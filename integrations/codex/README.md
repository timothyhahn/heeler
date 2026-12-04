# Codex baseline setup

This optional install-time helper creates a native stdio MCP binding and the
manual `heeler-lead` skill. It uses the verified Heeler installation's
`export mcp` and canonical `export bootstrap`; the sidecar disables implicit
skill invocation. The human selects `$heeler-lead` in the intended conversation.
Installation never selects a lead or starts a model turn.
The baseline was checked against stock Codex 0.173.0; setup does not inspect a
running client's version or prove it activated the resources.

First follow the selected release's [native installation instructions](../../INSTALL.md).
From the verified herdr `plugin_root`, run its packaged helper with the explicit
project root. Select MCP and skill scope separately; they can differ:

```sh
python3 integrations/codex/setup.py --native-root "$PLUGIN_ROOT" \
  --project "$PROJECT_ROOT" --mcp-scope project --skill-scope user
```

The default is a dry-run. The helper runs the native `scripts/install.py --check`
before either export. Optional `--herdr-bin` and `--state-dir` select the same
native/state scope used by the shared MCP export. Existing `HOME` and `CODEX_HOME`
retain their native meanings; project scope uses the selected project's `.codex`.
It never redirects Codex home to simulate project scope.

Review the JSON plan, then repeat the same arguments with `--apply --expected-plan`
and the returned fingerprint. Apply requires both explicit scopes. New files use
exclusive creation and private modes. Existing matching bindings need no write.
MCP and skill discovery are independent; missing or ambiguous scopes require a
choice. A trusted project's `.codex/config.toml` supplies its MCP binding; user
MCP lives in the current Codex home's `config.toml`. Skills live in the chosen
project or user's `.agents/skills/heeler-lead` directory. Project trust is left to
Codex's normal lifecycle. [Native MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli),
[skill scope and invocation policy](https://learn.chatgpt.com/docs/build-skills).

For occupied TOML, setup stages a private copy of the exact snapshot and invokes
the verified binary's native preserving renderer:

```text
heeler [selected globals] render codex --input PRIVATE_ORIGINAL --output PRIVATE_CANDIDATE
```

Python does not parse TOML or reconstruct entries through `codex mcp add`. The
renderer owns valid inline/dotted/table syntax and preserves comments, unrelated
servers, unknown options, custom environment and disabled state. Absent entries
can be added to occupied unrelated config. Renderer refusal/unavailability blocks
the selected scope without guessing another scope or using an upsert fallback.
The preserving parser is covered by native unit/CLI tests, and the helper was
paired with the actual exporter/renderer under Python 3.9 in isolated state.
Contract fakes cover failure/race cases; none of these checks proves live client
activation.

Any occupied-file change requires an explicit MCP scope, reviewed fingerprint and
`--backup-dir` pointing to a private directory owned by the installing user (or a
new directory to create privately). A binding command update also requires
`--replace-command EXPECTED_PREVIOUS_COMMAND`, deliberately provided by the
installing agent from the reviewed existing binding. It is never inferred from a
basename or printed in plans/errors. Do not guess it if the prior binding is
unknown. Repeat these options in both dry-run and apply.

Normally prior args must match the shared export. Deliberate `--keep-args` retains
the old args exactly, including omission and existing state/profile options; it
does not move that binding into the newly exported state scope. No preserved args
or environment values are passed through argv. The native renderer must refuse
remote/URL/malformed definitions. Existing custom, incomplete or disabled skill
resources are preserved; existing skill directories are never silently adopted.
Unselected scope contents stay untouched. Links/hardlinks and non-regular files
are refused. No resource uninstall/reinstall or implicit global promotion occurs.

The fingerprint and full-state recheck are a non-atomic preflight, **not CAS** or a
multi-file transaction. Before occupied replacement, setup retains exclusive
0600 recovery **bytes**, syncs them and their directory, then rechecks the full
original identity/content/parents. A private candidate is atomically replaced and
read back, preserving mode/owner/group. Extended ACL/xattr preservation is not
implemented or established; do not assume it for specialized configurations.
There is still a check-to-rename race;
replacement is not CAS. Exclusive new-file creates do not overwrite concurrent
creators. Failures can leave backups, private candidates, partial new files or an
already replaced config whose directory sync failed. Inspect `effects` and current
files before another plan; no automatic retry or blind rollback occurs. Plans and
errors omit preserved content, old entry values and native child diagnostics.

`files_verified` means only that requested files matched on read-back. MCP
connection, resource discovery and explicit skill activation remain unverified;
use Codex's normal activation/restart lifecycle. Report their actual state.
This baseline has no queue, wake, hooks, owner connections or transport receipts.
Use shared handoffs and `attention_list`/bounded `attention_wait`. Settled native
input keeps its existing busy refusal; task completion remains the handoff protocol.

Run owned fixture checks with Python 3.13:

```sh
PYTHONDONTWRITEBYTECODE=1 python3.13 tests/codex_setup_test.py
ruff format --check integrations/codex tests/codex_setup_test.py
ruff check integrations/codex tests/codex_setup_test.py
```

The optional `tests/codex_native_smoke.py CODEX_EXECUTABLE HEELER_EXECUTABLE` uses
temporary HOME/Codex home/project directories to read the rendered binding through
stock 0.173.0. It reports project-read failure without changing trust or bypassing
a guard. It does not verify a live MCP connection or skill invocation.
