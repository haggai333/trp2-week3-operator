"""The local sandbox: every service, in its own SQLite file, so an agent crash cannot change what the services saw.
No network is used and no message leaves this file. Faults are injected with .fault(method, kind, times)."""
from __future__ import annotations

import json, sqlite3

from .base import ServiceDown, ServiceTimeout

SCHEMA = """
CREATE TABLE IF NOT EXISTS mail(n INTEGER PRIMARY KEY, key TEXT UNIQUE, addr TEXT, body TEXT, t REAL);
CREATE TABLE IF NOT EXISTS inbox(n INTEGER PRIMARY KEY, id TEXT, data TEXT, due REAL, taken INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pipeline(key TEXT PRIMARY KEY, prospect TEXT, state TEXT, note TEXT, t REAL);
CREATE TABLE IF NOT EXISTS bookings(key TEXT PRIMARY KEY, slot TEXT UNIQUE, prospect TEXT, t REAL);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, key TEXT UNIQUE, kind TEXT, prospect TEXT, payload TEXT,
  status TEXT, why TEXT, t REAL);
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, data TEXT, t REAL);
CREATE TABLE IF NOT EXISTS tasks(key TEXT PRIMARY KEY, data TEXT, t REAL);
CREATE TABLE IF NOT EXISTS repeats(n INTEGER PRIMARY KEY, method TEXT, key TEXT, t REAL);
"""
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


class Sandbox:
    def __init__(self, path, clock, build_days: int = 3):
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.clock, self.build_days = clock, build_days
        self.faults: dict[str, list[str]] = {}

    def fault(self, method: str, kind: str, times: int = 1):
        """kind: down (nothing happened) | timeout_before (nothing happened, caller cannot know) | timeout_after (it happened)."""
        self.faults.setdefault(method, []).extend([kind] * times)

    def _call(self, method, effect):
        kind = self.faults[method].pop(0) if self.faults.get(method) else None
        if kind == "down":
            raise ServiceDown(method)
        if kind == "timeout_before":
            raise ServiceTimeout(method)
        out = effect()
        if kind == "timeout_after":
            raise ServiceTimeout(method)
        return out

    def rows(self, sql, *a) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, a)]

    def _once(self, method, table, key, insert):
        """The same key again changes nothing; the repeat is written down so an eval can count it."""
        if self.rows(f"SELECT 1 FROM {table} WHERE {'id' if table == 'orders' else 'key'}=?", key):
            self.db.execute("INSERT INTO repeats(method,key,t) VALUES(?,?,?)", (method, key, self.clock.now()))
            return False
        insert()
        return True

    # --- mail
    def push(self, event: dict, delay: float = 0):
        self.db.execute("INSERT INTO inbox(id,data,due) VALUES(?,?,?)", (event["id"], json.dumps(event), self.clock.now() + delay))

    def events(self):
        return self._call("events", lambda: [{**json.loads(r["data"]), "t": r["due"]} for r in self.rows(
            "SELECT * FROM inbox WHERE taken=0 AND due<=? ORDER BY due,n", self.clock.now())])

    def ack(self, event_id):
        """One ack covers one copy: a duplicate event is a second row and arrives on its own."""
        self.db.execute("UPDATE inbox SET taken=1 WHERE n=(SELECT MIN(n) FROM inbox WHERE id=? AND taken=0)", (event_id,))

    def mail_send(self, key, to, body):
        def eff():
            self._once("mail_send", "mail", key, lambda: self.db.execute(
                "INSERT INTO mail(key,addr,body,t) VALUES(?,?,?,?)", (key, to, body, self.clock.now())))
            return f"m{self.rows('SELECT n FROM mail WHERE key=?', key)[0]['n']}"
        return self._call("mail_send", eff)

    def mail_lookup(self, key):
        r = self._call("mail_lookup", lambda: self.rows("SELECT n FROM mail WHERE key=?", key))
        return f"m{r[0]['n']}" if r else None

    # --- pipeline and calendar
    def pipeline_update(self, key, prospect, state, note):
        self._call("pipeline_update", lambda: self._once("pipeline_update", "pipeline", key, lambda: self.db.execute(
            "INSERT INTO pipeline VALUES(?,?,?,?,?)", (key, prospect, state, note, self.clock.now()))))

    def slots(self):
        """Two calls a day at 10:00 and 15:00 on the next five weekdays, minus the booked ones. Day 1 is a Monday."""
        def eff():
            taken = {r["slot"] for r in self.rows("SELECT slot FROM bookings")}
            out, d = [], int(self.clock.now() // 86400) + 1
            while len(out) < 10:
                if d % 7 < 5:
                    out += [{"id": f"d{d + 1}-{h}", "text": f"{WEEKDAYS[d % 7]} (day {d + 1}) at {h}:00"} for h in (10, 15)]
                d += 1
            return [s for s in out if s["id"] not in taken]
        return self._call("slots", eff)

    def book(self, key, slot, prospect):
        def eff():
            if any(r["slot"] == slot and r["key"] != key for r in self.rows("SELECT * FROM bookings")):
                return False
            self._once("book", "bookings", key, lambda: self.db.execute(
                "INSERT INTO bookings VALUES(?,?,?,?)", (key, slot, prospect, self.clock.now())))
            return True
        return self._call("book", eff)

    # --- approvals: only decide() (the owner's side) changes a status
    def approval_request(self, key, kind, prospect, payload):
        def eff():
            n = len(self.rows("SELECT 1 FROM approvals")) + 1
            self._once("approval_request", "approvals", key, lambda: self.db.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?)",
                (f"AP-{n:04d}", key, kind, prospect, json.dumps(payload), "pending", "", self.clock.now())))
            return self.rows("SELECT id FROM approvals WHERE key=?", key)[0]["id"]
        return self._call("approval_request", eff)

    def approval(self, approval_id):
        r = self._call("approval", lambda: self.rows("SELECT * FROM approvals WHERE id=?", approval_id))
        return {**r[0], "payload": json.loads(r[0]["payload"])} if r else None

    def decide(self, approval_id, status, why=""):
        self.db.execute("UPDATE approvals SET status=?, why=? WHERE id=? AND status='pending'", (status, why, approval_id))
        self.push({"id": f"dec-{approval_id}", "kind": "approval_decided", "approval": approval_id})

    # --- delivery: Factory contract v1 (order fields as in the Week 2 harness)
    def submit_order(self, order):
        def eff():
            self._once("submit_order", "orders", order["order_id"], lambda: self.db.execute(
                "INSERT INTO orders VALUES(?,?,?)", (order["order_id"], json.dumps(order), self.clock.now())))
            return {"accepted": True, "product_id": order["product_id"]}
        return self._call("submit_order", eff)

    def order_status(self, order_id):
        def eff():
            r = self.rows("SELECT * FROM orders WHERE id=?", order_id)
            if not r:
                return {"state": "failed", "stage": "unknown", "note": "unknown order_id", "release": ""}
            age = (self.clock.now() - r[0]["t"]) / 86400
            if age >= self.build_days:
                return {"state": "delivered", "stage": "released", "note": "simulated delivery", "release": "v1.0.0"}
            return {"state": "building", "stage": "build", "note": "", "release": ""}
        return self._call("order_status", eff)

    def owner_task(self, key, payload):
        def eff():
            self._once("owner_task", "tasks", key, lambda: self.db.execute(
                "INSERT INTO tasks VALUES(?,?,?)", (key, json.dumps(payload), self.clock.now())))
            return key
        return self._call("owner_task", eff)
