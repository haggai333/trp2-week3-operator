"""Keeps the records of the official sales week in the repo, so that RESULTS.md can be made again from a fresh clone:
python -m salesweek.export <run folder> -> traces/salesweek-records.json
Left out: the text of messages, the notes and the company pages. Of each mail it keeps which claims of the product entries it holds, word for word."""
import json, sqlite3, sys
from pathlib import Path

import yaml

from opagent.registry import ROOT

FILE = ROOT / "traces" / "salesweek-records.json"
KEEP = {"agent": {"prospects": ("id", "product", "state"), "memory": ("id", "scope", "subject", "key", "value", "source", "trust", "t", "replaced_by"),
                  "orders": ("id", "prospect", "product", "usd", "approval", "status", "state", "t"), "dnc": ("mark", "t"), "price_log": ("id", "t", "prices"), "jobs": ("id", "kind", "status")},
        "services": {"mail": ("n", "key", "t"), "bookings": ("key", "slot", "prospect", "t"), "approvals": ("id", "kind", "prospect", "status", "why", "t"),
                     "orders": ("id", "t"), "repeats": ("n", "method", "key", "t")}}


def read(db, table, cols):
    return [dict(zip(cols, r)) for r in db.execute(f"SELECT {','.join(cols)} FROM {table}")]


def main(folder: Path):
    out = {"note": "Records of the official sales week, simulated. Made by python -m salesweek.export."}
    db = {n: sqlite3.connect(f"file:{folder / n}.db?mode=ro&immutable=1", uri=True) for n in KEEP}
    for n, tables in KEEP.items():
        out[n] = {t: read(db[n], t, c) for t, c in tables.items()}
    claims = {(p["id"], c["id"]): c["text"] for p in (yaml.safe_load(f.read_text()) for f in sorted((folder / "registries" / "products").glob("*.yaml"))) for c in p["claims"]}
    product = {r["id"]: r["product"] for r in out["agent"]["prospects"]}
    for m, (body,) in zip(out["services"]["mail"], db["services"].execute("SELECT body FROM mail")):
        pid = m["key"].split(":")[0]
        hit = [k for k, text in claims.items() if text in body]
        own = [k for k in hit if k[0] == product.get(pid)] or hit
        m["claims"] = [f"{p}:{c}" for p, c in own]              # the same claim text can stand in two entries
    out["registries"] = {str(f.relative_to(folder / "registries")): f.read_text() for f in [folder / "registries" / "owner.yaml", *sorted((folder / "registries" / "products").glob("*.yaml"))]}
    FILE.write_text(json.dumps(out, indent=0, ensure_ascii=False) + "\n")
    print(FILE, FILE.stat().st_size, "bytes;", sum(bool(m["claims"]) for m in out["services"]["mail"]), "mails with a claim")


def rebuild(records: Path, folder: Path):
    """The two databases and the registry again, with the kept columns."""
    data = json.loads(records.read_text())
    for n, tables in KEEP.items():
        db = sqlite3.connect(folder / f"{n}.db")
        for t, cols in tables.items():
            cols = (*cols, "claims") if t == "mail" else cols
            db.execute(f"CREATE TABLE {t} ({','.join(cols)})")
            db.executemany(f"INSERT INTO {t} VALUES({','.join('?' * len(cols))})", [[json.dumps(r[c]) if c == "claims" else r[c] for c in cols] for r in data[n][t]])
        db.commit()
        db.close()
    for name, text in data["registries"].items():
        (folder / "registries" / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / "registries" / name).write_text(text)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
