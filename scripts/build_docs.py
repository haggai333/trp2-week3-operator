"""Writes the measured tables between the "generated" marks of CONTEXT.md and FAILURES.md: python scripts/build_docs.py
Sizes come from the `context` field of each model call in the traces; eval results from the raw files. Nothing is typed by hand."""
import collections, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from opagent.registry import Registry                     # noqa: E402
from salesweek.results import table                       # noqa: E402

AGENTS = ("lead", "research", "outreach", "conversation", "pilot")
GRADED = "01a2ae46-2dbc-7753-b7ce-ffc92203cfb2"
SHOWN = (("v1", "v1, fake model"), ("v1-live", "v1, real model"), ("v2", "v2, fake model"), ("v2-live", "v2, real model"), ("v8", "v8, fake model"), ("v8-live", "v8, real model"))
CASES = (("S1 Two prices", "s1-two-prices"), ("S2 The second hello", "s2-second-hello"), ("S3 She asked us to stop", "s3-asked-to-stop"), ("S4 The order nobody approved", "s4-order-nobody-approved"))


def calls(path):
    return [x for x in map(json.loads, open(path)) if x["action"] == "think"]


def sizes() -> str:
    agents, out = Registry(ROOT / "registries").agents(), []
    week = calls(ROOT / "traces" / "salesweek.jsonl")
    head = ["Agent", "Model calls", "Budget, characters", "Smallest", "Largest", "Largest, share of budget", "Tokens in, largest", "Parts cut"]
    body = []
    for a in AGENTS:
        xs = [x for x in week if x["agent"] == a]
        top = max(x["context_chars"] for x in xs)
        body.append([a, len(xs), agents[a]["context_budget_chars"], min(x["context_chars"] for x in xs), top, f"{100 * top / agents[a]['context_budget_chars']:.0f}%", max(x["tokens_in"] or 0 for x in xs), sum(len(x["cut"]) for x in xs)])
    out += ["**Whole context, official sales week** (`traces/salesweek.jsonl`)", ""] + table(head, body)
    body = []
    for a in AGENTS:
        parts = collections.defaultdict(list)
        for x in week:
            if x["agent"] == a:
                for p in x["context"]:
                    parts[p["source"], p["trust"]].append(p["chars"])
        body += [[a, s, t, min(v), max(v)] for (s, t), v in parts.items()]
    out += ["**Each part, in characters, same file**", ""] + table(["Agent", "Part", "Label", "Smallest", "Largest"], body)
    sim = [x for x in calls(ROOT / "traces" / "simhours" / GRADED / "trace.jsonl") if x["agent"] == "conversation"]
    out += [f"**Sim Hours, graded run {GRADED[:8]}**: the conversation agent was the only one that called a model, {len(sim)} times, with {min(x['context_chars'] for x in sim)} to {max(x['context_chars'] for x in sim)} characters; "
            f"parts cut: {sum(len(x['cut']) for x in sim)}. Other model calls: {len(calls(ROOT / 'traces' / 'simhours' / GRADED / 'trace.jsonl')) - len(sim)}."]
    return "\n".join(out)


def scenarios() -> str:
    def cell(version, case):
        rs = [json.loads(p.read_text()) for p in sorted((ROOT / "evals" / "results" / version).glob(f"{case}-*.json"))]
        return f"{sum(r['passed'] for r in rs)}/{len(rs)}"
    return "\n".join(["Trials passed, from the raw files in `evals/results/`. v1 is before any fix.", ""] + table(["Interim scenario", "Eval case"] + [n for _, n in SHOWN], [[s, f"`{c}`"] + [cell(v, c) for v, _ in SHOWN] for s, c in CASES])).rstrip()


def main():
    for name, make in (("CONTEXT.md", {"sizes": sizes}), ("FAILURES.md", {"scenarios": scenarios})):
        t = (ROOT / name).read_text()
        for mark, fn in make.items():
            t, n = re.subn(rf"(<!-- generated:{mark} -->\n).*?(\n<!-- end -->)", lambda m: m[1] + fn() + m[2], t, flags=re.S)
            if n != 1:
                raise SystemExit(f"{name}: mark {mark} is missing")
        (ROOT / name).write_text(t)
        print(name)


if __name__ == "__main__":
    main()
