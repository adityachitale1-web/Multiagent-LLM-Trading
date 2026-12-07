"""News headlines (Google News RSS) with publication times, plus a fast lexicon sentiment score.

The point-in-time rule applies: an agent deciding at time t only sees headlines published at or
before t. Headlines are scored with a finance word list (in the spirit of Loughran & McDonald,
2011) before the sentiment agent reads them.
"""
from __future__ import annotations

import email.utils
import hashlib
import logging
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import config
from .markets import Market, get

log = logging.getLogger(__name__)

POS = set("""beat beats surge surges soar soars jump jumps rally rallies gain gains record upgrade upgrades
outperform strong stronger growth profit profits rise rises rising boost boosts bullish buy expands expansion
higher wins win approval approves recovery rebound rebounds optimism dividend buyback raises raised robust
exceeds tops climbs climb inflows demand easing cut cuts""".split())
NEG = set("""miss misses plunge plunges slump slumps fall falls falling drop drops decline declines loss losses
downgrade downgrades weak weaker bearish sell selloff crash probe fraud lawsuit penalty fine fined default
lower cut cuts warning warns risk risks slowdown recession inflation outflows tariff tariffs war sanctions
resigns resignation halt halts slashes concern concerns fears volatile tumble tumbles""".split())
# "cut" is good for rates-sensitive assets but bad for guidance; it appears in both lists and cancels out.

_QUERY = {
    "equities": "{name} share price",
    "commodities": "{name} price",
    "forex": "{name} exchange rate",
}


def score_headline(text: str) -> float:
    words = re.findall(r"[a-z]+", text.lower())
    p = sum(w in POS for w in words)
    n = sum(w in NEG for w in words)
    return 0.0 if p + n == 0 else (p - n) / (p + n)


class News:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, list[dict]]] = {}

    def headlines(self, market_id: str, limit: int = 12) -> tuple[list[dict], str]:
        m = get(market_id)
        hit = self._cache.get(m.id)
        if hit and time.time() - hit[0] < 600:
            return hit[1][:limit], "google-news"
        items = None
        if config.DATA_SOURCE != "demo":
            items = self._google(m)
        if not items:
            return self._demo(m)[:limit], "demo"
        self._cache[m.id] = (time.time(), items)
        return items[:limit], "google-news"

    def _google(self, m: Market) -> list[dict] | None:
        name = m.name.split(" / ")[0] if m.asset_class != "forex" else m.id[:3] + " " + m.id[3:]
        q = _QUERY[m.asset_class].format(name=name) + " when:3d"
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research app)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                root = ET.fromstring(r.read())
            out = []
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                pub = it.findtext("pubDate")
                ts = int(email.utils.parsedate_to_datetime(pub).timestamp()) if pub else int(time.time())
                src = it.find("source")
                out.append({"title": title, "time": ts, "source": src.text if src is not None else "",
                            "url": it.findtext("link") or "", "score": score_headline(title)})
            out.sort(key=lambda x: -x["time"])
            return out
        except Exception as e:
            log.warning("News fetch failed for %s: %s", m.id, e)
            return None

    def _demo(self, m: Market) -> list[dict]:
        """Clearly labelled synthetic headlines so the sentiment agent has input offline."""
        from .feed import FEED
        df, _ = FEED.candles(m.id, "1d")
        r5 = float(df["close"].iloc[-1] / df["close"].iloc[-6] - 1)
        seed = int(hashlib.md5(f"{m.id}{int(time.time() // 3600)}".encode()).hexdigest()[:6], 16)
        good = [f"{m.name} gains as buyers return", f"Analysts upgrade outlook for {m.name}",
                f"{m.name} climbs on strong demand", f"Inflows boost {m.name}"]
        bad = [f"{m.name} falls amid risk-off mood", f"Concerns over slowdown weigh on {m.name}",
               f"{m.name} slips as traders book profits", f"Weak data drags {m.name} lower"]
        flat = [f"{m.name} steady ahead of key data", f"Traders await cues; {m.name} range-bound"]
        pool = (good * 3 + bad + flat) if r5 > 0.01 else (bad * 3 + good + flat) if r5 < -0.01 else (good + bad + flat * 2)
        now = int(time.time())
        out = []
        for i in range(8):
            t = pool[(seed + i * 7) % len(pool)]
            out.append({"title": "[DEMO] " + t, "time": now - i * 2700 - (seed % 900), "source": "demo feed",
                        "url": "", "score": score_headline(t)})
        return out


NEWS = News()
