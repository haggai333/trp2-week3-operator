"""Relay worker: the live front door, reached through Sim Hours' relay (no public server needed, nothing is signed).

    python -m adapters.relay [--model live|fake] [--folder runs/simhours]

Reused from the Week 2 harness (harness/relay.py): the poll loop, the two sessions, reconnecting and the timing log.
Changed for Week 3: the handlers (the five operator tools), where settings come from, a reply no longer waits for
its ack (in Week 2 run 2 a reply expired behind a failing ack), and a failed call is not kept as the first answer.

Loop per poller: endpoint_inbox_next(wait_s=20) -> endpoint_inbox_ack -> handle in its own task ->
endpoint_reply(message_id, output|error). Reconnects on failure.

Two MCP sessions: "poll" carries the long polls and "ctl" carries acks and replies, which so never wait behind a poll.
The platform allows 4 waiting polls per key; at most 3 pollers run, so one slot stays free.
Settings: SIMHOURS_RELAY_KEY (needed) and SIMHOURS_RELAY_URL from the environment or .env; RELAY_POLLERS."""
from __future__ import annotations

import argparse, asyncio, fcntl, logging, os, signal, sys, time
from datetime import datetime
from pathlib import Path

from opagent.registry import ROOT

from .mcpconn import MCPConn
from .operator import Operator
from .redact import add_secret, jsonl

log = logging.getLogger("relay")
RELAY_URL = "https://simhours.10academy.org/api/mcp/relay"
MAX_POLLERS = 3
HEARTBEAT_S = 60
WEBHOOK_BUDGET_S = 6     # Sim Hours waits 10 s for a webhook (run 01a2ad77), 60 s or more for a deliver
CONFIRM_S = 5            # a second Ctrl+C within this time stops the agent


def settings() -> dict:
    """Read into memory only; never logged."""
    from dotenv import dotenv_values
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    return {"url": env.get("SIMHOURS_RELAY_URL") or RELAY_URL, "key": env.get("SIMHOURS_RELAY_KEY") or "", "pollers": int(env.get("RELAY_POLLERS") or MAX_POLLERS)}


def sent_ts(item) -> float:
    """Epoch seconds the relay sent the item (sent_at / sent_wall_ms); now if missing."""
    v = item.get("sent_wall_ms")
    if isinstance(v, (int, float)):
        return v / 1000
    v = item.get("sent_at")
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return time.time()


def _tool(item) -> str:
    t = str(item.get("tool") or "")
    return t.replace("/", ".").split(".")[-1]


class Relay:
    def __init__(self, op: Operator, url: str, key: str, pollers: int = MAX_POLLERS):
        self.op, self.url, self._key, self.pollers = op, url, key, max(1, min(pollers, MAX_POLLERS))
        self.raw_log = op.folder / "relay.jsonl"
        add_secret(key)
        self.conns: dict[str, MCPConn | None] = {"poll": None, "ctl": None}
        self.gens: dict[str, int] = {"poll": 0, "ctl": 0}
        self.locks: dict[str, asyncio.Lock] = {"poll": asyncio.Lock(), "ctl": asyncio.Lock()}
        self.active: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self.stop = asyncio.Event()
        self.last_poll, self.items, self.last_int = time.monotonic(), 0, float("-inf")

    async def connect(self, seen_gen=None, which: str = "poll"):
        async with self.locks[which]:
            if self.conns[which] is not None and (seen_gen is None or seen_gen != self.gens[which]):
                return
            if self.conns[which] is not None:
                await self.conns[which].close()
                self.conns[which] = None
            delay = 1
            while not self.stop.is_set():
                try:
                    self.conns[which] = await MCPConn(self.url, self._key, f"relay-{which}").open()
                    self.gens[which] += 1
                    log.info("relay connected (%s, gen %d)", which, self.gens[which])
                    return
                except Exception as e:  # noqa: BLE001
                    log.error("relay connect (%s) failed: %s; retry in %ds", which, type(e).__name__, delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)

    async def rcall(self, tool, args, timeout=40):
        which = "poll" if tool == "endpoint_inbox_next" else "ctl"     # acks/replies never wait behind a poll
        for attempt in range(3):
            if self.conns[which] is None:
                await self.connect(which=which)
            gen = self.gens[which]
            try:
                return await self.conns[which].call(tool, args, timeout=timeout)
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "ToolError":
                    raise
                log.warning("relay %s failed (%s); reconnecting %s", tool, type(e).__name__, which)
                await self.connect(seen_gen=gen, which=which)
        raise RuntimeError(f"relay {tool} failed after reconnects")

    async def poller(self, n):
        while not self.stop.is_set():
            try:
                res = await self.rcall("endpoint_inbox_next", {"wait_s": 20}, timeout=45)
            except Exception as e:  # noqa: BLE001
                log.error("poller %d: %s", n, e)
                await asyncio.sleep(2)
                continue
            self.last_poll = time.monotonic()
            item = res.get("item") if "item" in res else (res if res.get("message_id") else None)
            if not item:
                continue
            self.items += 1
            log.info("received %s %s", item.get("kind"), item.get("tool") or item.get("type") or "")
            t = asyncio.create_task(self.handle(item))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)

    async def handle(self, item: dict):
        mid = str(item.get("message_id") or "")
        jsonl(self.raw_log, {"t": time.time(), "dir": "in", "item": item})
        if not mid or mid in self.active:
            return                                   # duplicate delivery of an item we are already working on
        cached = self.op.first("relay", mid)
        self.active.add(mid)
        try:
            async def ack():
                try:
                    await self.rcall("endpoint_inbox_ack", {"message_id": mid}, timeout=15)
                except Exception as e:  # noqa: BLE001
                    log.warning("ack %s failed: %s", mid, e)
            t0 = time.time()
            ack_task = asyncio.create_task(ack())        # ack runs alongside the work, not before it
            if cached is not None:
                out, err = cached, None
            else:
                out, err = await self.dispatch(item)
                if err is None and self._tool_writes(item):
                    self.op.keep("relay", mid, out)
            t_work = time.time()
            args = {"message_id": mid}
            if err:
                args["error"] = err
            else:
                args["output"] = out
            res = await self.rcall("endpoint_reply", args, timeout=20)
            t_end = time.time()
            await ack_task
            timing = {"work_s": round(t_work - t0, 3), "reply_s": round(t_end - t_work, 3), "since_sent_s": round(t_end - sent_ts(item), 3)}
            jsonl(self.raw_log, {"t": t_end, "dir": "out", "message_id": mid, "kind": item.get("kind"),
                            "tool": item.get("tool"), "reply": args, "relay_status": res, "timing": timing})
            if timing["since_sent_s"] > (55 if _tool(item) in ("start_session", "deliver") and item.get("kind") == "call" else 2) or str((res or {}).get("status")) == "expired":
                log.warning("SLOW REPLY %s %s: %s, relay status %s", item.get("kind"), mid, timing,
                            (res or {}).get("status"))
        except Exception as e:  # noqa: BLE001
            log.error("handle %s failed: %s", mid, e)
        finally:
            self.active.discard(mid)

    @staticmethod
    def _tool_writes(item) -> bool:
        return item.get("kind") == "webhook" or _tool(item) in ("start_session", "deliver", "stop")

    async def dispatch(self, item) -> tuple[dict | None, dict | None]:
        kind, run_id = item.get("kind"), str(item.get("run_id") or "") or None
        args = item.get("args") or item.get("arguments") or {}
        try:
            if kind == "health":
                return self.op.describe(), None
            if kind == "probe":
                return {"status": 200, "body": self.op.describe()}, None
            if kind == "webhook":                              # the contract uses deliver; Week 2 sent some events this way
                body = item.get("body") if isinstance(item.get("body"), dict) else {}
                await asyncio.to_thread(self.op.call, "deliver", {"event_id": str(item.get("webhook_id") or item.get("message_id")), "kind": str(item.get("type") or "unknown"),
                                        "virtual_now": body.get("virtual_now"), "payload": body}, run_id, WEBHOOK_BUDGET_S)
                return {}, None
            if kind == "call":                                 # in a thread: a stop may wait for a write, and polls must go on
                return await asyncio.to_thread(self.op.call, _tool(item), args, run_id), None
            return None, {"code": "unknown_kind", "message": f"unknown kind {kind}"[:500]}
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None)
            if not isinstance(code, str):
                log.exception("dispatch failed")
                code = "internal_error"
            return None, {"code": code, "message": f"{type(e).__name__}: {e}"[:500] if code == "invalid_input" else type(e).__name__}

    async def heartbeat(self):
        """One line a minute, so that a silent terminal means that the agent is not running."""
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            age = time.monotonic() - self.last_poll
            log.log(logging.INFO if age < 60 else logging.ERROR, "%s: last poll answered %.0f s ago, %d calls received",
                    "listening" if age < 60 else "NOT REACHING THE RELAY", age, self.items)

    def on_signal(self, name: str):
        """25 Dec 09:49: the agent ended on a Ctrl+C without a word, and two contract checks found nobody (504)."""
        if name == "SIGINT" and time.monotonic() - self.last_int > CONFIRM_S:
            self.last_int = time.monotonic()
            log.warning("Ctrl+C: STILL RUNNING. Press it again within %d s to stop the agent; Sim Hours then gets no answer", CONFIRM_S)
            return
        log.warning("STOPPED by %s: Sim Hours gets no answer until the agent is started again", name)
        self.stop.set()

    async def run(self):
        await self.connect(which="poll")
        await self.connect(which="ctl")
        pollers = [asyncio.create_task(self.poller(i)) for i in range(self.pollers)]
        log.info("listening on the relay: %d pollers", len(pollers))
        pollers.append(asyncio.create_task(self.heartbeat()))
        await self.stop.wait()
        for p in pollers:
            p.cancel()
        for c in self.conns.values():
            if c:
                await c.close()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=("live", "fake"), default="live")
    ap.add_argument("--folder", type=Path, default=ROOT / "runs" / "simhours")
    a = ap.parse_args()
    a.folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(a.folder / "relay.log"), logging.StreamHandler()])
    for noisy in ("httpx", "httpx2", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    lock = open(a.folder / "relay.lock", "a+")                 # held until the process ends, however it ends
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another agent is already running on this folder; two would take each other's calls")
    cfg = settings()
    if not cfg["key"]:
        sys.exit("SIMHOURS_RELAY_KEY is missing in .env")
    from opagent.models import FakeModel, LiveModel
    op = Operator(a.folder, LiveModel() if a.model == "live" else FakeModel())
    relay = Relay(op, cfg["url"], cfg["key"], cfg["pollers"])
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):   # SIGHUP: the terminal window was closed
        loop.add_signal_handler(s, relay.on_signal, s.name)
    await relay.run()
    op.close()


if __name__ == "__main__":
    asyncio.run(main())
