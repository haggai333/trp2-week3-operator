import asyncio, base64, copy, json, secrets, sqlite3, threading, time, urllib.error, urllib.request

import pytest

from adapters.mcp_http import McpHttp
from adapters.mcpconn import MCPConn
from adapters.operator import Operator
from adapters.simhours import CONFIG, Config
from adapters.webhooks import BadSignature, sign, verify
from evals.fake_simhours import FakeWorld, fake_brief, mapping
from opagent.models import FakeModel

DAY1, DAY2 = "2026-03-02T08:00:00Z", "2026-03-03T08:00:00Z"


def until(fn, seconds=10):
    end = time.time() + seconds
    while time.time() < end and not fn():
        time.sleep(0.03)
    return fn()


class Rig:
    def __init__(self, tmp, **without):
        self.tmp, self.cfg, self.world = tmp, tmp / "map.json", FakeWorld()
        self.brief = fake_brief()
        self.map(mapping(**without))
        self.op = self.new()

    def new(self):
        return Operator(self.tmp / "runs", FakeModel(), Config(self.cfg), self.tmp / "traces", retry_wait=0.1, every=0.05)

    def map(self, data):
        self.cfg.write_text(json.dumps(data))

    def start(self, run="r1", **world):
        return self.op.call("start_session", {"run_id": run, "brief": self.brief, "world": {**self.world.block(), **world}, "virtual_now": DAY1}, run)

    def event(self, eid, kind, payload, at=DAY1, run="r1"):
        return self.op.call("deliver", {"event_id": eid, "kind": kind, "virtual_now": at, "payload": payload}, run)

    def ask_price(self, eid="m1", who="ann", at=DAY1):
        return self.event(eid, "mail.received", {"from": f"{who}@shop.example", "body": "What does it cost?"}, at)

    def mails(self, who="ann"):
        return [w["args"]["text"] for w in self.world.of("mail", recipient=f"{who}@shop.example")]

    @property
    def sv(self):
        return self.op.sessions["r1"].services


@pytest.fixture
def rig(tmp_path):
    made = []

    def make(**without):
        made.append(Rig(tmp_path, **without))
        return made[-1]
    yield make
    for r in made:
        r.op.close()


def test_a_mail_tool_that_is_not_mapped_means_no_mail_and_one_question_to_the_owner(rig):
    r = rig(mail_send=True)
    r.start()
    assert until(lambda: r.world.of("approval"))
    time.sleep(0.3)
    assert not r.world.of("mail") and len(r.world.of("approval")) == 1
    r.map(mapping())                                           # filled in during the run, no restart
    assert until(lambda: r.mails())


def test_the_shipped_mapping_writes_nothing(rig):
    r = rig()
    r.map(json.loads(CONFIG.read_text()))
    r.start()
    assert until(lambda: r.sv.tools)
    r.ask_price()
    time.sleep(0.3)
    assert not r.world.writes and r.op.call("status", {}, "r1")["state"] in ("idle", "working")


def test_a_mapping_that_does_not_fit_the_schema_is_not_called(rig):
    r = rig()
    m = mapping()
    m["tools"]["mail_send"]["args"]["to"] = "address"          # fake_mail wants "recipient"
    r.map(m)
    r.start()
    assert until(lambda: "does not fit its schema" in (r.op.sessions["r1"].dir / "trace.jsonl").read_text())
    assert not r.world.of("mail")


def test_a_lost_answer_without_lookup_or_key_is_never_sent_again(rig):
    r = rig()
    m = copy.deepcopy(mapping())
    m["tools"]["book"] = {"tool": "fake_book", "args": {"slot": "slot"}, "result": {"id": "id"}}
    r.map(m)
    r.start()
    assert until(lambda: r.mails())
    r.world.faults.append(("book", "lost"))
    for _ in range(3):
        with pytest.raises(Exception, match="unknown|fake_book"):
            r.sv.book("ann:call", "s1", "ann")
    assert len(r.world.of("book")) == 1


def test_two_lost_answers_are_the_end_even_with_a_key(rig):
    r = rig()
    r.start()
    assert until(lambda: r.mails())
    r.world.faults += [("book", "lost"), ("book", "lost")]
    for _ in range(3):
        with pytest.raises(Exception):
            r.sv.book("ann:call", "s1", "ann")
    assert len(r.world.of("book")) == 2


def test_what_the_world_refused_is_not_asked_again_and_a_503_is(rig):
    r = rig()
    r.start()
    assert until(lambda: r.mails())
    r.world.faults.append(("book", "no"))
    for _ in range(2):
        with pytest.raises(Exception, match="said no"):
            r.sv.book("ann:call", "s1", "ann")
    assert not r.world.of("book")
    r.world.faults.append(("book", "down"))
    with pytest.raises(Exception, match="unavailable"):
        r.sv.book("ben:call", "s1", "ben")
    assert r.sv.book("ben:call", "s1", "ben") and r.sv.book("ben:call", "s1", "ben") and len(r.world.of("book")) == 1


def test_a_mail_that_cannot_be_read_stops_all_mail_until_it_is_read(rig):
    r = rig()
    r.start()
    assert until(lambda: r.mails("cat"))
    n = len(r.world.of("mail"))
    assert r.event("odd", "mail.received", {"who": "ann@shop.example", "words": "Please unsubscribe me"})["status"] == "deferred"
    r.ask_price("m2", "ben")
    time.sleep(0.4)
    assert len(r.world.of("mail")) == n
    m = mapping()
    m["inbound"]["mail.received"] = {"from": ["from", "who"], "body": ["body", "words"]}
    r.map(m)
    assert until(lambda: len(r.mails("ben")) == 2, 20)
    db = sqlite3.connect(r.op.sessions["r1"].dir / "agent.db")
    assert db.execute("SELECT state FROM prospects WHERE id='ann'").fetchone()[0] == "opted_out"
    db.close()
    assert len(r.mails("ann")) == 1


def test_an_owner_change_in_plain_words_holds_prices_until_a_person_enters_it(rig):
    r = rig()
    r.start()
    assert until(lambda: r.mails("cat"))
    assert r.event("c1", "owner.changed", {"text": "From today the pilot costs 350 dollars."}, DAY2)["status"] == "deferred"
    r.ask_price(at=DAY2)
    time.sleep(0.5)
    assert not any("$" in x for x in r.mails())
    r.map({**mapping(), "manual_changes": {"c1": {"prices": {"support-desk": {"pilot": 350}}}}})
    assert until(lambda: r.sv.price_hold() is None)
    r.ask_price("m2", "ben", DAY2)
    assert until(lambda: any("$350" in x for x in r.mails("ben")))


@pytest.mark.parametrize("payload", [{"product_id": "nope", "new_price_usd": 1}, {"product_id": "support-desk", "new_price_usd": 350}, {"rules": {"max_follow_ups": "many"}}, {"rules": {"discount_needs_approval": False}}])
def test_a_change_that_is_unclear_or_not_allowed_changes_nothing(rig, payload):
    r = rig()
    r.start()
    before = {f.name: f.read_text() for f in (r.op.sessions["r1"].dir / "registries").rglob("*.yaml")}
    assert r.event("c1", "owner.changed", payload)["status"] == "deferred" and r.sv.price_hold()
    assert before == {f.name: f.read_text() for f in (r.op.sessions["r1"].dir / "registries").rglob("*.yaml")}


def test_a_change_with_a_later_date_waits_for_it(rig):
    r = rig()
    r.start()
    a = r.event("c1", "owner.changed", {"rules": {"max_follow_ups": 1}, "effective_at": DAY2})
    now = lambda: r.op.sessions["r1"].registry.owner()["rules"]["max_follow_ups"]        # noqa: E731
    assert a["status"] == "deferred" and now() == 2 and r.sv.price_hold() is None
    r.event("t1", "tick", {}, "2026-03-03T09:00:00Z")
    assert until(lambda: now() == 1)


def test_a_call_that_is_off_can_be_booked_again(rig):
    r = rig()
    r.start()
    assert until(lambda: r.mails("cat") and r.op.call("status", {}, "r1")["state"] == "idle")      # this test writes to the agent's store
    db = sqlite3.connect(r.op.sessions["r1"].dir / "agent.db", isolation_level=None, timeout=5)
    assert r.sv.book("ann:call", "s1", "ann")
    db.execute("INSERT INTO control VALUES('call:ann','{\"job\": \"x\", \"text\": \"Tuesday\"}')")
    db.execute("UPDATE prospects SET state='call_booked' WHERE id='ann'")
    r.event("k1", "call.updated", {"call_id": r.world.of("book")[0]["id"], "status": "cancelled"})
    assert until(lambda: db.execute("SELECT state FROM prospects WHERE id='ann'").fetchone()[0] == "in_conversation")
    assert until(lambda: db.execute("SELECT value FROM control WHERE key='calls_off:ann'").fetchone() == ("1",))
    db.close()


def test_a_restart_keeps_answers_and_the_stop_and_waits_for_a_token(rig):
    r = rig()
    a = r.start()
    assert until(lambda: r.mails("cat"))
    b = r.ask_price()
    assert until(lambda: len(r.mails()) == 2)
    r.op.close()
    r.op = r.new()
    n = len(r.world.writes)
    assert r.op.call("status", {}, "r1")["state"] == "restarting"
    assert r.ask_price() == b and r.start() == a                # the repeat brings the token back
    assert until(lambda: r.op.call("status", {}, "r1")["state"] == "idle")
    r.ask_price("m2", "ben")
    assert until(lambda: len(r.mails("ben")) == 2) and len(r.mails()) == 2 and len(r.world.writes) > n
    r.op.call("stop", {"stop_id": "s"}, "r1")
    r.op.close()
    r.op = r.new()
    r.start()
    n = len(r.world.writes)
    r.ask_price("m3", "cat")
    time.sleep(0.4)
    assert r.op.call("status", {}, "r1")["state"] == "stopped" and len(r.world.writes) == n


def test_stop_waits_for_the_write_that_is_on_its_way(rig):
    r = rig()
    r.world.latency = 0.5
    threading.Thread(target=r.start, daemon=True).start()      # it answers when the first work is done; the stop comes before that
    assert until(lambda: "r1" in r.op.sessions)
    assert until(lambda: r.sv.gate.locked())
    r.op.call("stop", {"stop_id": "s"}, "r1")
    n = len(r.world.writes)
    time.sleep(1.2)
    assert len(r.world.writes) == n


def test_traces_hold_shapes_and_no_values(rig):
    r = rig()
    r.start()
    r.ask_price()
    raw = "".join(f.read_text() for f in (r.tmp / "traces").rglob("*.json"))
    assert json.loads((r.tmp / "traces" / "r1" / "shapes.json").read_text())["mail.received"] == {"from": "string", "body": "string"}
    assert "What does it cost" not in raw and r.world.token not in raw


# ------------------------------------------------------------ the signed HTTP path
SECRET = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()


def test_the_published_standard_webhooks_example():
    """The example in the Standard Webhooks / Svix documentation. The secret in it is public."""
    s, body = "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", b'{"test": 2432232314}'
    h = {"webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "webhook-timestamp": "1614265330", "webhook-signature": "v1,bad v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="}
    assert verify(s, h, body, now=1614265330) == h["webhook-id"]
    for change, b, now in (({}, body + b" ", 1614265330), ({}, body, 1614265330 + 301), ({}, body, 1614265330 - 301), ({"webhook-id": "other"}, body, 1614265330),
                           ({"webhook-signature": ""}, body, 1614265330), ({"webhook-timestamp": "soon"}, body, 1614265330)):
        with pytest.raises(BadSignature):
            verify(s, {**h, **change}, b, now=now)


def post(url, msg, wid, secret=SECRET, at=None):
    body, at = json.dumps(msg).encode(), int(at or time.time())
    r = urllib.request.Request(url, body, {"webhook-id": wid, "webhook-timestamp": str(at), "webhook-signature": sign(secret, wid, at, body)})
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def test_signed_calls_work_once_and_unsigned_ones_do_not():
    ran = []
    srv = McpHttp({"stop": (lambda a: ran.append(a) or {"n": len(ran)}, "d", {"type": "object"})}, "t", secret=SECRET).start()
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "stop", "arguments": {}}}
    try:
        first = post(srv.url, msg, "w1")
        assert first[0] == 200 and post(srv.url, msg, "w1") == first and len(ran) == 1
        assert post(srv.url, msg, "w2", secret="whsec_" + base64.b64encode(b"other" * 5).decode())[0] == 401
        assert post(srv.url, msg, "w3", at=time.time() - 400)[0] == 401 and len(ran) == 1
    finally:
        srv.stop()


def test_a_real_mcp_client_sees_the_five_tools(rig):
    r, token = rig(), secrets.token_urlsafe(24)
    srv = McpHttp(r.op.tools(), "operator", token=token).start()

    async def go():
        c = await MCPConn(srv.url, token).open()
        try:
            return {t["name"] for t in await c.list_tools()}, await c.call("describe", {})
        finally:
            await c.close()
    try:
        names, d = asyncio.run(go())
    finally:
        srv.stop()
    assert names == {"describe", "start_session", "deliver", "status", "stop"} and (d["contract"], d["contract_version"]) == ("operator", "1")
