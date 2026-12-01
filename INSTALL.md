# Install Heeler

These instructions are for the installing agent. Complete the setup for the
human; do not turn it into a source-build or configuration-editing assignment.

## Select and install a release

Use the release tag supplied by the human. For an unversioned repository link,
select the newest published, non-draft release from
[GitHub releases](https://github.com/timothyhahn/heeler/releases). Report the
selected version and whether it is a preview. Use that same tag for both steps
below, not unreleased source from the default branch.

Requirements: herdr 0.9.5+, Git and Python 3.9+. Releases contain native binaries
for Linux and macOS 13+ on x86-64 and ARM64. The Pi binding uses the public MCP
registration API available in stock Pi 1.4.

Review the selected tag's plugin manifest and installer, then run
`herdr plugin install timothyhahn/heeler --ref TAG --yes`, substituting the tag.
Herdr runs the download step in a fresh managed checkout. It verifies the
matching archive and populates `dist/`; a failed build is not registered.
A missing release or unsupported platform is an error, not a compiler fallback.

Find the record with `plugin_id: heeler` in `herdr plugin list --json`. From its
`plugin_root`, run `python3 scripts/install.py --check` and parse the JSON paths.
This checks the payload and static executable version, not a model or live pane.
Herdr owns the native installation; workstream notes are separate.

## Install the Pi binding

Run `pi install git:github.com/timothyhahn/heeler@TAG`, substituting the same tag.
Use the existing installation scope if present; use `--local` only for a
project-scoped installation. The repository uses Pi's conventional `extensions/`
and `skills/` directories, without a dependency manifest or package-install scripts.
Pi owns the binding and manual lead skill. Its Git
package identity stays the same across release tags, preserving resource
selections instead of replacing a generation-specific local path.

The binding registers a Python launcher. On each MCP start it asks herdr's
plugin registry for the current Heeler payload and replaces itself with that
executable. It does not download software, start another lead, or call a model.
To configure another MCP implementation, discover the package directory through
`pi list`; its launcher is `integrations/pi/launch.py`.

Check the **effective MCP implementation**, not just whether Pi exposes
`registerMcpServer`. Current stock Pi and compatible adapters consume public
registrations; some replacements do not. Keep the existing implementation.
If it does not consume registrations, disable only Heeler's registration
extension through Pi's per-package resource selections, retain the lead skill
unless previously disabled, and configure the existing client with `python3`
and the discovered launcher path. The agent performs this setup; the human does
not fill in paths or JSON. Do not install a different MCP implementation.

An existing file-configured server named `heeler` takes precedence. Update only
that Heeler entry when appropriate, preserving user options and unrelated
servers. The launcher forwards Heeler arguments, including an existing
`--state-dir`. Discovery honors `--herdr-bin` first, then `HEELER_HERDR_BIN`,
`HERDR_BIN_PATH`, and herdr on PATH.
If the harness cannot find Python or herdr, resolve the executable paths in the
installing agent's environment and configure that binding accordingly.

Report connection state separately from installed files. When tools are
available, verify discovery and read-only `workstream_list`. Do not inspect
private pane output, move/open panes or prompt workers merely to check setup.
New resources use Pi's normal activation lifecycle. Report if a new session or
`/reload` is needed; do not inject commands or interrupt an existing conversation.
Invoking Pi reload from Heeler is outside v1.

The human selects `/skill:heeler-lead` in the conversation they want as Lead.
The skill reads `heeler://lead` through the working MCP connection, using that
server's canonical instructions without reconstructing child-process settings.
Installation does not assign that role to workers. Model controls are optional;
see `integrations/pi/README.md`.

## Update or remove

For an update, install the new tag through herdr, then repeat `pi install` with
the new Git tag in the **same scope**. Do not remove and reinstall the Pi
package: that discards resource selections. Preserve any existing Heeler MCP
configuration and per-project overrides. The registration entrypoint is
`extensions/heeler.ts`; when upgrading preview 0.1.0, translate any path-specific
filter for the former `integrations/pi/mcp.ts` entrypoint without changing its
inclusion/exclusion intent. Empty extension selections stay disabled.
Reconnect through the harness's normal
MCP controls or report its normal activation step. Existing workers are not
restarted. The stable launcher resolves the new native generation on its next
start; it does not rely on old installation paths remaining forever.

For removal, remove the Git package with `pi remove` in its installed scope,
remove any separately configured Heeler MCP entry, then run
`herdr plugin uninstall heeler`. Leave workstream notes and conversations alone.

## Other harnesses

Register the discovered native `binary` as a local stdio MCP server through the
harness's supported mechanism, and update its binding when installing a new
native generation. Use the bundled `lead_instructions`; do not install Pi for
another harness. Preserve existing settings and resolve paths for the human.
