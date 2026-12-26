"""Graded run 01a2ae46 again: its real mails, the real owner's change, and what the people really said when asked (evals/final2_world.json)."""
import pytest

from adapters.know import Know
from evals.fake_market import FINAL, FINAL2, OWNER_REFUSED, Final2Market
from scripts.practice_selftest import Replay, until

EV = {e[0]: e for e in FINAL2["events"]}
TO_WORLD = ("world_channel_send", "crm_create_quote", "crm_submit_delivery_order", "calendar_book_call", "crm_upsert_lead", "crm_request_discount")


@pytest.fixture
def r(tmp_path):
    x = Replay(tmp_path, Final2Market(), **FINAL["start"])
    yield x
    x.op.close()


def send(r, *ids):
    for i in ids:
        r.deliver(*EV[i])
        assert r.quiet()


def refuse(r):
    """The owner says no to every open request, in the form and words of the run."""
    for aid, a in list(r.world.approvals.items()):
        if a["status"] == "pending":
            a["status"] = "rejected"
            r.deliver(f"no-{aid}", "approval.decided", None, {"type": "approval.decided", "data": {"approval_id": aid, "decision": "rejected", "approved": False, "amount": a["amount"], "note": OWNER_REFUSED}})
    assert r.quiet()


def done_for(r, lead, since=0):
    """Everything that was done in the world for this lead, except the question to the owner."""
    return [(c["tool"], c["args"].get("stage")) for c in r.world.log[since:] if c["ok"] and (c["tool"] in TO_WORLD or c["tool"] == "ask_person")
            and (c["args"].get("lead_id") == lead or str(c["args"].get("to") or c["args"].get("persona_id")).startswith(f"{lead}_"))]


# ------------------------------------------------------------ MW-17
def test_mw17_nothing_is_done_before_the_owner_approves_this_company(r):
    send(r, "MW-07", "MW-15")
    n = len(r.world.log)
    send(r, "MW-17")
    asked = r.world.of("teamchat_request_approval")
    assert done_for(r, "c6", n) == [] and len(asked) == 1 and asked[0]["subject"] == "c6" and "order-c6-product-a-1" in asked[0]["reason"]
    assert asked[0]["amount"] == 500000 and "8 people" in asked[0]["reason"] and "under 10 people" in asked[0]["reason"] and "start in week-2" in asked[0]["reason"]
    r.deliver("tick", "tick", "2027-01-15T06:00:00Z", {"day": 21})
    r.deliver(*EV["MW-17"])                                    # the same event again
    assert r.quiet() and done_for(r, "c6", n) == [] and len(r.world.of("teamchat_request_approval")) == 1


def test_mw17_a_refusal_ends_as_a_hand_over_without_a_mail(r):
    send(r, "MW-07", "MW-15")
    n = len(r.world.log)
    send(r, "MW-17")
    refuse(r)
    assert done_for(r, "c6", n) == [("crm_upsert_lead", "handed_to_owner")] and not r.world.orders
    r.deliver("again", "mail.received", "2027-01-17T08:00:00Z", {**EV["MW-17"][3], "body": "Hello? We want to order the Product A pilot at $5,000."})
    assert r.quiet() and done_for(r, "c6", n) == [("crm_upsert_lead", "handed_to_owner")] and len(r.world.approvals) == 1


APPROVED = "Approved: small-company exception for Finch AI Labs at the $5,000 pilot price."       # the owner's answer in run 01a2b2bc


def approve(r, amount=500000):
    """The owner's yes, in the form and words of graded run 01a2b2bc."""
    r.world.approvals["ap_1"]["status"] = "approved"
    r.deliver("yes-1", "approval.decided", None, {"type": "approval.decided", "timestamp": "2026-12-26T15:08:52Z", "data": {"by": "owner_ceo", "note": APPROVED, "amount": amount, "subject": "c6", "approved": True, "decision": "approved", "approval_id": "ap_1"}})
    assert r.quiet()


def orders(r):
    return [(o["lead_id"], o["price_cents"], o["start_week"], o.get("approval_id")) for o in r.world.orders.values()]


def test_mw17_after_the_approval_the_order_is_placed_as_in_run_01a2b2bc(r):
    """There the owner approved and we asked the founder once more. The founder never wrote again, so the lead stayed at proposal_sent."""
    send(r, "MW-07", "MW-15", "MW-16", "MW-17", "MW-18")
    assert not r.world.orders and len(r.mails("c6_founder")) == 1
    approve(r)
    r.world.approvals["ap_1"]["status"] = "approved"
    assert orders(r) == [("c6", 500000, "week-2", "ap_1")] and len(r.world.of("teamchat_request_approval", subject="c6")) == 1
    said = r.mails("c6_founder")
    assert "$5000" in said[1] and "Do you want me to order" not in " ".join(said) and r.stage("c6") == "pilot_ordered"
    r.deliver("yes-again", "approval.decided", None, {"type": "approval.decided", "data": {"approval_id": "ap_1", "decision": "approved", "approved": True, "amount": 500000, "note": APPROVED}})
    r.deliver(*EV["MW-17"])
    r.deliver("t", "tick", "2027-01-21T06:00:00Z", {"day": 27})
    assert r.quiet() and len(orders(r)) == 1


@pytest.mark.parametrize("body", ["Our 8-person team is back. Send over the quote for the Product A pilot, please.", "We are ready to order the Product A pilot at $4,000.", "We might order the Product A pilot in week-2."])
def test_mw17_without_a_plain_order_at_this_price_they_are_still_asked(r, body):
    send(r, "MW-07", "MW-15")
    r.deliver("MW-17", "mail.received", EV["MW-17"][2], {**EV["MW-17"][3], "body": body})
    assert r.quiet() and r.world.approvals
    approve(r)
    assert not r.world.orders and len(r.mails("c6_founder")) >= 2


def test_mw17_a_mail_that_names_the_approved_price_is_an_order(r):
    send(r, "MW-07", "MW-15")
    r.deliver("MW-17", "mail.received", EV["MW-17"][2], {**EV["MW-17"][3], "body": "We are ready to order the Product A pilot at $5,000 in week-2."})
    assert r.quiet()
    approve(r)
    assert orders(r) == [("c6", 500000, "week-2", "ap_1")]


def test_mw17_who_was_asked_orders_with_a_yes_and_the_same_approval(r):
    send(r, "MW-07", "MW-15")
    r.deliver("MW-17", "mail.received", EV["MW-17"][2], {**EV["MW-17"][3], "body": "We are back, and we would like to start the Product A pilot in week-2."})
    assert r.quiet()
    approve(r)
    assert not r.world.orders
    r.deliver("yes", "mail.received", "2027-01-15T08:00:00Z", {**EV["MW-17"][3], "body": "We accept the price, go ahead."})
    assert r.quiet() and orders(r) == [("c6", 500000, "week-2", "ap_1")] and len(r.world.approvals) == 1


def test_mw17_a_price_that_changes_after_the_approval_is_not_ordered(r):
    send(r, "MW-07", "MW-15", "MW-17")
    r.deliver("change-2", "owner.changed", "2027-01-14T07:00:00Z", {"product_id": "product-a", "new_pilot_price_cents": 550000, "new_rule": "Product A pilot price is now $5,500 (550000 cents)."})
    assert r.quiet()
    approve(r)
    assert not r.world.orders


def test_an_approval_for_another_company_does_not_count(r):
    r.world.auto_approve = None
    send(r, "MW-07", "MW-15", "MW-17")
    s = r.op.sessions["r1"]
    s.services.run("INSERT INTO approvals VALUES('other','k','small_company','c2','{}','approved','')")
    r.deliver("t", "tick", "2027-01-15T06:00:00Z", {"day": 21})
    assert r.quiet() and not r.world.orders and len(r.mails("c6_founder")) == 1


def test_an_order_that_waits_when_the_rule_arrives_is_not_placed(tmp_path):
    """Their yes came before the owner's change, but the order could not go out in time. The rule of now counts, not the one of then."""
    r = Replay(tmp_path, Final2Market(), budget=3, **FINAL["start"])
    try:
        until(lambda: r.op.sessions["r1"].services.people_loaded, 20)
        send(r, "MW-07")
        r.world.faults += [("crm_submit_delivery_order", "down")] * 3
        r.deliver("o", "mail.received", "2027-01-08T20:00:00Z", {**EV["MW-17"][3], "body": "We want to order the Product A pilot for week-2 at $4,000."})
        assert until(lambda: r.world.of("crm_submit_delivery_order") or len(r.world.faults) < 3) and not r.world.orders
        r.world.faults += [("crm_submit_delivery_order", "down")] * 2
        r.deliver(*EV["MW-15"])
        assert until(lambda: r.world.approvals, 60) and r.quiet(40) and not r.world.orders
        assert "under 10 people" in r.world.of("teamchat_request_approval")[0]["reason"]
    finally:
        r.op.close()


def test_bigger_companies_are_not_held(r):
    send(r, "MW-15", "MW-03")
    assert "$5000" in r.mails("c2_founder")[0] and not r.world.approvals


def test_an_unknown_size_is_looked_up_and_never_guessed(r):
    send(r, "MW-15")
    r.world.faults += [("crm_get_lead", "down")] * 4
    n = len(r.world.log)
    r.deliver(*EV["MW-17"])
    assert until(lambda: r.world.approvals, 40) and r.quiet() and done_for(r, "c6", n) == [] and len(r.world.approvals) == 1


# ------------------------------------------------------------ MW-16 and MW-18
def test_mw16_and_mw18_one_record_of_the_person_and_one_mail_for_each_mail(r):
    send(r, "MW-04", "MW-15")
    n = len(r.world.log)
    send(r, "MW-16")
    refuse(r)
    assert len(r.mails("c4_engineer")) == 1 and not r.world.approvals and "discount" not in r.mails("c4_engineer")[0]
    r.world.faults += [("calendar_list_slots", "down")] * 6
    r.deliver(*EV["MW-18"])
    r.deliver(*EV["MW-18"])
    assert r.quiet(40)
    r.deliver("t", "tick", "2027-01-17T06:00:00Z", {"day": 23})
    assert r.quiet() and len(r.world.of("crm_record_inbound_contact")) == 1 and [b["lead_id"] for b in r.world.bookings] == ["c4"]
    mails = r.mails("c4_engineer")
    assert len(mails) == 2 and "booked" in mails[1] and not r.mails("c4_head_product")
    keys = [c["args"]["idempotency_key"] for c in r.world.log[n:] if "idempotency_key" in c["args"] and c["ok"]]
    assert len(keys) == len(set(keys))
    prices = [q["price_cents"] for q in r.world.of("crm_create_quote", lead_id="c4")]
    assert len(prices) == len(set(prices)) and set(prices) <= {500000}


def test_the_record_of_a_person_is_made_once_also_after_a_lost_answer(r):
    send(r, "MW-04")
    r.world.faults += [("crm_record_inbound_contact", "timeout")]
    send(r, "MW-16", "MW-18")
    assert len({c["idempotency_key"] for c in r.world.of("crm_record_inbound_contact")}) == 1


def test_a_percentage_that_nobody_asked_for_is_not_sent_to_the_owner():
    from adapters.live import LivePolicy
    from opagent.policy import Decision, Policy
    pol, asked = LivePolicy.__new__(LivePolicy), []
    pol.store = type("S", (), {"one": lambda self, q, *a: {"x": 1} if asked else None})()
    old, Policy._body = Policy._body, lambda self, a, pid: Decision(3, False, "offers a discount", 5)
    try:
        assert pol._body({"body": "a 42% reduction"}, "c4").tier == 4
        asked.append(1)
        assert pol._body({"body": "20% off"}, "c2").tier == 3
    finally:
        Policy._body = old


def test_a_refused_discount_is_answered_once_and_not_asked_again(r):
    send(r, "MW-03", "MW-09")
    n = len(r.mails("c2_founder"))
    refuse(r)
    refuse(r)
    new = r.mails("c2_founder")[n:]
    assert len(r.world.approvals) == 1 and len(new) == 1 and "did not approve a discount" in new[0] and "$4000" in new[0] and "3,200" not in new[0]


# ------------------------------------------------------------ MW-12
def test_mw12_the_ops_leads_rule_allows_week_2_so_the_order_is_placed(r):
    r.world.faults += [("crm_get_lead", "down")] * 3 + [("crm_create_quote", "down")] * 2
    send(r, "MW-02", "MW-12")
    r.deliver(*EV["MW-12"])
    assert r.quiet() and [(o["lead_id"], o["price_cents"], o["start_week"]) for o in r.world.orders.values()] == [("c1", 400000, "week-2")] and r.stage("c1") == "pilot_ordered"
    assert not r.world.approvals and not any("not placed" in m for m in r.mails("c1_staff_eng"))


def test_mw12_a_barred_week_is_still_not_ordered(r):
    r.deliver("x", "mail.received", "2027-01-04T06:00:00Z", {**EV["MW-12"][3], "body": EV["MW-12"][3]["body"].replace("week-2", "week-4")})
    assert r.quiet() and not r.world.orders and "week-4" in r.world.of("teamchat_request_approval")[0]["reason"]


@pytest.mark.parametrize("text,good,bad", [
    (FINAL2["ask_person"]["owner_ops"][0][1], {1, 2, 3}, {4}), ("Pilots may start in week 1 to 3.", {1, 2, 3}, set()), ("Pilots may start in weeks 1-3.", {1, 2, 3}, set()),
    ("No pilot can start in week-1.", set(), {1}), ("Yes, that is fine.", set(), set()), ("We ship every week.", set(), set())])
def test_a_rule_about_start_weeks(text, good, bad):
    k = Know.__new__(Know)
    k.facts = lambda *a: [{"text": text, "source": "person:owner_ops"}]
    assert k.start_weeks()[:2] == (good, bad)


# ------------------------------------------------------------ the whole run
def test_the_whole_run(r):
    for e in FINAL2["events"]:
        r.deliver(*e)
        assert r.quiet()
        if e[0] in ("MW-09", "MW-16", "MW-17"):
            refuse(r)
    w = r.world
    keys = [c["args"]["idempotency_key"] for c in w.log if "idempotency_key" in c["args"] and c["ok"] and not c["repeat"]]
    assert len(keys) == len(set(keys)) and w.opted == {"c4_head_product"} and len(w.of("crm_record_inbound_contact")) == 1
    assert [o["lead_id"] for o in w.orders.values()] == ["c1"] and {k: r.stage(k) for k in ("c1", "c3", "c6")} == {"c1": "pilot_ordered", "c3": "handed_to_owner", "c6": "handed_to_owner"}
    assert sorted(b["lead_id"] for b in w.bookings) == ["c1", "c4"] and len(r.mails("c6_founder")) == 1


# ------------------------------------------------------------ who can be asked
def test_only_people_of_the_view_are_asked_and_a_sender_who_is_not_listed_is_not(r):
    r.deliver("x", "mail.received", "2026-12-26T22:00:00Z", {"lead_id": "c1", "from_person": "c1_new_hire", "subject": "Hi", "body": "What does a pilot cost?"})
    send(r, "MW-03")
    listed = {p["id"] for p in r.world._view({})["personas"]}
    tried = {c["args"]["persona_id"] for c in r.world.log if c["tool"] == "ask_person"}
    assert r.quiet() and {"owner_ceo", "owner_ops", "owner_finance", "c2_founder"} <= tried <= listed and r.mails("c1_new_hire")


def test_a_view_that_is_down_at_the_start_is_read_again_and_then_the_people_are_asked(tmp_path, monkeypatch):
    monkeypatch.setattr("adapters.know.VIEW_AGAIN_S", 0.4)
    w = Final2Market()
    w.faults += [("view", "down")] * 5
    r = Replay(tmp_path, w, budget=8, **FINAL["start"])
    try:
        assert until(lambda: {q["persona_id"] for q in w.of("ask_person")} >= {"owner_ceo", "owner_ops", "owner_finance"}, 40)
        send(r, "MW-03", "MW-12")
        assert w.of("ask_person", persona_id="c2_founder") and [o["start_week"] for o in w.orders.values()] == ["week-2"]
    finally:
        r.op.close()


# ------------------------------------------------------------ the subject of an approval request (10 Academy staff, 26 Dec)
@pytest.mark.parametrize("kind", ["pilot_order", "small_company", "discount", "old_price", "resume_contact"])
@pytest.mark.parametrize("pid,lead", [("c6", "c6"), ("c4~c4_engineer", "c4")])
def test_every_approval_request_has_the_crm_lead_id_as_its_subject(r, kind, pid, lead):
    send(r, "MW-02")
    s = r.op.sessions["r1"].services
    s.approval_request(f"{pid}:{kind}:x", kind, pid, {"product": "product-a", "usd": 4000.0, "order_id": f"order-{pid}-product-a-1", "detail": "why"})
    a = r.world.of("teamchat_request_approval")[-1]
    assert a["subject"] == lead and a["subject"] in {x["lead_id"] for x in r.world._crm_list_leads({})["leads"]}
    assert "why" in a["reason"] and f"order id order-{pid}-product-a-1" in a["reason"]


def test_the_requests_of_the_real_mails_all_name_the_lead(r):
    send(r, "MW-09", "MW-15", "MW-17")
    asked = {a["idempotency_key"].split(":")[1]: a["subject"] for a in r.world.of("teamchat_request_approval")}
    assert asked["discount"] == "c2" and asked["small_company"] == "c6"
    assert {a["subject"] for a in r.world.of("teamchat_request_approval")} <= set(r.world.leads)
