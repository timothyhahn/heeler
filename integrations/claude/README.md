# Claude Code baseline

Claude Code uses the same Heeler MCP server and the shared manual `heeler-lead`
skill as other harnesses. There is no plugin, hook, monitor or channel in this
baseline, and nothing here changes Claude's model, authentication, sandbox or
permission settings.

## What works

- Workstreams, handoffs, questions/replies and reports through Heeler MCP tools.
- Attention through `attention_list` and bounded `attention_wait`.
- The human selects the lead role by running `/heeler-lead`; it reads
  `heeler://lead` through the MCP connection. Installation assigns no role.
- `agent_prompt` to a Claude worker uses settled native input while it is idle.

Not available: sending to a busy Claude worker (refused, not typed into the
terminal), idle wake-ups, delivery receipts or host-persisted delivery evidence.
MCP tool calls follow the user's existing Claude permission rules.

## Install or upgrade (installing agent)

1. Install and check Heeler through herdr as in [INSTALL.md](../../INSTALL.md).
   Keep the verified `binary` and the `plugin_root` it reports.
2. Export the binding with the same global options the human uses (for example
   an existing `--herdr-bin` or `--state-dir`):

   ```sh
   "$binary" export mcp > /path/to/heeler-binding.json
   ```

3. Review the plan from the project directory Claude Code will run in. It
   reads the existing configuration and changes nothing:

   ```sh
   python3 "$plugin_root/integrations/claude/setup.py" \
     --binding /path/to/heeler-binding.json --project-dir "$PWD"
   ```

   A fresh setup needs `--scope user`, `local` or `project`. An existing `heeler`
   server keeps its scope; asking for a different one is refused.
4. Re-run with `--apply` when the plan is what the human wants. Then tell the
   human that new MCP servers and skills load in the next Claude Code session.
   Project-scope servers also need the human's approval when Claude starts.

What `--apply` does:

- A new server is added with `claude mcp add-json --scope SCOPE heeler JSON`.
- The skill is copied byte-for-byte to `~/.claude/skills/heeler-lead/` (user or
  local scope; honours `CLAUDE_CONFIG_DIR`) or `.claude/skills/heeler-lead/`
  (project scope).
- An unchanged server and skill are left alone.
- Upgrades change only the `command` of a project-scope `.mcp.json` entry whose
  command is an absolute `heeler` executable and whose arguments match the
  export. Its environment, other fields and unrelated servers stay as they were.

It refuses, changing nothing, when:

- the server is a custom binding or is configured in more than one scope;
- its arguments differ from the export;
- a different `heeler-lead` skill already exists;
- configuration cannot be parsed.

Resolve those with the human; the helper never removes or reinstalls a server.

**User and local scope upgrades are refused.** Claude Code offers no in-place
MCP update command, and it manages `~/.claude.json` itself. The helper does not
remove and re-add the server to get around this. Report the refusal to the human.

## Tests

`python3 tests/claude_setup_test.py` uses a fake Claude CLI, fake executables and
temporary directories only.
