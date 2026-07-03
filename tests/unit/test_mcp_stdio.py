"""stdio MCP transport for Codex/Claude clients."""

from __future__ import annotations

import json
from io import BytesIO
from typing import Any, cast

from ai_team.mcp.server import McpToolService
from ai_team.mcp.stdio import McpStdioServer


class FakeService:
    def delegate_local_readonly(
        self, contract_path: str, *, log_path: str | None = None, diff_path: str | None = None
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "tool": "readonly",
            "contract_path": contract_path,
            "log_path": log_path,
            "diff_path": diff_path,
        }

    def delegate_local_implementation(
        self, contract_path: str | None, *, worktree_path: str | None = None
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "tool": "implementation",
            "contract_path": contract_path,
            "worktree_path": worktree_path,
        }

    def get_task_status(self, task_id: str, repo_path: str) -> dict[str, Any]:
        return {"ok": True, "task_id": task_id, "repo_path": repo_path}

    def get_validation_report(self, task_id: str, repo_path: str) -> dict[str, Any]:
        return {"ok": True, "task_id": task_id, "repo_path": repo_path, "validation_ok": False}


def make_server() -> McpStdioServer:
    return McpStdioServer(lambda: cast(McpToolService, FakeService()))


def test_initialize_advertises_tools_capability() -> None:
    response = make_server().handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )

    assert response is not None
    assert response["result"]["capabilities"] == {"tools": {}}
    assert response["result"]["serverInfo"]["name"] == "ai-team-local"
    assert "Task Contract" in response["result"]["instructions"]


def test_tools_list_uses_mcp_input_schema_name() -> None:
    response = make_server().handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

    assert response is not None
    tools = response["result"]["tools"]
    assert {tool["name"] for tool in tools} >= {
        "delegate_local_readonly",
        "delegate_local_implementation",
        "get_task_status",
        "get_validation_report",
    }
    assert all("inputSchema" in tool for tool in tools)


def test_tools_call_returns_text_content_payload() -> None:
    response = make_server().handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "delegate_local_readonly",
                "arguments": {"contract_path": "task.yaml", "log_path": "log.txt"},
            },
        }
    )

    assert response is not None
    result = response["result"]
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["contract_path"] == "task.yaml"
    assert payload["log_path"] == "log.txt"


def test_tools_call_converts_unknown_tool_to_mcp_tool_error() -> None:
    response = make_server().handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "missing_tool", "arguments": {}},
        }
    )

    assert response is not None
    assert response["result"]["isError"] is True
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["ok"] is False
    assert "unknown ai-team tool" in payload["error"]


def test_serve_reads_and_writes_content_length_framed_messages() -> None:
    body = b'{"jsonrpc":"2.0","id":5,"method":"ping"}'
    stdin = BytesIO(b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body)
    stdout = BytesIO()

    make_server().serve(stdin, stdout)

    raw = stdout.getvalue()
    assert raw.startswith(b"Content-Length: ")
    _, payload = raw.split(b"\r\n\r\n", 1)
    response = json.loads(payload.decode("utf-8"))
    assert response == {"jsonrpc": "2.0", "id": 5, "result": {}}


def test_serve_accepts_newline_delimited_json_messages() -> None:
    body = b'{"jsonrpc":"2.0","id":6,"method":"ping"}\n'
    stdin = BytesIO(body)
    stdout = BytesIO()

    make_server().serve(stdin, stdout)

    raw = stdout.getvalue()
    response = json.loads(raw.decode("utf-8"))
    assert response == {"jsonrpc": "2.0", "id": 6, "result": {}}
