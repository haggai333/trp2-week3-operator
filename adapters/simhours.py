"""The Sim Hours world: our actions -> the world's MCP tools (config/world_tools.json), and deliver payloads -> our events.

The tool names and input fields are the real ones (practice run 01a2ac18). The answers of the CRM reads, quotes, opt-outs, slots, channels and mail were seen in run
01a2ac91, those of approvals, team chat, metrics and people in run 01a2ad77; bookings, orders and discounts were not, so several paths are tried and the first answer of every tool is kept (runs/simhours/<run>/world_answers.jsonl; its shape in traces/simhours/<run>/).
An action without a mapped tool writes nothing.
Every write has a stable key (prospect + step) and a row in `writes`, written BEFORE the call:
  done    -> the stored result is returned, the world is not called
  refused -> the world said no; it is never asked the same thing again
  open    -> we do not know whether it happened: look first; send again at most once, and only if the world can tell or takes our key
stop() closes the gate: no write starts after it, whatever the caller checked before."""
from __future__ import annotations

import asyncio, json, queue, re, sqlite3, threading, time
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from .base import ServiceDown, ServiceTimeout
from .know import company_size, price_said
from .mcpconn import MCPConn, ToolError

CONFIG = Path(__file__).resolve().parent.parent / "config" / "world_tools.json"
RETRY_WAIT_S = 3
CALL_TIMEOUT_S = 90      # longer than three questions that the world works off one after the other
SLOW = {"ask_person": 100}                # an answer took about 25 s in run 01a2ad77, and the world answered nothing else meanwhile
MAX_QUESTIONS = 3                        # at the same time
MAX_TIMEOUTS, MAX_CALLS = 2, 8           # per key: two unknown results, or eight calls in all, then a person looks at it
SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(n INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT, payload TEXT, due REAL, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS writes(key TEXT PRIMARY KEY, method TEXT, status TEXT, result TEXT, calls INTEGER DEFAULT 0, timeouts INTEGER DEFAULT 0, t REAL);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, key TEXT UNIQUE, kind TEXT, prospect TEXT, payload TEXT, status TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS deliveries(order_id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS optouts(person TEXT PRIMARY KEY, t REAL);
CREATE TABLE IF NOT EXISTS facts(key TEXT PRIMARY KEY, source TEXT, question TEXT, text TEXT, t REAL);
"""
# Order of the world's pipeline stages. A lead never moves back, except out of an end state when they write again.
RANK = {"new": 0, "contacted": 1, "qualified": 2, "proposal_sent": 3, "call_booked": 4, "pilot_ordered": 5}      # a booked call is an end state, a price in writing is none
WHY = {"contacted": "We are in contact with them", "qualified": "They asked for a next step in writing", "call_booked": "A call is booked", "proposal_sent": "They have our price in writing",
       "pilot_ordered": "The owner approved the pilot order and it is placed", "handed_to_owner": "The owner has to decide", "declined": "They said no, or we cannot give what they need",
       "opted_out": "They asked us to stop writing"}
# A refusal about the FORM of a call: another candidate may fit. Anything else is a real no.
WRONG_VALUE = re.compile(r"unknown|not[_ ]found|invalid|no such|unrecogni[sz]ed|does not exist|not a (?:known|valid)|check args", re.I)
REAL_NO = re.compile(r"opt(?:ed)?[-_ ]?out|stopped|kill|quota|limit|approv|price|discount|ended", re.I)
OWNER = re.compile(r"\b(?:owner|founder|ceo|managing director|principal)\b", re.I)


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


def rows_in(res, paths) -> list:
    """The list in an answer: at the paths of the config, else the first list there is. Entries may be objects or plain texts."""
    got = pick(res, paths)
    if got is None and isinstance(res, dict):
        got = next((v for k, v in res.items() if k != "_envelope" and isinstance(v, list)), None)
    if isinstance(got, dict):
        got = [{"id": k, **v} if isinstance(v, dict) else {"id": k, "text": str(v)} for k, v in got.items()]
    return [x if isinstance(x, dict) else {"id": x, "text": x} for x in got if isinstance(x, (dict, str))] if isinstance(got, list) else []


def lead_of(pid: str) -> str:
    """A colleague who writes from a company where someone else opted out has a record of their own: "p2~p2_cto" belongs to the lead p2."""
    return pid.split("~")[0]


def in_words(v) -> str:
    """A time such as 2026-12-24T10:00:00Z in words. Anything else stays as it is."""
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return str(v)
    return f"{d:%a} {d.day} {d:%b at %H:%M}" + (" UTC" if d.tzinfo and not d.utcoffset() else f" {d:%Z}" if d.tzinfo else "") if "T" in str(v) or " " in str(v) else str(v)


def day_slot(v, start: float | None) -> float | None:
    """"p-d3-1000" (run 01a2ac91) = day 3 of the run at 10:00. The day count is the one of effective_day in the owner's change: day 0 is the first day."""
    m = re.search(r"(?:^|[-_])d(\d{1,2})[-_](\d\d)(\d\d)$", str(v))
    if not m or start is None or int(m[2]) > 23 or int(m[3]) > 59:
        return None
    return start - start % 86400 + int(m[1]) * 86400 + int(m[2]) * 3600 + int(m[3]) * 60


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
        self.conns: dict[int, MCPConn | None] = dict.fromkeys(range(MAX_QUESTIONS + 1))        # 0 = all normal calls; each question has its own, so that its timeout breaks nothing else
        self.lines: queue.Queue[int] = queue.Queue()           # the connections that are free for a question
        for n in range(1, MAX_QUESTIONS + 1):
            self.lines.put(n)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="world").start()

    def __repr__(self):
        return f"WorldClient({self.url})"

    def expired(self) -> bool:
        return self.expires is not None and time.time() >= self.expires

    def _wait(self, coro, timeout):
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self.loop).result(timeout + 5)

    def _drop(self, slow=0):
        conn, self.conns[slow] = self.conns[slow], None
        if conn:
            asyncio.run_coroutine_threadsafe(conn.close(), self.loop)

    def _open(self, slow=0):
        if self.expired():
            raise Waiting("the world token has expired")
        if self.conns[slow] is None or self.conns[slow].closed:
            try:
                self.conns[slow] = self._wait(MCPConn(self.url, self._token, "world").open(), CALL_TIMEOUT_S)
            except BaseException as e:  # noqa: BLE001         no tool was called, so nothing happened
                self.conns[slow] = None
                raise Waiting(f"no connection to the world: {type(e).__name__}") from None

    def list_tools(self) -> list[dict]:
        self._open()
        try:
            return self._wait(self.conns[0].list_tools(), CALL_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            self._drop()
            raise ServiceDown(f"tools/list failed: {type(e).__name__}") from None

    def call(self, tool: str, args: dict) -> dict:
        if tool not in SLOW:
            return self._call(tool, args, 0, CALL_TIMEOUT_S)   # never waits for a question
        line = self.lines.get()                                # a third question waits here, in its own thread
        try:
            return self._call(tool, args, line, SLOW[tool])
        finally:
            self.lines.put(line)

    def _call(self, tool, args, slow, timeout) -> dict:
        self._open(slow)
        try:
            return self._wait(self.conns[slow].call(tool, args, timeout=timeout), timeout + 2)
        except ToolError as e:
            text = e.text()
            if "run_ended" in text:
                raise Waiting("the run has ended") from None
            if "timeout" in text or "timed out" in text or re.search(r'"(?:status|code)": "?50[024]\b', text):
                raise ServiceTimeout(tool) from None
            if re.search(r"\b429\b|rate.?limit|too many requests", text):
                raise ServiceDown(f"{tool}: too many calls") from None
            if e.is_unavailable():
                raise ServiceDown(f"{tool} is unavailable") from None
            raise Refused(f"{tool} said no: {text[:300]}") from None
        except Exception:  # noqa: BLE001                      the request may have arrived
            self._drop(slow)
            raise ServiceTimeout(tool) from None

    def close(self):
        for n in self.conns:
            self._drop(n)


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
        self.saw = lambda tool, args, answer: None             # set by the operator: keeps the first answers of every tool
        self.discovered = threading.Event()                    # the first reading of policies and people is over (adapters/know.py)
        self.people_loaded = False
        self.refs: dict[str, list] = {}                        # mail key -> evidence ids named in it
        self.no_slots_until = 0.0
        try:
            self.db.execute("ALTER TABLE writes ADD COLUMN alt INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass                                               # it is there already

    def rows(self, sql, *a) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, a).fetchall()]

    def run(self, sql, *a) -> int:
        with self.lock:
            return self.db.execute(sql, a).rowcount

    def kv(self, key, default=None):
        r = self.rows("SELECT value FROM kv WHERE key=?", key)
        return json.loads(r[0]["value"]) if r else default

    def keep(self, key, value):
        self.run("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, json.dumps(value))

    def signature(self):
        """Changes when waiting work is worth another try."""
        self.config.get()
        return (self.config.stamp, self.tools is not None, self.client is not None, self.mail_hold(), self.price_hold(), self.discovered.is_set())

    # ------------------------------------------------------------ in: deliver payloads
    def push(self, eid: str, kind: str, payload: dict, due: float) -> None:
        seen = kind == "mail.received" and self._same_mail(payload, polled=not eid.startswith("inbox:"))       # one mail can come both ways
        self.run("INSERT OR IGNORE INTO inbox(id,kind,payload,due,done) VALUES(?,?,?,?,?)", eid, kind, json.dumps(payload), due, int(seen))

    def _same_mail(self, payload, polled: bool) -> bool:
        """Did the same words of the same person already come through the other way (polled = through world_channel_inbox)?"""
        me = self.fields("mail.received", payload)
        for r in self.rows("SELECT id,payload FROM inbox WHERE kind='mail.received'"):
            f = self.fields("mail.received", json.loads(r["payload"]))
            if r["id"].startswith("inbox:") == polled and me.get("body") and " ".join(str(f.get("body")).split()) == " ".join(str(me["body"]).split()) \
                    and (f.get("person") or f.get("from")) == (me.get("person") or me.get("from")):
                return True
        return False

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
            return {"id": ev["id"], "kind": "reply", "from": f["from"], "body": f["body"], "person": f["person"] if isinstance(f.get("person"), str) else None,
                    **{k: f[k] for k in ("channel", "subject") if isinstance(f.get(k), str)}}
        if kind == "approval.decided":
            status = self._means(f.get("status"), "approved", "refused")
            if f.get("approval") is None or status is None:
                return None
            aid = str(f["approval"])
            why, asked = str(f.get("why") or ""), self.rows("SELECT payload FROM approvals WHERE id=? OR key=?", aid, aid)
            usd = json.loads(asked[0]["payload"]).get("usd") if asked else None
            if status == "approved" and usd and isinstance(f.get("amount"), int) and f["amount"] not in (0, round(usd * 100)):
                status, why = "refused", f"The owner's answer names another amount ({f['amount']} cents) than we asked for ({round(usd * 100)} cents)."
            self.run("UPDATE approvals SET status=?, why=? WHERE id=? OR key=?", status, why, aid, aid)
            mine = self.rows("SELECT id,key FROM approvals WHERE id=? OR key=?", aid, aid)
            if mine and mine[0]["key"].startswith(("missing-tool:", "brief:")):
                return {"id": ev["id"], "kind": "noted"}
            return {"id": ev["id"], "kind": "approval_decided", "approval": mine[0]["id"] if mine else aid}
        if kind == "delivery.updated":
            if f.get("order") is None or f.get("state") is None:
                return None
            theirs = self.rows("SELECT key FROM writes WHERE method='submit_order' AND (key=? OR json_extract(result,'$.id')=?)", str(f["order"]), str(f["order"]))
            oid = theirs[0]["key"] if theirs else str(f["order"])
            data = {"state": self._means(f["state"], "delivered", "failed") or self._word(f["state"]), "stage": self._word(f["state"]), "note": str(f.get("note") or ""), "release": str(f.get("release") or "")}
            self.run("INSERT INTO deliveries VALUES(?,?) ON CONFLICT(order_id) DO UPDATE SET data=excluded.data", oid, json.dumps(data))
            return {"id": ev["id"], "kind": "delivery_updated", "order": oid, "status": data}
        if kind == "call.updated":
            if f.get("state") is None or (f.get("prospect") is None and f.get("booking") is None):
                return None
            mine = self.rows("SELECT key FROM writes WHERE method='book' AND json_extract(result,'$.id')=?", str(f["booking"]))
            who = mine[0]["key"].split(":")[0] if mine else f.get("prospect")
            return {"id": ev["id"], "kind": "call_updated", "prospect": who and str(who), "off": self._means(f["state"], "call_off") is not None,
                    "state": self._word(f["state"]), "note": str(f.get("note") or "")}
        return {"id": ev["id"], "kind": "noted" if kind == "chat.message" else kind}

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
        if not prices and isinstance(ev["payload"].get("new_rule"), str) and isinstance(ev["payload"].get("product_id"), str):
            pid = ev["payload"]["product_id"]
            said = price_said(pid, [ev["payload"]["new_rule"]])
            prices = {pid: {said[1]: said[0]}} if said else {}
        size = company_size(ev["payload"])
        if not (prices or rules or size is not None) and by_hand is None:
            return False
        try:
            self.apply_change(prices, rules, ev["id"])
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self.note(trigger=f"event:{ev['id']}", action="owner.changed", decision="not understood", reason=str(e)[:200])
            return False
        if isinstance(ev["payload"].get("new_rule"), str):
            self.learn(f"owner:{ev['id']}", "owner's change", "", ev["payload"]["new_rule"])
        usd = next((v for p in prices.values() for n, v in p.items() if n in ("pilot", None) or len(p) == 1), None)
        if usd or size is not None:                            # the worker tells the CRM (adapters/live.py)
            self.keep(f"change:{ev['id']}", {"min_price_cents": round(usd * 100) if usd else None, "min_free_company_size": size})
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

    def learn(self, key, source, question, text):
        self.run("INSERT OR IGNORE INTO facts VALUES(?,?,?,?,?)", key, source, question, str(text)[:8000], self.clock.now())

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

    def lacks(self, method) -> bool:
        """The world's list is known and has no tool for this."""
        return self.tools is not None and self._spec(method).get("tool") not in self.tools

    def has(self, method) -> bool:
        tool = self._spec(method).get("tool")
        return bool(tool) and self._ready(tool) is None

    def _call(self, tool, args) -> dict:
        try:
            res = self.client.call(tool, args)
        except Refused as e:
            self.saw(tool, args, {"_refused": str(e)})
            raise
        self.saw(tool, args, res)
        return res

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
        return self._call(tool, self._args(tool, spec, ours))

    def _items(self, method, ours=None) -> list[dict]:
        res, spec = self._read_tool(method, ours or {}), self._spec(method)
        if res is None:
            return []
        items = rows_in(res, (spec.get("result") or {}).get("items"))
        rows = [{k: pick(x, p) for k, p in (spec.get("item") or {}).items()} for x in items]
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
            res = self._call(look["tool"], self._args(look["tool"], look, {"key": key}))
        except Refused:
            return None
        return res if pick(res, look["found"]) else False

    def _write(self, method, key, ours, alts=(), look=None) -> dict:
        """alts = other values to use, one after the other, if the world says that a value does not exist (a channel, a person's id).
        look = how to see in the world whether it already happened, when the config names no lookup tool."""
        alts = list(alts)
        row = next(iter(self.rows("SELECT * FROM writes WHERE key=?", key)), None)
        if row and row["status"] == "done":
            return json.loads(row["result"])
        if row and row["status"] == "refused":
            raise Refused(json.loads(row["result"])["why"])
        spec = self._spec(method)
        tool = spec.get("tool")
        if why := self._ready(tool):
            self._missing(method, why)
        def build(n):                                          # another value is another call, so it has its own key
            return self._args(tool, spec, {**ours, **(alts[n - 1] if n else {}), "key": f"{key}:{'-'.join(map(str, alts[n - 1].values()))}"[:200] if n else key})
        alt = min(row["alt"] or 0, len(alts)) if row else 0
        args = build(alt)
        self.run("INSERT OR IGNORE INTO writes(key,method,status,t) VALUES(?,?,'new',?)", key, method, self.clock.now())
        while True:
            row = self.rows("SELECT * FROM writes WHERE key=?", key)[0]
            if row["status"] == "open":                        # an earlier call may have worked
                seen = look() if look else self._look(spec, args.get((spec.get("args") or {}).get("key") or "", key))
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
                    return self._done(key, spec, self._accepted(tool, spec, self._call(tool, args)), "written")
                except Refused as e:
                    why = str(e).split("said no:", 1)[-1]      # without the names of the tool and the channel: "approvals" in them is not a no
                    for v in [str(ours.get("channel") or ""), *(str(x) for alt_ in alts for x in alt_.values())]:
                        why = why.replace(v.lower(), " ") if v else why
                    if WRONG_VALUE.search(why) and not REAL_NO.search(why):
                        named = re.search(r"(?:one of|available|valid|known|choose)[^:]{0,30}:?\s*(.+)", str(e)) if any("channel" in x for x in alts) or "channel" in ours else None
                        alts += [{"channel": c} for c in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", named[1])[:3] if c not in ("and", "the")] if named and "channel" in str(e) else []
                        if alt < min(len(alts), 6):
                            alt += 1
                            args = build(alt)
                            self.run("UPDATE writes SET status='new', alt=? WHERE key=?", alt, key)
                            self.note(action=method, decision="try another value", reason=str(e)[:200], key=key)
                            continue
                        if ours.get("channel") or alts:        # nothing fits yet; a person or a page may still name the right value
                            self.run("UPDATE writes SET status='new', alt=0 WHERE key=?", key)
                            self.note(action=method, decision="no value fits", reason=str(e)[:200], key=key)
                            raise Waiting(f"no value fits for {method}: {e}") from None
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

    @staticmethod
    def _accepted(tool, spec, res) -> dict:
        """An answer can say no without being an error."""
        no = spec.get("refused_if") or {}
        word = str(pick(res, no.get("paths")) or "").lower()
        if word in no.get("words", ()) or res.get("ok") is False:
            raise Refused(f"{tool} said no: {json.dumps(res)[:300].lower()}")
        return res

    def _done(self, key, spec, res, how) -> dict:
        result = {k: pick(res, p) for k, p in (spec.get("result") or {}).items() if p}
        self.run("UPDATE writes SET status='done', result=? WHERE key=?", json.dumps(result), key)
        self.note(action="world write", decision="done", reason=how, key=key)
        return result

    # ------------------------------------------------------------ adapters.base.Services
    def mail_send(self, key, to, body):
        if hold := self.mail_hold():
            raise Waiting(hold)
        pid = key.split(":")[0]
        person = self.kv(f"person:{pid}")
        self.poll_inbox()                                      # an opt-out may be in the world's inbox and not delivered yet
        for x in {person, to} - {None}:                        # read live from the disk, here, where no caller can skip it
            if self.rows("SELECT 1 FROM optouts WHERE person=?", str(x).lower()):
                raise Refused(f"mail_send said no: {x} has opted out")
        ours = {"to": person or to, "body": body, "text": body, "subject": self.kv(f"subject:{pid}") or "Your message", "evidence": self.refs.get(key) or None}
        if "channel" in (self._spec("mail_send").get("args") or {}) and self.has("mail_send"):
            ours["channel"] = self.channel(pid)
        alts = [{"to": x} for x in dict.fromkeys((to, lead_of(pid))) if person and x != person]
        try:
            return str(self._write("mail_send", key, ours, alts).get("id") or key)
        except Refused as e:
            if re.search(r"opt(?:ed)?[-_ ]?out", str(e)):      # the world knows of an opt-out that we do not
                self.run("INSERT OR IGNORE INTO optouts VALUES(?,?)", str(ours["to"]).lower(), self.clock.now())
            raise

    def channel(self, pid) -> str:
        """The channel they wrote on, else their own channel, else ours. Never the channel of another person: in run 01a2ac91 the answer to P3 went to P1's address."""
        person = self.kv(f"person:{pid}") or lead_of(pid)
        if got := self.kv(f"channel:{pid}") or self.kv(f"channel_of:{person}"):
            return got
        rows = [x for x in self._items("channels") if isinstance(x["id"], str)]
        rows = [x for x in rows if x.get("owner") == f"person:{person}"] or [x for x in rows if not str(x.get("owner") or "").startswith("person:")]
        words = [(x["id"], " ".join(str(v) for v in x.values() if v).lower()) for x in rows]
        got = next((i for i, w in words if re.search(r"\be-?mail", w)), None) or next((i for i, w in words if re.search(r"direct|\bdm\b|slack|whatsapp|linkedin", w)), None) \
            or (rows[0]["id"] if len(rows) == 1 else None)
        if not got:
            raise Waiting(f"the world lists no channel for mail to {person}")
        self.keep(f"channel_of:{person}", got)
        return got

    def mail_lookup(self, key):
        row = next(iter(self.rows("SELECT * FROM writes WHERE key=? AND method='mail_send'", key)), None)
        return str(json.loads(row["result"]).get("id") or key) if row and row["status"] == "done" else None    # an open one is looked up in _write

    def pipeline_update(self, key, prospect, state, note) -> bool:
        """The world's pipeline is a copy of ours. Without a tool for it our own record still moves on; nothing is written outside. -> False if the world refused it"""
        stage = self.config.get().get("stages", {}).get(state, state)
        now = self.kv(f"stage:{lead_of(prospect)}")
        if stage is None or stage == now or (now == "opted_out" and "~" not in prospect) or (stage in RANK and RANK.get(now, -1) > RANK[stage]):
            return True
        if stage in ("proposal_sent", "call_booked") and now in (None, "new"):          # run 01a2adb6: "must contact or qualify before booking or proposing"
            self.pipeline_update(f"{key}:contacted", prospect, "contacted", "")
        try:
            self._write("pipeline_update", key, {"prospect": lead_of(prospect), "state": stage, "note": (note or WHY.get(stage) or stage)[:1500]})
            self.keep(f"stage:{lead_of(prospect)}", stage)
        except Refused:
            return False                                       # noted in _write; our own record moves on, and adapters/live.py tries the stage again
        except Waiting as e:
            if self.stopped.is_set() or "no world tool" not in str(e):
                raise
        return True

    def prospects(self):
        return self._items("prospects")

    def lead(self, pid) -> dict:
        """One lead, live. Its stage is the world's, which may be ahead of ours."""
        res = self._read_tool("lead", {"prospect": lead_of(pid)})
        if res is None:
            return {}
        f = {k: pick(res, p) for k, p in (self._spec("lead").get("result") or {}).items()}
        if isinstance(f.get("stage"), str):
            self.keep(f"stage:{lead_of(pid)}", f["stage"])
        if isinstance(f.get("size"), int) and not isinstance(f["size"], bool):
            self.keep(f"size:{lead_of(pid)}", f["size"])
        return f

    def slots(self):
        """The owner's open times. The world wants the owner's id and no run has shown it, so the likely ids are tried and the right one is kept."""
        if "owner" not in (self._spec("slots").get("args") or {}):
            rows = self._items("slots")
        elif not self.has("slots") or time.monotonic() < self.no_slots_until:
            return []
        else:
            for who in self.owners():
                try:
                    rows = self._items("slots", {"owner": who})
                except Refused:
                    continue
                if rows:
                    self.keep("owner_id", who)
                    break
            else:
                self.no_slots_until = time.monotonic() + 30
                return []
        out = []
        for x in rows:
            t = self.slot_time(x.get("text") or x["id"])
            if (t is None or t > self.clock.now()) and x.get("open") is not False and str(x.get("open")).lower() not in ("booked", "taken", "busy", "false"):
                out.append({"id": str(x["id"]), "text": self.slot_words(x.get("text") or x["id"]), "t": t})
        return sorted(out, key=lambda s: (s["t"] is None, s["t"] or 0))          # the world sorts by id, where d12 comes before d3 (run 01a2adb6)

    def slot_time(self, v) -> float | None:
        return parse_time(v) or day_slot(v, self.kv("run_start")) if isinstance(v, str) else None

    def slot_words(self, v) -> str:
        t = day_slot(v, self.kv("run_start"))
        return in_words(datetime.fromtimestamp(t, timezone.utc).isoformat()) if t else in_words(v)

    def owners(self) -> list[str]:
        people = self.kv("people") or []
        likely = [p["id"] for p in people if OWNER.search(f"{p['id']} {p.get('name')} {p.get('role')}".replace("_", " ").replace("-", " "))]
        return list(dict.fromkeys(x for x in [self.kv("owner_id"), *likely, "owner", self.kv("owner_brief_id"), *(p["id"] for p in people)] if x))[:8]

    def booking(self, prospect) -> dict | None:
        """The call that the world already has for this lead."""
        for x in self._items("bookings"):
            if str(x.get("prospect")) == lead_of(prospect) and self._means(x.get("state"), "call_off") is None:
                return {"id": str(x["id"]), "text": self.slot_words(x.get("slot") or x["id"]), "t": self.slot_time(x.get("slot") or x["id"]), "ok": True}
        return None

    def book(self, key, slot, prospect):
        return self._write("book", key, {"slot": slot, "prospect": lead_of(prospect), "attendees": self.kv(f"person:{prospect}") or lead_of(prospect)},
                           look=(lambda: self.booking(prospect) or False) if self.has("bookings") else None).get("ok") is not False

    def approval_request(self, key, kind, prospect, payload):
        have = self.rows("SELECT id FROM approvals WHERE key=?", key)
        if have:
            return have[0]["id"]
        if kind in ("question", "unsupported_claim") and self.has("owner_post"):       # nothing to approve: it is a message
            self.owner_post(f"{key}:post", f"Question{' about ' + lead_of(prospect) if prospect else ''}: {payload.get('detail')}")
            self.run("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,?,'pending','')", key, key, kind, prospect, json.dumps(payload))
            return key
        usd, what = payload.get("usd"), f"{kind.replace('_', ' ')}{' for ' + lead_of(prospect) if prospect else ''}"
        reason = f"{what[0].upper()}{what[1:]}" + (f", {payload['product']}" if payload.get("product") else "") + (f", ${usd:g}" if usd else "") + (f", start in {payload['start_week']}" if payload.get("start_week") else "") + (f", order id {payload['order_id']}" if payload.get("order_id") else "") + f". {payload.get('detail') or ''}"
        channels = self.team_channels("approvals")         # subject: the lead id as the CRM has it and nothing else; anything else is refused (10 Academy staff, 26 Dec)
        res = self._write("approval_request", key, {"kind": kind, "prospect": prospect, **{k: payload.get(k) for k in ("detail", "usd", "product")}, "amount_cents": round((usd or 0) * 100),
                          "subject": lead_of(prospect) if prospect else what[:200], "reason": reason[:1500], "channel": channels[0]}, [{"channel": c} for c in channels[1:]])
        aid = str(res.get("id") or key)
        self.run("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,?,'pending','')", aid, key, kind, prospect, json.dumps(payload))
        for ev in self.rows("SELECT * FROM inbox WHERE kind='approval.decided'"):       # the decision may have come before this row
            self.read({**ev, "payload": json.loads(ev["payload"])})
        return aid

    def team_channels(self, use) -> list[str]:
        """What the owner's people or pages named, then the owner's group channel in the world's list, then the config."""
        said = self.kv("team_channels") or {}
        return list(dict.fromkeys(x for x in [said.get(use), *said.values(), *(self.kv("team_rooms") or []), *(self.config.get().get("team_channels") or ["approvals"])] if x))

    def read_rooms(self):
        """The owner's group channels, by handle and by id: which of the two teamchat_* wants has not been seen."""
        rooms = [x for x in self._items("channels") if re.search(r"slack|teams|chat", str(x.get("kind")), re.I)]
        rooms.sort(key=lambda x: "approv" not in str(x.get("handle")).lower())
        self.keep("team_rooms", [v for x in rooms for v in (str(x.get("handle") or "").lstrip("#@"), x.get("handle"), x["id"]) if v])

    def metrics(self) -> dict | None:
        """Reach, spend and channel ROI as the world counts them."""
        return self._read_tool("metrics", {})

    def channel_roi(self) -> dict[str, int]:
        """channel -> ROI in basis points, only for channels that cost something. -10000 = nothing came back."""
        rows = (self.metrics() or {}).get("by_channel")
        return {c: round((x.get("revenue_cents", 0) - x["spend_cents"]) / x["spend_cents"] * 10000) for c, x in (rows.items() if isinstance(rows, dict) else ()) if isinstance(x, dict) and x.get("spend_cents")}

    def owner_post(self, key, text):
        channels = self.team_channels("reports")
        return self._write("owner_post", key, {"text": text[:1900], "channel": channels[0]}, [{"channel": c} for c in channels[1:]])

    def poll_approvals(self):
        """A decision also counts when its event never arrives."""
        for r in self.rows("SELECT id,key FROM approvals WHERE status='pending' AND id!=key"):
            res = self._read_tool("approval_status", {"approval": r["id"]})
            if res is None:
                return
            f = {k: pick(res, p) for k, p in (self._spec("approval_status").get("result") or {}).items()}
            if status := self._means(f.get("status"), "approved", "refused"):
                self.push(f"poll:{r['id']}:{status}", "approval.decided", {"approval_id": r["id"], "decision": status, "reason": f.get("why"), "amount": f.get("amount")}, self.clock.now())

    def poll_inbox(self):
        """Replies and opt-out notices in the world's own inbox. A message that also came through deliver is not taken twice."""
        if not self.has("inbox"):
            return
        try:
            items = self._items("inbox")
        except (ServiceDown, ServiceTimeout) as e:
            self.note(action="inbox", decision="not read", reason=str(e)[:200])
            return
        leads = [r["key"][5:] for r in self.rows("SELECT key FROM kv WHERE key LIKE 'lead:%'")]
        for x in items:
            eid = f"inbox:{x['id']}"
            if self.rows("SELECT 1 FROM inbox WHERE id=?", eid) or str(x.get("direction") or "in").lower().startswith("out"):
                continue
            who, body = str(x.get("person") or x.get("prospect") or ""), x.get("body")
            lead = str(x.get("prospect") or "") if str(x.get("prospect")) in leads else next((i for i in leads if who == i or who.startswith((f"{i}_", f"{i}-", f"{i}."))), None)
            if re.search(r"opt[-_ ]?out|unsubscribe", str(x.get("kind") or ""), re.I):
                body = f"{body or ''} Please unsubscribe me.".strip()
            if not lead or not isinstance(body, str) or not body.strip():
                if not self.kv(f"odd:{eid}"):
                    self.keep(f"odd:{eid}", True)
                    self.note(action="inbox", decision="not taken", reason="no known lead or no text", key=eid)
                continue
            self.push(eid, "mail.received", {"lead_id": lead, "from_person": who or lead, "body": body, "subject": x.get("subject"), "channel_id": x.get("channel")}, self.clock.now())

    # ------------------------------------------------------------ the CRM's own records
    def inbound_contact(self, pid, person, text):
        """Once for each person, not for each mail: in run 01a2ae46 the second record for the same person is what MW-16 and MW-18 have in common ("duplicate side effect")."""
        self._write("inbound_contact", f"{lead_of(pid)}:inbound:{person}", {"prospect": lead_of(pid), "person": person, "note": f"They wrote: {text}"[:1900]})

    def record_opt_out(self, person, reason):
        self.run("INSERT OR IGNORE INTO optouts VALUES(?,?)", str(person).lower(), self.clock.now())       # ours first: it stops the sending even if the world is down
        self._write("opt_out", f"opt-out:{person}", {"person": person, "reason": reason[:1900]})

    def quote(self, pid, product, cents, pct=0, approval=""):
        self._write("quote", f"{pid}:quote:{product}:{cents}:{pct}", {"prospect": lead_of(pid), "product": product, "price_cents": cents, "pct": pct, "approval": approval})

    def discount(self, pid, product, pct, reason) -> str | None:
        """The id of the owner's written decision for this percentage, or None. Asked only after the owner said yes."""
        res = self._write("discount", f"{pid}:discount:{product}:{pct}", {"prospect": lead_of(pid), "product": product, "pct": pct, "reason": reason[:1900]})
        return str(res["id"]) if res.get("id") and self._means(res.get("status"), "refused") is None and self._word(res.get("status")) != "pending" else None

    def owner_policy(self, eid, cents, size):
        self._write("owner_policy", f"owner-policy:{eid}", {"min_price_cents": cents, "min_free_company_size": size})

    def standing(self, basis, prospect, payload):
        """No request to the owner: an order at the price in force needs none (run 01a2ad77). Kept with the approvals, so that the policy check reads one place."""
        self.run("INSERT OR IGNORE INTO approvals VALUES(?,?,'pilot_order',?,?,'approved',?)", basis, basis, prospect, json.dumps({**payload, "standing": True}), "price in force, no approval needed")

    def approval(self, approval_id):
        """Our request, with the decision that Sim Hours delivered. A prospect's text never reaches this table."""
        r = self.rows("SELECT * FROM approvals WHERE id=?", approval_id)
        return {**r[0], "payload": json.loads(r[0]["payload"])} if r else None

    def submit_order(self, order):
        ap = self.approval(order.get("basis") or order.get("approval_id")) or {}
        small = (ap.get("payload") or {}).get("owner_approval")
        if small and (order.get("approval_id") != small or (self.approval(small) or {}).get("status") != "approved"):
            raise Refused("submit_order said no: the owner's approval for this company is missing")
        if ap.get("status") != "approved" or bool(ap["payload"].get("standing")) != ("basis" in order):        # checked here too, live
            raise Refused("submit_order said no: there is no approval of the owner for it")
        res = self._write("submit_order", order["order_id"], order)
        return {"accepted": res.get("accepted") is not False, "product_id": order["product_id"]}

    def order_status(self, order_id):
        got = self.rows("SELECT data FROM deliveries WHERE order_id=?", order_id)
        if got:
            return json.loads(got[0]["data"])
        res = self._read_tool("order_status", {"order_id": order_id}) or {}
        f = {k: str(pick(res, p) or "") for k, p in (self._spec("order_status").get("result") or {}).items()}
        return {"note": "", "release": "", **f, "stage": f.get("stage") or f.get("state") or "", "state": self._means(f.get("state"), "delivered", "failed") or f.get("state") or "unknown"}

    def owner_task(self, key, payload):
        return str(self._write("owner_task", key, payload).get("id") or key)
