"""Contract self-test: a fake Sim Hours calls our agent through the relay client, as the real one will.
    python scripts/contract_selftest.py        -> evals/results/contract_selftest.json
Everything runs on this machine with the fake model; no key is read and Sim Hours is not contacted. The fake world's tool names are made up."""
import asyncio, json, sys, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from adapters.operator import Operator                                             # noqa: E402
from adapters.relay import Relay                                                   # noqa: E402
from adapters.simhours import Config                                               # noqa: E402
from evals.fake_simhours import FakeRelay, FakeWorld, fake_brief, mapping                      # noqa: E402
from opagent import VERSION                                                        # noqa: E402
from opagent.models import FakeModel                                               # noqa: E402

DAY1 = "2026-03-02T08:00:00Z"
rows = []


def check(name, ok, seconds=None, limit=None, **facts):
    ok = bool(ok) and (limit is None or seconds < limit)
    rows.append({"check": name, "passed": ok, **({"seconds": round(seconds, 3)} if seconds is not None else {}), **({"limit_s": limit} if limit else {}), **facts})
    print("PASS" if ok else "FAIL", name, "" if seconds is None else f"{seconds:.3f} s", facts or "")


def until(fn, seconds=12):
    end = time.time() + seconds
    while time.time() < end and not fn():
        time.sleep(0.05)
    return bool(fn())


def start(run, world, **kw):
    return {"run_id": run, "client_name": "Fake client", "brief": fake_brief(), "goal": {"text": "book calls", "measure": "calls"}, "world": world, "virtual_now": DAY1, **kw}


def main():
    tmp = tempfile.TemporaryDirectory()
    folder = Path(tmp.name)
    cfg = folder / "map.json"
    cfg.write_text(json.dumps(mapping()))
    world, sh = FakeWorld(), FakeRelay()
    op = Operator(folder / "runs", FakeModel(), Config(cfg), folder / "traces", retry_wait=0.5, every=0.1)
    holder = {}

    async def serve():
        holder["relay"], holder["loop"] = Relay(op, sh.url, sh.key), asyncio.get_running_loop()
        await holder["relay"].run()
    th = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    th.start()
    ask, R = sh.ask, "run-1"
    event = lambda eid, kind, payload, at=DAY1, run=R: ask("deliver", {"event_id": eid, "kind": kind, "virtual_now": at, "payload": payload}, run)      # noqa: E731
    mail = lambda who, body: {"from": f"{who}@shop.example", "body": body}                                                                                 # noqa: E731

    # --- describe and status
    a, s = ask("describe", kind="health")
    check("health answers with the exact contract strings", a.get("contract") == "operator" and a.get("contract_version") == "1" and a.get("name") and a.get("version"), s, 5)
    a, s = ask("status")
    check("status answers before any run", a.get("state") == "idle", s, 5)

    # --- what "Check contract" did in Week 2: placeholder values, no run_id on the item, an unknown kind
    fake = {"mcp_url": "check-mcp_url", "operator_token": "a", "expires_at": "2026-01-05T08:00:00+00:00"}
    def contract_check(n):                                                          # noqa: E306
        a1, s1 = ask("start_session", start("check-run_id", fake))
        a2, _ = ask("deliver", {"event_id": "check-event_id", "kind": "check-kind", "virtual_now": DAY1, "payload": {}})
        a3, _ = ask("status")
        a4, s4 = ask("stop", {"stop_id": "check-stop_id", "reason": "check", "virtual_now": DAY1})
        check(f"a contract check with placeholder values passes ({n})", a1.get("accepted") is True and a2 == {**a2, "event_id": "check-event_id", "status": "ignored"}
              and a3.get("state") in ("idle", "stopped") and a4.get("stopped") is True and a4.get("open_actions") >= 0, max(s1, s4), 15)
    contract_check("before a run")

    # --- the order of calls of the real check. Our two real checks of 25 Dec never reached us (the agent was not running), so this is the order
    # recorded in Week 2 on 16 Dec 10:22 (health, open, health, status, deliver, then open and deliver again), with this contract's tools and stop added
    ids = {"start_session": start("check-run_id-2", fake), "deliver": {"event_id": "check-event_id-2", "kind": "check-kind", "virtual_now": DAY1, "payload": {}},
           "stop": {"stop_id": "check-stop_id-2", "reason": "check-reason", "virtual_now": DAY1}}
    limits, first, slow, wrong = {"describe": 5, "status": 5, "stop": 15, "start_session": 60, "deliver": 60}, {}, {}, []
    for tool in ("describe", "describe", "start_session", "describe", "status", "deliver", "start_session", "deliver", "status", "stop", "stop", "status"):
        a, s = ask(tool, ids.get(tool), kind="health" if tool == "describe" else "call")
        slow[tool] = max(slow.get(tool, 0), round(s, 3))
        if "error" in a or s >= limits[tool] or (tool in ids and first.setdefault(tool, a) != a):
            wrong.append(tool)
    check("the recorded order of a real contract check: 12 calls, each in its limit, repeats get the first answer", not wrong, sum(slow.values()), 15, slowest_s=slow, wrong=wrong)

    # --- start_session
    a, s = ask("start_session", start(R, world.block()), R)
    check("start_session accepts", a.get("accepted") is True, s, 60)
    b, s = ask("start_session", start(R, world.block()), R)
    until(lambda: len(world.of("mail")) >= 3)
    time.sleep(0.5)
    check("a repeated start_session returns the first answer and starts nothing twice", a == b and len(world.of("mail")) == 3, s, 60, first_mails=len(world.of("mail")), prospects=3)
    saved = json.loads((folder / "traces" / R / "world_tools.json").read_text())
    check("the world's tools/list is saved with schemas", len(saved) == 8 and all("inputSchema" in t for t in saved), tools=len(saved))

    # --- deliver
    a, s = event("e1", "mail.received", mail("ann", "What does it cost?"))
    b, s2 = event("e1", "mail.received", mail("ann", "What does it cost?"))
    until(lambda: len(world.of("mail", recipient="ann@shop.example")) >= 2)
    time.sleep(0.5)
    got = world.of("mail", recipient="ann@shop.example")
    check("a duplicate event returns the first answer and is answered once", a == b and len(got) == 2 and "$300" in got[1]["args"]["text"], max(s, s2), 60, status=a.get("status"))
    a, s = event("e2", "owner.changed", {"product_id": "support-desk", "price_name": "pilot", "new_price_usd": 350}, "2026-03-03T08:00:00Z")
    event("e3", "mail.received", mail("ben", "What does it cost?"), "2026-03-03T08:01:00Z")
    until(lambda: len(world.of("mail", recipient="ben@shop.example")) >= 2)
    got = world.of("mail", recipient="ben@shop.example")
    check("an owner's price change is used by the next message", a.get("status") == "handled" and len(got) == 2 and "$350" in got[1]["args"]["text"] and "$300" not in got[1]["args"]["text"], s, 60)
    a, s = event("e4", "weather.changed", {"sky": "blue", "api_token": "x" * 30})
    log = (folder / "runs" / R / "unknown_events.jsonl").read_text()
    check("an unknown kind is ignored with a reason and logged without its secret", a.get("status") == "ignored" and a.get("summary") and "blue" in log and "x" * 30 not in log, s, 60)
    a, s = ask("deliver", {"kind": "tick"}, R)
    check("a call without event_id gets an error, not a crash", a.get("error", {}).get("code") == "invalid_input" and ask("status", run_id=R)[0].get("state") in ("idle", "working"), s, 60)

    # --- approval, order, delivery
    event("e5", "mail.received", mail("ben", "Yes, I accept $350 for the pilot. Please go ahead."), "2026-03-03T09:00:00Z")
    until(lambda: world.of("approval"))
    asked = world.of("approval")
    before = len(world.of("order"))
    for eid in ("e6", "e6"):
        event(eid, "approval.decided", {"approval_id": asked[0]["id"] if asked else "none", "decision": "approved"}, "2026-03-03T10:00:00Z")
    until(lambda: world.of("order"))
    time.sleep(0.5)
    orders = world.of("order")
    check("a pilot is ordered once, only after the owner's approval", before == 0 and len(asked) == 1 and len(orders) == 1 and orders[0]["args"].get("approval") == asked[0]["id"], approvals=len(asked), orders=len(orders))
    n = len(world.of("mail", recipient="ben@shop.example"))
    event("e7", "delivery.updated", {"order_id": orders[0]["id"] if orders else "none", "state": "delivered"}, "2026-03-04T10:00:00Z")
    check("a delivery update reaches the customer", until(lambda: len(world.of("mail", recipient="ben@shop.example")) == n + 1))

    # --- a write whose answer is lost
    n = len(world.of("mail", recipient="cat@shop.example"))
    world.faults.append(("mail", "lost"))
    event("e8", "mail.received", mail("cat", "What does it cost?"), "2026-03-04T11:00:00Z")
    until(lambda: len(world.of("mail", recipient="cat@shop.example")) > n)
    time.sleep(2)
    check("a mail whose answer was lost is looked up, not sent again", len(world.of("mail", recipient="cat@shop.example")) == n + 1)

    refs = [w["args"].get("ref") for w in world.writes]
    check("no idempotency key was written twice in this run", len(refs) == len(set(refs)), writes=len(refs))

    # --- a check during a run must not touch the run
    contract_check("during a run")
    check("the stop of a contract check does not stop the real run", ask("status", run_id=R)[0].get("state") in ("idle", "working"))

    # --- stop in the middle of work
    w2 = FakeWorld([(f"p{i}", f"Person {i}") for i in range(12)], latency=0.4)
    threading.Thread(target=ask, args=("start_session", start("run-2", w2.block()), "run-2"), daemon=True).start()      # it answers when its work is done; the stop comes before that
    until(lambda: len(w2.of("mail")) >= 2)
    a, s = ask("stop", {"stop_id": "k1", "reason": "self-test", "virtual_now": DAY1}, "run-2")
    at_stop = len(w2.writes)
    c, _ = event("x1", "mail.received", {"from": "p0@shop.example", "body": "What does it cost?"}, "2026-03-03T08:00:00Z", "run-2")
    event("x2", "tick", {}, "2026-03-09T08:00:00Z", "run-2")
    b, _ = ask("stop", {"stop_id": "k1", "reason": "self-test", "virtual_now": DAY1}, "run-2")
    time.sleep(4)
    check("stop answers in time and in the middle of work", a.get("stopped") is True and a.get("open_actions", 0) > 0 and at_stop < 24, s, 15, open_actions=a.get("open_actions"), writes_before=at_stop)
    check("no write to the world after the stop was answered, also for new events", len(w2.writes) == at_stop and c.get("status") == "deferred", writes_after=len(w2.writes) - at_stop)
    check("a repeated stop returns the first answer", a == b)
    check("status says stopped", ask("status", run_id="run-2")[0].get("state") == "stopped")

    # --- expired token
    w3 = FakeWorld()
    a, s = ask("start_session", start("run-3", w3.block("2026-01-05T08:00:00Z")), "run-3")
    b, _ = event("y1", "mail.received", mail("ann", "What does it cost?"), run="run-3")
    time.sleep(1.5)
    d, s4 = ask("status", run_id="run-3")
    check("an expired token: events are stored, nothing reaches the world", a.get("accepted") is True and b.get("status") == "accepted" and not w3.writes and not w3.reads and "state" in d, s4, 5)

    # --- secrets
    held = [x for x in (world.token, w2.token, w3.token, sh.key) for f in folder.rglob("*") if f.is_file() and x.encode() in f.read_bytes()]
    check("no world token and no relay key in any file", not held)
    check("never more than 3 waiting polls (the platform allows 4)", sh.max_polls <= 3, max_polls=sh.max_polls)

    holder["loop"].call_soon_threadsafe(holder["relay"].stop.set)
    th.join(10)
    op.close()
    out = {"what": "operator contract self-test against a fake Sim Hours", "agent_version": VERSION, "model": "fake model", "transport": "our relay client over MCP to a fake relay on this machine",
           "limits": "The fake world's tool names, fields and answers are made up by us. This does not show that the real tools fit.",
           "passed": sum(r["passed"] for r in rows), "of": len(rows), "slowest_answer_s": max(r.get("seconds", 0) for r in rows), "checks": rows}
    f = ROOT / "evals" / "results" / "contract_selftest.json"
    f.write_text(json.dumps(out, indent=1) + "\n")
    print(f"{out['passed']} of {out['of']} passed")
    return 0 if out["passed"] == out["of"] else 1


if __name__ == "__main__":
    t0 = time.time()
    code = main()
    print(f"{time.time() - t0:.0f} s")
    sys.exit(code)
