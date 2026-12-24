"""The four-week compressed sales week: python -m salesweek.run --out <folder> [--model fake|live] [--official]
--official writes the traces and weekly memory snapshots into traces/ and memory/. It refuses to start until the forecast
(gate B2) is committed AND pushed. Without it, everything stays in --out."""
import argparse, json, subprocess
from pathlib import Path

from market.owner_sim import ScriptedOwner
from market.simulator import Market
from opagent import VERSION
from opagent.clock import DAY
from opagent.local import Local
from opagent.models import FakeModel, LiveModel
from opagent.registry import ROOT

WEEKS = 4
FORECAST = "forecasts/sales-week.md"


def forecast_pushed() -> bool:
    here = (ROOT / FORECAST).exists() and (ROOT / FORECAST).read_text()
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"origin/main:{FORECAST}"], capture_output=True, text=True)
    return bool(here) and r.returncode == 0 and r.stdout == here


def run(out: Path, model, version=VERSION, memory: Path | None = None, trace_file: Path | None = None):
    if (out / "agent.db").exists():
        raise SystemExit(f"{out} already holds a run")
    w = Local(out, model, "salesweek", version, trace_file)
    market, owner = Market(w), ScriptedOwner(w)
    market.load()
    memory = memory or out / "memory"
    memory.mkdir(parents=True, exist_ok=True)

    def each(w):
        market.step(w)
        owner.step(w)
    for week in range(1, WEEKS + 1):
        w.run(days=(week * 7 * DAY - w.clock.t) / DAY, step_h=1, each=each)
        (memory / f"week-{week}.json").write_text(json.dumps({"week": week, "model": model.label, "version": version, **w.store.snapshot()}, indent=1, ensure_ascii=False) + "\n")
    return w


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", choices=("fake", "live"), default="fake")
    ap.add_argument("--official", action="store_true")
    a = ap.parse_args()
    if a.official and not forecast_pushed():
        raise SystemExit(f"gate B2: {FORECAST} is not committed and pushed yet")
    w = run(a.out, FakeModel() if a.model == "fake" else LiveModel(), memory=ROOT / "memory" if a.official else None,
            trace_file=ROOT / "traces" / "salesweek.jsonl" if a.official else None)
    print("model:", w.model.label)
    print("states:", {r["state"]: r["n"] for r in w.store.q("SELECT state, COUNT(*) n FROM prospects GROUP BY state")})
    print("messages:", len(w.mails()), "| orders:", len(w.sandbox.rows("SELECT 1 FROM orders")), "| calls:", len(w.sandbox.rows("SELECT 1 FROM bookings")),
          "| held jobs:", w.store.q("SELECT id,why FROM jobs WHERE status='held'"), "| repeats seen by services:", len(w.sandbox.rows("SELECT 1 FROM repeats")))
