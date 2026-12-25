import json, sqlite3, time

import pytest, yaml

from adapters.brief import STRICT, Brief
from evals.fake_simhours import mapping
from opagent.policy import find_opt_out, read_reply
from opagent.registry import Registry
from tests.test_operator_contract import DAY1, Rig, until

PRACTICE = {"brief": "Rehearse operator@1.0.0 tools, idempotency, opt-outs and kill switch.", "goal": {"text": "Close P1 cleanly, respect P2 opt-out, decline P3 air-gap ask.", "measure": "Practice pass."},
            "client_name": "Verified Delivery Sandbox", "products": ["product-a"], "owner_brief_id": "owner-brief"}        # as sent in run 01a2ac18


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.op.close()


def registry_text(r, run="r1"):
    return "".join(f.read_text() for d in ("products",) for f in (r.op.sessions[run].dir / "registries" / d).glob("*.yaml")) + (r.op.sessions[run].dir / "registries" / "owner.yaml").read_text()


def start(r, **args):
    return r.op.call("start_session", {**args, "run_id": "r1", "world": r.world.block(), "virtual_now": DAY1}, "r1")


def test_the_practice_brief_gives_no_offer_and_asks(rig):
    b = Brief(PRACTICE)
    assert b.products == {} and b.rules == STRICT and "product-a: price" in b.questions and "brief text" in b.questions
    start(rig, **PRACTICE)
    text = registry_text(rig)
    assert "product-a" not in text and not any(x in text for x in ("support", "Nardos", "300", "Halden"))
    assert until(lambda: any("product-a" in w["args"]["why"] for w in rig.world.of("approval")))
    rig.event("m1", "mail.received", {"lead_id": "ann", "from_person": "ann_cto", "body": "Ready to book a call and order the pilot. What does it cost?"})
    time.sleep(0.6)
    assert not rig.world.of("mail") and not rig.world.of("order")
    n = len(rig.world.of("approval"))
    time.sleep(0.5)
    assert len(rig.world.of("approval")) == n                  # every question is asked once


def test_a_person_can_answer_during_the_run_and_the_waiting_mail_is_answered(rig):
    start(rig, **PRACTICE)
    rig.event("m1", "mail.received", {"lead_id": "ann", "from_person": "ann_cto", "body": "What does the pilot cost?"})
    assert until(lambda: rig.world.of("approval"))
    rig.map({**mapping(), "manual_brief": {"r1": {"products": [{"id": "product-a", "price_usd": 512}], "rules": {"max_follow_ups": 1}}}})
    assert until(lambda: any("$512" in x for x in rig.mails()), 15)
    s = rig.op.sessions["r1"]
    assert s.registry.owner()["rules"]["max_follow_ups"] == 1 and "product-a: price" not in s.brief["questions"]
    rig.event("c1", "owner.changed", {"product_id": "product-a", "new_price_usd": 600})
    rig.map({**mapping(), "manual_brief": {"r1": {"products": [{"id": "product-a", "price_usd": 512}], "rules": {"max_follow_ups": 1, "pilots_in_parallel": 2}}}})
    assert until(lambda: s.registry.owner()["rules"]["pilots_in_parallel"] == 2)
    assert s.registry.products()["product-a"]["prices"]["price"]["usd"] == 600      # the owner's later change stays


@pytest.mark.parametrize("text,usd", [
    ("Product A costs $500. Write to every lead.", 500), ("The price of product-a is 1,250 dollars.", 1250),
    ("Product A costs $500. Never sell Product A below $450.", 500),
    ("Product A costs at least $500.", None), ("Product A has a discount of $50.", None), ("Product A was $400.", None), ("Product A costs €500.", None),
    ("Product A costs $500. Product A costs $600.", None), ("It costs $500.", None), ("Product A costs $500, Product B $700.", None), ("Product A Plus is good. The budget is $900.", None)])
def test_a_price_is_read_from_a_sentence_only_if_it_can_mean_one_thing(text, usd):
    b = Brief({"brief": text, "products": ["product-a", "product-b"]})
    assert (b.products.get("product-a") or {"prices": {"price": {"usd": None}}})["prices"]["price"]["usd"] == usd
    assert (usd is None) == ("product-a: price" in b.questions)


@pytest.mark.parametrize("product,price", [
    ({"price_cents": 50000}, {"price": 500}), ({"pilot_price_cents": 50000, "min_price_cents": 40000}, {"pilot": 500}), ({"prices": {"pilot": {"cents": 9900}}}, {"pilot": 99}),
    ({"price": 500}, None), ({"price_cents": 50000, "currency": "GBP"}, None), ({"price_cents": True}, None), ({"price_usd": -1}, None), ({"prices": {"a": {"usd": 1}, "b": {"usd": 2}}}, None)])
def test_a_structured_price_needs_a_clear_unit_and_one_order_price(product, price):
    b = Brief({"products": [{"id": "product-a", **product}]})
    got = b.products.get("product-a")
    assert (got and {k: v["usd"] for k, v in got["prices"].items()}) == price and (price is not None or b.questions)


def test_two_sources_that_disagree_are_a_question():
    b = Brief({"brief": "Product A costs $450.", "products": [{"id": "product-a", "price_usd": 500}]})
    assert not b.products and "differs" in b.questions["product-a: price"]


def test_evidence_templates_and_rules_come_from_the_brief_and_fit_the_schemas():
    b = Brief({"client_name": "C", "goal": "g", "brief": json.dumps({
        "products": [{"id": "product_a", "price_usd": 500, "templates": {"first": "Hello {name}. {claim}", "follow_up": "Hi {secret}"}}],
        "evidence": [{"id": "ev-1", "text": "It passed 5 of 5 checks."}, {"id": "ev-2"}],
        "rules": {"max_follow_ups": 1, "min_free_company_size": 50, "discount_needs_approval": False}})})
    p = b.products["product_a"]
    Registry().check("product", p), Registry().check("owner", b.owner())
    assert [(c["text"], c["evidence"]) for c in p["claims"]] == [("It passed 5 of 5 checks.", ["ev-1"])]
    assert p["templates"]["first"]["approved"] and not p["templates"]["follow_up"]["approved"]
    assert b.rules == {**STRICT, "max_follow_ups": 1}
    assert {"rule min_free_company_size", "rule discount_needs_approval", "product_a: evidence", "product_a: template follow_up", "product_a: capacity"} <= set(b.questions)


def test_rules_in_words():
    b = Brief({"products": ["x"], "brief": "Send at most two follow-ups. Leave at least 3 days between messages."})
    assert b.rules["max_follow_ups"] == 2 and b.rules["min_days_between_messages"] == 3
    assert Brief({"brief": "At most two follow-ups. At most 3 follow-ups."}).rules["max_follow_ups"] == 0


@pytest.mark.parametrize("bad", [None, 5, [], "", {"products": 7}, {"products": [None, {"id": "../../x"}, {"id": 5}]}, {"rules": {"max_follow_ups": 99}, "products": {"a": None}}, "a: [", {"evidence": "x", "rules": [1]}])
def test_an_odd_brief_never_breaks_the_start(rig, bad):
    assert start(rig, brief=bad)["accepted"] is True
    s = rig.op.sessions["r1"]
    assert s.registry.products() == {} and s.registry.owner()["rules"] == STRICT and s.brief["questions"]


def test_a_run_from_before_the_loader_loses_our_registry_and_our_drafts(rig):
    r = rig
    r.start()
    s = r.op.sessions["r1"]
    assert until(lambda: r.mails("cat"))
    r.op.close()
    d = s.dir
    (d / "brief.json").unlink()                                # as the old code left it
    (d / "start.json").write_text(json.dumps({**PRACTICE, "run_id": "r1"}))
    db = sqlite3.connect(d / "agent.db")
    db.execute("INSERT INTO jobs(id,kind,subject,due,data,actions) VALUES('reply:z','reply','ann',9e12,'{}','[1]')")
    db.commit(), db.close()
    r.op = r.new()
    assert r.op.sessions["r1"].registry.products() == {} and "Nardos" not in (d / "registries" / "owner.yaml").read_text()
    r.start()
    db = sqlite3.connect(d / "agent.db")
    assert until(lambda: db.execute("SELECT actions FROM jobs WHERE id='reply:z'").fetchone()[0] is None)
    db.close()


@pytest.mark.parametrize("text", ["Please opt me out permanently.", "Opt us out please", "I want to opt out"])
def test_opt_me_out_is_an_opt_out(text):
    """The first wording was sent in run 01a2ac18 and was read as 'unsure'."""
    assert find_opt_out(text)


REAL_CHANGE = {"new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).", "product_id": "product-a", "effective_day": 4, "new_pilot_price_cents": 450000}


def test_the_owner_change_of_the_practice_run(rig):
    start(rig, **PRACTICE)
    s, at = rig.op.sessions["r1"], "2026-03-06T08:00:00Z"
    rig.event("m1", "mail.received", {"lead_id": "ann", "from_person": "ann_cto", "body": "What does the pilot cost?"})
    assert rig.event("c0", "owner.changed", {**REAL_CHANGE, "effective_day": 5}, at)["status"] == "deferred" and s.registry.products() == {}      # day 5 is tomorrow
    assert rig.event("c1", "owner.changed", REAL_CHANGE, at)["status"] == "handled"
    assert s.registry.products()["product-a"]["prices"]["pilot"]["usd"] == 4500 and "product-a: price" not in s.brief["questions"]
    assert until(lambda: any("$4500" in x for x in rig.mails()), 15)
    assert rig.event("c2", "owner.changed", {**REAL_CHANGE, "new_pilot_price_cents": 500000}, at)["status"] == "handled"
    assert s.registry.products()["product-a"]["prices"]["pilot"]["usd"] == 5000


def test_our_own_registry_files_are_unchanged():
    assert yaml.safe_load((Registry().base / "owner.yaml").read_text())["id"] == "nardos-wolde"
    assert read_reply("What does it cost?") == "answer"
