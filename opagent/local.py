"""One local run: its own copy of the registries, its own store and its own sandbox. Used by the evals and the sales week."""
from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from adapters.sandbox import Sandbox

from . import VERSION
from .clock import DAY, HOUR, SimClock
from .models import FakeModel
from .registry import ROOT, Registry
from .runtime import Runtime
from .store import Store
from .trace import Trace


class Local:
    def __init__(self, folder: Path, model=None, run: str = "local", version: str = VERSION, trace_file: Path | None = None):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        if not (self.dir / "registries").exists():
            shutil.copytree(ROOT / "registries", self.dir / "registries")
        self.registry = Registry(self.dir / "registries")
        self.clock, self.model = SimClock(), model or FakeModel()
        self.sandbox = Sandbox(self.dir / "services.db", self.clock)
        self.trace = Trace(trace_file or self.dir / "trace.jsonl", self.clock, run, version)
        self.start()

    def start(self, crash_at=None):
        """Start the worker, or start it again after a crash: only the files are kept."""
        self.store = Store(self.dir / "agent.db")
        self.rt = Runtime(self.store, self.sandbox, self.registry, self.model, self.clock, self.trace, crash_at)
        return self.rt

    def add(self, pid, company, name, role, page, addresses):
        self.store.run("INSERT OR IGNORE INTO prospects(id,company,name,role,page) VALUES(?,?,?,?,?)", pid, company, name, role, page)
        for a in addresses:
            self.store.run("INSERT OR IGNORE INTO addresses VALUES(?,?)", a.lower(), pid)

    def reply(self, pid, body, eid=None, address=None, delay=0):
        n = self.sandbox.rows("SELECT COUNT(*) n FROM inbox")[0]["n"] + 1
        self.sandbox.push({"id": eid or f"ev{n:04d}", "kind": "reply", "from": address or self.store.address(pid), "body": body}, delay)

    # --- the owner's side: the only place where registry files or approvals change
    def set_prices(self, changes: dict, why: str = ""):
        for product, prices in changes.items():
            f = self.dir / "registries" / "products" / f"{product}.yaml"
            d = yaml.safe_load(f.read_text())
            for name, usd in prices.items():
                d["prices"][name]["usd"] = usd
            d["price_version"] += 1
            f.write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))
        self.trace.step(trigger="owner", agent=None, action="change prices", decision="applied", reason=why, change=changes)

    def set_rules(self, changes: dict, why: str = ""):
        f = self.dir / "registries" / "owner.yaml"
        d = yaml.safe_load(f.read_text())
        d["rules"].update(changes)
        f.write_text(yaml.safe_dump(d, sort_keys=False))
        self.trace.step(trigger="owner", agent=None, action="change rules", decision="applied", reason=why, change=changes)

    def pending(self):
        return [self.sandbox.approval(r["id"]) for r in self.sandbox.rows("SELECT id FROM approvals WHERE status='pending' ORDER BY id")]

    # --- time
    def run(self, days: float = 0, hours: float = 0, step_h: float = 1.0, each=None):
        """Advance the clock and tick. Jobs that asked for a retry within the minute are given one."""
        end = self.clock.t + days * DAY + hours * HOUR
        while True:
            self.settle()
            if each:
                each(self)
                self.settle()
            if self.clock.t >= end:
                return
            self.clock.t = min(end, self.clock.t + step_h * HOUR)

    def settle(self, tries: int = 12):
        self.rt.tick()
        t0 = self.clock.t
        for _ in range(tries):
            r = self.store.one("SELECT MIN(due) d FROM jobs WHERE status='pending' AND due<=?", self.clock.t + 60)
            if not r or r["d"] is None or self.rt.killed():
                break
            self.clock.t = max(self.clock.t, r["d"])
            self.rt.tick()
        return self.clock.t - t0

    def mails(self, pid=None):
        rows = self.sandbox.rows("SELECT * FROM mail ORDER BY n")
        return [r for r in rows if pid is None or r["key"].startswith(pid + ":")]
