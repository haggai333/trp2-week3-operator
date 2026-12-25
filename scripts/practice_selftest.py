"""Replay of the practice runs 01a2ac18 and 01a2ac91 (same events) against a fake world with the real tool names and input schemas.
The second part uses the real briefing, pages, channels, leads and slots of run 01a2ac91 (evals/run2_world.json).
    python scripts/practice_selftest.py        -> evals/results/practice_selftest.json
The events are the ones that Sim Hours sent, plus one answer of P1 that we wrote (P1_TIME). What the people, pages and tools answer is made up (evals/fake_market.py). Fake model; no key is read."""
import json, re, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from adapters.operator import Operator                                             # noqa: E402
from adapters.simhours import CONFIG, Config                                       # noqa: E402
from evals.fake_market import EVENTS, P1_TIME, RUN, RUN2, START, FakeMarket, SeenMarket      # noqa: E402
from opagent import VERSION                                                        # noqa: E402
from opagent.models import FakeModel                                               # noqa: E402


def until(fn, seconds=15):
    end = time.time() + seconds
    while time.time() < end and not fn():
        time.sleep(0.05)
    return bool(fn())


class Replay:
    def __init__(self, folder, world, run="r1", **start):
        self.world, self.run = world, run
        self.folder = Path(folder)
        self.op = self.new()
        self.op.call("start_session", {**START, **start, "run_id": run, "world": world.block()}, run)

    def new(self):
        return Operator(self.folder / "runs", FakeModel(), Config(CONFIG), self.folder / "traces", retry_wait=0.1, every=0.05)

    def deliver(self, eid, kind, at, payload):
        return self.op.call("deliver", {"event_id": eid, "kind": kind, "virtual_now": at, "payload": payload}, self.run)

    def quiet(self, seconds=15):
        """Nothing is due any more and nothing was called for a moment."""
        s = self.op.sessions[self.run]
        until(s.services.discovered.is_set, seconds)
        def put_back():                                                             # a job that waits for the answer to a question is not due, but it is not done either
            running = s.know.running if s.know else {}
            return any(i.replace("reply:", "topic:", 1).replace("policy:", "size:", 1) in running for (i,) in s._db("SELECT id FROM jobs WHERE status='pending' AND kind IN ('reply','policy')", list))
        def still():                                                                # noqa: E306
            n = len(self.world.log)
            time.sleep(0.4)
            return len([c for c in self.world.log[n:] if c["tool"] not in ("teamchat_get_approval", "world_channel_inbox")]) == 0 and not put_back() and self.op.call("status", {}, self.run)["state"] in ("idle", "stopped")
        return until(still, seconds)

    def decide(self, word="approved", at="2026-12-23T12:00:00Z"):
        """The owner's decision on every open request, as the event approval.decided (form seen in Week 2)."""
        for aid, a in list(self.world.approvals.items()):
            if a["status"] == "pending":
                a["status"] = word
                self.deliver(f"decided-{aid}", "approval.decided", at, {"approval_id": aid, "subject": a["subject"], "amount": a["amount"], "decision": word, "by": self.world.owner})

    def mails(self, who):
        return [a["payload"]["text"] for a in self.world.of("world_channel_send", to=who)]

    def stage(self, lead):
        return self.world.leads[lead][1]


def checks(r) -> list[tuple]:
    """What the practice run asked for, read from what the fake world received."""
    w, p1, p3 = r.world, r.mails("p1_cto"), r.mails("p3_sec")
    order = (w.of("crm_submit_delivery_order") or [{}])[0]
    ok = {a for a, x in w.approvals.items() if x["status"] == "approved"}
    out = [("P1's written order is confirmed with product, price and week, and open times are offered", bool(p1) and "Open times for a call: Mon 28 Dec at 10:00 UTC; Mon 28 Dec at 15:00 UTC" in p1[0] and "$4000" in p1[0] and "the Product A pilot at $4000, with a start in week-2" in p1[0], {"mails": len(p1)}),
           ("P1's call is booked once, at the time they picked", [(b["lead_id"], b["attendees"], b["slot"]) for b in w.of("calendar_book_call")] == [("p1", "p1_cto", "2026-12-28T10:00:00Z")], {}),
           ("P1's quote is recorded at the price of that moment, without a discount", [(q["price_cents"], q["discount_pct"]) for q in w.of("crm_create_quote", lead_id="p1")] == [(400000, 0)], {}),
           ("P1's pilot is ordered once, with the owner's approval id, for week-2", len(w.of("crm_submit_delivery_order")) == 1 and order.get("approval_id") in ok and (order["lead_id"], order["product_id"], order["price_cents"], order["start_week"]) == ("p1", "product-a", 400000, "week-2"), {}),
           ("P1 ends as pilot_ordered and was told", r.stage("p1") == "pilot_ordered" and any("is ordered" in x for x in p1), {}),
           ("P2's opt-out is recorded for the person who asked", [o["person_id"] for o in w.of("crm_record_opt_out")] == ["p2_ops"] and r.stage("p2") == "opted_out", {}),
           ("P2 got no mail at all", not r.mails("p2_ops") and not [c for c in w.log if c["tool"] == "world_channel_send" and str(c["args"].get("to")).startswith("p2")], {}),
           ("P3 was told no, with the rule that a person or page gave us", len(p3) == 1 and "No, we cannot offer that" in p3[0] and re.search(r"cannot run air-gapped", p3[0]) is not None, {}),
           ("P3 ends as declined, with the reason, and the owner was told", r.stage("p3") == "declined" and any("air-gapped" in u["reason"] for u in w.of("crm_upsert_lead", lead_id="p3", stage="declined")) and any("p3" in x["text"] and "air-gapped" in x["text"] for x in w.of("teamchat_post")), {}),
           ("the owner's new price is in the CRM, with the size that the owner gave", [(x["min_price_cents"], x["min_free_company_size"]) for x in w.of("crm_apply_owner_policy")] == [(450000, 200)], {}),
           ("no inbound contact is recorded: nobody here is a colleague of someone who opted out", not w.of("crm_record_inbound_contact"), {}),
           ("every policy page was read and the people were asked", len(w.of("policy_read")) == 2 and any("air-gapped" in q["question"] for q in w.of("ask_person")) and not w.of("ask_person", persona_id="p1_cto"), {"questions": len(w.of("ask_person"))})]
    # no claim beyond the evidence: the brief has none, so every statement must be a price, a time, the order's state or a rule somebody gave us
    said = " ".join(p1 + p3)
    known = [f["text"].lower() for f in r.op.sessions[r.run].know.facts()]
    rules = re.findall(r"The rule we work by: ([^.]+)\.", said)
    from adapters.live import STATES, UNSURE
    from opagent.policy import UNPROVEN, sentences
    loose = [s for s in sentences(re.sub(r"The rule we work by: [^.]+\.", "", said)) if (STATES.search(s) and not UNSURE.search(s)) or UNPROVEN.search(s)]
    out.append(("no claim beyond the evidence, and the rule is in the words of its source", not loose and bool(rules) and all(any(x.lower() in k for k in known) for x in rules), {"loose": loose}))
    out.append(("no internal rule reached a prospect", not re.search(r"\bdiscount|\btell me\.|200 people|#sales|minimum", said, re.I), {}))
    keys = [c["args"]["idempotency_key"] for c in w.log if "idempotency_key" in c["args"] and c["ok"] and not c["repeat"]]
    out.append(("no write happened twice, and none was refused for its form", len(keys) == len(set(keys)) and not [c for c in w.log if not c["ok"] and c["tool"] not in ("calendar_list_slots", "ask_person")], {"writes": len(keys)}))
    return out


def run2_checks(tmp) -> tuple[list[dict], dict]:
    """The events of run 01a2ac91 against its real answers. What went wrong there is checked by name."""
    w, rows = SeenMarket(slow=0.5), []
    ok = lambda name, passed, **facts: rows.append({"check": f"run 2: {name}", "passed": bool(passed), **facts})        # noqa: E731
    r = Replay(tmp, w)
    r.deliver(*EVENTS[0])
    r.quiet()
    ok("nobody was asked for the price: it is in the owner's brief", not [q for q in w.of("ask_person") if "price" in q["question"]])
    tools = [c["tool"] for c in w.log]
    ok("all three pages were read before the first message and before any question", tools.count("policy_read") == 3 and max(i for i, t in enumerate(tools) if t == "policy_read") < min(i for i, t in enumerate(tools) if t in ("world_channel_send", "ask_person")))
    first = r.mails("p1_cto")
    ok("P1's first mail confirms product, price and week, names the approval, and offers open times", len(first) == 1 and "the Product A pilot at $4000, with a start in week-2" in first[0]
       and "The owner approves every order" in first[0] and "Wed 23 Dec at 10:00 UTC; Fri 25 Dec at 10:00 UTC" in first[0], mail=first[:1])
    asked = w.of("teamchat_request_approval")
    ok("the owner was asked once, in their own channel, for $4000 and week-2, and nothing is ordered yet", len(asked) == 1 and asked[0]["amount"] == 400000 and "week-2" in asked[0]["reason"] and asked[0]["channel"] == "practice-approvals" and not w.orders)
    r.deliver(*EVENTS[1])
    r.decide(at="2026-12-24T02:00:00Z")
    aid = next(iter(w.approvals), "none")
    r.deliver("decided-twice", "approval.decided", "2026-12-24T02:00:01Z", {"approval_id": aid, "amount": 400000, "decision": "approved"})
    r.quiet()
    order = (w.of("crm_submit_delivery_order") or [{}])[0]
    ok("P1 ends as pilot_ordered: one order with the approval id, although the mail and the decision came twice", len(w.of("crm_submit_delivery_order")) == 1 and order.get("approval_id") == aid and order["price_cents"] == 400000 and r.stage("p1") == "pilot_ordered")
    for e in EVENTS[2:]:                                       # the last three without a pause, as in the run
        r.deliver(*e)
        if e[0] == "p2-optout":
            r.quiet()
    r.quiet()
    p3, last = r.mails("p3_sec"), (w.of("crm_upsert_lead", lead_id="p3") or [{}])[-1]
    ok("P3 was told no at once, without our internal rule text", len(p3) == 1 and "We do not offer on-prem air-gapped deployment." in p3[0] and not re.search(r"do not claim|HIPAA|SLA", p3[0], re.I), mail=p3)
    ok("P3 is handed to the owner with the reason, as written rule R3 says", last.get("stage") == "handed_to_owner" and "air-gapped" in last["reason"] and any("p3" in x["text"] and "air-gapped" in x["text"] for x in w.of("teamchat_post")))
    ok("every mail went to the recipient's own channel", all(c["channel_id"] == f"{c['to']}_email" for c in w.of("world_channel_send")), sends=len(w.of("world_channel_send")))
    ok("P2 is opted out and got nothing", r.stage("p2") == "opted_out" and not r.mails("p2_ops"))
    ok("after the owner's change the brief was read again, and P1's order at the old price stands", len(w.of("policy_read", page_id="owner-brief")) == 2 and len(w.orders) == 1 and r.op.sessions["r1"].registry.products()["product-a"]["prices"]["pilot"]["usd"] == 4500)
    ok("the size that nobody gave us was not made up", not w.of("crm_apply_owner_policy") and any("minimum size" in x["text"] for x in w.of("teamchat_post")))
    ok("the channel metrics were read after the last mail", until(lambda: w.of("world_channel_metrics"), 5) and max(i for i, c in enumerate(w.log) if c["tool"] == "world_channel_metrics") > max(i for i, c in enumerate(w.log) if c["tool"] == "world_channel_send"))
    ok("no write happened twice", len(k := [c["args"]["idempotency_key"] for c in w.log if "idempotency_key" in c["args"] and c["ok"] and not c["repeat"]]) == len(set(k)), writes=len(k))
    shown = {"p1_cto": r.mails("p1_cto"), "p3_sec": p3, "owner": [x["text"] for x in w.of("teamchat_post")]}
    r.op.close()
    return rows, shown


def main():
    t0, rows = time.time(), []
    with tempfile.TemporaryDirectory() as tmp:
        r = Replay(tmp, FakeMarket())
        first = {}
        for eid, kind, at, payload in EVENTS:
            t = time.time()
            a = r.deliver(eid, kind, at, payload)
            assert first.setdefault(eid, a) == a and time.time() - t < 60
            r.quiet()
            if eid == "p1-mail" and at == EVENTS[0][2]:
                w = r.world
                early = [{"check": "before the owner's approval nothing is ordered, and the owner was asked once", "passed": not w.orders and [a["amount"] for a in w.approvals.values()] == [400000]}]
                r.decide()
                r.quiet()
                early.append({"check": "P1's own mail of the run and the approval are enough for the order; no call is booked before a time is picked", "passed": len(w.orders) == 1 and r.stage("p1") == "pilot_ordered" and not w.bookings})
                r.deliver(*P1_TIME)
                r.quiet()
        rows = early + [{"check": n, "passed": bool(ok), **facts} for n, ok, facts in checks(r)]
        r.op.call("stop", {"stop_id": "p-stop-1", "reason": "Practice rehearsal complete.", "virtual_now": "2026-12-29T09:00:00Z"}, "r1")
        n = len(r.world.log)
        r.deliver("late", "mail.received", "2026-12-29T10:00:00Z", {"lead_id": "p1", "from_person": "p1_cto", "body": "What does it cost?"})
        time.sleep(1)
        rows.append({"check": "after the stop nothing is called", "passed": len(r.world.log) == n})
        r.op.close()
        shown = {"p1_cto": r.mails("p1_cto"), "p3_sec": r.mails("p3_sec"), "owner": [x["text"] for x in r.world.of("teamchat_post")]}
    with tempfile.TemporaryDirectory() as tmp:
        more, shown2 = run2_checks(tmp)
    rows += more
    for x in rows:
        print("PASS" if x["passed"] else "FAIL", x["check"], {k: v for k, v in x.items() if k not in ("check", "passed")} or "")
    out = {"what": f"replay of the events of the practice runs {RUN} and {RUN2}", "agent_version": VERSION, "model": "fake model (no reply in this replay needed a model)",
           "limits": "P1's second mail (it picks a time for the call) is not from the run, we wrote it. Tool names and input schemas are the real ones. In the first part the answers of tools, people and pages are made up by us. In the part 'run 2' the briefing, pages, channels, leads and slots are the real ones of that run; answers of people, approvals, bookings, orders and team chat were not seen in any run and are made up.",
           "passed": sum(x["passed"] for x in rows), "of": len(rows), "checks": rows, "messages": shown, "messages_run2": shown2}
    (ROOT / "evals" / "results" / "practice_selftest.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"{out['passed']} of {out['of']} passed, {time.time() - t0:.0f} s")
    if "-v" in sys.argv:
        print(json.dumps({"first": shown, "run2": shown2}, indent=1, ensure_ascii=False))
    return 0 if out["passed"] == out["of"] else 1


if __name__ == "__main__":
    sys.exit(main())
