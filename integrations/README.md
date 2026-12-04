# Shared harness integration contract

The 0.4 baseline extends shared MCP/manual-role support to stock Codex and Claude
Code. Native message/wake transports described below remain a separate design,
not a claim that those stronger capabilities are implemented. The lead stays the
user interface; choosing a harness must not mean a different coordination workflow.

## One control plane; thin native adapters

Heeler owns workstreams, assignments, questions/replies, reports, attention,
ordinary-message intent, cancellation and retained history. Keep the same Rust
model and MCP tools across harnesses, and one canonical `heeler://lead` role.
Installation/discovery never assigns that role: the human selects its manual skill.

Each adapter supplies only native resource installation/activation, verified
conversation context, supported message/wake transport, exact receipt evidence,
and lifecycle cleanup. Do not build separate stores or task semantics per harness,
force everything through Pi-shaped callbacks, or add a Heeler-owned agent loop.

Prefer explicit modules/functions for three known harnesses over a general plugin
framework. Share invariants and data, not incidental callback shapes.

## Identity and ownership

Generalize the name `PiIdentity`, not every wire field at once. Its conversation
ID/path is qualified by the existing `AgentTarget.agent`; avoid duplicating that
harness discriminator in two places. Keep the explicit local session, terminal
identity and native conversation pin. IDs are scope markers, not authentication.

SDK context or documented lifecycle payloads are authority for current identity.
A long-lived MCP process's initial environment may be stale after clear/fork/resume.
Verify the current binding at delivery and invalidate previous activations. New
conversations never adopt old queues. Recover moves through stable terminal identity,
not a reused pane alias.

Resolve absent `HERDR_SESSION` through the explicitly marked native default and
validate the conversation; never infer it from focus or a guessed name. Reject
ambiguous context. This corrects the current Pi default-session bootstrap gap too.

Codex additionally needs its native execution owner: queue to the same local server
that owns the inspected thread. A UUID in a different store/server isn't enough.
This is Codex adapter data, not a mandatory generic owner framework. Never delete
writer locks, force resume, take over another runtime or silently select a server.

## Same operations; future transport capabilities

The lead keeps `agent_inspect`, `agent_prompt`, message get/list/cancel/reconcile,
the handoff tools, and attention list/wait. Don't add parallel send tools named
after each harness. Do not change assignment dispatch's prepared/submitted meaning
merely because a new ordinary-message transport exists.

When adding the new transports, inspection should describe three independent
capabilities, plus a short list of verified lifecycle boundaries. This is not yet
a new baseline wire schema:

| Field | Values/meaning |
| --- | --- |
| `ingress` | extension follow-up, native queue, notice-and-fetch, settled native input, or none |
| `wake` | supported, experimental/opt-in, or none |
| `evidence` | host-persisted entry, native queue acceptance, conversation-reported fetch, or none |

These are facts about a version, session mode, activation and owner—not just its
harness name. No single confidence rank: persistence and consumption are different
facts. Declare framing with the transport where relevant: a coordination notice is
not a manufactured human message.

Missing support produces an honest refusal or an explicitly described settled
fallback. Never type into a busy terminal or bypass a known-but-unverified receiver.
Attention remains the same durable inbox; push/wake is optional. Don't invent a
self-context or receiver-control tool until a concrete verified caller path needs it.

## Receipt semantics and future transport liveness

Retain durable intent before effects, stable IDs, bounded FIFO, no automatic resend
after ambiguity, cancellation only before delivery begins, and explicit reconciliation
that never reissues input. Task completion/acceptance stays on the handoff protocol.

Keep these meanings distinct:

- **Queued:** Heeler retains unsent intent.
- **Accepted:** a native transport acknowledged this enqueue/request; not conversation
  delivery. Establish queue durability separately before advertising it.
- **Reported:** a particular conversation fetched this particular message, attributed
  by a documented host callback; not host persistence.
- **Delivered:** preserve Pi's existing matching host-persisted-entry meaning.
- **Uncertain:** the effect might have occurred and no qualifying evidence closes it.
- **Resolved:** an operator deliberately reconciled it, separate from adapter evidence.

An unrelated later turn, idle status or successful hook print is not a receipt.
Native acceptance needs its actual native ID. A reported fetch needs message/attempt
IDs and current conversation identity. Parent inspection must never mark a message
received, so don't turn ordinary `agent_message_get` reads into acknowledgements.

For a future Claude notice-and-fetch path: emit IDs only at a safe turn boundary;
a dedicated worker fetch returns the body; a matching successful `PostToolUse`
callback supplies the current conversation ID and exact fetch result. Only that
reported evidence can release this attempt's FIFO barrier. Without a fetch it stays
uncertain. The MCP server's spawn-time session ID is not attribution authority.

Any store/wire change must preserve IDs, attempts, receipts and complete history.
Specify old-reader/writer behavior and downgrade cautions in `UPGRADING.md` before
activation. No implicit reset or migration through a read.

## Native boundaries and staged scope

### Baseline first

Make supported MCP configuration and explicit manual-role activation coherent in
all three harnesses. Workstreams, handoffs, questions/replies and reports use the
same tools. Attention uses list and bounded wait. Ordinary input uses the existing
settled native path where stronger support is absent; busy refusal is honest.

Use each harness's supported MCP CLI/config and skill conventions. Preserve scope,
existing server definitions, resource choices, model/auth and permission settings.
An installing agent supplies verified executable paths; humans don't fill in JSON.
Plugins are optional packaging, not a prerequisite for the shared control plane.
Do not block this baseline on a new marketplace/discovery mechanism.

Use the native installation's verified executable directly and refresh rendered
bindings on upgrade. No runtime Python discovery shim or separate current-binary
registry. Future plugin packaging must establish a supported discovery/copy/update
path before implementation. Command-generated marketplace sources introduce consent
and update semantics; they are not an assumed shortcut or an automatic updater.

### Add native transports behind the contract

- **Pi:** retain public SDK idle checks and matching persisted custom-message evidence.
  Generalize compatible registration names/flags without unnecessary wire churn.
- **Codex 0.171.0:** pinned source implements `thread/queue/add` and returns a queued-
  submission ID. The CLI creates a fresh client ID. Verify the owner; never add
  automatic resume or retry after ambiguous CLI effects. Do not claim TUI wake or
  consumption from enqueue success. Source is not runtime validation.
- **Claude Code 2.1.335:** baseline needs no Heeler hooks. A later Stop notice plus
  exact-fetch `PostToolUse` attribution can supply reported evidence, not persistence.
  Plugin monitors are experimental, have no documented per-event identity input,
  run outside the sandbox and don't stop on mid-session disable. Their clear/resume
  and busy-turn timing is not established: exclude them from ordinary delivery and
  the baseline. A content-free, conversation-bound `asyncRewake` window is only a
  future opt-in candidate after lifecycle/race validation.

Do not use dangerous development-channel flags, silent headless/background-session
substitution, mid-turn steering, permission approval or a new hosted workflow engine.
A denied operation is not rerouted through another harness.

## Baseline binding export

`heeler [existing global options] export mcp` prints one JSON stdio server definition:

```json
{"command":"/absolute/verified/heeler","args":["--herdr-bin","selected-herdr","--state-dir","/absolute/selected/state"]}
```

It describes that executable and selected native/state scope; it does not read or
write coordination files, contact herdr, inspect credentials, or modify client
configuration. Paths used for the executable and state directory are absolute;
argv remains structured, never a shell command. This export is not installation
verification: use the native install check first. It never exports arbitrary secrets
from a parent's environment.

Clients add only their native envelope or CLI syntax around this definition. Claude
can consume it through its supported MCP JSON configuration/add-json path; Codex
uses the same command/argv in its native MCP configuration. Preserve existing scope,
arguments, environment and unrelated servers; never blindly replace a custom binding
or remove/reinstall a resource package. Installation distinguishes a deliberately
approved update of a stdio server definition from uninstalling a resource package;
any native CLI replacement must be explicit, scoped, field-preserving and honest
about partial effects, never an implicit retry or remote-auth reset.

`export bootstrap` emits the shared manual skill that reads `heeler://lead`; use
that for client skill installation. `export skill` remains the full portable role
for standalone use. Neither is a second Claude/Codex copy of lead policy, and
changing canonical server instructions need not rewrite a client's bootstrap skill.

## Ownership and verification

Parent owns shared Rust/MCP/CLI contracts, migration, canonical role and release
integration. Workers own native resource templates, thin adapters and isolated
callback/protocol fixtures. One writer per worktree. No extra model sessions merely
as tests. Source/manifest validation, captured callbacks and live activation are
separate evidence; never claim one proves another.

## Primary references

- [Codex 0.171.0 queue implementation](https://github.com/openai/codex/blob/rust-v0.171.0/codex-rs/tui/src/session_queue_commands.rs)
- [Codex owner/writer distinction](https://github.com/openai/codex/issues/63991): resolved as differing server ownership, not universal TUI queue failure.
- [Codex plugin packaging](https://developers.openai.com/plugins/build/plugins)
- [Claude hooks](https://code.claude.com/docs/en/hooks.md)
- [Claude components and monitors](https://code.claude.com/docs/en/plugins/components.md#monitors)
- [Claude plugin manifest](https://code.claude.com/docs/en/plugins/manifest-reference.md)
