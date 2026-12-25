"""A small MCP server over streamable HTTP: POST /mcp with JSON answers and no session. Local only (127.0.0.1).
Used to serve the operator contract in tests, and to play Sim Hours' relay and world in the contract self-test.

Every request must carry either a Standard Webhooks signature (secret=whsec_...) or a bearer token (token=...).
With a signature, a repeated webhook-id gets the first answer and nothing runs twice."""
from __future__ import annotations

import hmac, json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .webhooks import BadSignature, verify

MAX_BYTES = 1_000_000
KEEP_IDS = 5000


class McpHttp:
    def __init__(self, tools: dict, name: str, token: str = "", secret: str = "", port: int = 0):
        """tools: name -> (function(args) -> dict, description, input schema). An exception becomes an isError answer."""
        if not (token or secret):
            raise SystemExit("this server needs a token or a signing secret")
        self.tools, self.name, self.token, self.secret = tools, name, token, secret
        self.seen: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"

    def rpc(self, msg: dict) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            return None                                        # a notification has no answer
        if method == "initialize":
            out = {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                   "serverInfo": {"name": self.name, "version": "1"}}
        elif method == "ping":
            out = {}
        elif method == "tools/list":
            out = {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in self.tools.items()]}
        elif method == "tools/call" and params.get("name") in self.tools:
            try:
                res, bad = self.tools[params["name"]][0](params.get("arguments") or {}), False
            except Exception as e:  # noqa: BLE001             the caller gets the type and our own short text only
                res, bad = {"code": getattr(e, "code", "internal_error"), "message": f"{type(e).__name__}: {e}"[:300]}, True
            out = {"content": [{"type": "text", "text": json.dumps(res)}], "structuredContent": res, "isError": bad}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method or tool"}}
        return {"jsonrpc": "2.0", "id": mid, "result": out}

    def once(self, webhook_id: str | None, msg: dict) -> dict | None:
        if webhook_id is None:
            return self.rpc(msg)
        with self.lock:
            slot = self.seen.get(webhook_id)
            mine = slot is None
            if mine:
                slot = self.seen[webhook_id] = {"done": threading.Event(), "answer": None}
                while len(self.seen) > KEEP_IDS:
                    self.seen.pop(next(iter(self.seen)))
        if mine:
            try:
                slot["answer"] = self.rpc(msg)
            finally:
                slot["done"].set()
        else:
            slot["done"].wait(60)
        return slot["answer"]

    def _handler(self):
        srv = self

        class H(BaseHTTPRequestHandler):
            timeout = 60
            protocol_version = "HTTP/1.1"

            def answer(self, code, data=None):
                out = b"" if data is None else json.dumps(data).encode()
                self.send_response(code)
                if out:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                try:
                    self.end_headers()
                    self.wfile.write(out)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True               # the caller has gone

            def do_GET(self):
                self.answer(405 if self.path == "/mcp" else 404)

            do_DELETE = do_GET

            def do_POST(self):
                size = self.headers.get("Content-Length", "")
                if self.path != "/mcp" or not size.isdigit() or int(size) > MAX_BYTES:
                    self.close_connection = True               # the body was not read
                    return self.answer(404 if self.path != "/mcp" else 413 if size.isdigit() else 411)
                body, wid = self.rfile.read(int(size)), None
                if srv.secret:
                    try:
                        wid = verify(srv.secret, self.headers, body)
                    except BadSignature as e:
                        return self.answer(401, {"error": str(e)})
                elif not hmac.compare_digest(self.headers.get("Authorization", "").encode("utf-8", "replace"), f"Bearer {srv.token}".encode()):
                    return self.answer(401, {"error": "token missing or wrong"})
                try:
                    msg = json.loads(body)
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    return self.answer(400, {"error": "the body is not a JSON object"})
                res = srv.once(wid, msg)
                self.answer(202 if res is None else 200, res)

            def log_message(self, *a):
                pass
        return H

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
