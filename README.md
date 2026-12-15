# Agent Harness

An inspectable Python agent runtime for learning how agent harnesses work. It uses the Inference Lab gateway for model calls and SQLite for local state.

## Run locally

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a running Inference Lab gateway, a gateway client key, and a model that supports structured tool calling.

```sh
cd agent-harness
uv sync
export INFERENCE_API_KEY='<gateway-client-key>'
export INFERENCE_BASE_URL='http://127.0.0.1:8081/v1'
uv run uvicorn agent_harness.app:app --port 8090
```

Open [http://127.0.0.1:8090](http://127.0.0.1:8090). Create an agent, select its tools, and run a prompt in the Playground. Use the run trace to inspect model calls, tools, approvals, and context decisions. Restart the server after updating code.

The default database is `./harness.db`. Set `HARNESS_DATABASE_URL` to an async SQLite URL to use another file. The bundled MCP demo server starts automatically; set `HARNESS_MCP_DEMO_ENABLED=0` to disable it.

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

This is a local learning project. It has no API authentication, and its stored traces can contain prompts, tool arguments, and results. Do not expose it to untrusted clients.
