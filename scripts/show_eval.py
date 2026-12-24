"""Prints every failed check of one result folder: python scripts/show_eval.py evals/results/v2-live"""
import glob, json, sys

for f in sorted(glob.glob(sys.argv[1] + "/*-[0-9].json")):
    r = json.load(open(f))
    bad = [c for c in r["checks"] if not c["passed"]]
    print(f"{r['case']} {r['variant']}: {'pass' if r['passed'] else 'FAIL'} {len(bad)}/{len(r['checks'])} {(r['error'] or '')[-200:]}")
    for c in bad:
        print("   ", c["kind"], "|", c["name"][:90], "|", c["detail"][:230].replace("\n", " "))
