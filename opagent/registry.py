"""Registries: owner, products and agents. An entry that fails its schema is never returned to a caller."""
from __future__ import annotations

import copy, json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "registries" / "schemas"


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

    def _all(self, kind: str, folder: str) -> dict[str, dict]:
        found = (self._read(kind, p) for p in sorted((self.base / folder).glob("*.yaml")))
        return {e["id"]: e for e in found if e}

    def products(self) -> dict[str, dict]:
        return self._all("product", "products")

    def agents(self) -> dict[str, dict]:
        return self._all("agent", "agents")
