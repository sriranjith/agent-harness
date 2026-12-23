# Agent Harness

An inspectable Python agent runtime for learning how agent harnesses work. It uses the Inference Lab gateway for model calls and SQLite for local state.

## Run locally

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a running Inference Lab gateway, a gateway client key, and a model that supports structured tool calling.

```sh
cd agent-harness
uv sync
export INFERENCE_API_KEY='<gateway-client-key>'
export INFERENCE_BASE_URL='http://127.0.0.1:8081/v1'
export HARNESS_DATABASE_URL='sqlite+aiosqlite:///./production.db'
uv run uvicorn agent_harness.api.app:app --port 8090
```

Open [http://127.0.0.1:8090](http://127.0.0.1:8090). Create an agent, select its tools, and run a prompt in the Playground. Use the run trace to inspect model calls, tools, approvals, and context decisions. Restart the server after updating code.

The service initializes a new SQLite database and tracks its schema version. Existing unversioned databases are rejected without modification: back up existing data and use a new database path until an explicit migration is available. Demo tools are disabled by default. For local experiments, set `HARNESS_ENABLE_DEMO_TOOLS=1` for native demos and `HARNESS_MCP_DEMO_ENABLED=1` for the bundled MCP server.

The harness UI and API are open and have no authentication or authorization. Anyone who can reach the service can view stored data, run agents, and approve tool actions. Keep it on a trusted interface or network. The Inference Lab gateway still requires its own client key.

`GET /health/live` reports that the HTTP process is responding. `GET /health/ready` checks startup state and database connectivity; it does not verify the gateway or MCP server.

SQLite uses WAL mode, full synchronous writes, and a five-second busy timeout. Run one server process per database, with the database and its WAL files on a persistent local filesystem. `HARNESS_MAX_CONCURRENT_RUNS` controls execution concurrency (default 4). Background runs are recorded as queued before execution; queued runs are started after a restart. On shutdown the server waits up to `HARNESS_SHUTDOWN_GRACE_SECONDS` (default 10) for background tasks, then cancels them. Runs interrupted after execution starts are not resumed.

To create a consistent online backup without overwriting an existing file:

```sh
uv run python -m agent_harness.storage.backup /secure/backups/harness.db
```

The command reads `HARNESS_DATABASE_URL`. Protect backup files as sensitive data and test restoring them. A container definition is provided in `Dockerfile`; mount persistent storage at `/data`, provide the required environment variables as secrets, and use a trusted TLS proxy for non-local access.

## Companies and missions

Open **Companies** to create a workspace and enter its charter. Add departments and agents with an Inference Lab model ID, then launch a mission with up to 12 tasks. Assign each task to a company agent, enter acceptance criteria, and list any prerequisite task keys. The mission board shows task status, work products, and run traces.

Missions execute one task at a time per company mission. The scheduler passes prerequisite work products to each task and stops the mission if a task fails or is interrupted. Completed work products are available for review against the supplied criteria. Company missions generate internal work products without tools. This local interface has no tenancy authorization for shared deployments.

Schema version 1 databases upgrade in place when the server restarts.

## What you can explore

- Reusable agents, conversations, streaming responses, and persisted run traces.
- Native tools, a local MCP server, approvals, timeouts, and isolated demo workers.
- Context budgets, tool-result previews, and task-aware summarization.
- Single-level agent delegation and parent/child traces.
- Evaluation datasets, assertions, and side-by-side comparisons.

The **Evaluations** view includes sample datasets. A model's tool-calling behavior and evaluation results may vary between runs.

## Tests

```sh
uv run pytest
```

For architecture, execution flows, configuration, and limitations, see [design/hld.md](design/hld.md).

The Python package separates HTTP and lifecycle code (`api`), execution (`core`), database access (`storage`), the model gateway (`adapters`), and tool integrations (`tools`).

This service is being hardened for a single-instance internal deployment. Stored traces can contain prompts, tool arguments, and results. Execution is not yet durable across restarts; it is not production-ready.
