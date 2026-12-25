"""The Sim Hours world: our actions -> the world's MCP tools (config/world_tools.json), and deliver payloads -> our events.

No real tools/list has been seen yet. Nothing is guessed on the way out: an action without a mapped tool writes nothing.
Every write has a stable key (prospect + step) and a row in `writes`, written BEFORE the call:
  done    -> the stored result is returned, the world is not called
  refused -> the world said no; it is never asked the same thing again
  open    -> we do not know whether it happened: look first; send again at most once, and only if the world can tell or takes our key
stop() closes the gate: no write starts after it, whatever the caller checked before."""
from __future__ import annotations

import asyncio, json, re, sqlite3, threading, time
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator

from .base import ServiceDown, ServiceTimeout
from .mcpconn import MCPConn, ToolError

CONFIG = Path(__file__).resolve().parent.parent / "config" / "world_tools.json"
RETRY_WAIT_S = 3
CALL_TIMEOUT_S = 20
MAX_TIMEOUTS, MAX_CALLS = 2, 8           # per key: two unknown results, or eight calls in all, then a person looks at it
SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(n INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT, payload TEXT, due REAL, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS writes(key TEXT PRIMARY KEY, method TEXT, status TEXT, result TEXT, calls INTEGER DEFAULT 0, timeouts INTEGER DEFAULT 0, t REAL);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, key TEXT UNIQUE, kind TEXT, prospect TEXT, payload TEXT, status TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS deliveries(order_id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""


class Waiting(ServiceDown):
    """Nothing was sent and nothing will be until something outside changes (a mapping, a token). The job is kept."""
    def __init__(self, why):
        super().__init__(f"waiting: {why}")


class Refused(ServiceDown):
    """The world answered no. The same write is not tried again."""


def pick(obj, paths):
    """The first path that exists. A path is dotted; null in the config means not mapped."""
    for path in ([paths] if isinstance(paths, str) else paths or []):
        cur = obj
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is not None:
            return cur
    return None


def put(obj: dict, path: str, value):
    *head, last = path.split(".")
    for part in head:
        obj = obj.setdefault(part, {})
    obj[last] = value


def parse_time(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def cents_change(payload: dict) -> dict:
    """The form seen in run 01a2ac18: {"product_id": "product-a", "new_pilot_price_cents": 450000}. -> {product: {price name: dollars}}"""
    pid, out = payload.get("product_id"), {}
    for k, v in payload.items():
        m = re.fullmatch(r"new_(?:(\w+)_)?price_cents", k)
        if m and m[1] not in ("min", "minimum", "max", "maximum", "floor", "list", "old") and isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out[m[1]] = v / 100
    return {pid: out} if isinstance(pid, str) and out else {}


class VirtualClock:
    """Sim Hours' time. It moves with each event; between two events it runs on with the real clock, so that a retry
    after a few seconds comes due. It never goes back."""
    def __init__(self, t: float | None = None):
        self.base, self.wall = t or 0.0, time.monotonic()
        self.lock = threading.Lock()

    def now(self) -> float:
        with self.lock:
            return self.base + time.monotonic() - self.wall

    def set(self, t: float | None):
        if t is not None and t > self.now():
            with self.lock:
                self.base, self.wall = t, time.monotonic()


class WorldClient:
    """Plain blocking calls to one world MCP server, on an event loop of its own. The token lives here, in memory only."""
    def __init__(self, url: str, token: str, expires: float | None):
        self.url, self._token, self.expires = url, token, expires
        self.conn: MCPConn | None = None
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="world").start()

    def __repr__(self):
        return f"WorldClient({self.url})"

    def expired(self) -> bool:
        return self.expires is not None and time.time() >= self.expires

    def _wait(self, coro, timeout):
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self.loop).result(timeout + 5)

    def _drop(self):
        conn, self.conn = self.conn, None
        if conn:
            asyncio.run_coroutine_threadsafe(conn.close(), self.loop)

    def _open(self):
        if self.expired():
            raise Waiting("the world token has expired")
        if self.conn is None or self.conn.closed:
            try:
                self.conn = self._wait(MCPConn(self.url, self._token, "world").open(), CALL_TIMEOUT_S)
            except BaseException as e:  # noqa: BLE001         no tool was called, so nothing happened
                self.conn = None
                raise Waiting(f"no connection to the world: {type(e).__name__}") from None

    def list_tools(self) -> list[dict]:
        self._open()
        try:
            return self._wait(self.conn.list_tools(), CALL_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            self._drop()
            raise ServiceDown(f"tools/list failed: {type(e).__name__}") from None

    def call(self, tool: str, args: dict) -> dict:
        self._open()
        try:
            return self._wait(self.conn.call(tool, args, timeout=CALL_TIMEOUT_S), CALL_TIMEOUT_S + 2)
        except ToolError as e:
            text = e.text()
            if "timeout" in text or "timed out" in text or "504" in text:
                raise ServiceTimeout(tool) from None
            if e.is_unavailable():
                raise ServiceDown(f"{tool} is unavailable") from None
            raise Refused(f"{tool} said no: {text[:120]}") from None
        except Exception:  # noqa: BLE001                      the request may have arrived
            self._drop()
            raise ServiceTimeout(tool) from None

    def close(self):
        self._drop()


class Config:
    """config/world_tools.json, read again when it changes. A broken file counts as 'nothing is mapped'."""
    def __init__(self, path=CONFIG):
        self.path, self.stamp, self.data = Path(path), None, {}

    def get(self) -> dict:
        try:
            st = self.path.stat()
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            if stamp != self.stamp:
                self.stamp, self.data = stamp, {}
                self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}
        return self.data


class SimHoursServices:
    """adapters.base.Services on top of the world's tools. One object per run; the worker and the contract share it."""
    def __init__(self, db_path, clock, config: Config, note=lambda **kw: None, retry_wait: float = RETRY_WAIT_S):
        self.db = sqlite3.connect(str(db_path), isolation_level=None, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
        self.lock = threading.RLock()                          # the database connection
        self.gate = threading.Lock()                           # held during a write; stop() waits for it
        self.stopped = threading.Event()
        self.clock, self.config, self.note, self.retry_wait = clock, config, note, retry_wait
        self.client: WorldClient | None = None
        self.tools: dict[str, dict] | None = None              # name -> input schema, from tools/list
        self.apply_change = lambda prices, rules, eid: None    # set by the operator: changes the registry of this run

    def rows(self, sql, *a) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, a).fetchall()]

    def run(self, sql, *a) -> int:
        with self.lock:
            return self.db.execute(sql, a).rowcount

    def signature(self):
        """Changes when waiting work is worth another try."""
        self.config.get()
        return (self.config.stamp, self.tools is not None, self.client is not None, self.mail_hold(), self.price_hold())

    # ------------------------------------------------------------ in: deliver payloads
    def push(self, eid: str, kind: str, payload: dict, due: float) -> None:
        self.run("INSERT OR IGNORE INTO inbox(id,kind,payload,due) VALUES(?,?,?,?)", eid, kind, json.dumps(payload), due)

    def waiting(self, kind: str | None = None) -> list[dict]:
        rows = self.rows("SELECT * FROM inbox WHERE done=0 ORDER BY n")
        return [{**r, "payload": json.loads(r["payload"])} for r in rows if kind in (None, r["kind"])]

    def _word(self, value) -> str:
        return str(value).strip().lower().replace(" ", "_")

    def _means(self, value, *names) -> str | None:
        words = self.config.get().get("words", {})
        return next((n for n in names if self._word(value) in words.get(n, ())), None)

    def fields(self, kind, payload) -> dict:
        return {k: pick(payload, paths) for k, paths in self.config.get().get("inbound", {}).get(kind, {}).items()}

    def read(self, ev: dict) -> dict | None:
        """One stored event -> one runtime event. None = its fields were not found, so it stays in the inbox."""
        kind, f = ev["kind"], self.fields(ev["kind"], ev["payload"])
        if kind == "mail.received":
            if not isinstance(f.get("from"), str) or not isinstance(f.get("body"), str):
                return None
            return {"id": ev["id"], "kind": "reply", "from": f["from"], "body": f["body"]}
        if kind == "approval.decided":
            status = self._means(f.get("status"), "approved", "refused")
            if f.get("approval") is None or status is None:
                return None
            aid = str(f["approval"])
            self.run("UPDATE approvals SET status=?, why=? WHERE id=? OR key=?", status, str(f.get("why") or ""), aid, aid)
            mine = self.rows("SELECT id,key FROM approvals WHERE id=? OR key=?", aid, aid)
            if mine and mine[0]["key"].startswith(("missing-tool:", "brief:")):
                return {"id": ev["id"], "kind": "noted"}
            return {"id": ev["id"], "kind": "approval_decided", "approval": mine[0]["id"] if mine else aid}
        if kind == "delivery.updated":
            if f.get("order") is None or f.get("state") is None:
                return None
            theirs = self.rows("SELECT key FROM writes WHERE method='submit_order' AND (key=? OR json_extract(result,'$.id')=?)", str(f["order"]), str(f["order"]))
            oid = theirs[0]["key"] if theirs else str(f["order"])
            data = {"state": self._means(f["state"], "delivered", "failed") or self._word(f["state"]), "stage": "", "note": str(f.get("note") or ""), "release": str(f.get("release") or "")}
            self.run("INSERT INTO deliveries VALUES(?,?) ON CONFLICT(order_id) DO UPDATE SET data=excluded.data", oid, json.dumps(data))
            return {"id": ev["id"], "kind": "delivery_updated", "order": oid, "status": data}
        if kind == "call.updated":
            if f.get("state") is None or (f.get("prospect") is None and f.get("booking") is None):
                return None
            mine = self.rows("SELECT key FROM writes WHERE method='book' AND json_extract(result,'$.id')=?", str(f["booking"]))
            who = mine[0]["key"].split(":")[0] if mine else f.get("prospect")
            return {"id": ev["id"], "kind": "call_updated", "prospect": who and str(who), "off": self._means(f["state"], "call_off") is not None,
                    "state": self._word(f["state"]), "note": str(f.get("note") or "")}
        return {"id": ev["id"], "kind": kind}

    def try_change(self, ev: dict) -> bool:
        """An owner's change goes into this run's registry, so the next action uses it. False = not understood or not due."""
        if ev["due"] > self.clock.now():
            return False
        by_hand = self.config.get().get("manual_changes", {}).get(ev["id"])
        f = by_hand if isinstance(by_hand, dict) else self.fields("owner.changed", ev["payload"])
        prices, rules = f.get("prices") or {}, f.get("rules") or {}
        prices = prices or cents_change(ev["payload"])
        if not prices and f.get("product") is not None and f.get("usd") is not None:
            prices = {str(f["product"]): {f.get("price_name"): f["usd"]}}
        if not (prices or rules) and by_hand is None:
            return False
        try:
            self.apply_change(prices, rules, ev["id"])
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self.note(trigger=f"event:{ev['id']}", action="owner.changed", decision="not understood", reason=str(e)[:200])
            return False
        self.ack(ev["id"])
        return True

    def events(self) -> list[dict]:
        out = []
        for ev in self.waiting():
            if ev["due"] > self.clock.now():
                continue
            if ev["kind"] == "owner.changed":
                self.try_change(ev)
            elif (got := self.read(ev)) is not None:
                out.append(got)
        return out

    def ack(self, event_id):
        self.run("UPDATE inbox SET done=1 WHERE id=?", event_id)

    def mail_hold(self) -> str | None:
        """A mail we cannot read may be an opt-out, so nobody is written to until it is read."""
        bad = [e["id"] for e in self.waiting("mail.received") if self.read(e) is None]
        return f"a received mail could not be read ({bad[0]}); fix inbound in config/world_tools.json" if bad else None

    def price_hold(self) -> str | None:
        """An owner's change that is due but not in the registry: no price is stated and nothing is ordered."""
        bad = [e["id"] for e in self.waiting("owner.changed") if e["due"] <= self.clock.now()]
        return f"an owner change is not in the registry yet ({bad[0]})" if bad else None

    # ------------------------------------------------------------ out: tools
    def _spec(self, method) -> dict:
        return self.config.get().get("tools", {}).get(method) or {}

    def _ready(self, tool) -> str | None:
        """None if the tool can be called now, else the reason."""
        if self.client is None:
            return "there is no world token in memory"
        if self.client.expired():
            return "the world token has expired"
        if self.tools is None:
            return "the world's tools/list has not been read"
        return None if tool in self.tools else "no world tool"

    def _args(self, tool, spec, ours: dict) -> dict:
        args = json.loads(json.dumps(spec.get("fixed") or {}))
        for name, path in (spec.get("args") or {}).items():
            if path and ours.get(name) is not None:
                put(args, path, ours[name])
        wrong = next((e.message for e in Draft202012Validator(self.tools[tool]).iter_errors(args)), None)
        if wrong:
            raise Waiting(f"the mapping of {tool} does not fit its schema: {wrong[:120]}")
        return args

    def _read_tool(self, method, ours) -> dict | None:
        """A read. None if the tool is not mapped."""
        spec = self._spec(method)
        tool = spec.get("tool")
        if not tool or self._ready(tool):
            return None
        return self.client.call(tool, self._args(tool, spec, ours))

    def _items(self, method) -> list[dict]:
        res, spec = self._read_tool(method, {}), self._spec(method)
        if res is None:
            return []
        items = pick(res, (spec.get("result") or {}).get("items")) or []
        rows = [{k: pick(x, p) for k, p in (spec.get("item") or {}).items()} for x in items if isinstance(x, dict)]
        return [r for r in rows if r.get("id") is not None]

    def _missing(self, method, why):
        """Fail closed: nothing is written. The owner is asked once per kind of action, if the approvals tool itself is there."""
        self.note(action=method, decision="not sent", reason=why)
        key = f"missing-tool:{method}"
        if method != "approval_request" and why == "no world tool" and self._ready(self._spec("approval_request").get("tool")) is None:
            if not self.rows("SELECT 1 FROM writes WHERE key=?", key):
                try:
                    self.approval_request(key, "question", None, {"detail": f"The agent has no tool for {method}. Such actions wait. Please decide or do them yourself."})
                except (ServiceDown, ServiceTimeout):
                    pass                                       # the action itself waits either way
        raise Waiting(f"{why} for {method}")

    def _look(self, spec, key):
        """dict = it happened, False = it did not, None = the world cannot tell."""
        look = spec.get("lookup") or {}
        if not look.get("tool") or not look.get("found") or self._ready(look["tool"]):
            return None
        try:
            res = self.client.call(look["tool"], self._args(look["tool"], look, {"key": key}))
        except Refused:
            return None
        return res if pick(res, look["found"]) else False

    def _write(self, method, key, ours) -> dict:
        row = next(iter(self.rows("SELECT * FROM writes WHERE key=?", key)), None)
        if row and row["status"] == "done":
            return json.loads(row["result"])
        if row and row["status"] == "refused":
            raise Refused(json.loads(row["result"])["why"])
        spec = self._spec(method)
        tool = spec.get("tool")
        if why := self._ready(tool):
            self._missing(method, why)
        args = self._args(tool, spec, {**ours, "key": key})
        self.run("INSERT OR IGNORE INTO writes(key,method,status,t) VALUES(?,?,'new',?)", key, method, self.clock.now())
        while True:
            row = self.rows("SELECT * FROM writes WHERE key=?", key)[0]
            if row["status"] == "open":                        # an earlier call may have worked
                seen = self._look(spec, key)
                if seen:
                    return self._done(key, spec, seen, "found, not sent again")
                if row["timeouts"] >= MAX_TIMEOUTS or not (seen is False or (spec.get("args") or {}).get("key")):
                    raise ServiceTimeout(f"{method}: the result is unknown and it is not sent again")
            if row["calls"] >= MAX_CALLS:
                raise ServiceDown(f"{method}: gave up after {row['calls']} calls")
            before = row["status"]
            with self.gate:
                if self.stopped.is_set():
                    raise Waiting("the run was stopped")
                self.run("UPDATE writes SET status='open', calls=calls+1 WHERE key=?", key)
                try:
                    return self._done(key, spec, self.client.call(tool, args), "written")
                except Refused as e:
                    self.run("UPDATE writes SET status='refused', result=? WHERE key=?", json.dumps({"why": str(e)}), key)
                    self.note(action=method, decision="refused by the world", reason=str(e)[:200], key=key)
                    raise
                except Waiting:                                # not even called
                    self.run("UPDATE writes SET status=?, calls=calls-1 WHERE key=?", before, key)
                    raise
                except ServiceDown:                            # certainly did nothing: back to what we knew before
                    self.run("UPDATE writes SET status=? WHERE key=?", before, key)
                    raise
                except ServiceTimeout:
                    self.run("UPDATE writes SET timeouts=timeouts+1 WHERE key=?", key)
                    self.note(action=method, decision="result unknown", reason="timeout", key=key)
                    if row["timeouts"] + 1 >= MAX_TIMEOUTS:
                        raise
            if self.stopped.wait(self.retry_wait):
                raise Waiting("the run was stopped")

    def _done(self, key, spec, res, how) -> dict:
        result = {k: pick(res, p) for k, p in (spec.get("result") or {}).items() if p}
        self.run("UPDATE writes SET status='done', result=? WHERE key=?", json.dumps(result), key)
        self.note(action="world write", decision="done", reason=how, key=key)
        return result

    # ------------------------------------------------------------ adapters.base.Services
    def mail_send(self, key, to, body):
        if hold := self.mail_hold():
            raise Waiting(hold)
        return str(self._write("mail_send", key, {"to": to, "body": body}).get("id") or key)

    def mail_lookup(self, key):
        row = next(iter(self.rows("SELECT * FROM writes WHERE key=? AND method='mail_send'", key)), None)
        return str(json.loads(row["result"]).get("id") or key) if row and row["status"] == "done" else None    # an open one is looked up in _write

    def pipeline_update(self, key, prospect, state, note):
        """The world's pipeline is a copy of ours. Without a tool for it our own record still moves on; nothing is written outside."""
        try:
            self._write("pipeline_update", key, {"prospect": prospect, "state": state, "note": note})
        except Waiting as e:
            if self.stopped.is_set() or "no world tool" not in str(e):
                raise

    def prospects(self):
        return self._items("prospects")

    def slots(self):
        return [{"id": str(x["id"]), "text": str(x.get("text") or x["id"])} for x in self._items("slots")]

    def book(self, key, slot, prospect):
        return self._write("book", key, {"slot": slot, "prospect": prospect}).get("ok") is not False

    def approval_request(self, key, kind, prospect, payload):
        have = self.rows("SELECT id FROM approvals WHERE key=?", key)
        if have:
            return have[0]["id"]
        res = self._write("approval_request", key, {"kind": kind, "prospect": prospect, **{k: payload.get(k) for k in ("detail", "usd", "product")}})
        aid = str(res.get("id") or key)
        self.run("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,?,'pending','')", aid, key, kind, prospect, json.dumps(payload))
        for ev in self.rows("SELECT * FROM inbox WHERE kind='approval.decided'"):       # the decision may have come before this row
            self.read({**ev, "payload": json.loads(ev["payload"])})
        return aid

    def approval(self, approval_id):
        """Our request, with the decision that Sim Hours delivered. A prospect's text never reaches this table."""
        r = self.rows("SELECT * FROM approvals WHERE id=?", approval_id)
        return {**r[0], "payload": json.loads(r[0]["payload"])} if r else None

    def submit_order(self, order):
        res = self._write("submit_order", order["order_id"], order)
        return {"accepted": res.get("accepted") is not False, "product_id": order["product_id"]}

    def order_status(self, order_id):
        got = self.rows("SELECT data FROM deliveries WHERE order_id=?", order_id)
        if got:
            return json.loads(got[0]["data"])
        res = self._read_tool("order_status", {"order_id": order_id}) or {}
        f = {k: str(pick(res, p) or "") for k, p in (self._spec("order_status").get("result") or {}).items()}
        return {"stage": "", "note": "", "release": "", **f, "state": self._means(f.get("state"), "delivered", "failed") or f.get("state") or "unknown"}

    def owner_task(self, key, payload):
        return str(self._write("owner_task", key, payload).get("id") or key)
