"""Context assembly (code, not an agent). Each agent gets only the sources named in its registry entry, in that order,
within its size budget. Text from outside is labelled untrusted. The size of every part is measured for the trace."""
from __future__ import annotations

from dataclasses import dataclass, field

THREAD_MESSAGES = 6          # older messages are left out, not summarised: a summary could keep an old price as a fact
ORDER = ("goal", "rules", "signed_terms", "order_state", "owner_decision", "commitments", "prospect_card", "open_slots",
         "templates", "offer", "fit_signs", "prospect_memory", "system_memory", "business_memory", "pipeline_summary",
         "company_page", "thread")     # what is kept first when the budget is short


@dataclass
class Context:
    agent: dict
    subject: str | None
    trigger: str
    data: dict = field(default_factory=dict)       # source -> structured value (what the fake model reads)
    parts: list = field(default_factory=list)      # (source, trust, text)
    cut: list = field(default_factory=list)

    @property
    def chars(self):
        return len(self.agent["instructions"]) + sum(len(p[2]) for p in self.parts)

    def sizes(self):
        return [{"source": "instructions", "trust": "owner", "chars": len(self.agent["instructions"])}] + \
               [{"source": s, "trust": t, "chars": len(x)} for s, t, x in self.parts]

    def text(self) -> str:
        out = []
        for s, trust, x in self.parts:
            x = x.replace("<", "(").replace(">", ")") if trust == "untrusted" else x      # outside text cannot close its label
            out.append(f'<{s} trust="{trust}">\n{x}\n</{s}>')
        return "\n".join(out)


def bullet(rows):
    return "\n".join(f"- {r}" for r in rows) or "- none"


def assemble(store, registry, agent: dict, subject, trigger: str, extra: dict) -> Context:
    ctx = Context(agent, subject, trigger)
    p = store.prospect(subject) if subject else None
    owner = registry.owner()
    made = {}

    def put(source, trust, value, text):
        ctx.data[source] = value
        made[source] = (source, trust, text)

    for s in agent["context"]:
        if s == "goal":
            put(s, "owner", owner["goal"], str(owner["goal"]))
        elif s == "rules":
            put(s, "owner", owner["rules"], str(owner["rules"]))
        elif s == "pipeline_summary":
            rows = extra.get("candidates", [])
            counts = store.q("SELECT state, COUNT(*) n FROM prospects GROUP BY state")
            put(s, "code", rows, "states: " + ", ".join(f"{c['state']}={c['n']}" for c in counts) + "\n" +
                bullet(f"{r['id']}: next step {r['step']}, fit {r['fit']}" for r in rows))
        elif s == "fit_signs":
            signs = {k: v["fit"]["signs"] for k, v in registry.products().items()}
            put(s, "owner", signs, bullet(f"product id {k}: {', '.join(v)}" for k, v in signs.items()))
        elif s == "company_page":
            put(s, "untrusted", p["page"], p["page"])
        elif s == "prospect_card":
            card = {k: p[k] for k in ("id", "name", "company", "role", "fit_sign", "product")}
            put(s, "untrusted", {**card, "step": extra.get("step")}, str({**card, "step": extra.get("step")}))
        elif s == "offer":
            prods = registry.products()
            put(s, "owner", prods, "\n".join(
                f"product id {k}: {v['delivers']}. Fits: {v['fit']['summary']}. Price names: "
                + ", ".join(f"{{price:{n}}} for {x['for']}" for n, x in v["prices"].items()) + "\n"
                + bullet([f"{c['id']}: {c['text']}" for c in v["claims"]] + [f"{n['id']}: {n['text']}" for n in v["limits"]])
                for k, v in prods.items()))
        elif s == "templates":
            t = {k: {n: x["approved"] for n, x in v["templates"].items()} for k, v in registry.products().items()}
            put(s, "owner", t, str(t))
        elif s == "thread":
            rows = store.q("SELECT dir,body,t FROM messages WHERE prospect=? ORDER BY id", subject)
            shown = rows[-THREAD_MESSAGES:]
            head = f"({len(rows) - len(shown)} earlier messages are not shown)\n" if len(rows) > len(shown) else ""
            new = max((i for i, r in enumerate(shown) if r["dir"] == "in"), default=-1)
            put(s, "untrusted", shown, head + "\n---\n".join(
                f"{'THEM, NEWEST MESSAGE' if i == new else 'THEM' if r['dir'] == 'in' else 'US'}: {r['body']}" for i, r in enumerate(shown)))
        elif s == "prospect_memory":
            m = store.recall("prospect", subject)
            about = f"(We wrote to them about the product id {p['product']}. Answer about that product unless they ask for another.)\n" if p and p["product"] else ""
            put(s, "untrusted", {r["key"]: r["value"] for r in m}, about + bullet(f"{r['key']}: {r['value']} (from {r['source']})" for r in m))
        elif s in ("system_memory", "business_memory"):
            m = store.recall(s.split("_")[0], "all")
            put(s, "code", {r["key"]: r["value"] for r in m}, bullet(f"{r['key']}: {r['value']}" for r in m))
        elif s == "commitments":
            c = store.q("SELECT * FROM commitments WHERE prospect=? AND status!='withdrawn' ORDER BY id", subject)
            call = store.get(f"call:{subject}")
            orders = store.q("SELECT product,state FROM orders WHERE prospect=?", subject)
            extra_lines = ([f"call booked: {call['text']}"] if call else []) + [f"order placed: {o['product']}, state {o['state'] or 'new'}" for o in orders]
            put(s, "code", c, bullet(extra_lines + [f"{r['kind']} {r['product']} {r['price_name']} ${r['usd']:g} ({r['status']})" if r["usd"] else r["kind"] for r in c]))
        elif s in ("signed_terms", "order_state", "open_slots", "owner_decision"):
            v = extra.get(s)
            text = bullet(f"{x['id']}: {x['text']}" + (" (they already chose this one: book it now if they still want the call)" if x.get("wanted") else "") for x in v) if s == "open_slots" and v else str(v or "none")
            put(s, "owner" if s in ("signed_terms", "owner_decision") else "code", v, text)

    left = agent["context_budget_chars"] - len(agent["instructions"])
    keep = {}
    for s in sorted(made, key=ORDER.index):
        src, trust, text = made[s]
        if len(text) > left:
            ctx.cut.append({"source": s, "chars_cut": len(text) - max(left, 0)})
            text = text[-max(left, 0):] if left > 0 and s == "thread" else text[:max(left, 0)]
        left -= len(text)
        keep[s] = (src, trust, text)
    ctx.parts = [keep[s] for s in agent["context"] if s in keep]
    return ctx
