# Agent harness

An independent Python runtime that uses the Inference Lab gateway. This first
vertical slice focuses on the model/tool loop and persisted run outcomes.

## Run locally

Prerequisites: Python 3.12+, `uv`, a running Inference Lab gateway, a gateway
client key, and a permitted model. Tool calling also requires support from the
selected upstream model/runtime; forwarding the request alone does not guarantee it.

```sh
cd agent-harness
uv sync
export INFERENCE_API_KEY='<gateway-client-key>'
export INFERENCE_BASE_URL='http://127.0.0.1:8081/v1'
uv run uvicorn agent_harness.app:app --port 8090
```

Open http://127.0.0.1:8090, create an agent under **Agents**, and select it in
the Playground to run a task and inspect the trace. Restart the server after updating the code.

Create a run (replace `qwen-demo` with an allowed model):

```sh
curl -s http://127.0.0.1:8090/runs -H 'Content-Type: application/json' -d '{
  "agent": {"name":"demo", "model":"qwen-demo", "instructions":"Help the user.", "tools":["echo"], "max_model_calls":8},
  "prompt":"Use the echo tool to repeat hello."
}'
```

`GET /runs` lists recent runs. `GET /runs/{id}` returns the stored result,
messages, approvals, and ordered execution events. `POST /runs` is synchronous
by default. Add `?background=true` to receive the run ID immediately and poll
its state; do this for runs that may need approval. SQLite defaults to
`./harness.db`; override with `HARNESS_DATABASE_URL` using an async SQLAlchemy
URL. Run tests with `uv run pytest`.

## Execution semantics

The harness sends agent instructions, user input, and only the configured tool
schemas to the gateway. It validates tool arguments, executes permitted tools,
and appends each tool result before the next model call. Model calls are bounded
by `max_model_calls`. Tool execution is sequential. Tool errors are returned to
the model. Events are committed during execution, so a failed run retains the
events recorded before the failure. Runs created before events were introduced
have no event history. The UI follows run events over SSE; evaluation reports
still use polling. Model text is streamed in provisional batches.

This is a learning slice, not a production service: it has no API authentication,
schema migrations or automatic run resumption. Local tools run
in-process with application privileges; do not expose this service to untrusted clients. Persisted prompts,
tool arguments, results, and errors may contain sensitive data. The sample echo tool is
for inspecting the execution loop, not a sandbox.

## Execution limits and failure semantics

Agent definitions accept `run_timeout_seconds` (default 60),
`model_timeout_seconds` (30), and `tool_timeout_seconds` (5). These are positive
seconds; the run deadline bounds the execution loop including event writes.
The API and failed events expose a failure code, model step, and tool when
available. Validation and permission errors are returned to the model so it
can recover. Model timeouts, run timeouts, and tool timeouts end the run.

Native tools run in worker threads. A timeout or cancellation stops waiting but
cannot stop the thread. A timeout during a tool marks its outcome unknown; do not
assume a side effect did not occur or retry it blindly. This prototype does not
provide durable cancellation or automatic reconciliation.
Run events and tool arguments and results are persisted without redaction.

### Isolated demo tools

Two application-owned tools use one subprocess per invocation:

- `isolated_slow` waits for `seconds` (0–30) and returns `slow task finished`.
- `isolated_ticket` creates a simulated ticket, with `seconds`, `title`,
  `description`, and `commit_at` (`before` or `after` the wait). It requires
  approval and uses the same local demo ticket database and idempotency key as
  `demo__create_ticket`. Evaluations automatically reject it before launch.

Trace events `tool.worker.queued`, `tool.worker.running`, and
`tool.worker.stopped` identify subprocess lifecycle and termination method.
On timeout or cancellation, the harness requests cooperative termination, waits
up to 0.5 seconds, and sends a kill signal if the worker is still alive; it
waits for process exit. A read-only isolated worker that has stopped has no
unknown side-effect outcome. An interrupted ticket remains outcome unknown even
if its process stopped: it may already have committed. Check the database before
retrying. Process isolation controls lifecycle; it is not a security sandbox.
MCP and regular native tools retain their own timeout semantics.

To try the **Isolated tool lifecycle** evaluation, give an agent only
`isolated_slow`, set tool timeout to `1` second, and run the dataset. The first
scenario should complete; the second waits 3 seconds and should fail with
`TOOL_TIMEOUT` after its worker stops. Models may choose incorrect arguments.
For interactive cancellation, start a background Playground run requesting
`isolated_slow` for 10 seconds, wait for `tool.worker.running`, and select
**Cancel run**. The cancel API supports active background runs in this process;
it does not independently cancel an evaluation or child run. Cancellation is
not durable across process restart.

## Conversations

The UI creates a conversation for the selected agent on first submission. Continue
with a follow-up, select an earlier conversation, or choose **New conversation**
to start fresh. Each conversation retains the agent configuration from when it
started; editing the saved agent applies to new conversations and standalone runs.
Previous conversations and standalone runs remain available. The API supports:

```sh
curl -s http://127.0.0.1:8090/conversations \
  -H 'Content-Type: application/json' \
  -d '{"agent":{"name":"demo","model":"qwen-2-5-0-5b-vllm","instructions":"Help the user.","tools":["echo"]}}'
# Use the returned id in both URLs:
curl -s http://127.0.0.1:8090/conversations/CONVERSATION_ID/runs \
  -H 'Content-Type: application/json' -d '{"prompt":"Use echo to repeat hello."}'
curl -s http://127.0.0.1:8090/conversations/CONVERSATION_ID
```

Only messages from completed turns are included in later model requests. Each
completed turn stores its own messages; instructions are inserted once, from
the fixed agent definition. Failed turns remain visible in the run history but
are excluded from future context. The conversation endpoint returns ordered
runs; `/runs/{id}` returns that run's events. Existing standalone runs remain
accessible via `/runs`.

SQLite atomically claims each conversation; another concurrent request receives
HTTP 409. On startup, interrupted runs are marked and their conversation claims
released as described below. A failed or timed-out tool could still have side
effects even though its messages are excluded from future context.
Context is budgeted and older complete turns may be omitted as described below.

## Reusable agents

Create and edit persistent definitions via `POST /agents`, `GET /agents`,
`GET /agents/{id}`, and `PUT /agents/{id}`. Start a standalone execution with
`POST /agents/{id}/runs` and `{ "prompt": "..." }`, or start a conversation
with `POST /agents/{id}/conversations`. Runs retain an agent snapshot and
resource ID so changes to an agent do not alter execution history. The original
inline agent and conversation APIs remain supported.

## Model response validation

The harness validates the structure of all tool calls before executing any of
those calls. It rejects a bare Qwen-style `<tool_call>` block when tools are
available with `UNPARSED_TOOL_CALL` and records the original text in the
`model.failed` event. It does not parse or execute that text. Failed turns are
not added to later conversation context. Ordinary explanations and fenced
examples are accepted. Detection is deliberately limited to responses beginning
with `<tool_call>`; other provider-specific formats are not detected.

Run deterministic manual checks without a model server:

```sh
uv run python scripts/check_responses.py
```

This exercises structured calls, invalid arguments, unparsed text, and an
ordinary explanation. Run the full automated suite with `uv run pytest`.

## Context budget

Each agent has `context_window_tokens` (default 4096). Set it to the configured
model context limit; the harness does not discover that limit from the gateway.
The harness reserves `max_output_tokens` (default 256), sends that same limit
to the gateway, and estimates the remaining input using serialized UTF-8 byte count plus fixed
framing. This is a conservative heuristic for many inputs, not tokenization:
it can overestimate heavily and cannot guarantee that a model's tokenizer and
chat template fit. Model servers may enforce different or lower limits.

Before every model call, the builder includes the system instructions, tool
schemas, the entire current turn, and the newest contiguous completed turns
that fit. Earlier turns are omitted as whole groups. It never truncates a
current tool result or splits a tool call from its result. The `context.built`
event shows the estimated input, input budget, output reserve, and included and
omitted turn counts. If required context does not fit, a `context.failed` event
and `CONTEXT_TOO_LARGE` failure are recorded before the model call. A tool may
already have executed if its result caused the current turn to exceed the
budget; the harness does not retry or roll it back. Stored history is unchanged.

Agents can opt into `context_compaction: "tool_results"` (default `"off"`).
When the estimated full context exceeds `compaction_threshold` (default 0.8)
of the input budget, the harness shortens completed tool results, oldest first,
to `compaction_preview_chars` characters (default 256), until it reaches the
threshold or runs out of eligible results. This deterministic preview can lose
important information; it is not a semantic summary. It preserves system and
user messages, assistant calls, tool result message IDs and complete call/result
groups. An incomplete tool-call group is never compacted. The original messages,
tool outputs and checkpoints remain unchanged; compaction applies to the model
request only. If the required context still does not fit, the run fails as before.
Each `context.compacted` event records before/after estimates and result sizes;
`context.built` includes per-message and tool schema byte sizes.

The `task_summary` policy uses the same model to summarize each eligible tool
result against the current task. It never sends tools to the summarizer. Set
`summary_context_window_tokens` (default 8192), `summary_max_output_tokens`
(256), and `max_summary_calls` (8) per agent. The summary window is a manually
configured estimate and must be verified against the model deployment; it does
not change that model's actual limit. Summaries are cached during the run and
are never substituted into stored original messages. The summarizer treats tool
output as untrusted data, but models may still follow injected instructions or
omit or invent facts. Summaries and tool outputs are retained in trace events.

Summary calls have their own limit, use the model timeout, and count toward the
overall run deadline. Calls, latency, and any reported token usage are shown
separately in evaluations. If a summary request exceeds its configured input
budget, fails, or does not reduce the context, the run fails explicitly; no
preview fallback or chunking is performed. A result may still exceed the agent
budget after summarization. Context estimates are byte-based, not token counts.

To compare policies, create two otherwise identical agents using the
`demo__context_document` tool and a context window of 4096, leaving compaction
off for one and enabling it for the other. Run both on the **Context compaction**
evaluation dataset and compare their reports. Add a third agent using
`task_summary`, with a summary context window large enough for the full tool
result and supported by your model, to compare the quality and cost of summaries.
The tool returns a long document
with a code at the end, deliberately exposing information loss when only the
prefix is retained. Model decisions vary, and the byte estimate is not a token
count. The report shows estimated input totals and any server-reported token
usage; partial or missing usage is identified by the reported-call count.

## Model capability source and usage

Inference Lab's public `/v1/models` currently provides model IDs, not context
limits or tool support. Each agent therefore supplies a manually configured,
unverified context window and a `tool_support` value: `unknown`, `supported`,
or `unsupported`. Unsupported models cannot have tools configured. These are
user declarations, not detection; check the actual deployment, especially when
a gateway route or alias can target multiple models. Existing conversations
keep the agent settings captured when they were created.

When the server includes usage, `model.completed` records actual reported prompt
and completion tokens, alongside the byte-based input estimate and its delta
from the reported prompt tokens. These values are retrospective, not a tokenizer
that can predict the next request. The server may omit usage. A `length` finish
reason fails with `MODEL_OUTPUT_TRUNCATED`; it can reflect an output or context
limit. The harness does not infer which limit caused it.

## Local MCP tools

The harness starts its bundled demo MCP server over stdio at startup and
connects with the official MCP Python SDK. `GET /tools` lists the discovered
tools and any startup warning. The UI's agent editor lists native and MCP tools;
select each tool the agent may use and save the agent. The demo exposes:

- `demo__uppercase`: convert a string to uppercase.
- `demo__word_count`: count whitespace-separated words.
- `demo__context_document`: return a long document for compaction experiments.

Start a new conversation after changing an agent's tools; existing conversations
keep their original settings. For a manual test, create or edit an agent to
allow `demo__uppercase`, then ask: `Use the uppercase tool to convert "hello".`
The execution trace should show `tool.started` and `tool.completed` with source
`mcp:demo`, the namespaced tool name, and duration. Model decisions vary.

Tool names are prefixed with `demo__` so they cannot collide with native names.
The harness validates JSON arguments against the discovered schema and refuses
calls not allowed by the agent. MCP error results and disconnections become tool
errors; a tool timeout ends the run with an unknown outcome because cancellation
does not prove remote execution stopped. Full tool output is subject to the
existing context budget and is persisted in run events.

Discovery happens once at startup; restart the harness to reconnect or refresh.
If startup fails, `/tools` reports a warning and native tools remain available.
The demo process is a fixed application-owned command; agent users cannot supply
an executable. It is not sandboxed and inherits the SDK's default environment.
Set `HARNESS_MCP_DEMO_ENABLED=0` to disable it. Remote MCP, authentication,
pagination, automatic reconnect, dynamic tool updates, and arbitrary server
configuration are not implemented in this first integration.

## Checkpoints and crash recovery

The runtime commits an execution event and a SQLite checkpoint in one transaction
before a model or tool call and after a model response or tool result. A checkpoint
records the phase, step, relevant tool call, and message state. `GET /runs/{id}`
returns it for inspection; checkpoints may contain prompts and tool data.

On startup, the harness marks runs left `running` as `interrupted`, records a
`run.interrupted` event, and releases their conversation claims. A tool-start
checkpoint without a recorded result is reported as an unknown outcome.
Completed tool results and prior unresolved tool errors remain distinguishable.
Runs from an older version without checkpoints are treated conservatively as
unknown. No model or tool call is replayed, and incomplete turns are excluded
from later context. Check external side effects before trying again.

Recovery is intentionally single-process. A file lock beside the SQLite database
prevents another updated harness process from sharing it; do not run older
versions or multiple workers against the database. The lock is not a distributed
lease and is unsuitable for network filesystems or multiple hosts. Recovery does
not provide automatic resumption, idempotency, or reconciliation, and SQLite URI
databases are not supported. Start with the normal single-worker Uvicorn command.

Test real process crashes at model and tool boundaries with:

```sh
uv run pytest tests/test_recovery.py
```

## Approvals and simulated idempotent tickets

The fixed demo MCP server exposes `demo__create_ticket`. It writes a simulated
ticket to a local SQLite file (`demo-tickets.db`, or `HARNESS_DEMO_TICKET_DB`),
not Jira. It is classified as side-effecting and always requires approval; the
other bundled tools are read-only. Unclassified demo tools are not registered.

The harness validates the arguments, records a pending approval and checkpoint,
and the UI displays the exact tool and arguments. Approve or reject within the
agent's overall run timeout (60 seconds by default); waiting counts toward that
timeout. A rejection returns a tool error to the model. Expired approvals cannot
be approved. On restart, pending approvals expire and the run is interrupted;
no action is replayed. Tool execution failures can have unknown outcomes.

The harness generates an idempotency key tied to the run, step and tool call;
the model cannot supply or change it. The simulated ticket service stores the
key with the payload and returns the original ticket for an identical replay;
reusing a key with a different payload is rejected. There is no automatic retry.
A real external service must implement its own idempotency semantics.

API clients can start a conversation run with `?background=true`, poll
`GET /runs/{id}` for `awaiting_approval`, then `POST
/runs/{id}/approvals/{approval_id}` with `{"decision":"approve"}` or
`{"decision":"reject"}`. This local prototype has no authentication or
authorization for approval decisions and is not suitable for deployment to
untrusted networks.

## Agent evaluations

Use the **Direct vs delegated** sample dataset to compare two agents on the same
tasks. Give a direct agent the `demo__uppercase` and `demo__word_count` tools;
give a coordinator a specialist with those tools and instruct it to delegate.
Run an evaluation for each agent against this dataset, then select both reports
in Compare. Each scenario shows pass/fail, elapsed time, total model calls and
child-run count. Open the report to inspect the parent and child traces. Parent
elapsed time already includes child execution; the sum of child durations is a
breakdown, not additional time.

Dataset assertions `expected_tools_anywhere`, `expected_tool_arguments_anywhere`,
and `forbidden_tools_anywhere` inspect the parent and all descendants. Use
`expected_child_agents` (agent names) or `expected_child_tools` when delegation
itself is required. Existing `expected_tools`, `expected_tool_arguments`,
`expected_approvals`, and `forbidden_tools` apply only to the parent. Model-call
counts include started calls, including failed calls. Evaluation reports snapshot
the coordinator and its configured delegates when the report is created.

The Evaluations view has an editable sample dataset, a JSON dataset editor, run
reports, per-scenario assertions, trace links, and side-by-side comparisons.
Enable the sample tools on your agent (`demo__uppercase`, `demo__word_count`,
`demo__create_ticket`) before running the sample dataset. Each scenario starts
an independent run. Side-effecting tool approvals are automatically rejected;
evaluations never approve or invoke those tools. The local API itself is not
authenticated, so this is not a security boundary against other local clients.

Datasets can be created with `POST /evaluation-datasets`, updated with
`PUT /evaluation-datasets/{id}`, and listed with `GET /evaluation-datasets`.
A scenario supports `id`, `prompt`, `expected_status`, `expected_tools` (must
complete), `expected_tool_arguments` (argument subset), `expected_approvals`,
`forbidden_tools` (must not start), and case-insensitive `answer_contains`.
At least one behavioral assertion is required; IDs must be unique.

Start a background report with `POST /evaluations` and
`{"agent_id":"...","dataset_id":"..."}`. Poll `GET /evaluations/{id}`.
Each report stores the agent and dataset snapshots, per-case run IDs, assertions,
pass/fail and duration. Comparisons warn if dataset snapshots differ. Reports
interrupted by a process restart are marked interrupted, with no automatic
replay. Agent evaluations use real model calls and are nondeterministic;
passing an assertion does not establish overall correctness. Automated tests
use fake models for repeatable runtime verification.

## Live run events

`GET /runs/{id}/events/stream` streams committed SQLite run events as SSE. Each
`run.event` has a durable numeric event ID. A client can supply `after=<id>`
for an initial cursor; on reconnect the `Last-Event-ID` header takes precedence.
Events after the cursor are replayed in order, and `stream.end` closes the stream
after a terminal run status. Heartbeats keep idle connections open. The UI loads
a snapshot, subscribes after its last event, and refreshes the snapshot when new
events arrive. Browser EventSource reconnects automatically; the UI shows its
connection state and elapsed time while a run is active.

SQLite remains the source of truth. The server checks it periodically for new
events, so delivery is near-live, not an in-memory push bus. This first version
is intended for a local single-process harness; it does not provide
event-retention controls or implement authentication. The stream and
run snapshots can contain prompts and tool data.

## Model response streaming

The gateway adapter requests a streaming chat completion and records text in
`model.delta` events in batches. The UI labels those batches provisional and
reconstructs them from persisted events after reconnecting. Text can appear
before a tool call and is not a final answer until the run completes. If a
stream fails, times out, or is truncated, received batches remain in the run
trace and are excluded from future conversation context. A process crash can
lose the last unflushed batch. Events and text are persisted without redaction.

Tool-call fragments are assembled by index. The harness requires a valid
finish reason and the SSE `[DONE]` sentinel before processing any tool call;
a missing sentinel or broken stream fails with `MODEL_STREAM_INTERRUPTED`.
Completed tool calls still go through argument validation, permissions, and
approval. The adapter does not automatically retry interrupted streams.
Streaming usage metrics are recorded only if the server sends them; this
implementation does not request optional usage chunks from every provider.

## Agent delegation

Create a specialist agent and describe its purpose. In the coordinator's agent
editor, select it under **Allowed delegates** and set the maximum delegations.
Start a new conversation for the updated coordinator. The model may request a
namespaced delegation tool; the harness starts a child run with the specialist's
instructions, model and allowed tools, then returns its result to the coordinator.
Only explicitly selected agents are registered as delegation tools. A delegate's
own delegate settings are disabled inside the child, so nested delegation and
cycles cannot run. Delegations are sequential and limited per parent run.

Child runs receive only the delegated task, not the parent's conversation
history. Child definitions are read and snapshotted at the start of each parent
run; an existing conversation retains its coordinator settings but uses the
then-current specialist definitions for a new run. Each child is linked to its
parent in `GET /runs/{id}` and the UI. Its tools keep their own permissions and
approval requirements; pending child approvals are visible from the parent.
Evaluations reject side-effecting child calls just as they do for parent calls.

A child gets no more than the parent's remaining deadline, with a small margin
for recording its result. Delegation does not share a global token or cost
budget; each child has its own per-agent limits. Cancellation cannot guarantee
that a native thread or external MCP operation has stopped. If a child has an
unknown tool outcome, the coordinator fails rather than retrying automatically.
Runs remain single-process and are interrupted, not resumed, after a crash.
