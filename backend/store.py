"""Strategy library: the three defaults plus the user's own strategies, saved to data/strategies.json."""
from __future__ import annotations

import json
import threading

from . import config
from .strategies import Strategy, default_strategies

_FILE = config.DATA_DIR / "strategies.json"


class StrategyStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: dict[str, Strategy] = {s.id: s for s in default_strategies()}
        if _FILE.exists():
            try:
                for d in json.loads(_FILE.read_text()):
                    s = Strategy.from_dict(d)
                    if s.id in self.items and s.source == "default":
                        # keep code-defined defaults, but remember tuning results
                        self.items[s.id].last_backtest = s.last_backtest
                    else:
                        self.items[s.id] = s
            except Exception:
                pass

    def save(self) -> None:
        with self._lock:
            _FILE.write_text(json.dumps([s.to_dict() for s in self.items.values()], default=float))

    def get(self, sid: str) -> Strategy | None:
        return self.items.get(sid)

    def all(self) -> list[Strategy]:
        return list(self.items.values())

    def put(self, s: Strategy) -> Strategy:
        self.items[s.id] = s
        self.save()
        return s

    def delete(self, sid: str) -> None:
        s = self.items.get(sid)
        if s and s.source != "default":
            del self.items[sid]
            self.save()


STRATEGIES = StrategyStore()
