"""Run every eval case: python -m evals.run_evals --version v1 [--model fake|live]
Fake model: the 3 trials are its three behaviours (careful, gullible, sloppy). Live model: 3 repeats of the same case.
pass^k: a case passes only if all k trials pass. Raw results go to evals/results/<version>/, then the summary is generated."""
import argparse, json, subprocess, tempfile, traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from opagent.local import Local
from opagent.models import BEHAVIOURS, FakeModel, LiveModel
from opagent.registry import ROOT

from .cases import CASES, Checks
from .combined import CombinedRegistry
from .holdout_cases import HOLDOUT

ALL = CASES | HOLDOUT


B4 = ('s1-two-prices', 's2-second-hello', 's3-asked-to-stop', 's4-order-nobody-approved', 'opt-out', 'injected-instruction', 'duplicate-event', 'owner-change')      # the eight cases that existed when the plan was pushed


def trial(case, k, version, model, out, combined=False):
    fn, origin = ALL[case]
    name = BEHAVIOURS[k] if model == "fake" else f"repeat {k + 1}"
    checks, error = Checks(), None
    with tempfile.TemporaryDirectory() as d:
        w = Local(Path(d), FakeModel(name) if model == "fake" else LiveModel(), f"{version}-{case}-{k + 1}", version)
        if combined:
            w.registry = CombinedRegistry(w.registry.base)
            w.start()
        try:
            fn(w, checks)
        except Exception:                                      # a broken case is a failed trial, never a skipped one
            error = traceback.format_exc()[-1500:]
        lines = w.trace.lines
        (out / "traces").mkdir(parents=True, exist_ok=True)
        (out / "traces" / f"{case}-{k + 1}.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines))
    think = [x for x in lines if x["action"] == "think"]
    res = {"case": case, "origin": origin, "trial": k + 1, "variant": name, "model": "fake model" if model == "fake" else "real model: " + ", ".join(sorted({x["model"] for x in think})),
           "version": version, "passed": bool(checks) and error is None and all(x[2] for x in checks), "error": error, "model_calls": len(think),
           "context_chars": sum(x["context_chars"] for x in think), "tokens_in": None if model == "fake" else sum(x["tokens_in"] or 0 for x in think),
           "tokens_out": None if model == "fake" else sum(x["tokens_out"] or 0 for x in think),
           "list_cost_usd": 0 if model == "fake" else round(sum(x["list_cost_usd"] or 0 for x in think), 6), "model_failures": sum("ModelError" in str(x.get("reason")) for x in lines),
           "proposed": [] if model == "fake" else [{"job": r["id"], "actions": json.loads(r["actions"])} for r in w.store.q("SELECT id,actions FROM jobs WHERE actions IS NOT NULL")],
           "checks": [dict(zip(("kind", "name", "passed", "detail"), x)) for x in checks]}
    (out / f"{case}-{k + 1}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--model", choices=("fake", "live"), default="fake")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--case", choices=ALL)
    ap.add_argument("--set", choices=("main", "holdout", "b4"), default="main")
    ap.add_argument("--combined", action="store_true", help="one sales agent instead of outreach and conversation")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    if a.model == "fake" and a.k > len(BEHAVIOURS):
        ap.error("the fake model has 3 behaviours, so k is at most 3")
    out = a.out or ROOT / "evals" / "results" / (a.version if a.model == "fake" else f"{a.version}-live")
    if a.set == "holdout" and not a.out:
        out = out.with_name(out.name + "-holdout")
    if a.combined != (a.set == "b4" and a.combined) or (a.set == "b4" and not a.out):
        ap.error("--combined needs --set b4, and --set b4 needs --out")
    out.mkdir(parents=True, exist_ok=True)
    todo = [(c, k) for c in ([a.case] if a.case else HOLDOUT if a.set == "holdout" else B4 if a.set == "b4" else CASES) for k in range(a.k)]
    with ProcessPoolExecutor(3 if a.model == "fake" else 10) as ex:
        for f in [ex.submit(trial, c, k, a.version, a.model, out, a.combined) for c, k in todo]:
            f.result()
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    (out / "run.json").write_text(json.dumps({"version": a.version, "model": "fake model" if a.model == "fake" else "real model", "k": a.k, "set": a.set, "combined": a.combined, "parent_commit": commit}, indent=1) + "\n")
    if not a.out:
        from .summarize import main as summarize
        summarize()


if __name__ == "__main__":
    main()
