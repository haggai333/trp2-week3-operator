"""Generates OFFER.md from the product entries: python -m opagent.offer_doc"""
from .registry import ROOT, Registry

WEEK2 = "https://github.com/haggai333/trp2-week2-harness"


def link(commit, f):
    return f"[{f}]({WEEK2}/{'tree' if f.endswith('/') else 'blob'}/{commit}/{f.rstrip('/')})"


def render(reg: Registry) -> str:
    out = ["# Offer", "Generated from `registries/products/` by `python -m opagent.offer_doc`. Do not edit by hand.",
           "Prices are simulated. Agents take a price from the registry at the moment of sending, not from this file.", ""]
    for p in sorted(reg.products().values(), key=lambda p: p["id"] != "support-desk"):
        cap = f"{p['capacity']['count']} " + ("at a time" if p["capacity"]["per"] == "at-once" else "a week")
        chan = {"factory-contract-v1": "Factory contract v1 (`submit_order`, `order_status`)", "owner-queue": "the owner's queue"}
        out += [f"## {p['name']}", f"{p['delivers']}.", "", f"- **Fits:** {p['fit']['summary']}."]
        out += [f"- **Price:** ${v['usd']:g} for {v['for']}." for v in p["prices"].values()]
        out += [f"- **Capacity:** {cap}.", f"- **Delivered through:** {chan[p['delivery']['channel']]}.", "",
                "### What we may claim", "| Id | Claim | Evidence (Week 2 repo) |", "|---|---|---|"]
        out += [f"| {c['id']} | {c['text']} | {', '.join(link(c['commit'], f) for f in c['evidence'])} |" for c in p["claims"]]
        out += ["", "### What it does not do, or has not shown"] + [f"- **{n['id']}** {n['text']}" for n in p["limits"]] + [""]
    out += ["Any claim that is not listed above is not made. The agent says it has no evidence and offers to ask the owner.", ""]
    return "\n".join(out)


if __name__ == "__main__":
    (ROOT / "OFFER.md").write_text(render(Registry()))
