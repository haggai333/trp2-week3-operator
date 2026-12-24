"""One JSONL line per step. Message text is never written here: only its length and a short hash."""
import hashlib, json, time
from pathlib import Path


def digest(text: str) -> dict:
    return {"chars": len(text), "sha": hashlib.sha256(text.encode()).hexdigest()[:10]}


class Trace:
    def __init__(self, path: Path | str | None, clock, run: str, version: str = "v1"):
        self.path, self.clock, self.run, self.version = path and Path(path), clock, run, version
        self.lines: list[dict] = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def step(self, **kw) -> str:
        tid = f"{self.run}-{len(self.lines) + 1:05d}-{int(time.time() * 1000) % 100000:05d}"
        line = {"id": tid, "t": round(self.clock.now(), 1), "wall": round(time.time(), 3), "version": self.version, **kw}
        self.lines.append(line)
        if self.path:
            with open(self.path, "a") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        return tid
