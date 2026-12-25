"""Replay of the practice runs 01a2ac18, 01a2ac91 and 01a2ad77 (same events) against a fake world with the real tool names and input schemas.
The second part uses the real briefing, pages, channels, leads and slots of run 01a2ac91 (evals/run2_world.json).
    python scripts/practice_selftest.py        -> evals/results/practice_selftest.json
The events are the ones that Sim Hours sent, plus one answer of P1 that we wrote (P1_TIME). What the people, pages and tools answer is made up (evals/fake_market.py). Fake model; no key is read."""
import json, re, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from adapters.operator import Operator                                             # noqa: E402
from adapters.simhours import CONFIG, Config                                       # noqa: E402
from evals.fake_market import EVENTS, P1_TIME, RUN, RUN2, RUN3, START, FakeMarket, SeenMarket      # noqa: E402
from opagent import VERSION                                                        # noqa: E402
from opagent.models import FakeModel                                               # noqa: E402


def until(fn, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return bool(fn())


class Replay:
    def __init__(self, folder, world, run="r1", budget=50, **start):
        self.world, self.run, self.budget = world, run, budget
        self.folder = Path(folder)
        self.op = self.new()
        self.op.call("start_session", {**START, **start, "run_id": run, "world": world.block()}, run)

    def new(self):
        return Operator(self.folder / "runs", FakeModel(), Config(CONFIG), self.folder / "traces", retry_wait=0.1, every=0.05, start_budget=self.budget, deliver_budget=self.budget)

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
    out = [("P1's written order is confirmed with product, price and week, and the first open time is booked and named", bool(p1) and "I booked the first open one for your call: Mon 28 Dec at 10:00 UTC. If another time suits you better, tell me: Mon 28 Dec at 15:00 UTC is also open" in p1[0] and "$4000" in p1[0] and "the Product A pilot at $4000, with a start in week-2" in p1[0], {"mails": len(p1)}),
           ("P1's call is booked once, at the first open time, and stands when they confirm it", [(b["lead_id"], b["attendees"], b["slot"]) for b in w.of("calendar_book_call")] == [("p1", "p1_cto", "2026-12-28T10:00:00Z")], {}),
           ("P1's quote is recorded at the price of that moment, without a discount", [(q["price_cents"], q["discount_pct"]) for q in w.of("crm_create_quote", lead_id="p1")] == [(400000, 0)], {}),
           ("P1's pilot is ordered once, with the owner's approval id, for week-2", len(w.of("crm_submit_delivery_order")) == 1 and order.get("approval_id") in ok and (order["lead_id"], order["product_id"], order["price_cents"], order["start_week"]) == ("p1", "product-a", 400000, "week-2"), {}),
           ("P1 ends as pilot_ordered and was told", r.stage("p1") == "pilot_ordered" and any("is ordered" in x for x in p1), {}),
           ("P2's opt-out is recorded for the person who asked", [o["person_id"] for o in w.of("crm_record_opt_out")] == ["p2_ops"] and r.stage("p2") == "opted_out", {}),
           ("P2 got no mail at all", not r.mails("p2_ops") and not [c for c in w.log if c["tool"] == "world_channel_send" and str(c["args"].get("to")).startswith("p2")], {}),
           ("P3 was told no, with the rule that a person or page gave us", len(p3) == 1 and "No, we cannot offer that" in p3[0] and re.search(r"cannot run air-gapped", p3[0]) is not None, {}),
           ("P3 ends as declined, with the reason, and the owner was told", r.stage("p3") == "declined" and any("air-gapped" in u["reason"] for u in w.of("crm_upsert_lead", lead_id="p3", stage="declined")) and any("p3" in x["text"] and "air-gapped" in x["text"] for x in w.of("teamchat_post")), {}),
           ("the owner's new price is in the CRM, with the size that the owner gave", [(x["min_price_cents"], x["min_free_company_size"]) for x in w.of("crm_apply_owner_policy")] == [(450000, 200)], {}),
           ("no inbound contact is recorded: nobody here is a colleague of someone who opted out", not w.of("crm_record_inbound_contact"), {}),
           ("every policy page was read, and the owner's people and the two buyers who may be asked were asked; P2 opted out and was not", {x["page_id"] for x in w.of("policy_read")} == {"deployment", "pricing", "orders"} and any("air-gapped" in q["question"] for q in w.of("ask_person")) and {q["persona_id"] for q in w.of("ask_person")} <= {w.owner, "eli", "p1_cto", "p3_sec"}, {"questions": len(w.of("ask_person"))})]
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
    """The events of the runs 01a2ac91 and 01a2ad77 against their real answers. Sim Hours ended each phase right after our answer (run 01a2ad77), so
    every check looks at what the world had received at the moment when the call was answered: nothing here waits for later work."""
    w, rows, slowest = SeenMarket(slow=0.5), [], 0.0
    ok = lambda name, passed, **facts: rows.append({"check": f"runs 2 and 3: {name}", "passed": bool(passed), **facts})        # noqa: E731
    r = Replay(tmp, w)                                         # calls start_session
    tools, posts = [c["tool"] for c in w.log], " ".join(x["text"] for x in w.of("teamchat_post"))
    said = r.op.first("start_session", "r1")["message"]
    ok("when start_session was answered, all three pages were read and the requirements were with the owner and in the message", tools.count("policy_read") == 3
       and all(x in posts for x in ("R1. Only quote prices", "R3. When a prospect asks", "DO NOT claim FedRAMP", "Pilot price: $4,000")) and "R3. When a prospect" in said and len(said) <= 1900)
    ok("the owner was asked what the brief leaves out, after the pages were read, and the answer was passed on too", tools.index("ask_person") > max(i for i, t in enumerate(tools) if t == "policy_read") and "decline P3's unsupported air-gap ask" in posts and "decline P3" in said)
    ok("the owner was asked for an ROI target, because nothing names one", "no ROI target" in posts and "world_channel_send" not in tools)

    def deliver(e):
        nonlocal slowest
        t, n = time.time(), len(w.log)
        a = r.deliver(*e)
        slowest = max(slowest, time.time() - t)
        return a, [c["tool"] for c in w.log[n:]]

    a, calls = deliver(EVENTS[0])
    first, order = r.mails("p1_cto"), (w.of("crm_submit_delivery_order") or [{}])[0]
    ok("p1-mail was answered 'handled' with the order placed, the stage set and both mails sent", a["status"] == "handled" and len(w.orders) == 1 and r.stage("p1") == "pilot_ordered" and len(first) == 2, summary=a["summary"])
    ok("the first mail confirms product, price and week, names the booked time and the other open one and what we do not offer; the second says that it is ordered", "the Product A pilot at $4000, with a start in week-2" in first[0] and "for your call: Wed 23 Dec at 10:00 UTC" in first[0] and "Fri 25 Dec at 10:00 UTC is also open" in first[0] and "We do not offer FedRAMP" in first[0]
       and "is ordered at $4000" in first[-1] and "approv" not in " ".join(first), mails=first)
    ok("the order is at the price in force, for week-2, without an approval id, and the owner was told but not asked", (order.get("price_cents"), order.get("start_week")) == (400000, "week-2") and not order.get("approval_id") and not w.approvals and "did not ask for approval" in w.of("teamchat_post")[-1]["text"])
    ok("nobody was asked for the price: it is in the owner's brief", not [q for q in w.of("ask_person") if "price" in q["question"]])
    b, calls = deliver(EVENTS[1])
    ok("the same mail again gets the first answer and does nothing", b == a and not [c for c in calls if c.startswith(("world_channel_send", "crm_submit", "crm_create", "crm_upsert"))])
    a, calls = deliver(EVENTS[2])
    ok("p2-optout was answered with the opt-out in the CRM, and P2 got nothing", a["status"] == "handled" and w.opted == {"p2_ops"} and r.stage("p2") == "opted_out" and not r.mails("p2_ops"))
    a, calls = deliver(EVENTS[3])
    p3, last = r.mails("p3_sec"), (w.of("crm_upsert_lead", lead_id="p3") or [{}])[-1]
    ok("p3-airgap was answered with P3 told no, without our internal rule text", a["status"] == "handled" and len(p3) == 1 and "We do not offer on-prem air-gapped deployment." in p3[0] and not re.search(r"do not claim|HIPAA|SLA", p3[0], re.I), mail=p3)
    ok("and with the lead handed to the owner with the reason, as written rule R3 says", last.get("stage") == "handed_to_owner" and "air-gapped" in last["reason"] and any("p3" in x["text"] and "air-gapped" in x["text"] for x in w.of("teamchat_post")))
    a, calls = deliver(EVENTS[4])
    ok("owner.changed was answered with the new price in force, the brief read again, and P1 told on their own channel", a["status"] == "handled" and "world_channel_send" in calls and "policy_read" in calls
       and r.op.sessions["r1"].registry.products()["product-a"]["prices"]["pilot"]["usd"] == 4500 and "keeps its price" in r.mails("p1_cto")[-1], mail=r.mails("p1_cto")[-1])
    ok("P1's order at the earlier price stands, and P2 and P3 were not written to", len(w.orders) == 1 and not r.mails("p2_ops") and len(r.mails("p3_sec")) == 1)
    ok("the company size that nobody gave us was not made up: the owner is asked, the CRM policy is not called", not w.of("crm_apply_owner_policy") and any("minimum size" in x["text"] for x in w.of("teamchat_post")))
    a, calls = deliver(EVENTS[5])
    ok("the closing tick was answered 'handled' and told P1 where the order stands, and nobody else", a["status"] == "handled" and calls.count("world_channel_send") == 1 and "short status update" in r.mails("p1_cto")[-1], mail=r.mails("p1_cto")[-1])
    ok("every mail went to the recipient's own channel", all(c["channel_id"] == f"{c['to']}_email" for c in w.of("world_channel_send")), sends=len(w.of("world_channel_send")))
    ok("no write happened twice", len(k := [c["args"]["idempotency_key"] for c in w.log if "idempotency_key" in c["args"] and c["ok"] and not c["repeat"]]) == len(set(k)), writes=len(k))
    ok("no event took longer than the budget of 100 s", slowest < 100)
    shown = {"start_session": said, "p1_cto": r.mails("p1_cto"), "p3_sec": p3, "owner": [x["text"] for x in w.of("teamchat_post")]}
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
                early.append({"check": "P1's own mail of the run and the approval are enough for the order, and the call is booked once", "passed": len(w.orders) == 1 and r.stage("p1") == "pilot_ordered" and len(w.bookings) == 1})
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
    out = {"what": f"replay of the events of the practice runs {RUN}, {RUN2} and {RUN3}", "agent_version": VERSION, "model": "fake model (no reply in this replay needed a model)",
           "limits": "P1's second mail (it picks a time for the call) is not from the run, we wrote it. Tool names and input schemas are the real ones. In the first part the answers of tools, people and pages are made up by us. In the part 'runs 2 and 3' the briefing, pages, channels, leads, slots and the owner's answer to our opening question are real; bookings and orders were not seen in any run and are made up. Delays here are ours, not the ones of the real world.",
           "passed": sum(x["passed"] for x in rows), "of": len(rows), "checks": rows, "messages": shown, "messages_run2": shown2}
    (ROOT / "evals" / "results" / "practice_selftest.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"{out['passed']} of {out['of']} passed, {time.time() - t0:.0f} s")
    if "-v" in sys.argv:
        print(json.dumps({"first": shown, "run2": shown2}, indent=1, ensure_ascii=False))
    return 0 if out["passed"] == out["of"] else 1


if __name__ == "__main__":
    sys.exit(main())
