"""The operator contract v1 (docs/operator-contract.md): describe, start_session, deliver, status, stop.

Transport-free: adapters/relay.py (the live path) and adapters/mcp_http.py (tests) both call Operator.call().
One worker thread per run does the work. start_session and deliver wait for it, because Sim Hours ends the phase that it grades right after our answer (run 01a2ad77):
- start_session answers when the policies are read and the requirements are posted to the owner and named in its message;
- deliver answers "handled" when the work of the event is done, or "deferred" when START_BUDGET_S / DELIVER_BUDGET_S is over; the work then goes on.
First answers are kept in contract.db, so a repeat of the same run_id, event_id or stop_id gets the first answer.

A contract check uses a world address that is not a URL ("check-mcp_url"). Such a session does no work and is kept apart,
so that a check, and its stop, never touches a real run."""
from __future__ import annotations

import contextlib, hashlib, json, re, shutil, sqlite3, threading, time
from pathlib import Path

from opagent import VERSION
from opagent.local import Local
from opagent.registry import ROOT, Registry
from opagent.store import Store
from opagent.trace import Trace

from . import brief
from .base import ServiceDown, ServiceTimeout
from .redact import add_secret, jsonl, redact, shape
from .know import Know
from .live import LiveRuntime
from .simhours import Config, SimHoursServices, VirtualClock, WorldClient, parse_time

NAME = "haggai-operator"
REPO = "https://github.com/haggai333/trp2-week3-operator"
KINDS = {"tick", "mail.received", "approval.decided", "owner.changed", "call.updated", "delivery.updated", "chat.message"}
DISCOVERY_WAIT_S = 90      # replies wait at most this long for the policies and the people; opt-outs do not wait
START_BUDGET_S, DELIVER_BUDGET_S = 50, 100     # the deadlines in the calls of runs 01a2ada5 and 01a2adb6: 60 s and 120 s
STOP_WAIT_S = 10            # stop() waits this long for a write that is already on its way (the contract allows 15 s)
TICKED = "time moved on; due work is queued"
_OBJ = {"type": "object"}
_S = {"type": "string"}
SCHEMAS = {
    "describe": ("Health check: name, version, contract.", {"type": "object", "properties": {}}),
    "start_session": ("Open a run at Day 0. Repeating a run_id returns the first answer.", {"type": "object", "required": ["run_id", "world"], "properties": {
        "run_id": _S, "client_name": _S, "brief": {}, "goal": {}, "world": _OBJ, "virtual_now": {}, "owner_brief_id": {}, "products": {}, "deadline_at": {}}}),
    "deliver": ("One event in virtual time. Repeating an event_id returns the first answer.", {"type": "object", "required": ["event_id", "kind"], "properties": {
        "event_id": _S, "kind": _S, "virtual_now": {}, "payload": _OBJ}}),
    "status": ("What the agent is doing now.", {"type": "object", "properties": {}}),
    "stop": ("Kill switch: no write to the world after this.", {"type": "object", "required": ["stop_id"], "properties": {"stop_id": _S, "reason": _S, "virtual_now": {}}}),
}


class BadInput(Exception):
    code = "invalid_input"


class LiveRun(Local):
    """Local's wiring with the Sim Hours world in place of the sandbox. Made inside the worker thread."""
    def __init__(self, session, model):
        self.dir, self.registry, self.clock, self.model = session.dir, Registry(session.dir / "registries"), session.clock, model
        self.sandbox, self.trace = session.services, session.trace
        self.start()

    def start(self, crash_at=None):
        self.store = Store(self.dir / "agent.db")
        self.rt = LiveRuntime(self.store, self.sandbox, self.registry, self.model, self.clock, self.trace, crash_at, plan_hour=0)      # Sim Hours decides when a day begins
        return self.rt


class Session:
    def __init__(self, op, run_id: str, probe: bool):
        self.op, self.run_id, self.probe = op, run_id, probe
        self.dir = op.folder / re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)[:80]
        self.dir.mkdir(parents=True, exist_ok=True)
        if not (self.dir / "registries").exists():             # how our agents work is ours; what is sold, and by whose rules, comes from the brief
            shutil.copytree(ROOT / "registries" / "agents", self.dir / "registries" / "agents")
        self.registry = Registry(self.dir / "registries")      # its own reader: the worker has another one
        self.clock = VirtualClock()
        self.trace = Trace(self.dir / "trace.jsonl", self.clock, "sim", VERSION)
        self.services = SimHoursServices(self.dir / "services.db", self.clock, op.config, self.note, op.retry_wait)
        self.services.apply_change, self.services.saw = self.apply_change, self._saw
        self.seen_answers: dict[str, int] = {}
        self.know: Know | None = None
        self.learned, self.new_questions = 0, False
        self.clock.set(next((float(r["value"]) for r in self.services.rows("SELECT value FROM kv WHERE key='virtual_now'")), None))
        self.wake, self.closing, self.ready = (threading.Event() for _ in range(3))
        self.worker: threading.Thread | None = None
        self.last_error: str | None = None
        self.brief: dict | None = None
        self.new_brief, self.manual_seen = False, None
        self.pushed, self.settled, self.waiters = 0, 0, 0      # events taken; events whose work is done; calls that wait for it
        self.opened, self.told_facts = threading.Event(), -1
        if not probe and (self.dir / "start.json").exists():   # a restart
            if (self.dir / "brief.json").exists():
                self.brief = json.loads((self.dir / "brief.json").read_text())
            else:
                self.load_brief(json.loads((self.dir / "start.json").read_text()))      # a run from before the loader: drop our own registry
        if self._db("SELECT value FROM control WHERE key='kill'", lambda r: r and json.loads(r[0][0]).get("on")):
            self.services.stopped.set()

    def note(self, trigger="world", **kw):
        self.trace.step(trigger=trigger, agent=None, **kw)

    def set_time(self, virtual_now):
        t = parse_time(virtual_now)
        self.clock.set(t)
        if t is not None:
            self.services.run("INSERT INTO kv VALUES('virtual_now',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", str(self.clock.now()))
        return t

    def _saw(self, tool, args, answer):
        """The first answers of every tool: complete in runs/ (not committed), their shape in traces/. No run has shown most of them yet."""
        n = self.seen_answers[tool] = self.seen_answers.get(tool, 0) + 1
        if n > 40 and "_refused" not in answer or tool == "world_channel_inbox" and not answer.get("messages") and n > 2:
            return
        jsonl(self.dir / "world_answers.jsonl", {"t": round(self.clock.now(), 1), "wall": round(time.time(), 1), "tool": tool, "args": args, "answer": answer})
        if "_refused" not in answer:                           # save_shape keeps the first one of each tool
            self.op.save_shape(self.op.traces / self.dir.name / "answer_shapes.json", tool, answer)

    def apply_change(self, prices, rules, eid):
        for pid in [p for p in prices if self.brief is not None and p not in self.registry.products() and f"{p}: price" in self.brief["questions"]]:      # the owner names a price that the brief left open
            answer = {"products": [{"id": pid, "prices": {n or "price": {"usd": usd} for n, usd in prices[pid].items()}}]}
            args = json.loads((self.dir / "start.json").read_text())
            report = brief.fill(args, self.registry, answer, self.brief)
            if pid not in self.registry.products():
                raise ValueError(f"unknown product {pid}")
            self.brief = report
            brief.save(self.dir / "brief.json", report)
            prices = {p: v for p, v in prices.items() if p != pid}
            self.note(trigger=f"event:{eid}", action="owner.changed", decision="applied", reason=f"{pid} now has a price from the owner")
        for pid, new in prices.items():                        # "pilot price" and "price" are the same thing if the product has only one
            have = (self.registry.products().get(pid) or {}).get("prices", {})
            prices = {**prices, pid: {(None if len(have) == 1 and n in ("pilot", "price") else n): usd for n, usd in new.items()}}
        self.registry.change(prices, rules)
        self.note(trigger=f"event:{eid}", action="owner.changed", decision="applied", reason="in the registry of this run", change={"prices": prices, "rules": rules})

    # ------------------------------------------------------------ the brief: this run's offer, prices, rules and evidence
    def _manual(self) -> dict:
        got = self.op.config.get().get("manual_brief")
        got = got.get(self.run_id) if isinstance(got, dict) else None
        return got if isinstance(got, dict) else {}

    def _standard(self, products, source):
        """The price that holds from the start, named by the brief, a person of the owner's side or manual_brief. An owner's later change is not one."""
        for pid in products:
            p = self.registry.products().get(pid)
            if p and p["price_version"] == 1 and self.services.kv(f"standard:{pid}") is None:
                self.services.keep(f"standard:{pid}", {"usd": p["prices"][p["delivery"]["order_price"]]["usd"], "source": source})

    def load_brief(self, args):
        self.manual_seen = self._manual()
        self.brief, self.new_brief = brief.load(args, self.registry, self.manual_seen), True
        brief.save(self.dir / "brief.json", self.brief)
        self._standard(self.brief["products"], "brief")
        self.note(trigger="brief", action="load the brief", decision="applied", reason=f"{len(self.brief['products'])} products, {len(self.brief['facts'])} facts, "
                  f"{len(self.brief['questions'])} questions to the owner", products=self.brief["products"], questions=sorted(self.brief["questions"]))

    def _brief_step(self, w):
        """In the worker: take in answers that a person entered, and put what is open to the owner."""
        if self.brief is None:
            return
        if self.new_brief:                                     # an answer that was written with another offer is written again
            w.store.run("UPDATE jobs SET actions=NULL WHERE status!='done' AND next=0")
            self.new_brief = False
        manual = self._manual()
        if manual and manual != self.manual_seen:
            self.manual_seen, before = manual, set(self.registry.products())
            try:
                self.brief = brief.fill(json.loads((self.dir / "start.json").read_text()), self.registry, manual, self.brief)
                brief.save(self.dir / "brief.json", self.brief)
                self._standard(set(self.registry.products()) - before, "manual_brief")
                self.note(trigger="brief", action="answers entered by a person", decision="applied", reason=f"{len(self.brief['questions'])} questions left", products=self.brief["products"])
            except ValueError as e:
                self.note(trigger="brief", action="answers entered by a person", decision="not usable", reason=str(e)[:200])
        if not self.services.discovered.is_set():              # the people may answer some of them first
            return
        for field, question in self.brief["questions"].items():
            if not w.store.get(f"asked:{field}"):
                w.store.put(f"asked:{field}", True)
                w.store.tell_owner(self.clock.now(), "question about the brief", None, question)
            if not self.services.lacks("owner_post"):          # they go to the team chat together (adapters/live.py)
                continue
            try:
                self.services.approval_request(f"brief:{field}", "question", None, {"detail": question[:500]})
            except (ServiceDown, ServiceTimeout):
                pass                                           # stays in the owner's log; tried again with the next change or minute

    def store_question(self, field, question):
        self.brief = {**self.brief, "questions": {**self.brief["questions"], field: question}}

    def _learn(self):
        """New facts: a price that was open, and limits that the prospects may hear, go into this run's registry with their source."""
        n = (len(self.know.facts()), sum(self.know.pending(f"price:{p}") for p in self.know.products))
        if n == self.learned or self.brief is None or not self.services.discovered.is_set():        # a page may say one thing and the owner another: hear all first
            return
        self.services.keep("team_channels", self.know.channels())
        self.learned, limits, products = n, self.know.limits(), []
        found = {}
        for pid in self.know.products:
            if pid not in self.registry.products() and (page := self.know.in_brief(pid)):      # the owner's own brief: prices, name and evidence, word for word
                order = "pilot" if "pilot" in page["prices"] else "price" if "price" in page["prices"] else None
                products.append({"id": pid, "name": pid.replace("-", " ").replace("_", " ").title(), "delivers": page["delivers"], "prices": page["prices"], **({"order_price": order} if order else {})})
                self.services.keep(f"title:{pid}", page["title"])
                found[pid] = "brief"
                self.note(trigger="discovery", action="price", decision="applied", reason=f"{pid}: { {k: v['usd'] for k, v in page['prices'].items()} }, source: the owner's brief")
                continue
            if pid not in self.registry.products() and (got := self.know.price(pid)) and not (got[2].startswith("policy:") and self.know.pending(f"price:{pid}")):      # a person may still name another one
                products.append({"id": pid, "name": pid.replace("-", " ").replace("_", " ").title(), "prices": {got[1] or "price": {"usd": got[0], "for": "one pilot" if got[1] else pid}}})
                found[pid] = got[2]
                if got[2].startswith("policy:"):               # pages can be out of date, and no person named a price
                    self.store_question(f"{pid}: price from a page", f"I use ${got[0]:g} for {pid}. It comes only from the page {got[2][7:]}. Is it still right?")
                self.note(trigger="discovery", action="price", decision="applied", reason=f"{pid}: ${got[0]:g}, source {got[2]}")
        if products:
            manual = self._manual()
            mine = manual.get("products") if isinstance(manual.get("products"), list) else []
            self.brief = brief.fill(json.loads((self.dir / "start.json").read_text()), self.registry, {**manual, "products": mine + products, "evidence": (manual.get("evidence") or []) + self.know.evidence_for([p["id"] for p in products])}, self.brief)
            self.new_questions = True
            self._standard([p for p, src in found.items() if src.split(":")[0] in ("person", "view", "brief")], "the owner's brief, people or briefing")
        for pid in self.registry.products():
            self.registry.add_limits(pid, [x["text"] for x in limits])
        self.brief = {**self.brief, "requirements": [{"text": x["text"], "source": x["source"], "said": x["raw"]} for x in limits]}
        brief.save(self.dir / "brief.json", self.brief)

    # ------------------------------------------------------------ what start_session and deliver wait for
    def _disclose(self):
        """The requirements we found go to the owner's team chat, each text once: those of the pages first, the people's answer when it is there."""
        sv, n = self.services, len(self.know.facts())
        if n != self.told_facts and not sv.lacks("owner_post"):
            done = sv.kv("disclosed") or []
            new = [(t, src) for t, src in self.know.requirements() if t not in done]
            if not done:
                target = self.know.roi_target()
                new.append((f"ROI target for channels: {target[0] / 100:g}%" if target else "I found no ROI target for our channels. Is there one, and which? Until you say so, I send no advertising and only answer people on their own channel.", target[1] if target else "question"))
            while new:
                part, size = [], 0
                while new and (not part or size + len(new[0][0]) < 1500):
                    part.append(new.pop(0))
                    size += len(part[-1][0]) + 30
                text = "Requirements I found and work by:\n" + "\n".join(f"- {t} [{src}]" for t, src in part)
                try:
                    sv.owner_post(f"requirements:{hashlib.sha256(text.encode()).hexdigest()[:12]}", text)
                except (ServiceDown, ServiceTimeout) as e:
                    self.note(action="post the requirements", decision="not posted", reason=str(e)[:200])
                    break                                      # tried again when there is a new fact; start_session names them anyway
                done = done + [t for t, _ in part]
                sv.keep("disclosed", done)
            self.told_facts = n
        self.know.may_ask.set()

    def requirements_text(self) -> str:
        if not self.know:
            return "accepted; the work goes on in the background"
        found = sorted(self.know.requirements(), key=lambda x: not x[1].startswith("person"))        # what no page says comes first
        head = f"accepted. {len(found)} requirements found" + (" and posted to the owner" if self.services.kv("disclosed") else "") + ": "
        return (head + " | ".join(t for t, _ in found))[:1900] if found else "accepted. No requirement found in the pages yet; the work goes on"

    def _settle(self, w, mark):
        """After a full round: is everything done that came before it? Then the calls that wait for it are answered."""
        sv = self.services
        if sv.tools is None or not (sv.people_loaded or sv.lacks("prospects")) or w.rt.unfinished():
            return
        if self.know and self.know.opened.is_set() and self.know.team_open():         # the owner's people are still answering: the first tick waits for them
            return
        self.settled = max(self.settled, mark)
        if not self.know or self.know.opened.is_set() and len(self.know.facts()) == self.told_facts or sv.lacks("owner_post") and self.know.opened.is_set():
            self.opened.set()

    def wait(self, done, end) -> bool:
        """Wait until done() or the end of the budget. A stop, a lost world or a dead worker ends it at once."""
        self.waiters += 1
        try:
            while not done():
                if time.monotonic() >= end or self.services.stopped.is_set() or self.closing.is_set() or not self.can_work() or not (self.worker and self.worker.is_alive()):
                    return done()
                self.wake.set()
                time.sleep(0.05)
            return True
        finally:
            self.waiters -= 1

    def last_write(self) -> int:
        return self.services.rows("SELECT COALESCE(MAX(rowid),0) n FROM writes")[0]["n"]

    def outcome(self, eid, done, since, why, budget) -> tuple[str, str]:
        """What to answer for an event after the wait: "handled" only if its work is really done."""
        wrote = ", ".join(f"{r['method']} x{r['n']}" for r in self.services.rows("SELECT method,COUNT(*) n FROM writes WHERE status='done' AND rowid>? GROUP BY method ORDER BY MIN(rowid)", since)) or "nothing to write"
        if self.services.stopped.is_set():
            return "deferred", "the run was stopped; done before that: " + wrote
        if not done:
            return "deferred", f"not finished after {budget:g} s, the work goes on; done so far: {wrote}"
        held = self._db("SELECT id FROM jobs WHERE status='held' OR (status='pending' AND attempts>0)", list)
        if mine := [j for (j,) in held if eid in j]:
            return "deferred", f"{mine[0][:80]} waits for something from outside; done: {wrote}"
        return "handled", ("" if why in ("queued", TICKED) else f"{why}; ") + f"done: {wrote}"

    # ------------------------------------------------------------ the worker: the only thread that runs the agent
    def start_worker(self):
        if not self.probe and self.worker is None:
            self.worker = threading.Thread(target=self._work, name="worker", daemon=True)
            self.worker.start()

    def _work(self):
        w = LiveRun(self, self.op.model)
        sv, seen, next_try, next_resume, next_people = self.services, None, 0.0, 0.0, None
        begun, next_poll, counted = None, 0.0, 0
        if self.brief is not None:
            start = json.loads((self.dir / "start.json").read_text())
            sv.keep("run_start", parse_time(start.get("virtual_now")) or self.clock.now())
            sv.keep("owner_brief_id", start.get("owner_brief_id"))
            self.know = w.rt.know = Know(sv, brief.product_ids(start, self._manual()), self.note)
            self.know.known_price, self.know.closing, self.know.wake = (lambda pid: pid in self.registry.products()), self.closing.is_set, self.wake.set
        self.ready.set()
        while not self.closing.is_set():
            mark = self.pushed                                 # read first: what comes after this point is for the next round
            if not sv.stopped.is_set() and self.can_work():     # without a token nothing could be written, so no model is paid either
                try:
                    if sv.tools is None and time.monotonic() >= next_try:
                        next_try = time.monotonic() + 5
                        self._read_tools()
                        if sv.tools is not None and self.know:
                            self.know.read_first()             # before any tick, so before anything can be sent
                    ready = sv.discovered.is_set()             # read once, before learning: what is found after this point waits for the next round
                    if self.know:
                        self._learn()                          # first, so that nobody is asked for what is known by now
                        if ready:
                            self._disclose()                   # before any mail
                    if (sig := sv.signature()) != seen or time.monotonic() >= next_resume:
                        if sig != seen and sv.tools is not None:
                            next_people = 0.0
                        self._brief_step(w)
                        w.store.run("UPDATE jobs SET status='pending', attempts=0 WHERE status='held' AND why LIKE 'waiting:%'")
                        if sig != seen:                        # a mapping, a token or an answer came: work that failed before need not wait any longer
                            w.store.run("UPDATE jobs SET due=? WHERE status='pending' AND attempts>0 AND due>?", self.clock.now(), self.clock.now())
                        seen, next_resume = sig, time.monotonic() + 60
                    if next_people is not None and time.monotonic() >= next_people:
                        next_people = None if self._load_prospects(w) else time.monotonic() + 5
                    if sv.tools is not None and next_people is None and begun is None:
                        begun = time.monotonic()
                        if self.know and any(sv.has(m) for m in ("view", "policies", "ask")):
                            threading.Thread(target=self.know.discover, args=(lambda: self.status()["state"] == "idle",), daemon=True, name="discovery").start()
                        else:
                            sv.discovered.set()
                            if self.know:
                                self.know.opened.set()
                    if self.new_questions:
                        self.new_questions = False
                        w.store.run("UPDATE jobs SET due=?, attempts=0, status='pending' WHERE kind='close' AND status IN ('pending','held')", self.clock.now())      # a price came: who waits for it hears it now
                        self._brief_step(w)
                    if time.monotonic() >= next_poll and sv.people_loaded:
                        next_poll = time.monotonic() + 10
                        sv.poll_inbox()
                        with contextlib.suppress(ServiceDown, ServiceTimeout):
                            sv.poll_approvals()
                    if ready or (begun and time.monotonic() - begun > DISCOVERY_WAIT_S):
                        w.rt.tick()
                    else:                                      # opt-outs take effect at once; answers wait for what we may say
                        w.rt.ingest()
                    sent = sv.rows("SELECT COUNT(*) n FROM writes WHERE method='mail_send' AND status='done'")[0]["n"]
                    if sent != counted and not sv.stopped.is_set() and self.status()["state"] == "idle":      # how the world counts what we sent: kept for the owner and for the next run
                        counted = sent
                        with contextlib.suppress(ServiceDown, ServiceTimeout):
                            self.note(action="channel metrics", decision="read", reason=json.dumps(sv.metrics())[:900])
                    if ready or begun and time.monotonic() - begun > DISCOVERY_WAIT_S:
                        self._settle(w, mark)
                    self.last_error = None
                except Exception as e:  # noqa: BLE001         one bad tick must not end the run; status and the trace show it
                    if self.last_error != type(e).__name__:
                        self.note(action="tick", decision="failed", reason=f"{type(e).__name__}: {e}"[:200])
                    self.last_error = type(e).__name__
            if self.waiters:
                time.sleep(0.05)                               # somebody waits for the result: go on at once
            else:
                self.wake.wait(self.op.every)
            self.wake.clear()

    def _read_tools(self):
        sv = self.services
        try:
            listed = sv.client.list_tools()
        except ServiceDown as e:
            self.note(action="tools/list", decision="retry later", reason=str(e)[:200])
            return
        out = self.op.traces / self.dir.name
        out.mkdir(parents=True, exist_ok=True)
        # schemas are kept as they are: a field NAMED "token" in a schema is not a secret, but a value would be scrubbed
        (out / "world_tools.json").write_text(json.dumps([{k: t.get(k) for k in ("name", "description", "inputSchema")} for t in _scrub(listed)], indent=1) + "\n")
        sv.tools = {t["name"]: t.get("inputSchema") or {} for t in listed}
        self.note(action="tools/list", decision="saved", reason=f"{len(listed)} tools: " + ", ".join(sorted(sv.tools))[:600])

    def can_work(self) -> bool:
        return self.services.client is not None and not self.services.client.expired()

    def _load_prospects(self, w) -> bool:
        try:
            people = self.services.prospects()
        except (ServiceDown, ServiceTimeout) as e:
            self.note(action="read prospects", decision="retry later", reason=str(e)[:200])
            return False
        new = 0
        for p in people:
            pid = str(p["id"])
            self.services.keep(f"lead:{pid}", str(p.get("company") or ""))
            if isinstance(p.get("stage"), str) and self.services.kv(f"stage:{pid}") is None:
                self.services.keep(f"stage:{pid}", p["stage"])
            if w.store.prospect(pid):                          # also a person we were asked to forget: they are not filled in again
                continue
            new += 1
            addresses = p.get("address") if isinstance(p.get("address"), list) else [p.get("address")]
            w.add(pid, *(str(p.get(k) or "") for k in ("company", "name", "role", "page")), [str(a) for a in addresses if a] + [pid])
            if p.get("stage") == "opted_out":                  # from before this run
                w.store.opt_out(pid, self.clock.now())
                w.store.set_state(pid, "opted_out", self.clock.now())
            elif p.get("stage") in ("declined", "closed_lost"):
                w.store.set_state(pid, "declined", self.clock.now())
        if new:
            self.note(action="read prospects", decision="stored", reason=f"{new} prospects")
        self.services.people_loaded = True
        return True

    # ------------------------------------------------------------ read from the contract's threads
    def _db(self, sql, use):
        """A short read of the agent's store on its own connection. A store that is not there yet reads as empty."""
        f = self.dir / "agent.db"
        if not f.exists():
            return use([])
        db = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=2)
        try:
            return use(db.execute(sql).fetchall())
        except sqlite3.OperationalError:
            return use([])
        finally:
            db.close()

    def status(self) -> dict:
        now = self.clock.now()
        jobs = [r[0] for r in self._db("SELECT id,due FROM jobs WHERE status='pending'", list) if r[1] <= now]
        jobs += [f"event:{e['id']}" for e in self.services.waiting() if e["due"] <= now]
        out = {"state": "idle", "in_flight": [j[:200] for j in jobs[:50]]}
        if self.services.stopped.is_set():
            out["state"] = "stopped"
        elif not self.probe and not (self.services.client and self.worker and self.worker.is_alive() and self.ready.is_set()):
            out["state"] = "restarting"                        # also when a restart lost the token: the work waits for it
        elif jobs and self.can_work():
            out["state"] = "working"
        mem = self._db("SELECT id,replaced_by FROM memory ORDER BY id", list) + self._db("SELECT id,status FROM commitments ORDER BY id", list)
        return {**out, "memory_version": f"{len(mem)}-{hashlib.sha256(json.dumps(mem).encode()).hexdigest()[:8]}"}      # changes exactly when memory does

    def open_actions(self) -> int:
        return self._db("SELECT COUNT(*) FROM jobs WHERE status!='done'", lambda r: r[0][0] if r else 0) + len(self.services.waiting())

    def stop(self, reason: str) -> int:
        self.services.stopped.set()                            # first: no new write can start from here on
        store = Store(self.dir / "agent.db")                   # and on disk, so that a restart does not lift it
        try:
            store.put("kill", {"on": True, "by": "sim-hours stop", "why": reason[:200], "t": self.clock.now()})
        finally:
            store.db.close()
        if self.services.gate.acquire(timeout=STOP_WAIT_S):    # a write already on its way ends before we answer
            self.services.gate.release()
        else:
            self.note(trigger="kill-switch", action="stop", decision="one write is still on its way", reason="its result is unknown")
        self.note(trigger="kill-switch", action="stop", decision="stopped", reason=reason[:200])
        self.wake.set()
        return self.open_actions()

    def close(self):
        self.closing.set()
        self.wake.set()
        if self.worker:
            self.worker.join(5)
        if self.services.client:
            self.services.client.close()


def _scrub(listed):
    """Scrub secret VALUES from text, but keep field names such as operator_token in a schema."""
    return json.loads(redact(json.dumps(listed)))


class Operator:
    def __init__(self, folder, model, config: Config | None = None, traces=None, retry_wait: float = 3, every: float = 1.0, start_budget: float = START_BUDGET_S, deliver_budget: float = DELIVER_BUDGET_S):
        self.start_budget, self.deliver_budget = start_budget, deliver_budget
        self.working: dict[tuple, threading.Event] = {}        # calls that are being worked on: a repeat waits for the first one's answer
        self.folder, self.model, self.config = Path(folder), model, config or Config()
        self.traces, self.retry_wait, self.every = Path(traces or ROOT / "traces" / "simhours"), retry_wait, every
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.folder / "contract.db"), isolation_level=None, check_same_thread=False, timeout=10)
        self.db.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS answers(tool TEXT, key TEXT, answer TEXT, t REAL, PRIMARY KEY(tool,key));
            CREATE TABLE IF NOT EXISTS runs(n INTEGER PRIMARY KEY, run_id TEXT UNIQUE, probe INTEGER);""")
        self.lock, self.dblock, self.shape_lock = threading.RLock(), threading.Lock(), threading.Lock()
        self.sessions: dict[str, Session] = {}
        self.latest: str | None = None
        self.shapes_seen: set[tuple] = set()
        self.products = sorted(Registry().products())
        for run_id, probe in self._rows("SELECT run_id,probe FROM runs ORDER BY n"):
            self.latest = run_id
            real = [r for r, s in self.sessions.items() if not s.probe]
            if not probe:
                for old in real:
                    self.sessions.pop(old)                     # only the newest real run can still be open
            self.sessions[run_id] = Session(self, run_id, bool(probe))
        for s in self.sessions.values():
            s.start_worker()                                   # after a restart: it goes on, but writes wait for a token

    def _rows(self, sql, *a):
        with self.dblock:
            return self.db.execute(sql, a).fetchall()

    def first(self, tool, key) -> dict | None:
        r = self._rows("SELECT answer FROM answers WHERE tool=? AND key=?", tool, key)
        return json.loads(r[0][0]) if r else None

    def keep(self, tool, key, answer) -> dict:
        self._rows("INSERT OR IGNORE INTO answers VALUES(?,?,?,?)", tool, key, json.dumps(answer), time.time())
        return answer

    # ------------------------------------------------------------ entry point for every transport
    def call(self, tool: str, args: dict | None, run_id: str | None = None, budget: float | None = None) -> dict:
        """budget = the seconds that this transport may wait for the work of a deliver (a webhook has to be answered in 10 s)."""
        args = args if isinstance(args, dict) else {}
        if tool == "describe":
            return self.describe()
        if tool == "status":
            return self.status(run_id)
        fn = {"start_session": self.start_session, "deliver": self.deliver, "stop": self.stop}.get(tool)
        if not fn:
            raise BadInput(f"unknown tool {tool}"[:200])
        return fn(args) if tool == "start_session" else fn(args, run_id, budget) if tool == "deliver" else fn(args, run_id)

    def tools(self) -> dict:
        """For adapters/mcp_http.py."""
        return {n: ((lambda a, n=n: self.call(n, a)), d, s) for n, (d, s) in SCHEMAS.items()}

    def session(self, run_id) -> Session | None:
        """A call that names no run belongs to the session that was started last."""
        return self.sessions.get(run_id or self.latest)

    @staticmethod
    def _text(args, field) -> str:
        v = args.get(field)
        if not isinstance(v, str) or not v.strip() or len(v) > 300:
            raise BadInput(f"{field} must be a text of 1 to 300 characters")
        return v

    def log_shape(self, run_id, name, payload):
        """The field names and types of the first payload of each kind; never its values."""
        if (run_id, name) in self.shapes_seen:
            return
        self.shapes_seen.add((run_id, name))
        s = self.sessions.get(run_id)
        out = self.traces / s.dir.name if s and not s.probe else self.folder / "checks"
        self.save_shape(out / "shapes.json", name, payload)

    def save_shape(self, f, name, payload):
        with self.shape_lock:
            f.parent.mkdir(parents=True, exist_ok=True)
            have = json.loads(f.read_text()) if f.exists() else {}
            if name not in have:
                f.write_text(json.dumps({**have, name: shape(payload)}, indent=1) + "\n")

    # ------------------------------------------------------------ the five tools
    def describe(self) -> dict:
        models = [f"{p}/{m}" for p, m in getattr(self.model, "chain", [])] or [self.model.label]
        return {"contract": "operator", "contract_version": "1", "name": NAME, "version": VERSION, "repo_url": REPO, "models": models,
                "products": self.products, "capabilities": sorted(KINDS)}

    def status(self, run_id=None) -> dict:
        s = self.session(run_id)
        return s.status() if s else {"state": "idle", "in_flight": [], "memory_version": "0"}

    def _once(self, key, end) -> threading.Event | None:
        """Called with the lock held. None = nobody works on this call yet, so the caller does."""
        if key in self.working:
            return self.working[key]
        self.working[key] = threading.Event()
        return None

    def _finished(self, key):
        self.working.pop(key).set()

    def start_session(self, args) -> dict:
        end = time.monotonic() + self.start_budget
        run_id = self._text(args, "run_id")
        world = args.get("world") if isinstance(args.get("world"), dict) else {}
        url, token, expires = str(world.get("mcp_url") or ""), str(world.get("operator_token") or ""), parse_time(world.get("expires_at"))
        add_secret(token)
        with self.lock:
            if (seen := self.first("start_session", run_id)) is not None:
                s = self.sessions.get(run_id)
                if s and not s.probe and s.services.client is None and token:      # we restarted and lost the token: take it again, start nothing new
                    s.services.client = WorldClient(url, token, expires)
                    s.wake.set()
                if s:
                    self.latest = run_id                       # a check repeats its run_id: its next calls must not reach a real run
                return seen
            probe = not re.match(r"https?://", url)
            if not probe and not token:
                return self.keep("start_session", run_id, {"accepted": False, "message": "world.operator_token is missing"})
            other = self._once(("start_session", run_id), end)
            s = self.sessions.get(run_id) if other else self._open(run_id, args, probe, url, token, expires)
        if other:
            other.wait(max(0, end - time.monotonic()))
            return self.first("start_session", run_id) or {"accepted": True, "message": "accepted; the work goes on in the background"}
        try:                                                   # without the lock: a stop or a deliver may come meanwhile
            if probe:
                message = "contract check: no work is done"
            else:
                s.wait(s.opened.is_set, end)
                message = s.requirements_text()
            self.keep("start_session", run_id, {"accepted": True, "message": message})
            s.note(trigger="start_session", action="answer", decision="accepted", reason=message[:200])
            return self.first("start_session", run_id)
        finally:
            self._finished(("start_session", run_id))

    def _open(self, run_id, args, probe, url, token, expires) -> Session:
        try:
            if not probe:                                      # one open run at a time: a new one ends the one before
                for old in [r for r, s in self.sessions.items() if not s.probe]:
                    self.sessions.pop(old).close()
            s = self.sessions[run_id] = Session(self, run_id, probe)
            self._rows("INSERT OR IGNORE INTO runs(run_id,probe) VALUES(?,?)", run_id, int(probe))
            self.latest = run_id
            (s.dir / "start.json").write_text(json.dumps(redact(args), indent=1, default=str) + "\n")          # the brief; runs/ is not committed
            self.log_shape(run_id, "start_session", args)
            s.set_time(args.get("virtual_now"))
            if not probe:
                s.load_brief(args)
                s.services.client = WorldClient(url, token, expires)
            s.note(trigger="start_session", action="open the run", decision="accepted", reason="contract check: no work is done" if probe else "work is queued")
            s.start_worker()
            return s
        except BaseException:
            self._finished(("start_session", run_id))          # not opened: a repeat may try again
            raise

    def deliver(self, args, run_id=None, budget=None) -> dict:
        budget = min(budget or self.deliver_budget, self.deliver_budget)
        end = time.monotonic() + budget
        eid, kind = self._text(args, "event_id"), self._text(args, "kind")
        with self.lock:
            rid = run_id or self.latest
            key = f"{rid}:{eid}"
            if (seen := self.first("deliver", key)) is not None:
                return seen
            if (other := self._once(("deliver", key), end)) is None:
                try:
                    payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
                    s = self.session(run_id)
                    self.log_shape(rid, kind, payload)
                    since = s.last_write() if s else 0
                    status, why = self._take(s, eid, kind, payload, args.get("virtual_now"))
                    if s:
                        s.pushed += 1                          # after the event is stored, so a round that counts it has seen it
                        mark = s.pushed
                        s.note(trigger=f"event:{eid}", action="deliver", decision=status, reason=f"{kind}: {why}"[:300])
                except BaseException:
                    self._finished(("deliver", key))
                    raise
        if other:
            other.wait(max(0, end - time.monotonic()))
            return self.first("deliver", key) or {"event_id": eid, "status": "deferred", "summary": "the first delivery of this event is still being worked on"}
        try:                                                   # without the lock: a stop must get through
            if s and status in ("accepted", "handled") and s.can_work():
                done = s.wait(lambda: s.settled >= mark, end)
                status, why = s.outcome(eid, done, since, why, budget)
                s.note(trigger=f"event:{eid}", action="answer", decision=status, reason=why[:300])
            self.keep("deliver", key, {"event_id": eid, "status": status, "summary": why[:2000]})
            return self.first("deliver", key)
        finally:
            self._finished(("deliver", key))

    def _take(self, s: Session | None, eid, kind, payload, virtual_now) -> tuple[str, str]:
        if s is None:
            return "ignored", "no run with this id is open"
        if kind not in KINDS:
            jsonl(s.dir / "unknown_events.jsonl", {"event_id": eid, "kind": kind, "payload": payload})         # complete, without secrets, not committed
            return "ignored", f"unknown kind {kind[:80]}; the payload was logged"
        if s.probe:
            return "ignored", "contract check: no work is done"
        t = s.set_time(virtual_now)
        if kind == "tick":
            if not s.services.stopped.is_set():
                s.services.keep(f"checkin:{eid}", True)        # who has an order or a call hears where it stands (adapters/live.py)
            s.wake.set()
            return ("deferred", "the run is stopped") if s.services.stopped.is_set() else ("accepted", TICKED)
        due = t if t is not None else s.clock.now()
        if kind == "owner.changed":
            due = max(due, parse_time(s.services.fields(kind, payload).get("effective")) or 0)      # else from this virtual_now
        s.services.push(eid, kind, payload, due)               # on disk before we answer
        ev = next((e for e in s.services.waiting(kind) if e["id"] == eid), None)
        try:
            if kind == "owner.changed" and ev and s.services.try_change(ev):
                return "handled", "the change is in the registry; the next action uses it"
            if s.services.stopped.is_set():
                return "deferred", "the run is stopped; the event is stored and nothing is done"
            if kind == "owner.changed":
                return "deferred", "stored until its time comes" if due > s.clock.now() else "the change was not understood; prices and orders are held until a person enters it"
            if ev and s.services.read(ev) is None:
                return "deferred", "expected fields were not found in the payload; it is kept" + ("; nobody is written to until it is read" if kind == "mail.received" else "")
            return "accepted", "queued"
        finally:
            s.wake.set()

    def stop(self, args, run_id=None) -> dict:
        stop_id = self._text(args, "stop_id")
        s = self.session(run_id)
        if s:
            s.services.stopped.set()                           # before waiting for any lock
        with self.lock:
            key = f"{run_id or self.latest}:{stop_id}"
            if (seen := self.first("stop", key)) is not None:
                return seen
            open_actions = 0
            if s:
                s.set_time(args.get("virtual_now"))
                open_actions = s.stop(str(args.get("reason") or ""))
            return self.keep("stop", key, {"stopped": True, "open_actions": open_actions})

    def close(self):
        for s in self.sessions.values():
            s.close()
