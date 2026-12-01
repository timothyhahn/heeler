# Pi integration

The installed Pi binding connects directly to Heeler's native MCP executable and
provides the manual `heeler-lead` skill. See [INSTALL.md](../../INSTALL.md) for
setup and updates.

## Attention in the selected conversation

The package also exposes `heeler_attention_watch`. The selected lead can enable
it using the actual store directory returned by Heeler's `attention_list` tool.
It observes durable coordination changes and queues a normal Pi follow-up with
handoff IDs—not raw report text or a manufactured user message. Delivery waits
for Pi's public idle state, including compaction and tree navigation. The agent reads
the handoff before acting. No watcher or model turn starts on installation.

A worker waiting for clarification can watch its own assignment and exact
question ID. An answer already present is returned immediately; a later answer
wakes that conversation and stops its one-question watch. Lead watches remain
active until stopped. File notifications are backed by a five-second read so a
missed filesystem event does not lose a durable question or result.

Selection is stored in the conversation's tool result. Reload/resume of the same
session restores it; a fork/new conversation does not inherit ownership. Shutdown
closes timers and pending readers. A terminal marker paired with its matching
persisted conversation notice keeps a delivered worker answer or failed watch
stopped across reload. Fire-and-forget submission alone does not close recovery;
an undelivered notice remains recoverable from the durable inbox. Observation errors stop the
watch and are reported; they do not create a replacement channel or retry native
actions. Explicitly start a new watch to rearm after completion or failure.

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
