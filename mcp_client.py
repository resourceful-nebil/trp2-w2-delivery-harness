"""A minimal MCP client over Streamable HTTP, standard library only.

Used twice: to talk to the Sim Hours relay (our front door's inbox) and to the
world (help desk, payments, team chat, ask_person, mark_build_complete).
"""
import json
import threading
import urllib.error
import urllib.request


class McpError(Exception):
    pass


class McpClient:
    def __init__(self, url, token, name="nebiyou-harness", timeout=60):
        self.url = url
        self.token = token
        self.name = name
        self.timeout = timeout
        self.session_id = None
        self._id = 0
        self._lock = threading.Lock()
        self._initialized = False

    def _post(self, payload, timeout=None):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
            "MCP-Protocol-Version": "2025-06-18",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                body = resp.read().decode("utf-8", "replace")
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raise McpError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:800]}") from None
        if not body.strip():
            return None
        if "text/event-stream" in ctype:
            last = None
            for line in body.splitlines():
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data:
                        msg = json.loads(data)
                        if "id" in msg and msg.get("id") == payload.get("id"):
                            return msg
                        last = msg
            return last
        return json.loads(body)

    def _next_id(self):
        with self._lock:
            self._id += 1
            return self._id

    def initialize(self):
        msg = self._post({
            "jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": self.name, "version": "0.1.0"}},
        })
        if msg and "error" in msg:
            raise McpError(str(msg["error"]))
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True
        return msg.get("result") if msg else None

    def request(self, method, params=None, timeout=None):
        if not self._initialized:
            self.initialize()
        msg = self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": method, "params": params or {}},
                         timeout=timeout)
        if msg is None:
            raise McpError(f"{method}: empty answer")
        if "error" in msg:
            err = msg["error"]
            # A lost session: start a new one once and retry.
            if "session" in str(err).lower():
                self.session_id = None
                self._initialized = False
                self.initialize()
                msg = self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": method,
                                  "params": params or {}}, timeout=timeout)
                if "error" not in msg:
                    return msg["result"]
            raise McpError(f"{method}: {err}")
        return msg["result"]

    def list_tools(self):
        return self.request("tools/list")["tools"]

    def call(self, tool, args=None, timeout=None):
        """Calls a tool and returns its structured content, or the parsed text."""
        res = self.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=timeout)
        if res.get("structuredContent") is not None:
            out = res["structuredContent"]
        else:
            texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
            joined = "\n".join(texts)
            try:
                out = json.loads(joined)
            except (ValueError, TypeError):
                out = {"text": joined}
        if res.get("isError"):
            raise McpError(f"{tool} error: {json.dumps(out)[:800]}")
        return out


def load_env(path=".env"):
    env = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k] = v
    return env
