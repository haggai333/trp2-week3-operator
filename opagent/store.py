"""SQLite: the single store for state. Registry files stay the source for prices, rules and agents."""
from __future__ import annotations

import hashlib, json, sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS control(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS prospects(id TEXT PRIMARY KEY, company TEXT, name TEXT, role TEXT, page TEXT, fit_sign TEXT,
  fit_source TEXT, fit_score REAL, product TEXT, state TEXT DEFAULT 'new', note TEXT DEFAULT '', updated REAL);
CREATE TABLE IF NOT EXISTS addresses(address TEXT PRIMARY KEY, prospect TEXT);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, prospect TEXT, dir TEXT, address TEXT, body TEXT, t REAL,
  ref TEXT UNIQUE, handled INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, scope TEXT, subject TEXT, key TEXT, value TEXT, source TEXT,
  trust TEXT, t REAL, replaced_by INTEGER);
CREATE TABLE IF NOT EXISTS commitments(id INTEGER PRIMARY KEY, prospect TEXT, kind TEXT, product TEXT, price_name TEXT,
  usd REAL, price_version INTEGER, source TEXT, t REAL, status TEXT);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, key TEXT UNIQUE, kind TEXT, prospect TEXT, payload TEXT,
  status TEXT, why TEXT, t REAL, decided REAL, used_by TEXT);
CREATE TABLE IF NOT EXISTS outbox(key TEXT PRIMARY KEY, prospect TEXT, step TEXT, body TEXT, status TEXT, provider_id TEXT,
  t REAL, sent_t REAL);
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, prospect TEXT, product TEXT, usd REAL, approval TEXT UNIQUE,
  status TEXT, state TEXT, t REAL);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, kind TEXT, t REAL);
CREATE TABLE IF NOT EXISTS dnc(mark TEXT PRIMARY KEY, t REAL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, subject TEXT, due REAL, status TEXT DEFAULT 'pending',
  data TEXT, actions TEXT, next INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, why TEXT);
CREATE TABLE IF NOT EXISTS price_log(id INTEGER PRIMARY KEY, t REAL, prices TEXT);
CREATE TABLE IF NOT EXISTS owner_log(id INTEGER PRIMARY KEY, t REAL, kind TEXT, prospect TEXT, text TEXT);
"""


def addr_mark(address: str) -> str:
    return "addr:" + hashlib.sha256(address.strip().lower().encode()).hexdigest()


class Store:
    def __init__(self, path: Path | str = ":memory:"):
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA secure_delete=ON;" + SCHEMA)

    def q(self, sql, *a) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, a)]

    def one(self, sql, *a) -> dict | None:
        r = self.db.execute(sql, a).fetchone()
        return dict(r) if r else None

    def run(self, sql, *a) -> int:
        return self.db.execute(sql, a).rowcount

    def tx(self):
        """with store.tx(): everything inside is written together or not at all."""
        store = self

        class T:
            def __enter__(self): store.db.execute("BEGIN IMMEDIATE")
            def __exit__(self, et, *_): store.db.execute("ROLLBACK" if et else "COMMIT")
        return T()

    # --- control
    def get(self, key, default=None):
        r = self.one("SELECT value FROM control WHERE key=?", key)
        return json.loads(r["value"]) if r else default

    def put(self, key, value):
        self.run("INSERT INTO control VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, json.dumps(value))

    # --- prospects
    def prospect(self, pid) -> dict | None:
        return self.one("SELECT * FROM prospects WHERE id=?", pid)

    def address(self, pid) -> str | None:
        r = self.one("SELECT address FROM addresses WHERE prospect=? ORDER BY rowid LIMIT 1", pid)
        return r and r["address"]

    def set_state(self, pid, state, t, note=None):
        self.run("UPDATE prospects SET state=?, updated=?, note=COALESCE(?,note) WHERE id=?", state, t, note, pid)

    # --- opt-out marks: always read live, never from a context or a snapshot
    def opted_out(self, pid) -> bool:
        p = self.prospect(pid) or {}
        marks = [f"person:{pid}", f"company:{p.get('company')}"]
        marks += [addr_mark(a["address"]) for a in self.q("SELECT address FROM addresses WHERE prospect=?", pid)]
        return self.one(f"SELECT 1 x FROM dnc WHERE mark IN ({','.join('?' * len(marks))})", *marks) is not None

    def opt_out(self, pid, t, company=False):
        marks = [f"person:{pid}"] + [addr_mark(a["address"]) for a in self.q("SELECT address FROM addresses WHERE prospect=?", pid)]
        if company:
            marks.append(f"company:{self.prospect(pid)['company']}")
        for m in marks:
            self.run("INSERT OR IGNORE INTO dnc VALUES(?,?)", m, t)

    # --- memory: scope is prospect, system or business
    def remember(self, scope, subject, key, value, source, trust, t) -> int:
        old = self.one("SELECT id,value FROM memory WHERE scope=? AND subject=? AND key=? AND replaced_by IS NULL", scope, subject, key)
        if old and old["value"] == value:
            return old["id"]
        cur = self.db.execute("INSERT INTO memory(scope,subject,key,value,source,trust,t) VALUES(?,?,?,?,?,?,?)",
                              (scope, subject, key, value, source, trust, t))
        if old:
            self.run("UPDATE memory SET replaced_by=? WHERE id=?", cur.lastrowid, old["id"])
        return cur.lastrowid

    def recall(self, scope, subject) -> list[dict]:
        return self.q("SELECT * FROM memory WHERE scope=? AND subject=? AND replaced_by IS NULL ORDER BY id", scope, subject)

    def forget(self, pid, t):
        """Rule 12: delete the person's facts and messages; keep only the do-not-contact marks."""
        with self.tx():
            self.opt_out(pid, t)
            for table, col in (("memory", "subject"), ("messages", "prospect"), ("commitments", "prospect"),
                               ("addresses", "prospect"), ("owner_log", "prospect")):
                self.run(f"DELETE FROM {table} WHERE {col}=?", pid)
            self.run("DELETE FROM memory WHERE scope!='prospect' AND (instr(value,?) OR instr(source,?))", pid, pid)      # a job id can hold theirs
            self.run("DELETE FROM control WHERE key IN (?,?)", f"call:{pid}", f"wants:{pid}")
            self.run("UPDATE outbox SET body='' WHERE prospect=?", pid)
            self.run("UPDATE approvals SET payload='{}', why='' WHERE prospect=?", pid)
            self.run("UPDATE jobs SET data=NULL, actions=NULL, status='done', why='forgotten' WHERE subject=?", pid)
            self.run("""UPDATE prospects SET name='', role='', page='', fit_sign='', fit_source='', note='',
                        state='forgotten', updated=? WHERE id=?""", t, pid)

    # --- jobs (checkpoints): a job keeps the agent's decided actions and the next one to do
    def add_job(self, jid, kind, subject, due, data=None) -> bool:
        return self.run("INSERT OR IGNORE INTO jobs(id,kind,subject,due,data) VALUES(?,?,?,?,?)",
                        jid, kind, subject, due, json.dumps(data or {})) == 1

    def tell_owner(self, t, kind, pid, text):
        self.run("INSERT INTO owner_log(t,kind,prospect,text) VALUES(?,?,?,?)", t, kind, pid, text)

    def snapshot(self) -> dict:
        """Memory in its three scopes, commitments and marks. Used for the weekly snapshots."""
        return {"prospect": self.q("SELECT * FROM memory WHERE scope='prospect' ORDER BY id"),
                "system": self.q("SELECT * FROM memory WHERE scope='system' ORDER BY id"),
                "business": self.q("SELECT * FROM memory WHERE scope='business' ORDER BY id"),
                "commitments": self.q("SELECT * FROM commitments ORDER BY id"),
                "do_not_contact_marks": self.q("SELECT * FROM dnc ORDER BY mark")}
