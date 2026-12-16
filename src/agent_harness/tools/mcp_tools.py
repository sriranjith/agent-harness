"""MCP stdio tool discovery and invocation through the official SDK."""
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import ValidationError as SchemaValidationError, validate
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent_harness.core.runtime import ToolInputError


@dataclass(frozen=True)
class MCPTool:
    name: str
    remote_name: str
    description: str
    input_schema: dict
    session: ClientSession
    source: str = "mcp:demo"
    effect: str = "read_only"
    requires_approval: bool = False

    def schema(self) -> dict[str, Any]:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                  "parameters": self.input_schema}}

    def validate_arguments(self, arguments: str) -> dict:
        try:
            value = json.loads(arguments)
            validate(value, self.input_schema)
            if not isinstance(value, dict):
                raise ValueError("tool arguments must be an object")
            return value
        except (ValueError, SchemaValidationError) as exc:
            raise ToolInputError(str(exc)) from exc

    async def invoke(self, args: dict, idempotency_key: str | None = None) -> Any:
        args = dict(args)
        if self.requires_approval:
            if not idempotency_key:
                raise RuntimeError("side-effecting tool requires a harness idempotency key")
            args["idempotency_key"] = idempotency_key
        result = await self.session.call_tool(self.remote_name, arguments=args)
        if result.isError:
            raise RuntimeError("MCP tool returned an error: " + json.dumps([x.model_dump(exclude_none=True) for x in result.content]))
        # Keep content blocks intact instead of silently discarding non-text results.
        output = {"content": [x.model_dump(exclude_none=True) for x in result.content]}
        if result.structuredContent is not None:
            output["structured_content"] = result.structuredContent
        return output


@asynccontextmanager
async def open_demo_tools():
    # Only a fixed local server is launched; agent definitions cannot choose commands.
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("mcp_demo.py"))], env={"HARNESS_DEMO_TICKET_DB": os.getenv("HARNESS_DEMO_TICKET_DB", "demo-tickets.db")})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            tools = []
            for remote in result.tools:
                if remote.name not in {"uppercase", "word_count", "create_ticket", "context_document"}:
                    raise ValueError(f"unclassified demo MCP tool: {remote.name}")
                name = f"demo__{remote.name}"
                if len(name) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                    raise ValueError(f"unsupported MCP tool name: {name}")
                schema = dict(remote.inputSchema)
                ticket_tool = remote.name == "create_ticket"
                if ticket_tool:
                    schema["properties"] = {k: v for k, v in schema.get("properties", {}).items() if k != "idempotency_key"}
                    schema["required"] = [k for k in schema.get("required", []) if k != "idempotency_key"]
                    schema["additionalProperties"] = False
                tools.append(MCPTool(name, remote.name, remote.description or "", schema, session,
                                     effect="side_effecting" if ticket_tool else "read_only",
                                     requires_approval=ticket_tool))
            if result.nextCursor:
                raise RuntimeError("MCP tool pagination is not supported by this demo")
            yield tools
