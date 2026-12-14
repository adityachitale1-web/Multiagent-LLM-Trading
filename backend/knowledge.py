"""RAG knowledge base: a local vector index the desk retrieves evidence from.

What is in it
* market playbooks and central bank policy history: the Markdown files in knowledge/ (one passage per
  `## ` section, each with its source)
* company filings and anything else a trader adds in the app (POST /api/knowledge), saved to
  data/knowledge/added.json; filings are not bundled, because the app has no filings feed
* the trader's personal trading rules: every strategy they wrote in their own words, kept in sync
  with the strategy library

How it works
Passages are embedded as TF-IDF vectors (sublinear term frequency, unigrams and bigrams, L2-normalised)
and searched by cosine similarity, all in numpy on this machine: no external service, deterministic,
and the same query always returns the same passages. Before COS decides, the desk retrieves the top
passages for the market, its sector, the asset class and any release in the calendar window. They go
into COS's prompt as cited evidence (when a model is connected), into the decision record as
"knowledge", and into the audit log as a retrieval entry with the scores, so every call can be traced
back to the text it saw.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import Counter
from pathlib import Path

import numpy as np

from . import audit, config

SRC_DIR = config.ROOT / "knowledge"
ADDED = config.DATA_DIR / "knowledge" / "added.json"
ADDED.parent.mkdir(parents=True, exist_ok=True)
KINDS = ("playbook", "policy", "filing", "rules", "note")
_STOP = set("""a an the and or of to in on for with by at from as is are was were be been it its this that these those
not no but if then than so such into over under about after before during when while which who whom what how
can will would should could may might must do does did has have had their there they them you your we our""".split())


def tokens(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9.%-]*", text.lower()) if w not in _STOP and len(w) > 1]
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


def parse_markdown(text: str, default_source: str) -> list[dict]:
    """A Markdown file -> passages: one per `## ` section, with the file's kind and source."""
    title = re.search(r"^# (.+)$", text, re.M)
    kind = re.search(r"^kind:\s*(\w+)", text, re.M)
    src = re.search(r"^source:\s*(.+)$", text, re.M)
    out = []
    for m in re.finditer(r"^## (.+?)\n(.*?)(?=^## |\Z)", text, re.M | re.S):
        body = m.group(2).strip()
        if body:
            out.append({"title": m.group(1).strip(), "text": body, "kind": kind.group(1) if kind else "note",
                        "source": src.group(1).strip() if src else default_source,
                        "doc": title.group(1).strip() if title else default_source})
    return out


class Knowledge:
    def __init__(self, src_dir: Path = SRC_DIR, added: Path = ADDED) -> None:
        self.src_dir, self.added_file = Path(src_dir), Path(added)
        self._lock = threading.Lock()
        self.passages: list[dict] = []
        self._vocab: dict[str, int] = {}
        self._idf: np.ndarray | None = None
        self._mat: np.ndarray | None = None
        self._rules_sig = ""
        self.reload()

    # ------------------------------------------------------------------ content
    def _added(self) -> list[dict]:
        try:
            return json.loads(self.added_file.read_text()) if self.added_file.exists() else []
        except Exception:
            return []

    def _trader_rules(self) -> list[dict]:
        try:
            from .store import STRATEGIES
        except Exception:
            return []
        out = []
        for s in STRATEGIES.all():
            words = (getattr(s, "user_text", "") or "").strip()
            if s.source != "default" and words:
                out.append({"title": f"My rule: {s.name}", "text": words, "kind": "rules", "doc": "Your trading rules",
                            "source": f"your strategy '{s.name}' ({s.id})"})
        return out

    def reload(self) -> None:
        items = []
        for f in sorted(self.src_dir.glob("*.md")) if self.src_dir.exists() else []:
            if f.name.lower() != "readme.md":
                items += parse_markdown(f.read_text(encoding="utf-8"), f"knowledge/{f.name}")
        items += self._added() + self._trader_rules()
        for p in items:
            p["id"] = p.get("id") or hashlib.sha256((p["title"] + p["text"]).encode()).hexdigest()[:10]
        with self._lock:
            self.passages = items
            self._rules_sig = self._sig()
            self._build()

    def _sig(self) -> str:
        return hashlib.sha256(json.dumps([(p["title"], p["text"]) for p in self._trader_rules()]).encode()).hexdigest()

    def _build(self) -> None:
        docs = [Counter(tokens(p["title"] + " " + p["title"] + " " + p["text"])) for p in self.passages]
        df = Counter(t for d in docs for t in d)
        self._vocab = {t: i for i, t in enumerate(sorted(df))}
        n = max(1, len(docs))
        self._idf = np.array([math.log((1 + n) / (1 + df[t])) + 1 for t in sorted(df)]) if df else np.zeros(0)
        mat = np.zeros((len(docs), len(self._vocab)))
        for i, d in enumerate(docs):
            for t, c in d.items():
                mat[i, self._vocab[t]] = 1 + math.log(c)
        mat *= self._idf
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        self._mat = mat / np.where(norms == 0, 1, norms)

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(len(self._vocab))
        for t, c in Counter(tokens(text)).items():
            if t in self._vocab:
                v[self._vocab[t]] = 1 + math.log(c)
        v *= self._idf
        nrm = np.linalg.norm(v)
        return v / nrm if nrm else v

    # ------------------------------------------------------------------ API
    def search(self, query: str, k: int = 4, kinds: list[str] | None = None, min_score: float = 0.05) -> list[dict]:
        if self._sig() != self._rules_sig:          # the trader changed their strategies: re-index their rules
            self.reload()
        with self._lock:
            if self._mat is None or not len(self.passages):
                return []
            scores = self._mat @ self._vec(query)
            order = np.argsort(-scores)
            out = []
            for i in order:
                p = self.passages[int(i)]
                if scores[i] < min_score or (kinds and p["kind"] not in kinds):
                    continue
                out.append({**p, "score": round(float(scores[i]), 4)})
                if len(out) >= k:
                    break
            return out

    def add(self, title: str, text: str, kind: str = "note", source: str = "added in the app") -> dict:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not title.strip() or len(text.strip()) < 20:
            raise ValueError("give a title and at least a sentence of text")
        rows = self._added()
        p = {"title": title.strip()[:200], "text": text.strip()[:20000], "kind": kind, "source": source.strip()[:300] or "added in the app",
             "doc": "Added in the app", "added": time.time()}
        p["id"] = hashlib.sha256((p["title"] + p["text"]).encode()).hexdigest()[:10]
        rows.append(p)
        self.added_file.write_text(json.dumps(rows, indent=1))
        audit.record("settings", "you", {"knowledge_added": {k: v for k, v in p.items() if k != "text"}, "chars": len(p["text"])})
        self.reload()
        return p

    def delete(self, pid: str) -> bool:
        rows = self._added()
        keep = [r for r in rows if r.get("id") != pid]
        if len(keep) == len(rows):
            return False
        self.added_file.write_text(json.dumps(keep, indent=1))
        audit.record("settings", "you", {"knowledge_deleted": pid})
        self.reload()
        return True

    def summary(self) -> dict:
        return {"passages": len(self.passages), "by_kind": dict(Counter(p["kind"] for p in self.passages)),
                "index": "TF-IDF vectors (unigrams + bigrams), cosine similarity, local numpy",
                "docs": sorted({(p["doc"], p["kind"], p["source"]) for p in self.passages})}


KB = Knowledge()


def evidence_for(market, events: list[dict] | None = None, k: int = 4) -> list[dict]:
    """The passages COS sees for a decision on this market."""
    q = f"{market.name} {market.id} {market.sector} {market.asset_class} " + " ".join(e["title"] for e in events or [])
    if market.asset_class == "forex":
        q += " rupee dollar currency rate decision"
    elif market.asset_class == "commodities":
        q += " crude oil gold commodity dollar"
    else:
        q += " equities stocks rbi rate-sensitive"
    hits = KB.search(q, k)
    rules = KB.search(q, 2, kinds=["rules"], min_score=0.0)        # the trader's own rules always come along
    seen = {h["id"] for h in hits}
    hits += [r for r in rules if r["id"] not in seen]
    audit.record("tool_call", "KNOWLEDGE", {"tool": "retrieve", "inputs": {"query": q, "k": k},
                                            "output": [{"id": h["id"], "title": h["title"], "score": h["score"], "source": h["source"]} for h in hits]})
    return [{"id": h["id"], "title": h["title"], "kind": h["kind"], "source": h["source"], "score": h["score"],
             "text": h["text"][:700]} for h in hits]
