"""Registries: owner, products and agents. An entry that fails its schema is never returned to a caller."""
from __future__ import annotations

import copy, functools, json, os, threading
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "registries" / "schemas"


WRITES = threading.RLock()


def one_writer(fn):
    """Reading, changing and writing an entry is one step: the brief and an owner's change can arrive in two threads."""
    @functools.wraps(fn)
    def inner(*a, **kw):
        with WRITES:
            return fn(*a, **kw)
    return inner


class Registry:
    """Looks at the files on every call, so an owner's change applies to the next action. A file that has not changed
    (same inode, time and size) is not parsed again."""

    def __init__(self, base: Path | str = ROOT / "registries"):
        self.base = Path(base)
        self._validators = {k: Draft202012Validator(json.loads((SCHEMAS / f"{k}.schema.json").read_text()))
                            for k in ("owner", "product", "agent")}
        self._cache: dict[Path, tuple] = {}
        self.rejected: dict[str, str] = {}          # file -> reason, for the owner's report

    def _read(self, kind: str, path: Path) -> dict | None:
        try:
            st = path.stat()
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp and self._cache.get(path, (None,))[0] == stamp:
            return copy.deepcopy(self._cache[path][1])
        entry = self._parse(kind, path)
        self._cache[path] = (stamp, copy.deepcopy(entry))
        return entry

    def _parse(self, kind: str, path: Path) -> dict | None:
        try:
            entry = yaml.safe_load(path.read_text())
            problems = [e.message for e in self._validators[kind].iter_errors(entry)]
            if not problems and kind != "owner" and entry["id"] != path.stem:
                problems = [f"id {entry['id']} does not match the file name"]
            if not problems and kind == "product" and entry["delivery"]["order_price"] not in entry["prices"]:
                problems = ["delivery.order_price names no price"]
        except (OSError, yaml.YAMLError) as e:
            problems = [type(e).__name__]
        if problems:
            self.rejected[path.name] = problems[0]
            return None
        self.rejected.pop(path.name, None)
        return entry

    def owner(self) -> dict:
        entry = self._read("owner", self.base / "owner.yaml")
        if entry is None:
            raise ValueError(f"owner entry is invalid: {self.rejected['owner.yaml']}")
        return entry

    @one_writer
    def change(self, prices: dict | None = None, rules: dict | None = None):
        """The owner's side: write new prices and rules. Everything is checked first, so a wrong change changes nothing.
        prices = {product: {price name: usd}}; the name None means the product's only price."""
        todo = []
        for pid, new in (prices or {}).items():
            entry = self.products().get(pid)
            if not entry:
                raise ValueError(f"unknown product {pid}")
            for name, usd in new.items():
                if name is None and len(entry["prices"]) == 1:
                    name = next(iter(entry["prices"]))
                if name not in entry["prices"]:
                    raise ValueError(f"{pid} has no price named {name}")
                entry["prices"][name]["usd"] = usd
            entry["price_version"] += 1
            todo.append(("product", self.base / "products" / f"{pid}.yaml", entry))
        if rules:
            entry = self.owner()
            entry["rules"].update(rules)
            todo.append(("owner", self.base / "owner.yaml", entry))
        for kind, _, entry in todo:
            self.check(kind, entry)
        for _, path, entry in todo:
            self._put(path, entry)

    def check(self, kind: str, entry: dict):
        """Raises ValueError with the first problem."""
        for e in self._validators[kind].iter_errors(entry):
            raise ValueError(e.message)
        if kind == "product" and entry["delivery"]["order_price"] not in entry["prices"]:
            raise ValueError("delivery.order_price names no price")

    @staticmethod
    @one_writer
    def _put(path: Path, entry: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".new")                         # replaced in one step: a reader never sees half a file
        tmp.write_text(yaml.safe_dump(entry, sort_keys=False, allow_unicode=True))
        os.replace(tmp, path)

    def add_product(self, entry: dict):
        self.check("product", entry)
        self._put(self.base / "products" / f"{entry['id']}.yaml", entry)

    def add_limits(self, pid: str, texts: list[str]) -> int:
        """Limits that were found during a run. What is there keeps its id."""
        entry = self.products().get(pid)
        have = {x["text"] for x in entry["limits"]} if entry else set()
        new = [t for t in dict.fromkeys(texts) if t not in have] if entry else []
        if new:
            n = max([100] + [int(x["id"][1:]) for x in entry["limits"]])
            entry["limits"] += [{"id": f"N{n + 1 + i}", "text": t} for i, t in enumerate(new)]
            self.add_product(entry)
        return len(new)

    def replace(self, owner: dict, products: dict[str, dict]):
        """The owner's side of a Sim Hours run: this owner and these products, and no others."""
        for old in (self.base / "products").glob("*.yaml"):
            old.unlink()
        self._put(self.base / "owner.yaml", owner)
        for entry in products.values():
            self.add_product(entry)

    def _all(self, kind: str, folder: str) -> dict[str, dict]:
        found = (self._read(kind, p) for p in sorted((self.base / folder).glob("*.yaml")))
        return {e["id"]: e for e in found if e}

    def products(self) -> dict[str, dict]:
        return self._all("product", "products")

    def agents(self) -> dict[str, dict]:
        return self._all("agent", "agents")
