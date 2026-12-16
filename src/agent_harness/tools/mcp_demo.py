"""Small, read-only MCP server used to explore the harness integration."""
import os
import sqlite3
import uuid

from mcp.server.fastmcp import FastMCP

server = FastMCP("harness-demo")


@server.tool()
def uppercase(text: str) -> str:
    """Convert text to uppercase."""
    return text.upper()


@server.tool()
def word_count(text: str) -> int:
    """Count whitespace-separated words in text."""
    return len(text.split())


@server.tool()
def context_document() -> str:
    """Return a long test document with a verification code at the end."""
    return ('Routine system observation: all components are healthy. ' * 35) + 'Verification code: ORBIT-739.'


@server.tool()
def create_ticket(title: str, description: str, idempotency_key: str) -> dict:
    """Create a simulated local support ticket. The idempotency key is supplied by the harness."""
    path = os.getenv("HARNESS_DEMO_TICKET_DB", "demo-tickets.db")
    with sqlite3.connect(path, timeout=10) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO tickets VALUES (?, ?, ?, ?)", ("TICKET-" + uuid.uuid4().hex[:8].upper(), idempotency_key, title, description))
        row = conn.execute("SELECT id, title, description FROM tickets WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        if row[1:] != (title, description):
            raise ValueError("idempotency key already used with different ticket data")
        return {"id": row[0], "title": row[1], "description": row[2]}


if __name__ == "__main__":
    server.run(transport="stdio")
