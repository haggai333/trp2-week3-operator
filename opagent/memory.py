"""The two memory scopes that are about us and not about a prospect: `system` (our own work) and `business` (the owner's decisions).
Nothing here is written by a model. Each entry is copied from a record that exists already, names that record as its source, and has a time; an entry that
changes gets a new row, and the old row points to it (replaced_by). They are for reading: every check still reads the record itself, live."""
from __future__ import annotations

import json

CODE, KEEP = "code", 20          # trust label; how many old rows of a fast-changing entry are kept
FAST = ("last_checkpoint", "outbox", "last_start")


def _put(store, scope, subject, key, value, source, t):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    store.remember(scope, subject, key, text, source, "owner" if scope == "business" else CODE, t)
    if key in FAST:
        store.run("""DELETE FROM memory WHERE scope=? AND subject=? AND key=? AND replaced_by IS NOT NULL AND id NOT IN
                     (SELECT id FROM memory WHERE scope=? AND subject=? AND key=? ORDER BY id DESC LIMIT ?)""", scope, subject, key, scope, subject, key, KEEP + 1)


def note_start(store, t):
    """What a new process finds: the work that the last one left."""
    n = lambda sql: store.one(sql)["n"]                                                                                     # noqa: E731
    _put(store, "system", "all", "last_start", {"t": t, "jobs_not_finished": n("SELECT COUNT(*) n FROM jobs WHERE status='pending'"),
         "jobs_begun": n("SELECT COUNT(*) n FROM jobs WHERE status='pending' AND actions IS NOT NULL"),
         "mails_to_look_up": n("SELECT COUNT(*) n FROM outbox WHERE status IN ('intent','unknown')")}, "tables jobs and outbox", t)


def note_checkpoint(store, job, done, of, t):
    _put(store, "system", "all", "last_checkpoint", {"job": job, "actions_done": done, "of": of}, f"jobs:{job}", t)


def note_kill(store, t):
    k = store.get("kill")
    if k:
        _put(store, "system", "all", "kill_switch", {"on": k["on"], "by": k["by"], "since": k["t"], "why": k.get("why", "")}, "control:kill", t)


def note_all(store, registry, t):
    """Copy what changed since the last time. Called after each tick, at a start and when the kill switch moves."""
    note_kill(store, t)
    _put(store, "system", "all", "outbox", {r["status"]: r["n"] for r in store.q("SELECT status, COUNT(*) n FROM outbox GROUP BY status")}, "table outbox", t)
    for name, value in registry.owner()["rules"].items():
        _put(store, "business", "all", f"rule:{name}", json.dumps(value), "registries/owner.yaml", t)
    for pid, p in registry.products().items():
        for name, x in p["prices"].items():
            _put(store, "business", "all", f"price:{pid}:{name}", f"${x['usd']:g}, version {p['price_version']}", f"registries/products/{pid}.yaml", t)
    count = {}
    for a in store.q("SELECT id,kind,status,payload FROM approvals ORDER BY t,id"):      # without the person and without the owner's words: both may be personal
        count[a["status"]] = count.get(a["status"], 0) + 1
        pay = json.loads(a["payload"] or "{}")
        # ids made by us can hold the prospect's id; the approval stays findable by its row
        row = store.one("SELECT rowid n FROM approvals WHERE id=?", a["id"])["n"]
        what = f"{a['kind']}" + (f", {pay['product']}" if pay.get("product") else "") + (f", ${pay['usd']:g}" if pay.get("usd") else "")
        if not pay and (old := store.one("SELECT value FROM memory WHERE scope='business' AND subject='approvals' AND key=? AND replaced_by IS NULL", f"approval {row}")):
            what = old["value"].rsplit(": ", 1)[0]                                       # the terms were erased with the person (rule 12); the decision stays
        _put(store, "business", "approvals", f"approval {row}", f"{what}: {a['status']}", f"approvals, row {row}", t)
    if count:
        _put(store, "business", "all", "approvals", count, "table approvals", t)
