# Claude Code baseline

Claude Code uses the same Heeler MCP server and the canonical manual
`heeler-lead` bootstrap skill as other harnesses. There is no plugin, hook,
monitor or channel in this baseline. Nothing here changes Claude's model,
authentication, sandbox, permission or server enable/disable settings.

## What works

- Workstreams, handoffs, questions/replies and reports through Heeler MCP tools.
- Attention through `attention_list` and bounded `attention_wait`.
- The human selects the lead role by running `/heeler-lead`. That skill reads
  `heeler://lead` through the MCP connection. Installation assigns no role.
- `agent_prompt` to a Claude worker uses settled native input while it is idle.

Not available:

- sending to a busy Claude worker (refused, never typed into the terminal);
- idle wake-ups;
- delivery receipts or host-persisted delivery evidence.

## Install or upgrade (installing agent, ordinary shell)

1. Install and check Heeler through herdr as in [INSTALL.md](../../INSTALL.md).
   Use the checked `binary` and `payload` paths it reports.
2. Review the plan from the project directory Claude Code will run in:

   ```sh
   python3 "$payload/integrations/claude/setup.py" --heeler "$binary" \
     --project-dir "$PWD" [--herdr-bin H] [--state-dir S] --scope user
   ```

   The helper runs `"$binary" [options] export mcp` and `export bootstrap`. They
   print the server definition and the skill without touching Heeler state. Pass the
   human's existing `--herdr-bin`/`--state-dir` choices, if any.
3. Re-run with `--apply` when the plan is what the human wants. Claude Code
   2.1.327 or later is required, because the server JSON goes through stdin.
   Run it outside any Claude Code session: Claude's docs require that, and
   `CLAUDECODE=1` is refused. New servers and skills load in the next Claude
   Code session, and project-scope servers also need the human's approval there.

Scope:

- MCP scope (`--scope user|local|project`) and skill scope (`--skill-scope
  user|project`) are separate.
- An existing server or skill keeps its own scope, and a conflicting request is
  refused.
- A fresh user or project server defaults to the same skill scope.
- A fresh local server needs an explicit `--skill-scope`; it is never promoted to
  user scope implicitly.

Effects:

- A new server is added with `claude mcp add-json --scope SCOPE heeler -`, with the
  JSON on stdin.
- The skill bytes come from `export bootstrap` and are never written over an
  existing file.
- An identical definition or skill is left alone.

The helper refuses, changing nothing, when:

- a definition differs without an explicitly pinned command-only update;
- a skill differs from the export, or exists in both scopes;
- a container has the wrong type;
- a path is a symlink or a dangling link where it must not be;
- a name or option contains flags or control characters;
- the configuration changed between planning and applying.

These rechecks are a best-effort preflight; Claude offers no compare-and-swap.

### Replacing an existing server's executable

This happens only with explicit consent:

```sh
python3 .../setup.py --heeler "$binary" --project-dir "$PWD" --scope user \
  --replace-command /exact/current/heeler --backup-dir /private/dir --apply
```

Select its existing `user`, `local` or `project` scope explicitly. By default,
arguments must match the export. For a command-only upgrade of a legacy binding,
add `--keep-args` deliberately: its existing argument vector (including omitted
arguments) is then preserved exactly, not replaced by the export's normalized
profile options. This flag requires the expected prior command and scope; it is
not a way to change profiles.

The existing entry must be a stdio server. The helper then:

1. writes a 0600 recovery copy of just that definition into the private backup
   directory;
2. runs `claude mcp remove --scope SCOPE heeler`;
3. runs `add-json` with the same definition, changing only `command`;
4. reads the result back.

Environment values and other preserved fields stay out of argv and output; CLI
mutation output is not echoed. User/local/project CLI replacement was checked with
Claude Code 2.1.335 in isolated profiles, including unrelated data, disabled choices
and file modes. This does not prove live activation. Remote, OAuth or header-bearing
servers are never replaced.

If a step fails, the report states each effect separately:
- `changed`, `unchanged`, `failed`, `possibly_changed` or `not_attempted`;
- the recovery copy's path.

Nothing is retried or rolled back automatically. The recovery file contains a
context record and its `definition`, not a directly addable MCP JSON wrapper; an
installing agent can inspect the selected scope and recover that definition with
the human's consent. It may contain private environment values: do not publish or
commit it. A replacement is not atomic, and another writer can still race the
native commands after preflight. Inspect actual state before any further action.

## Tests

`python3 tests/claude_setup_test.py` uses fake Claude and Heeler executables and
temporary directories only.
