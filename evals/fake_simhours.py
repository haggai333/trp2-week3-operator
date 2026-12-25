"""A fake Sim Hours for tests: its relay and one world, both real MCP servers on this machine.
The relay tools have the names and fields seen in Week 2. The WORLD's tool names and answers are MADE UP by us (they all start
with fake_): they test our adapter, and say nothing about what the real world's tools are called or how they behave."""
from __future__ import annotations

import copy, json, queue, secrets, threading, time

from adapters.mcp_http import McpHttp
from adapters.simhours import CONFIG
from opagent.registry import Registry

ANY = {"type": "object"}


def fake_brief() -> dict:
    """A complete, structured brief. The form is made up by us; it carries the data of our support-desk entry."""
    p = Registry().products()["support-desk"]
    return {"products": [{"product_id": p["id"], "name": p["name"], "description": p["delivers"], "fit": p["fit"], "capacity": p["capacity"], "order_price": "pilot",
                          "prices": p["prices"], "evidence": [{"id": c["id"], "text": c["text"]} for c in p["claims"]], "limits": [x["text"] for x in p["limits"]],
                          "templates": {k: t["body"] for k, t in p["templates"].items()}}],
            "rules": {"max_follow_ups": 2, "min_days_between_messages": 4, "company_opt_out_on_us": True, "pilots_in_parallel": 1}}


def need(*names):
    return {"type": "object", "required": list(names), "properties": {n: {} for n in names}, "additionalProperties": False}


class No(Exception):
    code = "refused"


class FakeWorld:
    PEOPLE = [("ann", "Ann Lee"), ("ben", "Ben Ode"), ("cat", "Cat Roy")]

    def __init__(self, people=None, latency=0.0):
        self.token = secrets.token_urlsafe(24)
        self.people = people or self.PEOPLE
        self.latency, self.writes, self.reads, self.faults = latency, [], [], []
        self.server = McpHttp({
            "fake_people": (self.read(lambda a: {"people": [{"pid": p, "shop": f"{p} shop", "full_name": n, "job": "Owner", "about": "We sell gifts online. We have 90 open tickets.",
                                                             "mail": f"{p}@shop.example"} for p, n in self.people]}), "People in the market", ANY),
            "fake_calendar": (self.read(lambda a: {"open": [{"sid": "s1", "when": "Tuesday at 10:00"}, {"sid": "s2", "when": "Wednesday at 15:00"}]}), "Open slots", ANY),
            "fake_mail": (self.write("mail"), "Send one mail", need("ref", "recipient", "text")),
            "fake_mail_find": (self.read(lambda a: {"mail": next((w["id"] for w in self.writes if w["args"].get("ref") == a["ref"]), None)}), "Find a mail", need("ref")),
            "fake_pipeline": (self.write("pipeline"), "Update a record", ANY),
            "fake_book": (self.write("book"), "Book a call", ANY),
            "fake_ask_owner": (self.write("approval"), "Ask the owner", ANY),
            "fake_order": (self.write("order"), "Order a pilot", ANY),
        }, "fake-world", token=self.token).start()
        self.url = self.server.url

    def read(self, fn):
        def tool(args):
            self.reads.append(args)
            return fn(args)
        return tool

    def write(self, kind):
        """faults: (kind, what) with what = lost (it happened, the answer did not arrive) | down | no"""
        def tool(args):
            time.sleep(self.latency)
            fault = self.faults.pop(0)[1] if self.faults and self.faults[0][0] == kind else None
            if fault == "down":
                raise No("503 unavailable")
            if fault == "no":
                raise No("not allowed")
            w = {"id": f"{kind}-{len(self.writes) + 1}", "kind": kind, "args": args, "t": time.time()}
            self.writes.append(w)
            if fault == "lost":
                raise No("upstream timeout")
            return {"id": w["id"], "accepted": True}
        return tool

    def of(self, kind, **match):
        return [w for w in self.writes if w["kind"] == kind and all(w["args"].get(k) == v for k, v in match.items())]

    def block(self, expires="2099-01-01T00:00:00Z"):
        return {"mcp_url": self.url, "operator_token": self.token, "expires_at": expires}


def mapping(**without) -> dict:
    """config/world_tools.json with the fake names filled in. without: mail_send=True leaves that tool unmapped."""
    cfg = copy.deepcopy(json.loads(CONFIG.read_text()))
    cfg["order_without_approval"] = False                      # this world stands for our own rules: every order needs an approval
    t = cfg["tools"]
    t["prospects"] = {"tool": "fake_people", "args": {}, "result": {"items": "people"}, "item": {"id": "pid", "company": "shop", "name": "full_name", "role": "job", "page": "about", "address": "mail"}}
    t["slots"] = {"tool": "fake_calendar", "args": {}, "result": {"items": "open"}, "item": {"id": "sid", "text": "when"}}
    t["mail_send"] = {"tool": "fake_mail", "args": {"key": "ref", "to": "recipient", "body": "text"}, "result": {"id": "id"}, "lookup": {"tool": "fake_mail_find", "args": {"key": "ref"}, "found": "mail"}}
    t["pipeline_update"] = {"tool": "fake_pipeline", "args": {"key": "ref", "prospect": "who", "state": "state"}, "result": {}}
    t["book"] = {"tool": "fake_book", "args": {"key": "ref", "slot": "slot", "prospect": "who"}, "result": {"id": "id"}}
    t["approval_request"] = {"tool": "fake_ask_owner", "args": {"key": "ref", "kind": "kind", "prospect": "who", "detail": "why", "usd": "usd"}, "result": {"id": "id"}}
    t["submit_order"] = {"tool": "fake_order", "args": {"key": "ref", "product_id": "product", "approval_id": "approval"}, "result": {"id": "id", "accepted": "accepted"}}
    for name in without:
        t[name]["tool"] = None
    return cfg


class FakeRelay:
    def __init__(self):
        self.key = secrets.token_urlsafe(24)
        self.items, self.waiting, self.n = queue.Queue(), {}, 0
        self.polls = self.max_polls = 0
        self.lock = threading.Lock()
        self.server = McpHttp({"endpoint_inbox_next": (self._next, "Long-poll", ANY), "endpoint_inbox_ack": (lambda a: {"status": "ok"}, "Ack", ANY),
                               "endpoint_reply": (self._reply, "Answer", ANY)}, "fake-relay", token=self.key).start()
        self.url = self.server.url

    def _next(self, args):
        with self.lock:
            self.polls += 1
            self.max_polls = max(self.max_polls, self.polls)
        try:
            return {"item": self.items.get(timeout=min(args.get("wait_s", 20), 2))}
        except queue.Empty:
            return {"item": None}
        finally:
            with self.lock:
                self.polls -= 1

    def _reply(self, args):
        slot = self.waiting.get(args["message_id"])
        if not slot:
            return {"status": "unknown"}
        if slot["done"].is_set():
            return {"status": "duplicate"}
        slot["answer"] = args
        slot["done"].set()
        return {"status": "accepted"}

    def ask(self, tool, args=None, run_id=None, kind="call", timeout=30) -> tuple[dict, float]:
        """Send one item and wait for the answer: (output or {"error": ...}, seconds)."""
        with self.lock:
            self.n += 1
            mid = f"msg_{self.n}"
        slot = self.waiting[mid] = {"done": threading.Event(), "answer": None}
        t0 = time.time()
        self.items.put({"message_id": mid, "run_id": run_id, "kind": kind, "tool": tool, "args": args or {}, "sent_wall_ms": t0 * 1000})
        if not slot["done"].wait(timeout):
            return {"error": {"code": "no_answer"}}, time.time() - t0
        a = slot["answer"]
        return a.get("output") if "output" in a else {"error": a.get("error")}, time.time() - t0
