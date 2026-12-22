# Install Heeler

These instructions are for the installing agent. Complete the setup for the
human; do not turn it into a source-build or configuration-editing assignment.

## Select and install a release

Use the release tag supplied by the human. For an unversioned repository link,
select the newest published, non-draft release from
[GitHub releases](https://github.com/timothyhahn/heeler/releases). Report the
selected version and whether it is a preview. Use that same tag for both steps
below, not unreleased source from the default branch.

Requirements: herdr 0.9.5+, Git and Python 3.9+ for installation. Releases contain
native binaries for Linux and macOS 13+ on x86-64 and ARM64. Python is not needed
by the running MCP server. The Pi binding uses the public MCP registration API
available in stock Pi 1.4.

Review the selected tag's plugin manifest and installer, then run
`herdr plugin install timothyhahn/heeler --ref TAG --yes`, substituting the tag.
Herdr runs the download step in a fresh managed checkout. It verifies the
matching archive and populates `dist/`; a failed build is not registered.
A missing release or unsupported platform is an error, not a compiler fallback.

Find the record with `plugin_id: heeler` in `herdr plugin list --json`. From its
`plugin_root`, run `python3 scripts/install.py --check` and parse the JSON paths.
This checks the payload and static executable version, not a model or live pane.
Herdr owns the native installation; workstream notes are separate.

## Select the harness binding

Keep the human's harness; do not install or switch to Pi for another client.
All bindings use the same native MCP server and explicit manual lead role:

- **Pi:** follow the Git-package installation below, preserving resource selections.
- **Claude Code:** follow [the scoped baseline setup](integrations/claude/README.md).
- **Codex:** follow [the scoped baseline setup](integrations/codex/README.md).

Baseline support means MCP, manual skill, durable handoffs and pull attention.
Treat optional busy-message delivery and wake-ups as separate capabilities, not
features inferred from the harness name or successful file installation.

## Install the Pi binding

Run `pi install git:github.com/timothyhahn/heeler@TAG`, substituting the same tag.
Use the existing installation scope if present; use `--local` only for a
project-scoped installation. The repository uses Pi's conventional `extensions/`
and `skills/` directories, without a dependency manifest or package-install scripts.
Pi owns the binding, manual lead skill, conversation-bound message receiver and
opt-in attention tool. Its Git
package identity stays the same across release tags, preserving resource
selections instead of replacing a generation-specific local path.

At session startup, the binding discovers herdr's active Heeler installation and
registers its native executable directly. It does no discovery while Pi merely
loads package resources, and does not download software or call a model.
Discovery uses `HEELER_HERDR_BIN`, then `HERDR_BIN_PATH`, then herdr on PATH.

Check the **effective MCP implementation**, not just whether Pi exposes
`registerMcpServer`. Current stock Pi and compatible adapters consume public
registrations; some replacements do not. Keep the existing implementation.
If it does not consume registrations, disable only Heeler's registration
extension through Pi's per-package resource selections, retain the lead skill
unless previously disabled, and register the verified `binary` from the native
installation step as a local stdio server. The agent performs this setup; the
human does not fill in paths or JSON. Retain `extensions/heeler-attention.ts`
unless the user's selections disable it; retain `extensions/heeler-messages.ts`
where receiving is wanted. These independent extensions supply notifications and
ordinary messages without registering another MCP server. Do not install a
different MCP client.

An existing file-configured server named `heeler` takes precedence. Preserve its
scope, options, environment, Heeler arguments (including `--state-dir`) and
unrelated servers. Use its chosen herdr executable/environment for discovery:
an existing `--herdr-bin` takes priority over the environment and PATH. Set the
server's `HEELER_HERDR_BIN` to that executable: Rust does not interpret herdr's
launch-only `HERDR_BIN_PATH`. The automatic Pi binding performs this mapping.
When migrating a preview 0.1.0/0.1.1 Python-launcher entry, replace the command with the
verified native `binary`, remove only the launcher-path argument and keep the
remaining Heeler arguments. Confirm before replacing a custom development binding.

Report connection state separately from installed files. When tools are
available, verify discovery and read-only `workstream_list`. Do not inspect
private pane output, move/open panes or prompt workers merely to check setup.
New resources use Pi's normal activation lifecycle. Report if a new session or
`/reload` is needed; do not inject commands or interrupt an existing conversation.
Invoking Pi reload from Heeler is outside v1.

The human selects `/skill:heeler-lead` in the conversation they want as Lead.
The skill reads `heeler://lead` through the working MCP connection, using that
server's canonical instructions without reconstructing child-process settings.
Installation does not assign that role to workers. Each selected lead can enable
`heeler_attention_watch` with the actual `store_dir` from `attention_list` and its
own `workstream_ids`. Reserve `global: true` for a deliberately store-wide lead.
No watcher starts merely because the package is installed. Waiting workers can
subscribe to their own handoff/question; forks do not inherit a subscription.
Other harnesses retain the durable inbox and bounded `attention_wait`, without
claiming automatic wake-up. Model controls are optional; see
`integrations/pi/README.md`.

## Update or remove

**First read [UPGRADING.md on the default branch](https://github.com/timothyhahn/heeler/blob/main/UPGRADING.md).**
Apply all version entries between the installed and target versions, including
post-release advisories. Keep the chosen target tag; use its installation commands.

For an update, install the new tag through herdr, then repeat `pi install` with
the new Git tag in the **same scope**. Do not remove and reinstall the Pi
package: that discards resource selections. Preserve any existing Heeler MCP
configuration and per-project overrides. The registration entrypoint is
`extensions/heeler.ts`; when upgrading preview 0.1.0, translate any path-specific
filter for the former `integrations/pi/mcp.ts` entrypoint without changing its
inclusion/exclusion intent. Empty extension selections stay disabled.
Use Pi's normal `/reload` or a new session after the update: session startup
discovers the new native generation. An MCP reconnect alone retains the binary
registered by the existing session. For a separately configured MCP entry,
refresh its native binary path using the installation check above, then use that
client's normal activation mechanism. Existing workers are not restarted; do not
rely on retained old installation paths lasting forever.

For queued ordinary Pi messages, refresh the receiving workers' Pi resources as
well as the lead's native MCP server. If using resource filters, keep
`extensions/heeler-messages.ts` enabled where receiving is wanted; do not undo
intentional exclusions. Older servers do not honor the new inbox, so avoid mixed
versions while using it. The receiver verifies its own conversation at startup;
no restart, patched Pi or terminal-key injection is required. See the
[receiver controls and receipt semantics](integrations/pi/README.md#ordinary-messages-to-busy-workers).

### Store-format upgrade

Heeler 0.2.0 and later read state versions 1, 2 and 3 and write version 3. Reads
leave old notes untouched. The first write retains a byte-exact original under
the state directory's `backups/` before replacing the notes. Managed reports and
question/reply history remain associated with the handoff; archival preserves
that record and frees an active slot. External report files are not copied.

Refresh **all Heeler writers** before using the new format. Older versions reject
v3 rather than resetting it. Use the harness's normal activation mechanism; do
not restart conversations or inject reload commands. A backup is not an automatic
downgrade path: restoring old notes after new work would discard newer history.
Leave notes, archives, message queues/receipts and backups alone during removal.

For removal, remove the Git package with `pi remove` in its installed scope,
remove any separately configured Heeler MCP entry, then run
`herdr plugin uninstall heeler`. Leave workstream notes and conversations alone.

## Other harnesses

Use the native installation check's verified `binary`. Invoke that executable
with the selected existing global options **before** `export mcp` to render its
client-neutral JSON stdio definition (`command` and literal `args`). For example,
include the existing `--herdr-bin` and `--state-dir` selections; do not guess a new
profile. Exporting a definition does not verify installation or modify client
configuration, coordination files, or native sessions.

Apply the definition through the harness's supported MCP mechanism, preserving
scope, existing environment/arguments, custom bindings and unrelated servers.
Refresh its executable binding after native generation updates. The installing
agent resolves these paths and configuration; the human does not fill in JSON.
Use `export bootstrap` for the shared manual skill that reads `heeler://lead`;
`export skill` remains the full portable role for standalone use. Do not install Pi
for another harness or change its model, authentication, sandbox or approval defaults.
