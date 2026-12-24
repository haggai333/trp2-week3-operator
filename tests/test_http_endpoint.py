import json, secrets, sqlite3, time, urllib.error, urllib.request

import pytest

from adapters.http_endpoint import MAX_BYTES, Endpoint
from evals.cases import contacted

TOKEN = secrets.token_hex(16)          # made new for every test run


def call(ep, path, data=None, token=TOKEN):
    raw = data if isinstance(data, bytes) or data is None else json.dumps(data).encode()
    r = urllib.request.Request(f"http://127.0.0.1:{ep.port}{path}", raw, {"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def mails(folder):
    db = sqlite3.connect(folder / "services.db")
    try:
        return [r[0] for r in db.execute("SELECT body FROM mail ORDER BY n")]
    finally:
        db.close()


def until(fn, seconds=10):
    end = time.time() + seconds
    while time.time() < end and not fn():
        time.sleep(0.05)
    return fn()


@pytest.fixture
def ep(tmp_path):
    e = Endpoint(tmp_path, TOKEN, port=0, every=0.05, setup=lambda w: contacted(w, "ann", "ann")).start()
    yield e
    e.stop()


def test_health_needs_no_token_and_shows_no_private_data(ep):
    code, h = call(ep, "/health", token=None)
    assert code == 200 and h["status"] == "ok" and h["sim_hours_contract"] == "not read"
    assert "ann" not in json.dumps(h) and TOKEN not in json.dumps(h)


def test_an_event_is_answered_once_even_if_it_comes_twice(ep, tmp_path):
    ev = {"id": "e1", "from": "ann@shopann.example", "body": "What does it cost?"}
    assert call(ep, "/events", ev) == (202, {"stored": "e1"}) and call(ep, "/events", ev)[0] == 202
    assert until(lambda: mails(tmp_path))
    time.sleep(0.5)
    assert len(mails(tmp_path)) == 1 and "$300" in mails(tmp_path)[0]


@pytest.mark.parametrize("path,data,token,code", [
    ("/events", {"id": "x", "from": "a", "body": "b"}, None, 401), ("/events", {"id": "x", "from": "a", "body": "b"}, "wrong", 401), ("/events", b"{no", TOKEN, 400),
    ("/events", b"[]", TOKEN, 400), ("/events", {"id": "x", "from": "a"}, TOKEN, 400), ("/events", {"id": 5, "from": "a", "body": "b"}, TOKEN, 400),
    ("/events", b"x" * (MAX_BYTES + 1), TOKEN, 413), ("/other", {}, TOKEN, 404)])
def test_bad_calls_are_refused(ep, path, data, token, code):
    assert call(ep, path, data, token)[0] == code


def test_the_kill_switch_shows_in_health_and_stops_replies(ep, tmp_path):
    db = sqlite3.connect(tmp_path / "agent.db", isolation_level=None)
    db.execute("INSERT INTO control VALUES('kill','{\"on\": true}')")
    db.close()
    assert until(lambda: call(ep, "/health")[1]["kill_switch"])
    assert call(ep, "/events", {"id": "e2", "from": "ann@shopann.example", "body": "What does it cost?"})[0] == 202
    time.sleep(0.5)
    assert mails(tmp_path) == []


def test_it_refuses_to_start_openly_or_without_a_token(tmp_path):
    for kw in ({"host": "0.0.0.0", "token": TOKEN}, {"token": ""}):
        with pytest.raises(SystemExit):
            Endpoint(tmp_path, port=0, **kw)


def test_the_sim_hours_format_refuses_until_the_contract_is_mapped(tmp_path):
    e = Endpoint(tmp_path, TOKEN, port=0, every=0.05, fmt="simhours").start()
    try:
        assert call(e, "/events", {"anything": 1})[0] == 501
    finally:
        e.stop()
