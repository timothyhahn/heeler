# Pi integration

The installed Pi binding connects directly to Heeler's native MCP executable and
provides the manual `heeler-lead` skill. See [INSTALL.md](../../INSTALL.md) for
setup and updates.

## Ordinary messages to busy workers

Inside herdr, `heeler-messages.ts` registers a receiver only after native metadata
matches that Pi conversation. If launch metadata omits `HERDR_SESSION`, Rust resolves
the native server's explicitly marked default and still verifies the conversation;
it never guesses from focus. It uses stock Pi's public follow-up API, not terminal
input or a patched core. Discovery alone starts no model turn and assigns no role.
The receiver is independent of automatic MCP registration and the attention watcher.
If using Pi resource filters, keep `extensions/heeler-messages.ts` enabled on workers.

`agent_prompt` queues messages for registered receivers, busy or idle. Its receipt
contains `receiver_id` and `message_id`; **queued is not delivered or completed**.
Inspect pending headers with `agent_message_list` and the full record with
`agent_message_get`. Delivery waits for Pi's public idle state, including compaction
and tree navigation, and is acknowledged only after a matching custom message is
present in that conversation's session entries. Messages remain bound to that
conversation and are never adopted by a replacement or fork.

Use `heeler_message_receiver` in the receiving conversation to inspect, start or
stop it. For a custom MCP profile, start with the actual `store_dir` returned by
Heeler's `attention_list`; do not guess it. Explicit stop survives same-session
reload. Shutdown leaves pending messages waiting for that receiver to return.
An expired receiver lease is reported as offline; accepting a durable queue write
does not guarantee that Pi is currently running.

Cancel a still-queued message with its latest revision and `agent_message_cancel`.
An interrupted claim or fire-and-forget send can remain **uncertain**. Recovery
checks persisted session entries; it never resends merely because a receipt is
missing. After deliberate conversation inspection, `agent_message_reconcile`
records an operator observation and unblocks later messages without sending the
old one. This is distinct from a companion delivery receipt. All terminal records
retain their original text. Nothing approves dialogs or interrupts a turn.

Without a matching receiver, `agent_prompt` retains settled native sending and
honestly refuses busy workers. Native option-shaped text restrictions still apply
there, not to queued Pi messages. Assignment dispatch remains its separate
prepared/submitted handoff protocol; it is not silently routed through this inbox.

Queues are bounded to 64 pending messages per receiver, 2,048 overall and a 16 MiB
mailbox document. Delivery uses receiver-specific wake hints with five-second
polling recovery; there is no extra server, scheduler or automatic native retry.

## Attention in the selected conversation

Use `heeler_attention_watch` with the actual `store_dir` from Heeler's
`attention_list`. A project lead explicitly lists its workstreams; a lead
responsible for the entire store can explicitly opt into `global: true`.
For example, these are separate `start` calls in separate Pi conversations:

```json
{"action":"start","state_dir":"/path/to/store","workstream_ids":["project-build","project-release"]}
{"action":"start","state_dir":"/path/to/store","workstream_ids":["other-project"]}
{"action":"start","state_dir":"/path/to/store","global":true}
```

`workstream_id` still works for a single workstream. `status` shows the effective
scope and whether a delivery is pending. The scope is a notification filter,
not access control or a claim of ownership. Workspace location is not used:
workstreams can move or span workspaces. Subscriptions may overlap deliberately.

The watcher queues an ordinary follow-up with handoff IDs, not raw report text
or a manufactured user message. Delivery waits for Pi idle, including compaction
and tree navigation. No watcher or model turn starts on installation.

A worker waiting for clarification can watch its own assignment and exact
question ID. An answer already present is returned immediately; a later answer
wakes that conversation and stops its one-question watch. Lead watches remain
active until stopped. File notifications are backed by a five-second read so a
missed filesystem event does not lose a durable question or result. Unrelated
store revisions do not trigger follow-ups.

A successful `start` replaces the whole subscription. Read its returned snapshot:
existing items in newly added scope are shown there, not sent as follow-ups.
Still-current unread changes in retained scope stay pending; removed scope is
not delivered. Lead notices are rechecked against the store before sending. A
notice already submitted to Pi cannot be recalled.

Selection is stored in the conversation's tool result. Reload/resume of the same
session restores it and reconciles against the starting snapshot and notices
persisted on that branch. A fork/new conversation does not inherit ownership.
Shutdown closes timers and pending readers. A terminal marker paired with its matching
persisted conversation notice keeps a delivered worker answer or failed watch
stopped across reload. Fire-and-forget submission alone does not close recovery;
an undelivered notice remains recoverable from the durable inbox. Observation
errors stop the watch and are reported; they do not create a replacement channel
or retry native actions. If the store revision regresses below the watch's saved
starting point or a delivered notice, reconcile the store before starting a new
watch. Explicitly start a new watch to rearm after completion or failure.

This extension is separate from `extensions/heeler.ts`, so an existing MCP
adapter can keep it while disabling unused automatic MCP registration. Harnesses
without this adapter can use `attention_list` and bounded `attention_wait`.
Neither provides unattended scheduling, worker interruption or dialog approval.

## Optional worker model controls

`model-controls.ts` lets a worker inspect and change its own Pi model when a task
calls for it. Normal Heeler coordination does not need model switching, so these
tools are not loaded by the package. They use Pi's public APIs and leave its
authentication, thinking adjustments and model-change hooks in charge.

To try it for one Pi invocation without saving configuration:

```sh
pi --extension /absolute/path/to/heeler/integrations/pi/model-controls.ts
```

It adds two tools to **that Pi session**:

- `heeler_model_inspect`: current model identifiers and thinking level; no catalog
  refresh or authentication check.
- `heeler_model_select`: exact `provider` and `model_id`, passed to Pi's normal
  model setter. The result separates whether Pi accepted the request from the
  subsequently observed model. Saved defaults are not changed by that API.

Example request to that worker: “Select model `<model-id>` from `<provider>`
using `heeler_model_select`, then report the current model.”

These are worker tools, not new Heeler MCP endpoints. A lead can ask the worker
through an ordinary handoff; the reply is a worker report, not a direct control
receipt. This extension starts no server and does not attach to other sessions.
It does not retry changes. Cancellation after Pi's setter starts cannot guarantee
that the change was prevented.

Reload is not exposed: stock Pi keeps reload in command contexts. Use Pi's normal
`/reload` command rather than retaining a command context or patching Pi.

## Tests

The unit tests use fake Pi callbacks and Pi's pure TypeBox dependency. Point them
at an existing stock Pi package; they do not load a runtime or contact a provider:

```sh
PI_PACKAGE_JSON=/absolute/path/to/pi-coding-agent/package.json \
  node --test tests/pi_model_controls.test.mjs
```

The adapter is type-checked against stock Pi 1.4.0. No Pi source patch is included.
