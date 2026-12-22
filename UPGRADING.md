# Upgrading Heeler

Read this file on the [default branch](https://github.com/timothyhahn/heeler/blob/main/UPGRADING.md)
**before updating**. It can include advisories discovered after a release.
Apply every entry newer than your installed version through your chosen target,
oldest first. This does not change which version you selected. Use that target's
`INSTALL.md` for its installation commands and supported platforms.

## Every upgrade

- Use the same published tag for the native herdr plugin and harness resources.
- Update in the existing installation scope. Preserve MCP arguments/environment,
  project overrides and resource selections; do not remove/reinstall to upgrade.
- Activate updated resources through the harness's supported lifecycle when safe.
  In Pi, use `/reload` or a new session; reconnecting MCP alone does not refresh
  an automatically registered executable. Do not inject reload commands or
  interrupt workers on the human's behalf.
- Refresh separately configured MCP executable paths after checking installation.
- Keep notes, queues, receipts, archives, backups and conversations. Verify installed
  versions and read-only discovery separately from live worker behavior.

## Unreleased — Explicit Pi attention subscriptions

On 0.4.0, use a singular `workstream_id` in each project lead as a temporary
workaround; otherwise an unscoped Pi watch receives attention from the whole
shared store. In the next release, update the Pi package and the native Heeler
binary it uses together. Multi-workstream scopes require a binary that accepts
repeated `heeler attention --workstream-id` flags; there is no global fallback.

After updating, activate the new Pi resources in each lead when idle and check
`heeler_attention_watch` with `action: "status"`. Existing exact lead and worker
subscriptions restore. Legacy implicit-global subscriptions stay inactive: start
with the intended `workstream_ids`, or explicitly choose `global: true` for a
store-wide lead. Read the start snapshot to reconcile already outstanding work.
Check status in each conversation, not from another lead's pane. No store or
mailbox format change and no history deletion are needed.

If rolling back, stop the updated watches before activating the older package.
The old adapter cannot restore the new checkpoints; re-enable only intended
singular scopes on 0.4.0 and never omit the scope for a project lead.

## 0.4.0 — Shared client baseline

The shared baseline adds native
MCP binding/bootstrap exports and scoped Claude Code/Codex setup without installing
Pi, changing models/permissions, or claiming busy delivery and wake in those clients.
Configuration and skill scopes are independent; review both. Existing custom
bindings/resources remain protected, and replacements require explicit prior-state
pins, private recovery material and fresh preflight. Do not remove resource packages
or clear disabled/consent choices to upgrade. A native stdio-definition replacement
is a separate, explicitly planned operation—not an automatic reinstall or rollback.

The Pi default-session bootstrap fix requires updated native **and** Pi resources.
It resolves the native marked default and still checks the conversation, rather
than guessing a name. Existing explicit session choices are preserved.

Notes remain v3 and the Pi mailbox remains v1 in this baseline; no message-history
migration or deletion is required. Installation/exports, client configuration and
live activation are separate checks. Claude's stdin configuration CLI requires a
normal outside-session setup context; do not clear its host guard to force apply.

## 0.3.0 — Ordinary messages to busy Pi workers

**Bootstrap caveat:** the 0.3.0 Pi receiver requires `HERDR_SESSION` in its launch
environment. Some herdr default-session launches omit it, so the receiver remains
inactive even when installation succeeds. Check the worker's receiver status and
`agent_inspect` messaging capability; package discovery alone is not proof that
busy queuing is available. Do not guess a session, type into the busy terminal,
or resend to work around a missing receiver.

Update both the native plugin and receiving workers' Pi package to this version.
Keep `extensions/heeler-messages.ts` enabled where receiving is wanted, without
undoing intentional exclusions. Activate it normally in each receiving session.
For custom state directories, start `heeler_message_receiver` with the actual
`store_dir` returned by Heeler's `attention_list`, not a guessed default.

Older servers do not honor the inbox: avoid mixed versions while using queuing.
Queued messages bind to the inspected conversation. Queued is not delivered;
delivered is not task completion. Missing receipts never justify automatic resend.
Inspect and explicitly reconcile uncertain delivery before proceeding.

Workstream notes remain format v3. The new mailbox/history are separate state;
older versions neither drain nor reconcile them. Downgrading does not cancel
pending messages. Inspect and deliberately cancel/reconcile them before retiring
receivers; do not delete their files to make an upgrade or downgrade succeed.

## 0.2.0 — Durable handoffs and notes format v3

Refresh all Heeler writers before using v3. Reads accept formats v1/v2/v3 without
rewriting; the first upgrading write retains a byte-exact pre-v3 backup. Older
writers reject v3 rather than resetting it. Managed questions, replies, reports
and archives are retained with their handoff; external report files are not copied.

A pre-v3 backup is not an automatic downgrade path after newer work. Restoring it
would discard that work's newer history. Leave notes, archives and backups alone.

## 0.1.2 — Direct Pi registration

Pi registers Rust directly; the old Python launcher is gone. For a separately
configured launcher entry, replace only the launcher command/path with the verified
native executable. Preserve remaining arguments, environment and scope; confirm
before replacing a custom development binding. Rust uses `HEELER_HERDR_BIN`, not
herdr's launch-only `HERDR_BIN_PATH`; preserve the selected herdr executable through
that mapping. Pi's automatic binding performs it for you.

## 0.1.1 — Conventional Pi resources

When carrying forward resource filters from 0.1.0, translate a path-specific filter
for `integrations/pi/mcp.ts` to `extensions/heeler.ts` while preserving its inclusion
or exclusion intent. Empty selections remain disabled. The corrected Git package
installs without npm; removing/reinstalling is not required.

## Release preparation

Review this file for every release. Add a version entry with required actions,
compatibility/data changes and downgrade cautions—or explicitly say there are no
special steps. Keep routine commands in `INSTALL.md`, not duplicated here. Include
this file in packaged resources and link it from release notes. Do not rewrite
published tags to backfill guidance; update the default-branch advisory instead.
