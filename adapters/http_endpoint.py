"""HTTP endpoint for the agent: python -m adapters.http_endpoint --folder runs/http [--port 8765] [--model fake|live] [--format local|simhours]

GET  /health   no token. 200 while the worker thread runs, 503 when it does not. Holds no names, messages or keys.
POST /events   needs "Authorization: Bearer <token>". Stores one event and answers 202; the worker handles it afterwards.

It listens on this machine only (127.0.0.1) and refuses any other address: no public tunnel is opened here.
--format local is our own event form, for tests: {"id", "from", "body"}. --format simhours goes through adapters/simhours.py, which
refuses until the operator contract is mapped. Everything that goes out still goes to the local sandbox, never to Sim Hours.
The token comes from the environment variable OPAGENT_ENDPOINT_TOKEN, and the endpoint does not start without it."""
from __future__ import annotations

import argparse, hmac, json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from opagent import VERSION
from opagent.clock import HOUR
from opagent.local import Local
from opagent.models import FakeModel, LiveModel

from . import simhours
from .sandbox import Sandbox

MAX_BYTES = 64_000
LOCAL_ONLY = ("127.0.0.1", "localhost")


class RealTime:
    """Day 1 starts 8 hours before the first start of this folder. A restart goes on from the same day."""
    def __init__(self, folder: Path):
        f = Path(folder) / "started"
        if not f.exists():
            f.write_text(str(time.time()))
        self.t0 = float(f.read_text())

    def now(self):
        return time.time() - self.t0 + 8 * HOUR


def local_event(payload: dict) -> dict:
    return {"kind": "reply", **{k: payload.get(k) for k in ("id", "from", "body")}}


FORMATS = {"local": local_event, "simhours": simhours.read_event}


def check(ev: dict) -> str | None:
    for field, longest in (("id", 200), ("from", 320), ("body", 20_000)):
        v = ev.get(field)
        if not isinstance(v, str) or not v.strip() or len(v) > longest:
            return f"{field} must be a text of 1 to {longest} characters"
    return None


class Endpoint:
    def __init__(self, folder, token: str, model=None, host="127.0.0.1", port=8765, fmt="local", every: float = 0.5, setup=None):
        if host not in LOCAL_ONLY:
            raise SystemExit("this endpoint listens on this machine only")
        if len(token or "") < 16:
            raise SystemExit("set OPAGENT_ENDPOINT_TOKEN to a secret of at least 16 characters")
        self.folder, self.token, self.model, self.read, self.every, self.setup = Path(folder), token, model or FakeModel(), FORMATS[fmt], every, setup
        self.folder.mkdir(parents=True, exist_ok=True)
        self.clock = RealTime(self.folder)
        self.stop_flag, self.ready = threading.Event(), threading.Event()
        self.last_tick, self.killed, self.last_error = None, False, None
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.worker = threading.Thread(target=self._work, name="worker", daemon=True)

    # --- the only thread that runs the agent
    def _work(self):
        w = Local(self.folder, self.model, "http", VERSION)
        w.clock = w.sandbox.clock = w.trace.clock = self.clock
        w.start()
        if self.setup:
            self.setup(w)
        while not self.stop_flag.is_set():
            try:
                self.killed = w.rt.killed()
                w.rt.tick()
                self.last_error = None
            except Exception as e:                             # one bad tick must not end the worker; health shows it
                self.last_error = type(e).__name__
            self.last_tick = time.monotonic()
            self.ready.set()
            self.stop_flag.wait(self.every)

    def store(self, ev):
        """Written to disk before we answer 202. Each request has its own connection. The runtime drops an id it has seen."""
        box = Sandbox(self.folder / "services.db", self.clock)
        try:
            box.push(ev)
        finally:
            box.db.close()

    def health(self) -> tuple[int, dict]:
        up = self.worker.is_alive() and self.ready.is_set()
        return (200 if up else 503), {
            "status": "ok" if up and not self.last_error else "failing" if up else "down", "version": VERSION, "model": self.model.label, "worker_running": up,
            "seconds_since_last_tick": None if self.last_tick is None else round(time.monotonic() - self.last_tick, 1),
            "kill_switch": self.killed, "last_error": self.last_error, "sim_hours_contract": "mapped" if simhours.TOOLS and simhours.INBOUND else "not read"}

    def _handler(self):
        ep = self

        class H(BaseHTTPRequestHandler):
            timeout = 10

            def answer(self, code, data):
                out = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                self.answer(*ep.health()) if self.path == "/health" else self.answer(404, {"error": "not found"})

            def do_POST(self):
                self.close_connection = True                   # a refused body is not read, so the connection cannot be used again
                if self.path != "/events":
                    return self.answer(404, {"error": "not found"})
                given = self.headers.get("Authorization", "").encode("utf-8", "replace")
                if not hmac.compare_digest(given, f"Bearer {ep.token}".encode()):
                    return self.answer(401, {"error": "token missing or wrong"})
                size = self.headers.get("Content-Length", "")
                if not size.isdigit():
                    return self.answer(411, {"error": "Content-Length is needed"})
                if int(size) > MAX_BYTES:
                    return self.answer(413, {"error": f"more than {MAX_BYTES} bytes"})
                try:
                    payload = json.loads(self.rfile.read(int(size)))
                    if not isinstance(payload, dict):
                        raise ValueError
                except ValueError:
                    return self.answer(400, {"error": "the body is not a JSON object"})
                try:
                    ev = ep.read(payload)
                except simhours.ContractNotRead as e:
                    return self.answer(501, {"error": str(e)})
                if bad := check(ev):
                    return self.answer(400, {"error": bad})
                ep.store(ev)
                self.answer(202, {"stored": ev["id"]})

            def log_message(self, *a):
                pass                                           # no addresses or paths in a log; the trace holds what matters
        return H

    def start(self):
        self.worker.start()
        self.ready.wait(30)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.stop_flag.set()
        self.worker.join(90)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", type=Path, required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--model", choices=("fake", "live"), default="fake")
    ap.add_argument("--format", choices=FORMATS, default="local")
    a = ap.parse_args()
    ep = Endpoint(a.folder, os.environ.get("OPAGENT_ENDPOINT_TOKEN", ""), FakeModel() if a.model == "fake" else LiveModel(), a.host, a.port, a.format).start()
    print(f"listening on http://{a.host}:{ep.port}  (local only)", flush=True)
    try:
        while ep.worker.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        ep.stop()
