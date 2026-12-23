# Agent Harness: High-Level Design

## Purpose and scope

The harness is an inspectable runtime for learning how agents execute. An agent is a reusable configuration; a run executes one task using that configuration, a model, and permitted tools. The harness records the decisions and outcomes so they can be examined and evaluated.

The current implementation is a single-process Python application being hardened for an internal single-instance deployment. It integrates with the Inference Lab gateway through an OpenAI-compatible API and uses SQLite for persistence. It is not a hosted multi-tenant agent platform.

## Architecture

```mermaid
flowchart TB
    User["User"] --> UI["Web UI"]
    UI --> API["FastAPI server"]
    API --> Runtime["Agent runtime"]
    API --> DB[("SQLite")]
    Runtime --> DB
    Runtime --> Gateway["Inference Lab gateway"]
    Gateway --> Model["Model server"]
    Runtime --> Tools["Tool execution"]
    Tools --> Native["Native tools"]
    Tools --> MCP["Local MCP server"]
    Tools --> Worker["Isolated workers"]
```

| Component | Responsibility |
|---|---|
| Web UI | Manage agents and conversations, run tasks, inspect traces and approvals, and compare evaluations. |
| FastAPI server | Expose the API, persist records, manage background tasks, and stream run events. |
| Agent runtime | Assemble context, drive the model/tool loop, enforce limits and approvals, and emit events. |
| Gateway adapter | Send chat requests to Inference Lab and assemble streamed model responses. |
| Tool adapters | Validate and invoke native tools, the fixed local MCP server, isolated workers, and delegation tools. |
| SQLite | Store agent resources, runs, messages, checkpoints, events, approvals, and evaluation results. |

The server uses SQLAlchemy's async SQLite driver, WAL mode, full synchronous writes, and a five-second busy timeout. The demo ticket tools use a separate SQLite file. A file lock limits ownership of the harness database to one server process. A new database is initialized with a schema version; unversioned existing databases and unsupported versions are rejected without modification. An online SQLite backup command creates a separate integrity-checked file without overwriting an existing destination.

The Python package is divided into `api` (HTTP and lifecycle), `core` (execution and evaluation), `storage` (database and recovery primitives), `adapters` (model gateway), and `tools` (native and MCP integrations). The API module still coordinates several application workflows; package boundaries alone do not provide isolation or durable execution.

## Main entities

| Entity | Meaning |
|---|---|
| Agent | Named, reusable definition containing the model, instructions, tool permissions, delegates, context settings, and execution limits. |
| Conversation | A sequence of turns using an agent snapshot captured when the conversation is created. |
| Run | One task or conversation turn, with its agent snapshot, prompt, status, answer, and error. |
| Event | An ordered, durable record of execution, such as `model.started`, `tool.completed`, or `context.compacted`. |
| Checkpoint | The latest recorded execution phase and associated state for a run. It supports interruption reporting, not automatic resumption. |
| Approval | A pending or decided request to execute a side-effecting tool. |
| Delegation | A link between a parent run and a child run, including the selected agent and tool-call ID. |
| Evaluation dataset and report | Scenarios with assertions, and the snapshots, runs, checks, and metrics from evaluating an agent. |

Updating an agent affects new standalone runs and new conversations. Existing conversations keep their original coordinator configuration. Delegates are resolved for each new parent run; evaluations capture their delegate definitions when the report starts.

## Run execution

```mermaid
sequenceDiagram
    participant U as User
    participant A as API
    participant H as Runtime
    participant M as Gateway/model
    participant T as Tool
    participant D as SQLite
    U->>A: Start run
    A->>D: Save run and agent snapshot
    A->>H: Execute task
    loop Until answer or limit
        H->>D: Record context and model events
        H->>M: Send messages and allowed tools
        M-->>H: Answer or tool calls
        opt Tool calls
            H->>H: Validate calls and permissions
            H->>T: Execute approved tool
            T-->>H: Result or error
            H->>D: Record outcome and checkpoint
        end
    end
    H->>D: Save terminal status
    A-->>U: Result and trace
```

The runtime sends instructions, the current prompt, eligible conversation history, and only the tools allowed for that agent. It validates model responses and tool arguments before execution. Tool calls are executed sequentially; their results are added to the model context for the next call. Validation and permission errors can be returned to the model, while model, run, and tool timeouts terminate the run.

Runs have bounded model-call counts and run, model, and tool timeouts. A model response containing an unparsed Qwen-style tool-call block is rejected rather than executed as a tool call. Model output deltas are provisional until the response completes; broken or truncated streams are not treated as completed answers.

## Context management

The input budget is the configured context window minus the output-token reserve. Before a model call, the harness estimates the size of messages and tool schemas using serialized UTF-8 bytes and framing. This is a heuristic, not a tokenizer or a discovered model limit. The model server may enforce a different limit.

The context builder retains system instructions, the current turn, and the newest contiguous completed conversation turns that fit. Earlier turns are omitted as whole groups. Required context that does not fit fails with `CONTEXT_TOO_LARGE`.

Agents can select one of three policies:

| Policy | Behavior |
|---|---|
| `off` | Retain tool results in full within the selected context. |
| `tool_results` | Replace eligible completed tool results with a bounded preview when the threshold is exceeded. |
| `task_summary` | Use the agent's model to summarize eligible completed tool results against the current task. |

Compaction modifies the model's context view, not stored original messages or tool results. It preserves assistant tool calls and their matching result messages; incomplete call groups are not compacted. Events record the size estimates and compaction decisions.

A summary has its own configured input window, output limit, model-call limit, timeout, and trace events. Summaries are cached within a run. An oversized summary request, model failure, or summary that does not reduce context fails explicitly; there is no silent preview fallback or chunking. Summaries can omit or invent facts and may be affected by instructions in tool output. Original results and summaries remain visible in the trace.

## Tools, approvals, and cancellation

| Tool type | Execution and limits |
|---|---|
| Native | Runs in an application worker thread. Stopping the wait does not stop the thread. |
| MCP demo | Runs in a fixed local MCP server over stdio; tools are discovered and classified at startup. A timeout does not prove the remote operation stopped. |
| Isolated demo | Runs a fixed application-owned operation in a subprocess. A stop request is followed by a bounded wait and forced termination if needed. |
| Delegation | Starts a child agent run and returns its outcome to the coordinator. |

Only configured tools may be called. Side-effecting tools require approval before invocation. The request and decision are persisted; approval wait time counts against the run deadline. Evaluation mode automatically rejects side effects, including in child runs. Simulated ticket tools use a harness-generated idempotency key, but the harness does not automatically retry or reconcile outcomes.

Stopping a worker does not roll back a side effect that may already have occurred. The harness reports interrupted side-effecting tool outcomes as unknown. Isolated subprocesses control lifecycle; they are not a security sandbox. Background runs started in the server process can be cancelled via the UI or `POST /runs/{id}/cancel`. Evaluation and child runs do not have independent cancellation through that endpoint.

## Delegation

A coordinator can delegate to explicitly selected agent resources through generated tool definitions. The child receives the delegated task and uses its own model, instructions, tools, context settings, and limits. It does not receive the parent's conversation history. The child's deadline is bounded by the parent's remaining time.

The harness links parent and child runs and exposes their traces and child approvals in the UI. Delegations are sequential and bounded by the coordinator's limit. Nested delegation is disabled. Children do not share a global token or cost budget with their parent. Unknown child tool outcomes fail the parent rather than triggering an automatic retry.

## Persistence and recovery

Events and checkpoints are committed during execution. The UI retrieves a run snapshot and follows committed events through server-sent events; the stream supports a cursor and reconnects. SQLite remains the source of truth. A conversation permits one active run at a time; only completed turns are included in subsequent conversation context.

Background runs are persisted in `queued` state before execution. The single server limits concurrent execution and starts queued runs again after restart. On startup, the server marks already running or approval-waiting runs as interrupted, releases their conversation claims, expires pending approvals, and marks running evaluations as interrupted. Checkpoints help identify tool outcomes that may be unknown. No model or tool call from an interrupted run is replayed, and execution is not automatically resumed. Recovery assumes a single process owning the database; the file lock is not a distributed lease.

## Evaluations

A dataset defines independent scenarios and explicit assertions over status, answers, tool activity, approvals, events, and failure codes. Assertions can inspect the parent or selected activity across the run tree. An evaluation snapshots the agent, dataset, and configured delegates, then executes scenarios in the background with side effects rejected.

Reports contain per-scenario checks, run IDs, elapsed time, parent/child model-call counts, context estimates, compaction and summary-call metrics, and reported token usage when available. Parent elapsed time already includes child execution. The UI compares reports and flags different dataset snapshots. Evaluations use real model calls and are nondeterministic; a passing dataset is not a guarantee of general correctness.

## API overview

| Area | Endpoints |
|---|---|
| Tools | `GET /tools` |
| Agents | `GET/POST /agents`, `GET/PUT /agents/{id}`, `POST /agents/{id}/runs` |
| Conversations | `POST /agents/{id}/conversations`, `GET /conversations/{id}`, `POST /conversations/{id}/runs` |
| Runs | `POST /runs`, `GET /runs`, `GET /runs/{id}`, `POST /runs/{id}/cancel` |
| Events and approvals | `GET /runs/{id}/events/stream`, `POST /runs/{id}/approvals/{approval_id}` |
| Evaluations | `GET/POST /evaluation-datasets`, `PUT /evaluation-datasets/{id}`, `GET/POST /evaluations`, `GET /evaluations/{id}` |

Run-creation endpoints support `?background=true` where applicable. The UI uses background runs for interactive approvals and live updates.

## Access and operational boundaries

- The UI, API, and event stream are open without authentication or authorization. Anyone who can reach the service can access run data and approve tool actions. Deploy only on a trusted interface or network.
- Tool output, prompts, messages, and summaries are stored without redaction.
- Schema version 2 adds company and mission tables and upgrades version 1 databases in place. Unversioned databases require explicit migration. There is no automatic replay, automatic run resumption, or durable cancellation.
- Local file locking and SQLite are intended for a single server process, not distributed coordination.
- Context and tool support settings are manually configured and are not guarantees of model behavior.
- Shutdown waits a bounded grace period for background tasks, then cancels remaining tasks. Interrupted work is not resumed automatically.
