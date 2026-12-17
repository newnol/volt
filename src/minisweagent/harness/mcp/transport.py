"""Stdio and Streamable-HTTP JSON-RPC 2.0 transports for MCP servers."""

from __future__ import annotations

import collections
import json
import os
import queue
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from minisweagent.harness.backends import build_sanitized_env
from minisweagent.harness.mcp.config import MCPServerConfig, resolve_env_placeholders


class MCPTransportError(RuntimeError):
    """Raised when an MCP transport fails, times out, or returns a protocol error."""


class MCPTransport(Protocol):
    """Protocol shared by stdio and HTTP MCP transports."""

    def send_request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> Any: ...

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None: ...

    def close(self) -> None: ...


class StdioMCPTransport:
    """Line-delimited JSON-RPC 2.0 transport over subprocess stdio."""

    def __init__(self, config: MCPServerConfig) -> None:
        assert config.command
        self.config = config
        self._next_id = 1
        self._lock = threading.Lock()
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=40)
        self._closed = False

        expanded_env = resolve_env_placeholders(config.env)
        child_env = build_sanitized_env(extra_env=expanded_env, scrub=True)
        self._proc = subprocess.Popen(
            [config.command, *config.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
            bufsize=1,
            start_new_session=os.name == "posix",
        )
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            msg_id = msg.get("id")
            if msg_id is not None:
                with self._lock:
                    q = self._pending.get(int(msg_id))
                if q is not None:
                    q.put(msg)

    def _read_stderr(self) -> None:
        assert self._proc.stderr is not None
        for line in self._proc.stderr:
            self._stderr_tail.append(line.rstrip())

    def send_request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> Any:
        if self._closed or self._proc.poll() is not None:
            tail = "\n".join(self._stderr_tail)
            raise MCPTransportError(
                f"MCP stdio server '{self.config.name}' is not running. stderr tail:\n{tail}"
            )
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            resp_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[req_id] = resp_queue

        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params

        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            response = resp_queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise MCPTransportError(
                f"MCP request '{method}' to '{self.config.name}' timed out after {timeout}s"
            ) from exc
        except OSError as exc:
            raise MCPTransportError(f"Failed writing to MCP server '{self.config.name}': {exc}") from exc
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

        if "error" in response and response["error"] is not None:
            err = response["error"]
            raise MCPTransportError(f"MCP error from '{self.config.name}': {err}")
        return response.get("result")

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._closed or self._proc.poll() is not None or self._proc.stdin is None:
            return
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except OSError:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except OSError:
            pass
        if self._proc.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(self._proc.pid, signal.SIGTERM)
                else:
                    self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    if os.name == "posix":
                        os.killpg(self._proc.pid, signal.SIGKILL)
                    else:
                        self._proc.kill()
                    self._proc.wait(timeout=1.0)
                except Exception:
                    pass


class StreamableHTTPMCPTransport:
    """Streamable-HTTP JSON-RPC 2.0 transport with bounded retries and SSE support."""

    def __init__(self, config: MCPServerConfig) -> None:
        assert config.url
        self.config = config
        self._next_id = 1
        self._lock = threading.Lock()
        self.session_id: str | None = None

    def _auth_headers(self) -> dict[str, str]:
        headers = resolve_env_placeholders(self.config.headers)
        if self.config.bearer_token_env:
            if token := os.getenv(self.config.bearer_token_env):
                headers.setdefault("Authorization", f"Bearer {token}")
        if self.config.oauth_token_file and Path(self.config.oauth_token_file).is_file():
            try:
                data = json.loads(Path(self.config.oauth_token_file).read_text(encoding="utf-8"))
                if tok := data.get("access_token"):
                    headers.setdefault("Authorization", f"Bearer {tok}")
            except Exception:
                pass
        return headers

    def _parse_response_body(self, content_type: str, body: str) -> dict[str, Any]:
        if "text/event-stream" in content_type.lower():
            last_obj: dict[str, Any] = {}
            for line in body.splitlines():
                if line.startswith("data:"):
                    raw_json = line[5:].strip()
                    if raw_json and raw_json != "[DONE]":
                        last_obj = json.loads(raw_json)
            return last_obj
        return json.loads(body) if body.strip() else {}

    def send_request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> Any:
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params

        raw_bytes = json.dumps(payload).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(3):
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **self._auth_headers(),
            }
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id

            req = urllib.request.Request(self.config.url, data=raw_bytes, headers=headers, method="POST")  # type: ignore[arg-type]
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if sid := resp.headers.get("Mcp-Session-Id"):
                        self.session_id = sid
                    content_type = resp.headers.get("Content-Type", "application/json")
                    body = resp.read().decode("utf-8", errors="replace")
                parsed = self._parse_response_body(content_type, body)
                if "error" in parsed and parsed["error"] is not None:
                    raise MCPTransportError(f"MCP HTTP error from '{self.config.name}': {parsed['error']}")
                return parsed.get("result")
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (408, 429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise MCPTransportError(
                    f"MCP HTTP {exc.code} from '{self.config.name}' on {method}: {detail[:300]}"
                ) from exc
            except urllib.error.URLError as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise MCPTransportError(
                    f"MCP connection error for '{self.config.name}' ({self.config.url}): {exc.reason}"
                ) from exc

        raise MCPTransportError(f"MCP HTTP request failed for '{self.config.name}': {last_exc}")

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        headers = {
            "Content-Type": "application/json",
            **self._auth_headers(),
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        req = urllib.request.Request(
            self.config.url,  # type: ignore[arg-type]
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0):
                pass
        except Exception:
            pass

    def close(self) -> None:
        self.session_id = None
