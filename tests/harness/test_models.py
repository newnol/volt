"""Tests for multi-provider HarnessModel against a real local OpenAI-compatible HTTP server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from minisweagent.exceptions import FormatError
from minisweagent.harness.hooks import HookBus, HookType
from minisweagent.harness.models import HarnessModel, ModelCapabilities
from minisweagent.harness.tools import ToolRegistry, tool


class _OpenAICompatServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.mode: str = "toolcall"  # "toolcall" | "stream" | "no_tools"
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                server_ref.requests.append(body)

                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = [
                        {
                            "id": "chatcmpl-1",
                            "object": "chat.completion.chunk",
                            "created": 1,
                            "model": body["model"],
                            "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Thinking... "}, "finish_reason": None}],
                        },
                        {
                            "id": "chatcmpl-1",
                            "object": "chat.completion.chunk",
                            "created": 1,
                            "model": body["model"],
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_stream_1",
                                                "type": "function",
                                                "function": {"name": "ping", "arguments": '{"value": "pong"}'},
                                            }
                                        ]
                                    },
                                    "finish_reason": None,
                                }
                            ],
                        },
                        {
                            "id": "chatcmpl-1",
                            "object": "chat.completion.chunk",
                            "created": 1,
                            "model": body["model"],
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                        },
                    ]
                    for chunk in chunks:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if server_ref.mode == "no_tools":
                    msg: dict[str, Any] = {"role": "assistant", "content": "Forgot to call a tool."}
                    finish = "stop"
                else:
                    msg = {
                        "role": "assistant",
                        "content": "Calling ping",
                        "tool_calls": [
                            {
                                "id": "call_http_1",
                                "type": "function",
                                "function": {"name": "ping", "arguments": '{"value": "hello"}'},
                            }
                        ],
                    }
                    finish = "tool_calls"
                payload = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body["model"],
                    "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 10, "total_tokens": 35},
                }
                self.wfile.write(json.dumps(payload).encode("utf-8"))

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _OpenAICompatServer:
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def test_harness_model_openai_compat_reasoning_strict_window_and_multi_tool():
    @tool(name="ping", description="Ping test")
    def ping(value: str) -> str:
        return value

    registry = ToolRegistry(bash_only=False)
    registry.register_bash_placeholder()
    registry.register(ping)

    with _OpenAICompatServer() as srv:
        model = HarnessModel(
            model_name="local-qwen-test",
            api_base=srv.base_url,
            api_key="sk-local-secret-should-not-serialize",
            reasoning_effort="high",
            capabilities=ModelCapabilities(
                context_window=2048,
                max_output_tokens=1900,
                strict_window=True,
                supports_reasoning_effort=True,
            ),
            tool_registry=registry,
        )
        res = model.query([{"role": "user", "content": "Say hi"}])
        assert res["extra"]["actions"] == [
            {"tool_name": "ping", "arguments": {"value": "hello"}, "tool_call_id": "call_http_1"}
        ]
        assert res["extra"]["usage"]["total_tokens"] == 35

        sent = srv.requests[-1]
        assert [t["function"]["name"] for t in sent["tools"]] == ["bash", "ping"]
        assert sent["reasoning_effort"] == "high"
        # strict_window=True clamps max_tokens below context_window - est_input - 1024
        assert sent["max_tokens"] < 1900
        assert sent["max_tokens"] >= 128

        # Secret api_key must never appear in serialized config or template vars
        dumped = json.dumps(model.serialize())
        assert "sk-local-secret" not in dumped
        assert "api_key" not in model.get_template_vars()


def test_harness_model_streaming_emits_delta_hooks_and_format_error_persists_response():
    @tool(name="ping", description="Ping test")
    def ping(value: str) -> str:
        return value

    registry = ToolRegistry()
    registry.register(ping)
    bus = HookBus()
    deltas: list[tuple[str, str]] = []
    bus.register(
        HookType.MODEL_STREAM_DELTA,
        lambda ev: deltas.append((ev.delta_type, ev.text)),
    )

    with _OpenAICompatServer() as srv:
        model = HarnessModel(
            model_name="local-stream-test",
            api_base=srv.base_url,
            api_key="sk-local",
            stream=True,
            tool_registry=registry,
            hook_bus=bus,
        )
        res = model.query([{"role": "user", "content": "Stream test"}])
        assert res["extra"]["actions"][0]["arguments"] == {"value": "pong"}
        assert ("text", "Thinking... ") in deltas
        assert any(dt == "tool_call" for dt, _ in deltas)

        srv.mode = "no_tools"
        model.config.stream = False
        with pytest.raises(FormatError) as exc_info:
            model.query([{"role": "user", "content": "Bad format"}])
        assert "response" in exc_info.value.messages[0]["extra"]
        assert exc_info.value.messages[0]["extra"]["usage"]["total_tokens"] == 35
