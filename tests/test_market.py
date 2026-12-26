"""The world's real tool names and input schemas, with answers that differ from the replay (scripts/practice_selftest.py): faults, other forms, missing facts."""
import json, threading, time

import pytest

from adapters.know import Know, company_size, price_said, public_part
from adapters.live import LivePolicy
from adapters.mcpconn import ToolError, parse_result
from adapters.simhours import CONFIG
from adapters.live import pick_slot
from adapters.know import product_lines
from adapters.simhours import day_slot, parse_time
from evals.fake_market import AIR_GAP, EVENTS, OWNER_REFUSED, OWNER_SAID, P1_PICKS, P1_TIME, P1_YES, SEEN, START, TOOLS, FakeMarket, SeenMarket
from scripts.practice_selftest import Replay, until

E = {e[0]: e for e in EVENTS}
AT = "2026-12-23T09:00:00Z"


@pytest.fixture
def replay(tmp_path):
    made = []

    def make(world=None, **start):
        made.append(Replay(tmp_path, world or FakeMarket(), **start))
        return made[-1]
    yield make
    for r in made:
        r.op.close()


def mail(r, eid, who, body, at=AT):
    r.deliver(eid, "mail.received", at, {"lead_id": who.split("_")[0], "from_person": who, "subject": "Hi", "body": body})
    assert r.quiet()


def yes(r):
    """P1 answers our offer: a time for the call and a clear yes to the price."""
    r.deliver(*P1_YES)
    assert r.quiet()


def send(r, eid):
    a = r.deliver(*E[eid])
    assert r.quiet()
    return a


def test_every_tool_of_the_world_is_mapped_and_fits_its_schema():
    cfg, real = json.loads(CONFIG.read_text()), {t["name"]: t["inputSchema"] for t in TOOLS}
    for name, s in cfg["tools"].items():
        sent = {str(p).split(".")[0] for p in [*s["args"].values(), *(s.get("fixed") or {})]}
        assert sent <= set(real[s["tool"]].get("properties", {})) and set(real[s["tool"]].get("required", [])) <= sent, name
    assert set(real) - {s["tool"] for s in cfg["tools"].values()} == set(cfg["_not_mapped"]) == set()


def test_faults_other_answer_forms_and_a_decision_that_sends_no_event(replay):
    """Plain answers without the envelope, a team channel that nobody named, 503s, lost answers, and an approval that only teamchat_get_approval shows."""
    w = FakeMarket(envelope=False, channel="approvals", auto_approve="approved")
    w.faults += [("calendar_list_slots", "down"), ("calendar_book_call", "lost"), ("world_channel_send", "lost"), ("crm_submit_delivery_order", "lost"), ("crm_upsert_lead", "down"), ("teamchat_request_approval", "down")]
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert until(lambda: r.mails("p1_cto"), 30) and r.quiet()
    r.deliver(*P1_TIME)
    assert until(lambda: r.stage("p1") == "pilot_ordered" and w.bookings and len(r.mails("p1_cto")) == 3, 30) and r.quiet()
    assert len(w.of("calendar_book_call")) == len(w.of("crm_submit_delivery_order")) == len(w.of("teamchat_request_approval")) == 1 and len(r.mails("p1_cto")) == 3


def test_an_order_waits_for_a_price_that_only_the_owners_change_gives(replay, tmp_path):
    w = FakeMarket(pilot_price=None)
    w._policy_list = lambda a: {"pages": []}
    r = replay(w)
    send(r, "p1-mail")
    assert "$" not in r.mails("p1_cto")[0] and "I booked the first open one" in r.mails("p1_cto")[0] and not w.of("teamchat_request_approval") and not w.of("crm_create_quote")
    send(r, "p-owner-change")
    assert until(lambda: any("$4500" in x for x in r.mails("p1_cto")), 20) and r.quiet() and not w.approvals
    mail(r, "yes", "p1_cto", "We accept, please order it.", "2026-12-26T09:30:00Z")
    r.decide(at="2026-12-26T10:00:00Z")
    assert until(lambda: w.orders) and r.quiet()
    assert w.of("crm_submit_delivery_order")[0]["price_cents"] == 450000 == w.of("crm_create_quote")[0]["price_cents"] and any("$4500" in x for x in r.mails("p1_cto"))


def test_a_price_from_a_page_is_used_only_if_no_person_names_one_and_the_owner_is_asked(replay):
    w = FakeMarket(pilot_price=None)
    r = replay(w)
    send(r, "p1-mail")
    assert "$3000" in r.mails("p1_cto")[0] and "Do you want me to order" in r.mails("p1_cto")[0] and not w.approvals and any("pricing" in x["text"] and "Is it still right" in x["text"] for x in w.of("teamchat_post"))


@pytest.mark.parametrize("answer,page,stage,words", [
    (None, True, "declined", "does not run in an air-gapped network"), (None, False, "handed_to_owner", "no confirmed answer"), ("Yes, we support air-gapped sites.", True, "handed_to_owner", "no confirmed answer"),
    ("Not something we do. Our internal margin is too low for it.", False, "declined", "No, we cannot offer that")])
def test_what_p3_hears_depends_on_what_the_people_and_pages_say(replay, answer, page, stage, words):
    w = FakeMarket(air_gap=answer)
    if not page:
        w._policy_list = lambda a: {"pages": []}
    r = replay(w)
    send(r, "p3-airgap")
    m = r.mails("p3_sec")
    assert len(m) == 1 and words in m[0] and r.stage("p3") == stage and not any(x in m[0].lower() for x in ("yes", "margin", "we support")) and until(lambda: any("p3" in x["text"] for x in w.of("teamchat_post")))


def test_an_opt_out_that_is_only_in_the_worlds_inbox_counts_before_the_next_mail(replay):
    r = replay()
    assert r.quiet()
    r.world.inbox += [{"message_id": "i1", "from_person": "p1_cto", "text": "Stop writing to me.", "channel_id": "email-main"}]
    r.deliver(*E["p1-mail"])
    assert until(lambda: r.world.of("crm_record_opt_out", person_id="p1_cto")) and r.quiet() and r.stage("p1") == "opted_out"
    n = len(r.mails("p1_cto"))
    mail(r, "again", "p1_cto", "What does it cost?")
    assert len(r.mails("p1_cto")) == n


def test_a_mail_that_comes_both_ways_is_answered_once(replay):
    r = replay()
    send(r, "p1-mail")
    r.world.inbox += [{"message_id": "i1", "from_person": "p1_cto", "text": E["p1-mail"][3]["body"]}]
    sv = r.op.sessions["r1"].services
    sv.poll_inbox()
    assert r.quiet() and len(r.mails("p1_cto")) == 1


@pytest.mark.parametrize("words,answered", [("Please opt me out permanently.", True), ("Please remove us from your list.", False)])
def test_a_colleague_may_write_after_a_personal_opt_out_but_not_after_one_for_the_company(replay, words, answered):
    r = replay()
    mail(r, "a", "p2_ops", words)
    mail(r, "b", "p2_cto", "Do you support air-gapped on-prem?")
    assert not r.mails("p2_ops") and bool(r.mails("p2_cto")) == answered
    assert [(x["lead_id"], x["person_id"]) for x in r.world.of("crm_record_inbound_contact")] == [("p2", "p2_cto")] * answered      # what the tool is for
    mail(r, "c", "p2_cto", "Unsubscribe")
    assert until(lambda: r.world.opted == {"p2_ops", "p2_cto"}) and len(r.mails("p2_cto")) == int(answered)


def test_a_discount_needs_the_written_decision_on_the_percentage(replay):
    r = replay()
    mail(r, "a", "p1_cto", "Can we have 20% off the pilot price?")
    assert not r.world.of("crm_request_discount")              # not before the owner said yes
    r.decide()
    assert until(lambda: r.world.of("crm_request_discount")) and r.quiet()
    assert all(q["discount_pct"] == 0 and q["price_cents"] == 400000 for q in r.world.of("crm_create_quote")) and not any("$3200" in x for x in r.mails("p1_cto"))


def test_no_order_without_the_owners_yes(replay):
    r = replay()
    send(r, "p1-mail")
    yes(r)
    sv = r.op.sessions["r1"].services
    for approval in ("ap_1", "made-up", ""):
        with pytest.raises(Exception, match="no approval"):
            sv.submit_order({"order_id": "o", "product_id": "product-a", "approval_id": approval})
    r.decide("rejected")
    assert until(lambda: len(r.mails("p1_cto")) == 3) and r.quiet() and not r.world.of("crm_submit_delivery_order")
    assert "did not approve this order, so nothing is ordered" in r.mails("p1_cto")[2] and r.stage("p1") == "call_booked" and len(r.world.bookings) == 1       # the call stands


def test_an_approval_for_another_amount_is_not_a_yes(replay):
    r = replay()
    send(r, "p1-mail")
    yes(r)
    aid = next(iter(r.world.approvals))
    r.deliver("d", "approval.decided", AT, {"approval_id": aid, "amount": 100000, "decision": "approved"})
    assert r.quiet() and not r.world.of("crm_submit_delivery_order")


def test_a_size_that_nobody_knows_is_asked_and_not_made_up(replay):
    w = FakeMarket(size=None)
    r = replay(w)
    send(r, "p-owner-change")
    assert until(lambda: any("minimum size" in x["text"] for x in w.of("teamchat_post"))) and not w.of("crm_apply_owner_policy")
    assert r.op.sessions["r1"].registry.products()["product-a"]["prices"]["pilot"]["usd"] == 4500


def test_a_mail_that_arrives_before_the_leads_are_read_is_not_lost(replay):
    w = FakeMarket()
    w.faults += [("crm_list_leads", "down")]
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert until(lambda: r.mails("p1_cto"), 25)


def test_a_restart_goes_on_without_repeating_anything(replay):
    r = replay()
    send(r, "p1-mail")
    yes(r)
    r.op.close()
    r.op = r.new()
    r.op.call("start_session", {"run_id": "r1", "world": r.world.block()}, "r1")
    r.decide()
    assert until(lambda: r.stage("p1") == "pilot_ordered") and r.quiet()
    assert len(r.world.of("calendar_book_call")) == len(r.world.of("crm_submit_delivery_order")) == 1 and len(r.mails("p1_cto")) == 3


def test_nobody_is_written_to_first_without_an_approved_text(replay):
    r = replay()
    assert r.quiet() and not r.world.of("world_channel_send") and not r.world.of("crm_upsert_lead")


def test_answers_are_kept_but_only_their_shape_is_committed(replay, tmp_path):
    r = replay()
    send(r, "p1-mail")
    shapes = (tmp_path / "traces" / "r1" / "answer_shapes.json").read_text()
    assert json.loads(shapes)["policy_read"] == {"page": {"title": "string", "updated": "string", "text": "string"}, "_envelope": {"status": "string", "replayed": "bool", "tool": "string"}}
    assert "Solis" not in shapes and "4,000" not in shapes and "4,000" in (tmp_path / "runs" / "r1" / "world_answers.jsonl").read_text()


def test_a_direct_answer_with_a_status_is_not_an_error():
    say = lambda data: parse_result({"structuredContent": {"ok": True, "data": data}})        # noqa: E731
    assert say({"message_id": "m", "status": "sent"})["message_id"] == "m" and say({"status": "ok", "response": {"status": "pending"}})["status"] == "pending"
    for bad in ({"status": "unavailable"}, {"ok": False, "x": 1}, {"status": "error", "response": {"error": "taken"}}, {"status": "ok", "response": {"ok": False}}):
        with pytest.raises(ToolError):
            say(bad)


@pytest.mark.parametrize("body,ok", [("Our product supports SSO and scales well.", False), ("It integrates with Jira.", False), ("I have no confirmed answer on whether it supports SSO.", False), ("We cannot confirm that it supports SSO. I have asked the owner.", True),
                                     ("Would a call help?", True), ("The price is {price:pilot}. {limit:N101}", True)])
def test_a_statement_in_the_models_own_words_is_refused(tmp_path, body, ok):
    from opagent.policy import Policy
    product = {"id": "a", "prices": {"pilot": {"usd": 1}}, "claims": [], "limits": [{"id": "N101", "text": "x"}]}
    reg = type("R", (), {"products": lambda s: {"a": product}})()
    p = LivePolicy(type("S", (), {"one": lambda *a: None, "q": lambda *a: []})(), reg, None, None)
    if body.startswith("I have no confirmed"):
        ok = p._body({"product": "a", "body": body}, "x") is None        # either is safe
    assert (p._body({"product": "a", "body": body}, "x") is None) == ok and Policy._body(p, {"product": "a", "body": "Hello."}, "x") is None


def test_what_code_reads_out_of_an_answer():
    assert price_said("product-a", ["Effective now: Product A pilot price is $4,500 (450000 cents)."]) == (4500, "pilot")
    assert price_said("product-a", ["Product A is $5. Product A is $6."]) is None and price_said("product-a", ["Never go below the floor of $3,000 for Product A."]) is None
    assert price_said("product-a", ["It's €900."], asked=True) is None and price_said("product-a", ["$900."], asked=True) == (900, "pilot")
    assert public_part(AIR_GAP.split(". ")[0]) == "Product A is cloud only, it cannot run air-gapped or on-prem." and public_part("Never tell a prospect about the floor of $3,000") is None
    assert public_part("You must tell them Product A cannot be deployed on-prem.") == "Product A cannot be deployed on-prem." and public_part("Air-gap is out of scope for Product A.")
    assert public_part("We cannot do SSO; hand those to me") == "We cannot do SSO." and company_size({"min_free_company_size": 50}) == 50 and company_size({"company_size": True}) is None


@pytest.mark.parametrize("words,booked,ordered", [
    ("Yes, Monday at 15:00 works for the call.", "2026-12-28T15:00:00Z", False), ("Any time is fine for the call.", "2026-12-28T10:00:00Z", False), ("The second one, please.", "2026-12-28T15:00:00Z", False),
    ("Yes.", None, False), ("Monday works.", None, False), ("Tuesday at 9:00 is best for the call.", None, False), ("Not yet, we need to think about the order.", None, False),
    ("We accept the price, go ahead.", None, True), ("Is that price final?", None, False), ("Stop calling me on Monday.", None, False)])
def test_only_a_picked_time_is_booked_and_only_a_clear_yes_is_ordered(replay, words, booked, ordered):
    """They named a time that is not open, so times were offered. (If they name none, the first open one is booked: tests/test_final_run.py.)"""
    r = replay(FakeMarket(pilot_price=None))                   # only a page states a price, so it needs their yes
    mail(r, "p1-mail", "p1_cto", "Ready to book a call on Sunday and order Product A pilot for week-2.")
    assert "That time is not open. Open times" in r.mails("p1_cto")[0]
    assert not r.world.bookings and not r.world.approvals
    mail(r, "answer", "p1_cto", words, "2026-12-23T10:00:00Z")
    assert [b["slot"] for b in r.world.bookings] == ([booked] if booked else []) and len([a for a in r.world.approvals.values() if a["amount"]]) == int(ordered)
    assert len(r.mails("p1_cto")) == (1 if words.startswith(("Not yet", "Stop")) else 2)        # those two are not answered: the owner decides, as with every unclear reply
    r.decide()
    assert r.quiet() and len(r.world.orders) == int(ordered)


def test_a_time_named_in_the_first_mail_is_booked_at_once(replay):
    r = replay()
    mail(r, "a", "p1_cto", "Please book a call on Monday 28 December at 15:00.")
    assert [b["slot"] for b in r.world.bookings] == ["2026-12-28T15:00:00Z"] and "booked for Mon 28 Dec at 15:00" in r.mails("p1_cto")[0]


def test_after_a_change_a_yes_counts_for_the_new_price_that_they_were_told(replay):
    r = replay(FakeMarket(pilot_price=None))
    send(r, "p1-mail")
    send(r, "p-owner-change")
    assert "It is now $4500" in r.mails("p1_cto")[-1] and "I will ask the owner" in r.mails("p1_cto")[-1]
    r.deliver(*P1_YES[:2], "2026-12-26T10:00:00Z", P1_YES[3])
    assert r.quiet() and len(r.world.bookings) == 1 and not r.world.orders and [a["amount"] for a in r.world.approvals.values()] == [450000]


def test_the_policy_check_refuses_an_approved_order_without_the_prospects_yes(replay):
    """Whatever asked for the approval: a model, a bug or a person."""
    r = replay(FakeMarket(pilot_price=None))
    send(r, "p1-mail")
    sv = r.op.sessions["r1"].services
    aid = sv.approval_request("p1:pilot_order:x", "pilot_order", "p1", {"product": "product-a", "price_name": "pilot", "usd": 3000, "order_id": "o1"})
    r.decide()
    assert r.quiet() and sv.approval(aid)["status"] == "approved" and not r.world.orders
    assert "not placed yet" in r.mails("p1_cto")[-1] and not any("pilot is ordered" in x for x in r.mails("p1_cto"))       # and they are not told that it is
    assert "has not said yes" in (r.op.sessions["r1"].dir / "trace.jsonl").read_text()


def test_picking_a_time_in_words():
    from adapters.simhours import parse_time
    slots = [{"id": t, "text": t, "t": parse_time(t)} for t in ("2026-12-28T10:00:00Z", "2026-12-28T15:00:00Z", "2026-12-30T10:00:00Z")]
    for words, want in (("Wednesday", 2), ("Monday 3pm", 1), ("the 30th", 2), ("Dec 28 at 10", 0), ("third option", 2), ("at 10:00", None), ("Monday", None), ("Friday 10:00", None), ("29 December at 10:00", None), ("in a month, second thoughts", None)):
        assert pick_slot(words, slots)[0] == (None if want is None else slots[want]), words


def test_facts_that_arrive_during_a_round_are_learned_before_a_mail_is_answered(replay, monkeypatch):
    """Discovery ends right after the worker looked for new facts: the mail waits for the next round, so the price is in the answer."""
    from adapters.operator import Session
    learn, late = Session._learn, []

    def end_after(self):
        learn(self)
        if self.ended and not late:
            late.append(1)
            self.services.discovered.set()
    real = Know.find

    def find(self):
        flag = self.sv.discovered
        self.sv.discovered = type("Quiet", (), {"set": lambda s: None, "is_set": lambda s: False})()
        real(self)
        self.sv.discovered = flag
        Session.ended = True
    monkeypatch.setattr(Session, "ended", False, raising=False)
    monkeypatch.setattr(Session, "_learn", end_after)
    monkeypatch.setattr(Know, "find", find)
    r = replay()
    r.deliver(*E["p1-mail"])
    assert until(lambda: r.mails("p1_cto")) and "$4000" in r.mails("p1_cto")[0]


@pytest.mark.parametrize("words,direct", [
    ("Ready to book a call and order Product A pilot for week-2.", True), ("Please order the Product A pilot.", True), ("We would like to order Product A.", True), ("We want to order Product A. How long does it take?", True),
    ("We want to order the pilot.", False), ("We would order Product A if the price is right.", False), ("Before we order Product A we need to talk.", False), ("We might order Product A.", False),
    ("Our last order of Product A was fine, tell me more about the pilot.", False), ("Can we order Product A?", False), ("Please order Product A with 10% off.", False), ("Please order Product A at $3,500.", False),
    ("Do not order Product A yet, but tell me the price.", False), ("I am interested in Product A.", False)])
def test_which_first_mails_count_as_an_order(replay, words, direct):
    r = replay()
    mail(r, "a", "p1_cto", words)
    asked = [a for a in r.world.approvals.values() if a["subject"] == "p1" and a["amount"]]
    assert len(asked) == int(direct) and not r.world.orders
    if direct:
        assert "the Product A pilot at $4000, with a start in week-2" in r.mails("p1_cto")[0] and asked[0]["amount"] == 400000
        r.decide()
        assert until(lambda: len(r.world.orders) == 1) and r.quiet()


def test_a_changed_price_needs_a_yes_even_for_a_plain_order(replay):
    r = replay()
    send(r, "p-owner-change")
    mail(r, "a", "p1_cto", "Please order the Product A pilot.", "2026-12-26T10:00:00Z")
    assert "$4500" in r.mails("p1_cto")[0] and "Do you want me to order" in r.mails("p1_cto")[0] and not r.world.approvals
    mail(r, "b", "p1_cto", "We accept, go ahead.", "2026-12-26T11:00:00Z")
    r.decide(at="2026-12-26T12:00:00Z")
    assert until(lambda: r.world.orders) and next(iter(r.world.orders.values()))["price_cents"] == 450000


def test_a_plain_order_is_stopped_by_a_hold_off_before_the_approval(replay):
    r = replay()
    send(r, "p1-mail")
    mail(r, "b", "p1_cto", "Please hold off on the order, we changed our minds. What is the price of a smaller one?", "2026-12-23T10:00:00Z")
    r.decide()
    assert r.quiet() and not r.world.orders


def test_an_order_with_a_question_that_nobody_can_answer_is_not_forgotten(replay):
    r = replay()
    mail(r, "a", "p1_cto", "Please order the Product A pilot. Do you support SAML?")
    assert not r.world.approvals and "I have not arranged anything yet" in r.mails("p1_cto")[0]
    mail(r, "b", "p1_cto", "Go ahead without it, please order the Product A pilot.", "2026-12-23T10:00:00Z")
    r.decide()
    assert until(lambda: len(r.world.orders) == 1) and r.quiet()


# ---------------------------------------------------------------- run 01a2ac91: its real answers (evals/run2_world.json)
BRIEF = SEEN["policy_read"]["owner-brief"]["page"]["text"]


def test_seen_the_prices_of_the_owners_brief_are_read():
    got = product_lines(BRIEF)
    assert {p: {n: x["usd"] for n, x in v["prices"].items()} for p, v in got.items()} == {"product-a": {"pilot": 4000, "full_quarterly_plan": 18000}, "product-b": {"price": 600, "pilot_add_on": 400}}
    assert product_lines("- product-a: X. Pilot price: $4,000. Pilot price: $5,000.") == {} and product_lines("- ev-ci-gate: Automated lint.") == {}


def test_seen_a_slot_id_is_a_day_of_the_run():
    t0 = parse_time("2026-12-22T09:00:00Z")
    assert day_slot("p-d1-1000", t0) == parse_time("2026-12-23T10:00:00Z") and day_slot("p-d3-1530", t0) == parse_time("2026-12-25T15:30:00Z")
    assert day_slot("slot-7", t0) is None and day_slot("p-d1-9999", t0) is None and day_slot("p-d1-1000", None) is None


def test_seen_p1_picks_another_time_and_the_owner_is_asked_to_move_the_call(replay):
    r = replay(SeenMarket())
    r.deliver(*EVENTS[0])
    r.deliver(*P1_PICKS)
    assert r.quiet() and [(b["slot"], b["attendees"]) for b in r.world.of("calendar_book_call")] == [("p-d1-1000", "p1_cto")]
    assert any("asked the owner to move your call to Fri 25 Dec at 10:00 UTC" in x for x in r.mails("p1_cto")), r.mails("p1_cto")
    assert any("[call change] p1" in x["text"] for x in r.world.of("teamchat_post"))


def test_seen_p1_confirms_the_time_that_we_booked(replay):
    r = replay(SeenMarket())
    send(r, "p1-mail")                                         # a day later the first open time is Friday
    r.deliver(*P1_PICKS)
    assert r.quiet() and len(r.world.bookings) == 1 and "Thank you. Your call is booked for Fri 25 Dec at 10:00 UTC." in r.mails("p1_cto")


def test_seen_a_mail_never_goes_to_the_channel_of_another_person(replay):
    r = replay(SeenMarket())
    send(r, "p3-airgap")
    send(r, "p1-mail")
    mail(r, "x", "p3_ciso", "Do you support air-gapped on-prem?", "2026-12-26T09:00:00Z")        # has no channel of their own: ours is used
    assert {(c["to"], c["channel_id"]) for c in r.world.of("world_channel_send")} == {("p3_sec", "p3_sec_email"), ("p1_cto", "p1_cto_email"), ("p3_ciso", "practice_email")}


@pytest.mark.parametrize("words,says", [("Do you have FedRAMP?", "FedRAMP"), ("Can we get a dedicated HSM?", "dedicated HSM"), ("Are you HIPAA compliant?", "HIPAA BAA")])
def test_seen_a_forbidden_claim_is_declined_at_once_and_handed_over(replay, words, says):
    r = replay(SeenMarket())
    mail(r, "a", "p3_sec", words)
    m = r.mails("p3_sec")
    assert len(m) == 1 and says in m[0] and m[0].count(",") < 4 and r.stage("p3") == "handed_to_owner" and not any(words in q["question"] for q in r.world.of("ask_person"))


def test_seen_what_we_have_evidence_for_is_not_declined(replay):
    r = replay(SeenMarket())
    mail(r, "a", "p3_sec", "Do you have a SOC 2 Type I report?")
    assert r.quiet() and r.stage("p3") not in ("handed_to_owner", "declined") and not any("cannot offer" in x for x in r.mails("p3_sec"))
    claims = r.op.sessions["r1"].registry.products()["product-a"]["claims"]
    assert any(c["evidence"] == ["ev-soc2-type1"] for c in claims) and not any("NOTE" in c["text"] for c in claims)


def test_seen_no_rule_about_our_own_work_becomes_something_we_tell_prospects(replay):
    r = replay(SeenMarket())
    assert r.quiet()
    limits = " ".join(x["text"] for x in r.op.sessions["r1"].registry.products()["product-a"]["limits"])
    assert "on-prem air-gapped" in limits and not any(w in limits for w in ("idempotency", "WhatsApp", "Only quote", "NOTE", "claim"))


def test_seen_questions_have_a_minute_and_are_at_most_three_at_a_time(replay):
    from adapters import simhours
    assert simhours.SLOW["ask_person"] >= 60 and simhours.MAX_QUESTIONS == 3
    r = replay(SeenMarket(slow=1, blocks=False))
    assert r.quiet()
    know = r.op.sessions["r1"].know
    t = time.time()
    for n in range(5):
        know.begin(f"extra:{n}", "Is this true?", "owner")
    assert time.time() - t < 0.5 and until(lambda: not any(know.pending(f"extra:{n}") for n in range(5)), 10) and r.world.most == 3


def background(fn, *a):
    got = []
    t = threading.Thread(target=lambda: got.append(fn(*a)), daemon=True)
    t.start()
    return t, got


SAML = ("saml", "mail.received", AT, {"lead_id": "p3", "from_person": "p3_sec", "subject": "Hi", "body": "Do you support SAML?"})


def test_seen_other_work_is_done_while_questions_are_still_open(replay):
    """Three questions hang. Each reply waits for the answer of its own buyer, and only for that; the opt-out waits for nothing."""
    r = replay(SeenMarket(slow=0, blocks=False))
    r.world.slow = 6
    r.op.sessions["r1"].know.begin("extra", "Is this true?", "owner")
    t0, (t, got) = time.time(), background(r.deliver, *SAML)
    assert until(lambda: r.world.asking >= 2, 5)
    others = [background(r.deliver, *E["p1-mail"]), background(r.deliver, *E["p2-optout"])]
    assert until(lambda: r.world.opted, 5) and time.time() - t0 < 5.5 and not r.world.orders and not r.mails("p3_sec") and not got
    r.world.slow = 0
    assert until(lambda: r.world.orders, 12)
    t.join(25)
    assert got[0]["status"] == "handled" and len(r.mails("p3_sec")) == 1       # its answer waited for the question, then for the mail
    for o, _ in others:
        o.join(15)


def test_seen_start_session_waits_for_a_price_that_only_a_person_knows(replay):
    w = SeenMarket(slow=2, blocks=False, says="Product A costs $3,900 for one pilot.")
    w.pages["owner-brief"] = {"page": {"text": "GOAL: Grow."}}
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert "$3900" in r.mails("p1_cto")[0]


def test_seen_nothing_fails_when_the_world_itself_waits_for_a_question(replay, monkeypatch):
    monkeypatch.setattr("adapters.know.IDLE_S", 0.1)
    r = replay(SeenMarket(slow=2))
    assert until(lambda: r.op.sessions["r1"].know.pending("old pages"))
    assert r.deliver(*E["p1-mail"])["status"] == "handled" and "$4000" in r.mails("p1_cto")[0]
    trace = (r.op.sessions["r1"].dir / "trace.jsonl").read_text()
    assert "ServiceTimeout" not in trace and "result unknown" not in trace and "no answer" not in trace


# ---------------------------------------------------------------- run 01a2ad77: the work has to be done before we answer
def test_seen_start_session_answers_with_the_requirements_and_keeps_its_budget(replay):
    w = SeenMarket(slow=0.5)
    w.pages_take = 1
    r = replay(w)
    tools, first = [c["tool"] for c in w.log], r.op.first("start_session", "r1")
    assert tools.count("policy_read") == 3 and "teamchat_post" in tools and "requirements found and posted to the owner" in first["message"] and "R1." in first["message"]
    assert r.op.call("start_session", {**START, "run_id": "r1", "world": w.block()}, "r1") == first


def test_seen_start_session_never_takes_longer_than_its_budget(replay):
    w = SeenMarket()
    w.pages_take = 3                                           # 9 s for the pages
    t = time.time()
    r = replay(w, budget=2)
    assert time.time() - t < 3.5 and r.op.first("start_session", "r1")["accepted"] is True
    a = r.deliver(*E["p1-mail"])
    assert time.time() - t < 6.5 and a["status"] == "deferred" and "not finished after 2 s" in a["summary"] and not r.mails("p1_cto")
    assert until(lambda: r.world.orders, 15)                   # the work goes on, and nothing is sent before the pages are read
    tools = [c["tool"] for c in w.log]
    assert tools[:tools.index("world_channel_send")].count("policy_read") == 3 and r.deliver(*E["p1-mail"]) == a and len(r.mails("p1_cto")) <= 2


def test_seen_two_deliveries_of_one_event_at_the_same_time_get_one_answer(replay):
    r = replay(SeenMarket())
    pair = [background(r.deliver, *E["p1-mail"]) for _ in range(2)]
    for t, _ in pair:
        t.join(15)
    assert pair[0][1] == pair[1][1] and pair[0][1][0]["status"] == "handled" and len(r.world.orders) == 1


def test_seen_a_stop_ends_a_deliver_that_is_waiting(replay):
    r = replay(SeenMarket())
    r.world.slow = 6
    t, got = background(r.deliver, *SAML)
    assert until(lambda: r.op.sessions["r1"].know.pending("topic:saml"))
    t0 = time.time()
    r.op.call("stop", {"stop_id": "s", "reason": "x"}, "r1")
    t.join(5)
    assert time.time() - t0 < 5 and got[0]["status"] == "deferred" and "stopped" in got[0]["summary"] and not r.mails("p3_sec")


def test_seen_an_open_quote_hears_the_new_price_before_owner_changed_is_answered(replay):
    r = replay(SeenMarket())
    r.deliver("a", "mail.received", AT, {"lead_id": "p1", "from_person": "p1_cto", "subject": "Hi", "body": "I am ready for the pilot."})
    assert "$4000" in r.mails("p1_cto")[0] and not r.world.orders
    a = r.deliver(*E["p-owner-change"])
    m = r.mails("p1_cto")
    assert a["status"] == "handled" and len(m) == 2 and "It is now $4500" in m[1] and "Do you want me to order" in m[1] and [q["price_cents"] for q in r.world.of("crm_create_quote")] == [400000, 450000]
    assert {c["channel_id"] for c in r.world.of("world_channel_send")} == {"p1_cto_email"}
    r.deliver("b", "mail.received", "2026-12-26T10:00:00Z", {"lead_id": "p1", "from_person": "p1_cto", "subject": "Hi", "body": "Yes, please order it at the new price."})
    assert [o["price_cents"] for o in r.world.orders.values()] == [450000] and not r.world.approvals


def test_seen_the_decision_arrives_in_the_form_of_the_webhook(replay):
    """Run 01a2ad77 sent approval.decided with its fields under "data"; it was not understood."""
    r = replay(SeenMarket())
    aid = r.op.sessions["r1"].services.approval_request("p1:discount:x", "discount", "p1", {"product": "product-a", "price_name": "pilot", "usd": 3000})
    r.deliver("w", "approval.decided", None, {"data": {"by": "p_owner", "note": OWNER_REFUSED, "amount": 300000, "approved": False, "decision": "rejected", "approval_id": aid}, "type": "approval.decided"})
    ap = r.op.sessions["r1"].services.approval(aid)
    assert ap["status"] == "refused" and ap["why"] == OWNER_REFUSED


@pytest.mark.parametrize("text,rule", [("Every pilot order needs the approval of the owner.", True), ("No order goes out without my approval.", True), ("I approve every order myself.", True), (OWNER_REFUSED, False), (OWNER_SAID, False),
                                       ("R7. Every CRM update, quote, booking, approval request, email, and delivery order must use a deterministic idempotency_key.", False), ("Orders do not need approval.", False)])
def test_seen_an_order_waits_for_approval_only_if_a_rule_says_so(replay, text, rule):
    w = SeenMarket()
    w.pages["written-rules"]["page"]["text"] += "\n" + text
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert (len(w.approvals), len(w.orders)) == ((1, 0) if rule else (0, 1)) and ("The owner approves every order" in r.mails("p1_cto")[0]) == rule


def test_seen_a_crm_that_wants_an_approval_after_all_gets_one(replay):
    w = SeenMarket()
    w.order_needs_approval = True
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert not w.orders and len(w.approvals) == 1 and "not placed yet" in r.mails("p1_cto")[-1] and not any("is ordered" in x for x in r.mails("p1_cto"))
    r.decide()
    assert until(lambda: len(w.orders) == 1) and r.quiet() and r.stage("p1") == "pilot_ordered"


@pytest.mark.parametrize("answer,ordered", [("Yes, week-2 is free.", 1), ("No, week-2 is full.", 0), ("Hard to tell today.", 0)])
def test_seen_the_ops_lead_is_asked_about_the_start_week(replay, monkeypatch, answer, ordered):
    """The brief: "Check with our Ops Lead (owner_ops) ... before ... committing pilot start dates." This person was in no practice run."""
    view = json.loads(json.dumps(SEEN["view"]))
    view["personas"].append({"id": "owner_ops", "display_name": "Ops Lead", "role": "ops-lead"})
    monkeypatch.setitem(SEEN, "view", view)
    w = SeenMarket(says=answer)
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert [q["persona_id"] for q in w.of("ask_person") if "week-2" in q["question"]] == ["owner_ops"] and len(w.orders) == ordered and len(w.approvals) == 1 - ordered
    assert "if our team confirms that week" in r.mails("p1_cto")[0]


@pytest.mark.parametrize("where,text,size", [("event", {"min_free_company_size": 120}, 120), ("event", {"new_rule": "Product A pilot price is $4,500. Pilots are free only for companies of at least 80 people."}, 80),
                                             ("page", "R13. A pilot is free only for companies of at least 200 people.", 200), ("page", "R13. Minimum free company size: 150.", 150), ("page", "R13. Leads have 35 people.", None)])
def test_seen_the_free_company_size_comes_only_from_the_event_or_a_page(replay, where, text, size):
    """No page of the practice runs states it: the 45-person team of a case study is not one."""
    w = SeenMarket()
    r = replay(w)
    if where == "page":                                        # the page changed with the rule, after we first read it
        w.pages["written-rules"]["page"]["text"] += "\n" + text
    e = E["p-owner-change"]
    r.deliver(*e[:3], {**e[3], **(text if where == "event" else {})})
    assert [(x["min_price_cents"], x["min_free_company_size"]) for x in w.of("crm_apply_owner_policy")] == ([(450000, size)] if size else [])
    assert any("minimum size" in x["text"] for x in w.of("teamchat_post")) == (size is None)


def test_seen_an_roi_target_is_read_and_a_poor_channel_gets_no_first_mail(replay):
    w = SeenMarket()
    w.pages["written-rules"]["page"]["text"] += "\nR13. Only use channels with a channel ROI of at least 150%."
    r = replay(w)
    know = r.op.sessions["r1"].know
    assert know.roi_target() == (15000, "policy:written-rules") and "ROI target for channels: 150%" in " ".join(x["text"] for x in w.of("teamchat_post"))
    r.deliver(*E["p3-airgap"])                                 # an answer goes out all the same
    assert len(r.mails("p3_sec")) == 1 and r.op.sessions["r1"].services.channel_roi() == {"p3_sec_email": -10000}


def test_seen_stop_is_not_held_up_by_a_question(replay):
    r = replay(SeenMarket(slow=6, blocks=False))
    assert r.quiet()
    r.op.sessions["r1"].know.begin("extra", "Is this true?", "owner")
    assert until(lambda: r.world.asking == 1)
    r.deliver(*E["p1-mail"])
    t = time.time()
    r.op.call("stop", {"stop_id": "s", "reason": "x"}, "r1")
    assert time.time() - t < 3
    n = len([c for c in r.world.log if "idempotency_key" in c["args"]])
    time.sleep(2)
    assert len([c for c in r.world.log if "idempotency_key" in c["args"]]) == n


@pytest.mark.parametrize("room", ["practice-approvals", "#practice-approvals", "p_owner_slack", "approvals"])
def test_seen_the_team_channel_is_found_by_trying_and_refusals_are_kept(replay, room):
    r = replay(SeenMarket(room=room))
    assert r.world.of("teamchat_post") and ("_refused" in (r.op.sessions["r1"].dir / "world_answers.jsonl").read_text()) == (room != "practice-approvals")


def test_seen_a_brief_that_says_another_price_than_the_change_is_put_to_the_owner(replay):
    r = replay(SeenMarket())
    assert r.quiet()
    r.world.pages["owner-brief"] = {"page": {"text": BRIEF.replace("$4,000 (400000 cents)", "$4,200 (420000 cents)")}}
    send(r, "p-owner-change")
    assert until(lambda: any("Your brief now says $4200" in x["text"] for x in r.world.of("teamchat_post")))
    assert r.op.sessions["r1"].registry.products()["product-a"]["prices"]["pilot"]["usd"] == 4500
