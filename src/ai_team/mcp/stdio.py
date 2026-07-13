"""Minimal stdio MCP transport for the local ai-team tool service.

The business boundary lives in ``McpToolService``. This module only translates
MCP JSON-RPC messages to service method calls so Codex/Claude can launch the
orchestrator as a local stdio server.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any, BinaryIO

from pydantic import BaseModel

from .server import McpToolService, create_tool_manifest

_DEFAULT_PROTOCOL_VERSION = "2025-06-18"
_FRAMING_CONTENT_LENGTH = "content-length"
_FRAMING_NEWLINE = "newline"


class McpStdioServer:
    """Small MCP stdio server for the ai-team local tools."""

    def __init__(self, service_factory: Callable[[], McpToolService]) -> None:
        self._service_factory = service_factory
        self._service: McpToolService | None = None

    @property
    def service(self) -> McpToolService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def serve(self, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
        """Read MCP messages until EOF and write framed JSON-RPC responses."""
        in_stream = stdin or sys.stdin.buffer
        out_stream = stdout or sys.stdout.buffer
        while True:
            received = _read_message(in_stream)
            if received is None:
                return
            message, framing = received
            response = self.handle_message(message)
            if response is not None:
                _write_message(out_stream, response, framing=framing)

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC request or notification."""
        request_id = message.get("id")
        method = str(message.get("method", ""))
        raw_params = message.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        if request_id is None:
            return None

        try:
            result = self._dispatch(method, params)
        except Exception as exc:  # noqa: BLE001 - convert tool failures to JSON-RPC errors
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": str(exc)},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            return {
                "protocolVersion": requested or _DEFAULT_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-team-local", "version": "0.0.1"},
                "instructions": self._instructions(),
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return self._tools_list()
        if method == "tools/call":
            return self._tools_call(params)
        if method in {"resources/list", "prompts/list"}:
            return {method.split("/", 1)[0]: []}
        raise ValueError(f"unsupported MCP method: {method}")

    def _tools_list(self) -> dict[str, Any]:
        manifest = create_tool_manifest()
        return {
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.input_schema,
                }
                for tool in manifest.tools
            ]
        }

    def _tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name", ""))
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}

        try:
            payload = self._call_service(name, arguments)
            return _tool_response(payload, is_error=False)
        except Exception as exc:  # noqa: BLE001 - MCP tool errors are data, not transport death
            return _tool_response({"ok": False, "error": str(exc)}, is_error=True)

    def _call_service(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "delegate_local_readonly":
            return self.service.delegate_local_readonly(
                str(arguments.get("contract_path", "")),
                log_path=_optional_str(arguments.get("log_path")),
                diff_path=_optional_str(arguments.get("diff_path")),
            )
        if name == "delegate_local_implementation":
            return self.service.delegate_local_implementation(
                _optional_str(arguments.get("contract_path")),
                worktree_path=_optional_str(arguments.get("worktree_path")),
            )
        if name == "get_task_status":
            return self.service.get_task_status(str(arguments.get("task_id", "")))
        if name == "get_validation_report":
            return self.service.get_validation_report(str(arguments.get("task_id", "")))
        raise ValueError(f"unknown ai-team tool: {name}")

    @staticmethod
    def _instructions() -> str:
        return (
            "Use ai-team-local to delegate bounded repo tasks to local Ollama agents. "
            "Always create or validate a Task Contract first. Read-only delegation can inspect "
            "repository structure, logs, or diffs. Implementation delegation is only for low-risk "
            "tasks and must target a repository root or registered worktree; high-risk tasks are "
            "returned for human/cloud approval."
        )


def _tool_response(payload: dict[str, Any] | BaseModel, *, is_error: bool) -> dict[str, Any]:
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, default=str, indent=2, sort_keys=True)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _read_message(stream: BinaryIO) -> tuple[dict[str, Any], str] | None:
    headers: dict[str, str] = {}
    first = stream.readline()
    if first == b"":
        return None
    stripped = first.strip()
    if stripped.startswith(b"{"):
        parsed = json.loads(stripped.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("expected JSON-RPC object")
        return parsed, _FRAMING_NEWLINE
    line = first
    while line not in {b"\r\n", b"\n", b""}:
        decoded = line.decode("ascii", errors="replace").strip()
        if ":" in decoded:
            key, value = decoded.split(":", 1)
            headers[key.lower()] = value.strip()
        line = stream.readline()
    if line == b"":
        return None

    length_raw = headers.get("content-length")
    if length_raw is None:
        # Some simple test clients send one JSON object per line. Accept that
        # form as a convenience without advertising it as the primary transport.
        text = first.decode("utf-8").strip()
        parsed = json.loads(text) if text else None
        if parsed is None:
            return None
        if not isinstance(parsed, dict):
            raise ValueError("expected JSON-RPC object")
        return parsed, _FRAMING_NEWLINE

    body = stream.read(int(length_raw))
    if not body:
        return None
    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("expected JSON-RPC object")
    return parsed, _FRAMING_CONTENT_LENGTH


def _write_message(
    stream: BinaryIO,
    message: dict[str, Any],
    *,
    framing: str = _FRAMING_CONTENT_LENGTH,
) -> None:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == _FRAMING_NEWLINE:
        stream.write(body)
        stream.write(b"\n")
        stream.flush()
        return
    stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    stream.write(body)
    stream.flush()
