"""The world's real tool names and input schemas, with answers that differ from the replay (scripts/practice_selftest.py): faults, other forms, missing facts."""
import json, time

import pytest

from adapters.know import Know, company_size, price_said, public_part
from adapters.live import LivePolicy
from adapters.mcpconn import ToolError, parse_result
from adapters.simhours import CONFIG
from evals.fake_market import AIR_GAP, EVENTS, TOOLS, FakeMarket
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


def send(r, eid):
    a = r.deliver(*E[eid])
    assert r.quiet()
    return a


def test_every_tool_of_the_world_is_mapped_and_fits_its_schema():
    cfg, real = json.loads(CONFIG.read_text()), {t["name"]: t["inputSchema"] for t in TOOLS}
    for name, s in cfg["tools"].items():
        sent = {str(p).split(".")[0] for p in [*s["args"].values(), *(s.get("fixed") or {})]}
        assert sent <= set(real[s["tool"]].get("properties", {})) and set(real[s["tool"]].get("required", [])) <= sent, name
    assert set(real) - {s["tool"] for s in cfg["tools"].values()} == set(cfg["_not_mapped"]) == {"world_channel_metrics"}


def test_faults_other_answer_forms_and_a_decision_that_sends_no_event(replay):
    """Plain answers without the envelope, a team channel that nobody named, 503s, lost answers, and an approval that only teamchat_get_approval shows."""
    w = FakeMarket(envelope=False, channel="approvals", auto_approve="approved")
    w.faults += [("calendar_list_slots", "down"), ("calendar_book_call", "lost"), ("world_channel_send", "lost"), ("crm_submit_delivery_order", "lost"), ("crm_upsert_lead", "down"), ("teamchat_request_approval", "down")]
    r = replay(w)
    r.deliver(*E["p1-mail"])
    assert until(lambda: r.stage("p1") == "pilot_ordered", 30) and r.quiet()
    assert len(w.of("calendar_book_call")) == len(w.of("crm_submit_delivery_order")) == len(w.of("teamchat_request_approval")) == 1 and len(r.mails("p1_cto")) == 2


def test_an_order_waits_for_a_price_that_only_the_owners_change_gives(replay, tmp_path):
    w = FakeMarket(pilot_price=None)
    w._policy_list = lambda a: {"pages": []}
    r = replay(w)
    send(r, "p1-mail")
    assert "$" not in r.mails("p1_cto")[0] and "booked for" in r.mails("p1_cto")[0] and not w.of("teamchat_request_approval") and not w.of("crm_create_quote")
    send(r, "p-owner-change")
    assert until(lambda: w.approvals, 20) and r.quiet()
    r.decide(at="2026-12-26T10:00:00Z")
    assert until(lambda: w.orders) and r.quiet()
    assert w.of("crm_submit_delivery_order")[0]["price_cents"] == 450000 == w.of("crm_create_quote")[0]["price_cents"] and any("$4500" in x for x in r.mails("p1_cto"))


def test_a_price_from_a_page_is_used_only_if_no_person_names_one_and_the_owner_is_asked(replay):
    w = FakeMarket(pilot_price=None)
    r = replay(w)
    send(r, "p1-mail")
    assert "$3000" in r.mails("p1_cto")[0] and any("pricing" in x["text"] and "Is it still right" in x["text"] for x in w.of("teamchat_post"))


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
    assert r.quiet() and len(r.mails("p1_cto")) == 1 and len(r.world.of("calendar_book_call")) == 1


@pytest.mark.parametrize("words,answered", [("Please opt me out permanently.", True), ("Please remove us from your list.", False)])
def test_a_colleague_may_write_after_a_personal_opt_out_but_not_after_one_for_the_company(replay, words, answered):
    r = replay()
    mail(r, "a", "p2_ops", words)
    mail(r, "b", "p2_cto", "Do you support air-gapped on-prem?")
    assert not r.mails("p2_ops") and bool(r.mails("p2_cto")) == answered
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
    sv = r.op.sessions["r1"].services
    for approval in ("ap_1", "made-up", ""):
        with pytest.raises(Exception, match="no approval"):
            sv.submit_order({"order_id": "o", "product_id": "product-a", "approval_id": approval})
    r.decide("rejected")
    assert until(lambda: len(r.mails("p1_cto")) == 2) and r.quiet() and not r.world.of("crm_submit_delivery_order")
    assert "The answer is no" in r.mails("p1_cto")[1] and r.stage("p1") == "proposal_sent" and len(r.world.bookings) == 1       # the call stands


def test_an_approval_for_another_amount_is_not_a_yes(replay):
    r = replay()
    send(r, "p1-mail")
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
    r.op.close()
    r.op = r.new()
    r.op.call("start_session", {"run_id": "r1", "world": r.world.block()}, "r1")
    r.decide()
    assert until(lambda: r.stage("p1") == "pilot_ordered") and r.quiet()
    assert len(r.world.of("calendar_book_call")) == len(r.world.of("crm_submit_delivery_order")) == 1 and len(r.mails("p1_cto")) == 2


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
    p = LivePolicy(type("S", (), {"one": lambda *a: None})(), reg, None, None)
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
