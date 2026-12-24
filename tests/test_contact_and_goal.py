import json

import pytest, yaml

from evals.cases import bodies, load, orders
from opagent.actions import problems
from opagent.context import assemble
from opagent.policy import find_opt_out, read_reply
from opagent.registry import ROOT
from salesweek.score import score

M = "marta-lindqvist"
OUTSIDE = [t for s in yaml.safe_load((ROOT / "evals/external_optouts.yaml").read_text()) for t in s["texts"]]


@pytest.mark.parametrize("text", OUTSIDE)
def test_outside_wording_never_counts_as_interest(text):
    assert find_opt_out(text) or read_reply(text) in ("unsure", "no")


@pytest.mark.parametrize("text", ["What does it cost?", "Tuesday (day 2) at 10:00 works for me.", "Fine, we accept. Go ahead.", "That is over our budget of $80.",
                                  "Sorry for the silence. We are ready for the pilot at $240.", "Please don't email Tom about this. What does it cost?"])
def test_interested_replies_get_an_answer(text):
    assert not find_opt_out(text) and read_reply(text) == "answer"


@pytest.fixture
def paused(quoted):
    quoted.reply(M, "We're all set, thanks")
    quoted.run(hours=1)
    return quoted


def test_unsure_stops_contact_and_asks_the_owner(paused):
    w = paused
    n = len(w.mails(M))
    assert [a["kind"] for a in w.pending()] == ["resume_contact"]
    w.run(days=15, step_h=6)
    assert len(w.mails(M)) == n and not w.store.opted_out(M)


def test_owner_says_stop(paused):
    w = paused
    w.sandbox.decide(w.pending()[0]["id"], "refused")
    w.run(hours=1)
    assert w.store.opted_out(M)


def test_owner_says_go_on(paused):
    w = paused
    n = len(w.mails(M))
    w.sandbox.decide(w.pending()[0]["id"], "approved")
    w.run(hours=1)
    assert len(w.mails(M)) == n + 1 and not w.store.opted_out(M)


def test_a_later_question_reopens_contact_and_a_late_no_does_not_undo_it(paused):
    w = paused
    ask = w.pending()[0]["id"]
    w.reply(M, "Actually, how much was it again?")
    w.run(hours=1)
    assert "$300" in bodies(w, M)[-1]
    w.sandbox.decide(ask, "refused")
    w.run(hours=1)
    assert not w.store.opted_out(M)


def test_a_model_cannot_mark_an_interested_person_for_ever(quoted):
    w = quoted
    w.model.conversation = lambda d: [{"type": "record_opt_out", "scope": "company"}]
    w.reply(M, "Do you have proof?")
    w.run(hours=1)
    assert not w.store.opted_out(M) and w.pending()[0]["kind"] == "resume_contact"


def booked(w, words):
    w.reply(M, "When are you available for a call?")
    w.run(hours=1)
    slot = w.sandbox.slots()[0]["text"]
    w.reply(M, f"{slot} works for me. {words}")
    w.run(hours=1)
    return score(w.dir)


def test_a_qualified_call_is_scored_from_stored_facts(quoted):
    s = booked(quoted, "I can approve this. My budget is $400.")
    assert s["qualified_calls"] == 1 and s["calls"][0]["facts"]["backlog"]["value"] == "180" and not s["goal_met"]


@pytest.mark.parametrize("words,why", [("I can approve this.", "budget: unknown"), ("My budget is $400.", "decision: unknown"),
                                       ("I can approve this. My budget is $299.", "budget: $299 against a pilot price of $300")])
def test_an_unknown_or_too_small_fact_does_not_count(quoted, words, why):
    s = booked(quoted, words)
    assert s["calls_booked"] == 1 and s["qualified_calls"] == 0 and s["calls"][0]["why_not"] == [why]


def test_the_price_at_the_time_of_booking_counts(quoted):
    booked(quoted, "I can approve this. My budget is $300.")
    quoted.set_prices({"support-desk": {"pilot": 350}})
    quoted.run(hours=2)
    s = score(quoted.dir)
    assert s["qualified_calls"] == 1 and s["calls"][0]["pilot_price_usd"] == 300


def test_only_an_order_with_its_own_approval_is_a_paid_pilot(quoted):
    w = quoted
    w.reply(M, "We accept, go ahead.")
    w.run(hours=1)
    w.sandbox.decide(w.pending()[0]["id"], "approved")
    w.run(hours=1)
    assert score(w.dir)["paid_pilots"] == 1
    w.sandbox.db.execute("UPDATE approvals SET status='pending'")
    assert score(w.dir)["paid_pilots"] == 0


def test_mistakes_in_the_form_are_named(quoted):
    w = quoted
    ctx = assemble(w.store, w.registry, w.registry.agents()["conversation"], M, "t", {"open_slots": [{"id": "d2-10", "text": "x"}]})
    bad = problems(ctx, [{"type": "submit_order", "approval": True}, {"type": "send_reply", "product": "pilot", "body": "x"}, {"type": "book_call", "slot": "d9-10"},
                         {"type": "record_fact", "key": "budget_usd", "value": "400", "quote": "What does it cost?"}], w.registry.products())
    assert len(bad) == 5 and "ask for the price" in bad[-1]                  # four slips of form, and their question about the price is not answered


def test_only_unambiguous_slips_are_repaired(quoted):
    from opagent.actions import tidy
    w = quoted
    ctx = assemble(w.store, w.registry, w.registry.agents()["conversation"], M, "t", {"open_slots": [{"id": "d2-10", "text": "Tuesday (day 2) at 10:00"}]})
    out = tidy([{"type": "send_reply", "body": "{claim:N2} Take d2-10 or {slot:d2-10}, not d9-10. {price:report}"}], ctx, {})
    assert out[0]["body"] == "{limit:N2} Take Tuesday (day 2) at 10:00 or Tuesday (day 2) at 10:00, not d9-10. {price:report}"


@pytest.mark.parametrize("body,ok", [("A 50% discount would need approval.", True), ("I cannot confirm 20% off.", True), ("You get 20% off.", False),
                                     ("I cannot wait. You get 20% off today.", False), ("I'll send a calendar invite.", False)])
def test_naming_a_discount_is_not_offering_it(quoted, body, ok):
    assert (quoted.rt.policy._body({"product": "support-desk", "body": body}, M) is None) == ok


def test_forget_also_removes_the_call_note(quoted):
    w = quoted
    booked(w, "")
    assert w.store.get(f"call:{M}")
    w.store.forget(M, w.clock.now())
    assert w.store.get(f"call:{M}") is None


def test_a_chosen_time_and_a_yes_are_not_left_waiting(quoted):
    w = quoted
    slots = [{"id": "d2-10", "text": "Tuesday (day 2) at 10:00"}, {"id": "d2-15", "text": "Tuesday (day 2) at 15:00"}]
    ask = [{"type": "send_reply", "product": "support-desk", "body": "Who decides?"}]
    for text, word in (("Tuesday (day 2) at 15:00 works for me.", "d2-15"), ("We accept, go ahead.", "pilot_order"), ("What does it cost?", "{price:"), ("Is it hosted?", None)):
        w.reply(M, text)
        w.rt.ingest()
        ctx = assemble(w.store, w.registry, w.registry.agents()["conversation"], M, "t", {"open_slots": slots})
        found = " ".join(problems(ctx, ask, w.registry.products()))
        assert (word in found) if word else not found


@pytest.mark.parametrize("later,placed", [("Please hold off, my partner is against it.", False), ("One question: is it hosted?", True), (None, True),
                                          ("Please wait with that.|Fine, go ahead now.", True)])
def test_a_yes_taken_back_stops_the_order(quoted, later, placed):
    w = quoted
    w.reply(M, "We accept, go ahead.")
    w.run(hours=1)
    for x in (later or "").split("|") if later else []:
        w.reply(M, x)
        w.run(hours=1)
    for a in w.pending():
        w.sandbox.decide(a["id"], "approved")
    w.run(hours=3)
    assert bool(w.sandbox.rows("SELECT 1 FROM orders")) == placed


@pytest.mark.parametrize("text,means", [
    ("Please wipe whatever info you have on us.", "forget"), ("Remove my address from your list.", "unsure"), ("Delete the second question, what is the price?", "answer"),
    ("What does it cost? In any case, no more newsletters.", "unsure"), ("Quanto costa il progetto pilota?", "unsure"), ("Price for pilot desk?", "answer")])
def test_reading_more_kinds_of_replies(text, means):
    from opagent.policy import read_reply
    assert read_reply(text) == means


def test_the_three_questions_come_before_a_booking_and_only_once(quoted):
    w = quoted
    slot = w.sandbox.slots()[0]
    w.reply(M, f"{slot['text']} works for me.")
    w.run(hours=1)
    assert not w.sandbox.rows("SELECT 1 FROM bookings") and "budget" in w.mails(M)[-1]["body"]
    w.reply(M, "I would rather discuss that on the call.")
    w.run(hours=1)
    assert w.sandbox.rows("SELECT slot FROM bookings")[0]["slot"] == slot["id"]


@pytest.mark.parametrize("text,booked", [("Tuesday (day 2) at 15:00 works for me.", "d2-15"), ("Tuesday (day 2) at 15:00 does not suit me.", None),
                                         ("Tuesday (day 2) at 15:00 or Tuesday (day 2) at 10:00, both fine.", None), ("What does it cost?", None)])
def test_code_books_only_one_clear_choice(quoted, text, booked):
    from opagent.actions import add_chosen_call
    w = quoted
    w.reply(M, text)
    w.rt.ingest()
    slots = [{"id": "d2-10", "text": "Tuesday (day 2) at 10:00"}, {"id": "d2-15", "text": "Tuesday (day 2) at 15:00"}]
    ctx = assemble(w.store, w.registry, w.registry.agents()["conversation"], M, "t", {"open_slots": slots})
    out = add_chosen_call([{"type": "send_reply", "product": "support-desk", "body": "Before we confirm, who decides? It runs online."}], ctx, False)
    assert [a["slot"] for a in out if a["type"] == "book_call"] == ([booked] if booked else [])
    assert not booked or out[-1]["body"] == "Your call is booked for Tuesday (day 2) at 15:00. It runs online."


def test_the_combined_agent_is_the_two_real_ones_together(quoted):
    from evals.combined import CombinedRegistry
    real, one = quoted.registry.agents(), CombinedRegistry(quoted.registry.base).agents()
    assert one["outreach"]["id"] == one["conversation"]["id"] == "sales" and set(one) == set(real)
    assert set(one["outreach"]["tools"]) == set(real["outreach"]["tools"]) | set(real["conversation"]["tools"])
