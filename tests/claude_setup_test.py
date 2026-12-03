#!/usr/bin/env python3
"""Claude baseline setup checks with a fake Claude CLI and owned temporary state."""

import contextlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "claude_setup", SOURCE / "integrations/claude/setup.py"
)
assert spec is not None and spec.loader is not None
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)

# Emulates `claude mcp add-json` storage, including its refusal of duplicates.
FAKE_CLAUDE = textwrap.dedent(
    """\
    import json, os, sys
    from pathlib import Path
    with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
        log.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\\n")
    _, _, scope_flag, scope, name, definition = sys.argv[1:]
    assert sys.argv[1:3] == ["mcp", "add-json"] and scope_flag == "--scope"
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.environ["HOME"]
    path = Path(os.getcwd(), ".mcp.json") if scope == "project" else Path(
        base, ".claude.json")
    data = json.loads(path.read_text()) if path.exists() else {}
    holder = data
    if scope == "local":
        holder = data.setdefault("projects", {}).setdefault(os.getcwd(), {})
    servers = holder.setdefault("mcpServers", {})
    if name in servers:
        sys.exit("already exists")
    servers[name] = json.loads(definition)
    path.write_text(json.dumps(data, indent=2))
    print("Added stdio MCP server")
    """
)


class ClaudeSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="heeler-claude-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home with space"
        self.project = self.root / "project 'quoted'"
        self.home.mkdir()
        self.project.mkdir()
        self.heeler = self.make_executable(self.root / "gen 2/bin/heeler", "")
        self.old_heeler = self.make_executable(self.root / "gen 1/bin/heeler", "")
        self.claude = self.make_executable(
            self.root / "fake-bin/claude", f"#!{sys.executable}\n{FAKE_CLAUDE}"
        )
        self.log = self.root / "claude.log"
        self.args = ["--herdr-bin", "herdr", "--state-dir", str(self.root / "st 'x'")]
        self.binding = self.root / "binding.json"
        self.write_binding({"command": str(self.heeler), "args": self.args})
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "FAKE_CLAUDE_LOG": str(self.log),
        }

    def make_executable(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o755)
        return path

    def assertNoClaudeHomeWrites(self):
        # The fake CLI's interpreter may create unrelated caches under HOME.
        self.assertFalse((self.home / ".claude.json").exists())
        self.assertFalse((self.home / ".claude").exists())

    def write_binding(self, value):
        self.binding.write_text(json.dumps(value))

    def run_setup(self, *extra, env=None):
        argv = ["--binding", str(self.binding), "--project-dir", str(self.project)]
        argv += ["--claude", str(self.claude), *extra]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = setup.main(argv, env or self.env)
        return code, json.loads(output.getvalue())

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def user_config(self):
        return json.loads((self.home / ".claude.json").read_text())

    def skill(self, base=None):
        return (base or self.home / ".claude") / "skills/heeler-lead/SKILL.md"

    def write_config(self, data):
        (self.home / ".claude.json").write_text(json.dumps(data))

    def test_dry_run_plans_without_writes(self):
        code, report = self.run_setup("--scope", "user")
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "planned")
        self.assertEqual(report["mcp"]["action"], "add")
        self.assertEqual(report["skill"]["action"], "add")
        self.assertEqual(self.calls(), [])
        self.assertNoClaudeHomeWrites()

    def test_apply_adds_through_cli_and_copies_shared_skill(self):
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual((code, report["status"]), (0, "applied"))
        (call,) = self.calls()
        self.assertEqual(
            call["argv"][:5], ["mcp", "add-json", "--scope", "user", "heeler"]
        )
        self.assertEqual(call["cwd"], str(self.project))
        entry = self.user_config()["mcpServers"]["heeler"]
        self.assertEqual(
            entry, {"type": "stdio", "command": str(self.heeler), "args": self.args}
        )
        self.assertEqual(self.skill().read_bytes(), setup.SKILL.read_bytes())
        self.assertTrue(any("busy refused" in limit for limit in report["limits"]))

        code, report = self.run_setup("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(report["applied"], {"mcp": "unchanged", "skill": "unchanged"})
        self.assertEqual(len(self.calls()), 1)

    def test_fresh_setup_requires_explicit_scope(self):
        code, report = self.run_setup("--apply")
        self.assertEqual((code, report["status"]), (2, "refused"))
        self.assertIn("--scope", report["reason"])
        self.assertEqual(self.calls(), [])

    def test_existing_scope_is_kept_and_conflicting_scope_refused(self):
        self.write_config(
            {
                "projects": {
                    str(self.project): {
                        "mcpServers": {
                            "heeler": {"command": str(self.heeler), "args": self.args}
                        }
                    }
                }
            }
        )
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("local scope", report["reason"])
        code, report = self.run_setup("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(report["scope"], "local")
        self.assertEqual(report["mcp"]["action"], "unchanged")
        self.assertEqual(self.calls(), [])
        self.assertTrue(self.skill().is_file())

    def test_custom_or_ambiguous_bindings_are_refused_untouched(self):
        cases = {
            "custom": {
                "mcpServers": {
                    "heeler": {"command": "python3", "args": ["launcher.py"]}
                }
            },
            "two scopes": {
                "mcpServers": {"heeler": {"command": str(self.heeler), "args": []}},
                "projects": {
                    str(self.project): {
                        "mcpServers": {
                            "heeler": {"command": str(self.heeler), "args": []}
                        }
                    }
                },
            },
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.write_config(data)
                before = (self.home / ".claude.json").read_bytes()
                code, _ = self.run_setup("--apply")
                self.assertEqual(code, 2)
                self.assertEqual((self.home / ".claude.json").read_bytes(), before)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.skill().exists())

    def test_user_scope_upgrade_is_refused_rather_than_reinstalled(self):
        old = {"command": str(self.old_heeler), "args": self.args, "env": {"A": "1"}}
        self.write_config({"mcpServers": {"heeler": old}, "other": True})
        before = (self.home / ".claude.json").read_bytes()
        code, report = self.run_setup("--apply")
        self.assertEqual(code, 2)
        self.assertIn("no supported in-place update", report["reason"])
        self.assertEqual((self.home / ".claude.json").read_bytes(), before)
        self.assertEqual(self.calls(), [])

    def test_project_upgrade_changes_only_the_command(self):
        mcp_json = self.project / ".mcp.json"
        original = {
            "mcpServers": {
                "other": {"command": "other-server", "args": ["x"]},
                "heeler": {
                    "type": "stdio",
                    "command": str(self.old_heeler),
                    "args": self.args,
                    "env": {"HEELER_HERDR_BIN": "/opt/herdr"},
                    "timeout": 600000,
                },
            }
        }
        mcp_json.write_text(json.dumps(original))
        mcp_json.chmod(0o640)
        code, report = self.run_setup("--apply")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["mcp"]["action"], "update")
        updated = json.loads(mcp_json.read_text())
        original["mcpServers"]["heeler"]["command"] = str(self.heeler)
        self.assertEqual(updated, original)
        self.assertEqual(stat.S_IMODE(mcp_json.stat().st_mode), 0o640)
        self.assertTrue(
            (self.project / ".claude/skills/heeler-lead/SKILL.md").is_file()
        )
        self.assertEqual(self.calls(), [])
        self.assertNoClaudeHomeWrites()

    def test_changed_arguments_are_refused(self):
        mcp_json = self.project / ".mcp.json"
        entry = {"command": str(self.old_heeler), "args": ["--state-dir", "/custom"]}
        mcp_json.write_text(json.dumps({"mcpServers": {"heeler": entry}}))
        code, report = self.run_setup("--apply")
        self.assertEqual(code, 2)
        self.assertIn("different args", report["reason"])
        self.assertEqual(
            json.loads(mcp_json.read_text())["mcpServers"]["heeler"], entry
        )

    def test_custom_skill_blocks_the_whole_apply(self):
        self.skill().parent.mkdir(parents=True)
        self.skill().write_text("my own lead skill\n")
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("custom skill", report["reason"])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.skill().read_text(), "my own lead skill\n")

    def test_config_dir_override_and_unparseable_config(self):
        config_dir = self.root / "alt config"
        config_dir.mkdir()
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(config_dir))
        code, _ = self.run_setup("--scope", "user", "--apply", env=env)
        self.assertEqual(code, 0)
        self.assertIn(
            "heeler",
            json.loads((config_dir / ".claude.json").read_text())["mcpServers"],
        )
        self.assertTrue(self.skill(config_dir).is_file())
        self.assertNoClaudeHomeWrites()

        (config_dir / ".claude.json").write_text("{broken")
        code, report = self.run_setup("--apply", env=env)
        self.assertEqual(code, 2)
        self.assertEqual((config_dir / ".claude.json").read_text(), "{broken")

    def test_binding_must_match_export_contract(self):
        bad = [
            {"command": str(self.heeler), "args": [], "env": {"TOKEN": "x"}},
            {"command": "heeler", "args": []},
            {"command": str(self.heeler), "args": "--state-dir x"},
            {"command": str(self.root / "missing/heeler"), "args": []},
        ]
        for value in bad:
            with self.subTest(value=value):
                self.write_binding(value)
                code, report = self.run_setup("--scope", "user", "--apply")
                self.assertEqual(code, 2)
                self.assertNotIn("TOKEN", json.dumps(report))
        self.assertEqual(self.calls(), [])

    def test_cli_failure_is_reported(self):
        self.make_executable(self.claude, "#!/bin/sh\necho denied >&2\nexit 3\n")
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual((code, report["status"]), (1, "error"))
        self.assertIn("denied", report["reason"])
        self.assertFalse(self.skill().exists())


if __name__ == "__main__":
    unittest.main()
