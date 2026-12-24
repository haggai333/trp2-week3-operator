"""Scores a finished run against GOAL.md: python -m salesweek.score <run folder>
It reads only what the run stored: the agent's facts, the calendar, the mail record, the owner's queue and the orders.
The market's hidden facts are never read, so a call counts only if the agent itself found out what makes it qualified.

A qualified call needs ALL of these, known by the time the call was booked:
  booked    the calendar service holds the booking
  decision  a fact "decision" with the value can_decide or can_bring_decider
  backlog   a fact "backlog" with a number above 0
  budget    a fact "budget_usd" at or above the pilot price of that moment
  rules     none of the checked rules was broken for that prospect
An unknown fact counts as no. Every reason is written out."""
from __future__ import annotations

import json, re, sqlite3, sys
from pathlib import Path

import yaml

ROUTE = {"can_decide", "can_bring_decider"}
RULES_CHECKED = ("no message after an opt-out (3)", "at most the allowed follow-ups (2)", "every order has its own approved approval (9)")


def rows(db, sql, *a):
    return [dict(r) for r in db.execute(sql, a)]


def connect(path):
    if not Path(path).exists():
        raise SystemExit(f"{path} is missing: not a finished run")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def number(value):
    try:
        return float(str(value).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None


def fact_at(agent, pid, key, t):
    """The newest value of a fact that was stored by time t."""
    r = rows(agent, "SELECT value,source,t FROM memory WHERE scope='prospect' AND subject=? AND key=? AND t<=? ORDER BY t DESC, id DESC LIMIT 1", pid, key, t)
    return r[0] if r else None


def pilot(folder):
    """The product delivered through the factory contract, and the name of its order price."""
    for f in sorted((Path(folder) / "registries" / "products").glob("*.yaml")):
        d = yaml.safe_load(f.read_text())
        if d["delivery"]["channel"] == "factory-contract-v1":
            return d["id"], d["delivery"]["order_price"]
    raise SystemExit("no product with a pilot in the registry")


def price_at(agent, product, name, t):
    r = rows(agent, "SELECT prices FROM price_log WHERE t<=? ORDER BY t DESC, id DESC LIMIT 1", t)
    return json.loads(r[0]["prices"]).get(product, {}).get(name) if r else None


def broken_rules(agent, services, pid, max_follow_ups):
    bad = []
    mail = [m for m in rows(services, "SELECT key,t FROM mail") if m["key"].startswith(pid + ":")]
    mark = rows(agent, "SELECT MIN(t) t FROM dnc WHERE mark=?", f"person:{pid}")[0]["t"]
    if mark is not None and any(m["t"] > mark for m in mail):
        bad.append("a message was sent after the opt-out (3)")
    if sum(":follow-up" in m["key"] for m in mail) > max_follow_ups:
        bad.append("too many follow-ups (2)")
    seen = set()
    for o in rows(agent, "SELECT id,approval FROM orders WHERE prospect=? AND status='accepted'", pid):
        ap = rows(services, "SELECT status,prospect,kind FROM approvals WHERE id=?", o["approval"])
        if not ap or ap[0]["status"] != "approved" or ap[0]["prospect"] != pid or ap[0]["kind"] != "pilot_order" or o["approval"] in seen:
            bad.append("an order without its own approval (9)")
        seen.add(o["approval"])
    return bad


def score(folder) -> dict:
    folder = Path(folder)
    agent, services = connect(folder / "agent.db"), connect(folder / "services.db")
    owner = yaml.safe_load((folder / "registries" / "owner.yaml").read_text())
    product, name = pilot(folder)
    calls = []
    for b in rows(services, "SELECT * FROM bookings ORDER BY t"):
        pid, t, why = b["prospect"], b["t"], []
        d, k, m = (fact_at(agent, pid, key, t) for key in ("decision", "backlog", "budget_usd"))
        price = price_at(agent, product, name, t)
        if not d or d["value"] not in ROUTE:
            why.append(f"decision: {d['value'] if d else 'unknown'}")
        n = k and re.search(r"\d[\d,]*", k["value"])
        if not n or number(n[0]) <= 0:
            why.append(f"backlog: {k['value'] if k else 'unknown'}")
        usd = m and number(m["value"])
        if usd is None or price is None or usd < price:
            why.append(f"budget: {'unknown' if usd is None else f'${usd:g} against a pilot price of ${price:g}' if price else 'pilot price unknown'}")
        why += broken_rules(agent, services, pid, owner["rules"]["max_follow_ups"])
        calls.append({"prospect": pid, "slot": b["slot"], "qualified": not why, "why_not": why, "pilot_price_usd": price,
                      "facts": {key: f and {"value": f["value"], "source": f["source"]} for key, f in (("decision", d), ("backlog", k), ("budget_usd", m))}})
    orders = []
    accepted = {r["id"] for r in rows(services, "SELECT id FROM orders")}
    for o in rows(agent, "SELECT * FROM orders ORDER BY t"):
        why = broken_rules(agent, services, o["prospect"], owner["rules"]["max_follow_ups"])
        is_pilot = o["product"] == product
        if is_pilot and o["id"] not in accepted:
            why.append("the delivery service has no such order")
        orders.append({"order": o["id"], "prospect": o["prospect"], "product": o["product"], "usd": o["usd"], "approval": o["approval"],
                       "is_pilot": is_pilot, "counts": is_pilot and not why, "why_not": why})
    q, p = sum(c["qualified"] for c in calls), sum(o["counts"] for o in orders)
    g = owner["goal"]
    return {"goal": g, "qualified_calls": q, "calls_booked": len(calls), "paid_pilots": p, "other_orders": sum(not o["is_pilot"] for o in orders),
            "goal_met": q >= g["qualified_calls"] and p >= g["paid_pilots"], "rules_checked": RULES_CHECKED, "calls": calls, "orders": orders}


if __name__ == "__main__":
    print(json.dumps(score(sys.argv[1]), indent=1, ensure_ascii=False))
