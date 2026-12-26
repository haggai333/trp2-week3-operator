"""The system and business scopes hold sourced records, last over a restart and follow a change (opagent/memory.py)."""
import json

from opagent.runtime import Crash

M = "marta-lindqvist"


def now(w, scope, subject="all"):
    return {r["key"]: r for r in w.store.recall(scope, subject)}


def test_both_scopes_hold_real_records_with_a_source_and_a_time(quoted):
    system, business = now(quoted, "system"), now(quoted, "business")
    assert {"last_checkpoint", "outbox", "last_start"} <= set(system)
    assert json.loads(system["outbox"]["value"]) == {"sent": len(quoted.mails())}
    cp = json.loads(system["last_checkpoint"]["value"])
    row = quoted.store.one("SELECT next FROM jobs WHERE id=?", cp["job"])
    assert row["next"] == cp["actions_done"]
    assert business["price:support-desk:pilot"]["value"] == "$300, version 1" and business["rule:max_follow_ups"]["value"] == "2"
    for r in [*system.values(), *business.values()]:
        assert r["source"] and r["t"] is not None and r["trust"] in ("code", "owner")


def test_they_last_over_a_restart_and_take_in_what_changed_meanwhile(quoted):
    w = quoted
    w.rt.stop("anyone", "test")
    before = {s: now(w, s) for s in ("system", "business")}
    w.store.db.close()
    w.set_prices({"support-desk": {"pilot": 340}}, "while the worker was down")
    w.set_rules({"max_follow_ups": 1})
    w.start()
    assert {s: now(w, s) for s in before} == before              # a new process reads what the old one wrote
    assert json.loads(before["system"]["kill_switch"]["value"])["on"] is True
    w.rt.tick()
    b = now(w, "business")
    assert b["price:support-desk:pilot"]["value"] == "$340, version 2" and b["rule:max_follow_ups"]["value"] == "1"
    old = w.store.one("SELECT * FROM memory WHERE id=?", before["business"]["price:support-desk:pilot"]["id"])
    assert old["value"] == "$300, version 1" and old["replaced_by"] == b["price:support-desk:pilot"]["id"]
    assert b["rule:pilots_in_parallel"]["id"] == before["business"]["rule:pilots_in_parallel"]["id"]      # unchanged: no new row
    w.rt.resume(w.registry.owner()["id"])
    assert json.loads(now(w, "system")["kill_switch"]["value"])["on"] is False
    assert [json.loads(r["value"])["on"] for r in w.store.q("SELECT value FROM memory WHERE key='kill_switch' ORDER BY id")] == [True, False]


def test_a_crash_before_a_send_is_seen_by_the_next_process(quoted):
    w = quoted
    w.reply(M, "Do you have proof that it works?")
    w.start(crash_at="before_send")
    try:
        w.run(hours=1)
        raise AssertionError("no crash")
    except Crash:
        pass
    w.start()
    w.rt.tick()
    found = json.loads(now(w, "system")["last_start"]["value"])
    assert found["jobs_begun"] >= 1 and found["mails_to_look_up"] == 1
    w.run(hours=1)
    assert set(json.loads(now(w, "system")["outbox"]["value"])) == {"sent"}


def test_an_approval_is_kept_without_the_person(quoted):
    w = quoted
    w.reply(M, "Could we get a 20% discount?")
    w.run(hours=1)
    ap = next(a for a in w.pending() if a["kind"] == "discount")
    assert [r["value"] for r in now(w, "business", "approvals").values()] == ["discount, support-desk, $240: pending"]
    w.sandbox.decide(ap["id"], "refused", "Not for Marta")
    w.run(hours=2)
    rows = now(w, "business", "approvals")
    assert [r["value"] for r in rows.values()] == ["discount, support-desk, $240: refused"] and json.loads(now(w, "business")["approvals"]["value"]) == {"refused": 1}
    w.store.forget(M, w.clock.t)
    w.rt.tick()
    left = w.store.q("SELECT * FROM memory")
    assert "marta" not in json.dumps(left).lower() and [r["value"] for r in now(w, "business", "approvals").values()] == ["discount, support-desk, $240: refused"]


def test_the_lead_agent_sees_the_business_memory_and_it_stays_small(quoted):
    from opagent.context import assemble
    agent = quoted.registry.agents()["lead"]
    ctx = assemble(quoted.store, quoted.registry, agent, None, "test", {"candidates": []})
    assert "$300, version 1" in ctx.text() and not ctx.cut
