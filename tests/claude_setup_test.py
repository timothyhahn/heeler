#!/usr/bin/env python3
"""Claude baseline setup checks with fake Claude/Heeler executables and owned state."""

import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any, cast

SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "claude_setup", SOURCE / "integrations/claude/setup.py"
)
assert spec is not None and spec.loader is not None
setup = cast(Any, importlib.util.module_from_spec(spec))
spec.loader.exec_module(setup)

SECRET = "sk-SYNTHETIC-secret-value"
BOOTSTRAP = (
    "---\nname: heeler-lead\ndescription: Lead.\ndisable-model-invocation: true\n"
    "---\n\nRead `heeler://lead` from the Heeler server.\n"
)

# Contract fake: prints its own path and selected options; no state access.
FAKE_HEELER = textwrap.dedent(
    """\
    import json, os, sys
    args = sys.argv[1:]
    if os.environ.get("FAKE_HEELER_FAIL") == args[-1]:
        sys.exit(1)
    if args[-2:] == ["export", "mcp"]:
        print(json.dumps({"command": os.path.abspath(sys.argv[0]),
                          "args": args[:-2]}))
    elif args[-2:] == ["export", "bootstrap"]:
        sys.stdout.write(os.environ["FAKE_BOOTSTRAP"])
    else:
        sys.exit(2)
    """
)

# Emulates `claude --version` and `claude mcp add-json/remove` storage.
FAKE_CLAUDE = textwrap.dedent(
    """\
    import json, os, sys
    from pathlib import Path
    args = sys.argv[1:]
    stdin = sys.stdin.read() if args[-1:] == ["-"] else None
    with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
        log.write(json.dumps({"argv": args, "cwd": os.getcwd(), "stdin": stdin}) + "\\n")
    if args == ["--version"]:
        print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.335 (Claude Code)"))
        sys.exit(0)
    action, scope, name = args[1], args[3], args[4]
    fail = os.environ.get("FAKE_CLAUDE_FAIL", "")
    if fail == action:
        sys.exit("failed: " + (stdin or ""))
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.environ["HOME"]
    path = Path(".mcp.json") if scope == "project" else Path(base, ".claude.json")
    data = json.loads(path.read_text()) if path.exists() else {}
    holder = data
    if scope == "local":
        holder = data.setdefault("projects", {}).setdefault(os.getcwd(), {})
    servers = holder.setdefault("mcpServers", {})
    if action == "add-json":
        if name in servers:
            sys.exit("already exists")
        servers[name] = json.loads(stdin)
    else:
        servers.pop(name)
    path.write_text(json.dumps(data, indent=2))
    if fail == action + "-after-write":
        sys.exit("failed after write: " + (stdin or ""))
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
        script = f"#!{sys.executable}\n"
        self.heeler = self.executable(
            self.root / "gen 2/bin/heeler", script + FAKE_HEELER
        )
        self.old = str(self.root / "gen 1/bin/heeler")
        self.claude = self.executable(self.root / "fake/claude", script + FAKE_CLAUDE)
        self.log = self.root / "claude.log"
        self.state = str(self.root / "state 'x'")
        self.args = ["--herdr-bin", "herdr", "--state-dir", self.state]
        self.backups = self.root / "backups"
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "FAKE_CLAUDE_LOG": str(self.log),
            "FAKE_BOOTSTRAP": BOOTSTRAP,
        }

    def executable(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o755)
        return path

    def argv(self, *extra):
        return [
            "--heeler", str(self.heeler), "--herdr-bin", "herdr",
            "--state-dir", self.state, "--project-dir", str(self.project),
            "--claude", str(self.claude), *extra,
        ]  # fmt: skip

    def namespace(self, **changes):
        values = dict(
            heeler=str(self.heeler), herdr_bin="herdr", state_dir=self.state,
            scope=None, skill_scope=None, project_dir=str(self.project),
            claude=str(self.claude), name="heeler", replace_command=None,
            backup_dir=None, keep_args=False,
        )  # fmt: skip
        values.update(changes)
        return setup.argparse.Namespace(**values)

    def run_setup(self, *extra, env=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = setup.main(self.argv(*extra), env or self.env)
        text = output.getvalue()
        self.assertNotIn(SECRET, text)
        return code, json.loads(text)

    def calls(self, action=None):
        if not self.log.exists():
            return []
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [c for c in calls if action is None or action in c["argv"]]

    def config_path(self):
        return self.home / ".claude.json"

    def write_config(self, data):
        self.config_path().write_text(json.dumps(data))
        return self.config_path().read_bytes()

    def user_skill(self):
        return self.home / ".claude/skills/heeler-lead/SKILL.md"

    def project_skill(self):
        return self.project / ".claude/skills/heeler-lead/SKILL.md"

    def binding(self, command=None, **extra):
        entry = {"type": "stdio", "command": command or str(self.heeler)}
        entry["args"] = self.args
        entry.update(extra)
        return entry

    def old_user_binding(self):
        entry = self.binding(self.old, env={"TOKEN": SECRET}, timeout=600000)
        return entry, self.write_config(
            {
                "mcpServers": {"heeler": entry, "other": {"command": "x"}},
                "projects": {str(self.project): {"disabledMcpServers": ["heeler"]}},
                "unrelated": {"keep": True},
            }
        )

    def replace_args(self, old=None):
        return ("--scope", "user", "--replace-command", old or self.old,
                "--backup-dir", str(self.backups), "--apply")  # fmt: skip

    # Fresh setup and scope.

    @unittest.skipUnless(
        os.environ.get("HEELER_TEST_BIN"), "actual exporter not supplied"
    )
    def test_actual_core_exporter_pairs_with_setup_without_starting_server(self):
        binary = str(Path(os.environ["HEELER_TEST_BIN"]).resolve())
        argv = self.argv("--scope", "project", "--apply")
        argv[1] = binary
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = setup.main(argv, self.env)
        self.assertEqual(code, 0, output.getvalue())
        configured = json.loads((self.project / ".mcp.json").read_text())["mcpServers"][
            "heeler"
        ]
        self.assertEqual(configured["command"], binary)
        self.assertEqual(configured["args"], self.args)
        expected = subprocess.check_output(
            [binary, *self.args, "export", "bootstrap"], env=self.env
        )
        self.assertEqual(self.project_skill().read_bytes(), expected)
        self.assertFalse(Path(self.state).exists())
        self.assertFalse(self.user_skill().exists())

    def test_dry_run_exports_and_plans_without_writes(self):
        code, report = self.run_setup("--scope", "user")
        self.assertEqual((code, report["status"]), (0, "planned"))
        self.assertEqual(report["mcp"]["action"], "add")
        self.assertEqual(report["mcp"]["args"], self.args)
        self.assertEqual(report["skill"]["scope"], "user")
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.config_path().exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_apply_adds_through_stdin_and_installs_exported_skill(self):
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual((code, report["status"]), (0, "applied"), report)
        (add,) = self.calls("add-json")
        self.assertEqual(
            add["argv"], ["mcp", "add-json", "--scope", "user", "heeler", "-"]
        )
        self.assertEqual(json.loads(add["stdin"]), self.binding())
        self.assertEqual(add["cwd"], str(self.project))
        config = json.loads(self.config_path().read_text())
        self.assertEqual(config["mcpServers"]["heeler"], self.binding())
        self.assertEqual(self.user_skill().read_text(), BOOTSTRAP)

        code, report = self.run_setup("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(report["effects"]["mcp"]["status"], "unchanged")
        self.assertEqual(report["effects"]["skill"]["status"], "unchanged")
        self.assertEqual(len(self.calls("add-json")), 1)

    def test_fresh_setup_requires_scope(self):
        code, report = self.run_setup("--apply")
        self.assertEqual((code, report["changed"]), (2, "nothing"))
        self.assertEqual(self.calls(), [])

    def test_local_scope_needs_explicit_skill_scope(self):
        code, report = self.run_setup("--scope", "local", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("--skill-scope", report["reason"])
        self.assertEqual(self.calls(), [])

        code, report = self.run_setup(
            "--scope", "local", "--skill-scope", "project", "--apply"
        )
        self.assertEqual(code, 0, report)
        self.assertTrue(self.project_skill().is_file())
        self.assertFalse((self.home / ".claude").exists())
        local = json.loads(self.config_path().read_text())["projects"]
        self.assertIn("heeler", local[str(self.project)]["mcpServers"])

    def test_existing_skill_scope_is_kept_and_conflicts_refused(self):
        self.project_skill().parent.mkdir(parents=True)
        self.project_skill().write_text(BOOTSTRAP)
        code, report = self.run_setup("--scope", "user")
        self.assertEqual(code, 0)
        self.assertEqual(report["skill"]["scope"], "project")
        self.assertEqual(report["skill"]["action"], "unchanged")
        code, report = self.run_setup("--scope", "user", "--skill-scope", "user")
        self.assertEqual(code, 2)
        self.user_skill().parent.mkdir(parents=True)
        self.user_skill().write_text(BOOTSTRAP)
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("both", report["reason"])
        self.assertEqual(self.calls(), [])

    def test_existing_mcp_scope_is_kept_and_conflicting_scope_refused(self):
        local = {"mcpServers": {"heeler": self.binding()}}
        self.write_config({"projects": {str(self.project): local}})
        code, _ = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        code, report = self.run_setup("--skill-scope", "user", "--apply")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["mcp"]["scope"], "local")
        self.assertEqual(self.calls("add-json"), [])

    # Skill content and filesystem boundaries.

    def test_custom_or_linked_skill_is_refused(self):
        skill_dir = self.user_skill().parent
        skill_dir.mkdir(parents=True)
        self.user_skill().write_text("my own lead\n")
        code, _ = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertEqual(self.user_skill().read_text(), "my own lead\n")

        self.user_skill().unlink()
        skill_dir.rmdir()
        skill_dir.symlink_to(self.root)
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("plain directory", report["reason"])

        skill_dir.unlink()
        skill_dir.mkdir()
        self.user_skill().symlink_to(self.root / "elsewhere.md")
        code, _ = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertEqual(self.calls(), [])

    def test_dangling_skill_base_is_refused(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/skills").symlink_to(self.root / "missing")
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("dangling", report["reason"])
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(self.calls(), [])

    def test_failed_or_invalid_exports_change_nothing(self):
        cases = [
            {"FAKE_HEELER_FAIL": "bootstrap"},
            {"FAKE_HEELER_FAIL": "mcp"},
            {"FAKE_BOOTSTRAP": "---\nname: other\n---\n"},
            {"FAKE_BOOTSTRAP": "---\nname: heeler-lead\n---\nmodel invocable\n"},
        ]
        for change in cases:
            with self.subTest(change):
                code, report = self.run_setup(
                    "--scope", "user", "--apply", env=dict(self.env, **change)
                )
                self.assertEqual((code, report["changed"]), (2, "nothing"))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.config_path().exists())

    def test_names_and_options_cannot_become_cli_flags(self):
        for extra in (
            ("--name=--evil",),
            ("--name", "a\nb"),
            ("--state-dir", "/x\ny"),
            ("--state-dir", "/x\x7fy"),
        ):
            with self.subTest(extra):
                code, _ = self.run_setup("--scope", "user", "--apply", *extra)
                self.assertEqual(code, 2)
        self.assertEqual(self.calls(), [])

    # Container validation.

    def test_malformed_containers_are_refused_untouched(self):
        project = str(self.project)
        for data in (
            {"mcpServers": []},
            {"mcpServers": None},
            {"projects": []},
            {"projects": None},
            {"projects": {project: None}},
            {"projects": {project: {"mcpServers": None}}},
            {"projects": {project: "x"}},
            {"projects": {project: {"mcpServers": "x"}}},
            {"mcpServers": {"heeler": "x"}},
            ["not", "an", "object"],
        ):
            with self.subTest(data):
                before = self.write_config(data)
                code, _ = self.run_setup("--scope", "user", "--apply")
                self.assertEqual(code, 2)
                self.assertEqual(self.config_path().read_bytes(), before)
        self.config_path().unlink()
        self.config_path().symlink_to(self.root / "missing.json")
        code, report = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("dangling", report["reason"])
        self.assertEqual(self.calls(), [])

    def test_non_dangling_config_link_is_not_replaced_or_followed(self):
        target = self.root / "other-config.json"
        target.write_text(json.dumps({"mcpServers": {}}))
        before = target.read_bytes()
        self.config_path().symlink_to(target)
        code, _ = self.run_setup("--scope", "user", "--apply")
        self.assertEqual(code, 2)
        self.assertTrue(self.config_path().is_symlink())
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.calls(), [])

    # Existing definitions and explicit replacement.

    def test_project_scope_replacement_preserves_the_entry(self):
        mcp_json = self.project / ".mcp.json"
        entry = self.binding(self.old)
        mcp_json.write_text(json.dumps({"mcpServers": {"heeler": entry}}))
        before = mcp_json.read_bytes()
        code, report = self.run_setup(
            "--scope", "project", "--replace-command", self.old,
            "--backup-dir", str(self.backups), "--apply",
        )  # fmt: skip
        self.assertEqual((code, report["status"]), (0, "applied"), report)
        expected = json.loads(before)
        expected["mcpServers"]["heeler"]["command"] = str(self.heeler)
        self.assertEqual(json.loads(mcp_json.read_text()), expected)
        self.assertTrue(self.project_skill().exists())
        self.assertFalse(self.user_skill().exists())

    def test_local_scope_replacement_does_not_promote_the_skill(self):
        entry = self.binding(self.old, env={"TOKEN": SECRET})
        self.write_config(
            {
                "projects": {
                    str(self.project): {
                        "mcpServers": {"heeler": entry},
                        "disabledMcpServers": ["heeler"],
                    }
                }
            }
        )
        code, report = self.run_setup(
            "--scope",
            "local",
            "--skill-scope",
            "project",
            "--replace-command",
            self.old,
            "--backup-dir",
            str(self.backups),
            "--apply",
        )
        self.assertEqual((code, report["status"]), (0, "applied"), report)
        local = json.loads(self.config_path().read_text())["projects"][
            str(self.project)
        ]
        self.assertEqual(
            local["mcpServers"]["heeler"], dict(entry, command=str(self.heeler))
        )
        self.assertEqual(local["disabledMcpServers"], ["heeler"])
        self.assertFalse(self.user_skill().exists())
        self.assertTrue(self.project_skill().exists())

    def test_explicit_command_update_can_keep_legacy_arguments(self):
        entry = {"type": "stdio", "command": self.old, "env": {"TOKEN": SECRET}}
        self.write_config({"mcpServers": {"heeler": entry}})
        code, report = self.run_setup(*self.replace_args(), "--keep-args")
        self.assertEqual((code, report["status"]), (0, "applied"), report)
        self.assertEqual(
            json.loads(self.config_path().read_text())["mcpServers"]["heeler"],
            dict(entry, command=str(self.heeler)),
        )
        self.assertNotIn("args", report["mcp"])
        self.assertNotIn(SECRET, json.dumps(report))

    def test_changed_definition_is_refused_without_explicit_pin(self):
        _, before = self.old_user_binding()
        code, report = self.run_setup("--apply")
        self.assertEqual(code, 2)
        self.assertIn("--replace-command", report["reason"])
        for extra in (
            self.replace_args(old="/wrong/heeler"),
            self.replace_args()[2:],  # no explicit --scope
            ("--scope", "user", "--replace-command", self.old, "--apply"),
        ):
            with self.subTest(extra):
                code, _ = self.run_setup(*extra)
                self.assertEqual(code, 2)
        self.assertEqual(self.config_path().read_bytes(), before)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.backups.exists())

    def test_different_args_and_remote_transports_are_refused(self):
        for entry in (
            self.binding(self.old, args=["--state-dir", "/custom"]),
            self.binding(self.old, type="http", url="https://example.invalid"),
            self.binding(self.old, headers={"Authorization": SECRET}),
        ):
            with self.subTest(entry):
                before = self.write_config({"mcpServers": {"heeler": entry}})
                code, _ = self.run_setup(*self.replace_args())
                self.assertEqual(code, 2)
                self.assertEqual(self.config_path().read_bytes(), before)
        self.assertEqual(self.calls(), [])

    def test_explicit_replacement_preserves_everything_but_command(self):
        entry, _ = self.old_user_binding()
        code, report = self.run_setup(*self.replace_args())
        self.assertEqual((code, report["status"]), (0, "applied"), report)
        config = json.loads(self.config_path().read_text())
        expected = dict(entry, command=str(self.heeler))
        self.assertEqual(config["mcpServers"]["heeler"], expected)
        self.assertEqual(config["mcpServers"]["other"], {"command": "x"})
        self.assertEqual(config["unrelated"], {"keep": True})
        project = config["projects"][str(self.project)]
        self.assertEqual(project["disabledMcpServers"], ["heeler"])
        mutations = [c["argv"][:2] for c in self.calls() if c["argv"] != ["--version"]]
        self.assertEqual(mutations, [["mcp", "remove"], ["mcp", "add-json"]])
        for call in self.calls():
            self.assertNotIn(SECRET, " ".join(call["argv"]))
        recovery = Path(report["effects"]["recovery_copy"])
        self.assertEqual(stat.S_IMODE(recovery.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.backups.stat().st_mode), 0o700)
        self.assertEqual(json.loads(recovery.read_text())["definition"], entry)

    def test_replacement_refused_inside_claude_or_on_old_cli(self):
        _, before = self.old_user_binding()
        for change in ({"CLAUDECODE": "1"}, {"FAKE_CLAUDE_VERSION": "2.1.300"}):
            with self.subTest(change):
                env = dict(self.env, **change)
                code, _ = self.run_setup(*self.replace_args(), env=env)
                self.assertEqual(code, 2)
        self.assertEqual(self.config_path().read_bytes(), before)
        self.assertEqual(self.calls("remove"), [])
        self.assertFalse(self.backups.exists())

    def test_unsafe_backup_directory_is_refused_before_removal(self):
        _, before = self.old_user_binding()
        self.backups.mkdir()
        self.backups.chmod(0o755)
        code, report = self.run_setup(*self.replace_args())
        self.assertEqual(code, 2)
        self.assertIn("accessible", report["reason"])
        self.assertEqual(stat.S_IMODE(self.backups.stat().st_mode), 0o755)
        self.backups.rmdir()
        self.backups.symlink_to(self.root)
        code, _ = self.run_setup(*self.replace_args())
        self.assertEqual(code, 2)
        self.assertEqual(self.config_path().read_bytes(), before)
        self.assertEqual(self.calls("remove"), [])

    # Truthful partial effects.

    def test_remove_success_then_add_failure_reports_removed_state(self):
        self.old_user_binding()
        env = dict(self.env, FAKE_CLAUDE_FAIL="add-json")
        code, report = self.run_setup(*self.replace_args(), env=env)
        self.assertEqual((code, report["status"]), (1, "partial"))
        effects = report["effects"]
        self.assertEqual(effects["mcp"]["status"], "possibly_changed")
        self.assertIn("original was removed", effects["mcp"]["detail"])
        self.assertNotIn(SECRET, effects["mcp"]["detail"])
        self.assertTrue(Path(effects["recovery_copy"]).is_file())
        self.assertEqual(effects["skill"]["status"], "not_attempted")
        servers = json.loads(self.config_path().read_text())["mcpServers"]
        self.assertNotIn("heeler", servers)
        self.assertEqual(len(self.calls("add-json")), 1)

    def test_native_error_output_cannot_leak_short_preserved_values(self):
        entry = self.binding(self.old, env={"TOKEN": "Z7!"})
        self.write_config({"mcpServers": {"heeler": entry}})
        code, report = self.run_setup(
            *self.replace_args(), env=dict(self.env, FAKE_CLAUDE_FAIL="add-json")
        )
        self.assertEqual(code, 1)
        self.assertNotIn("Z7!", json.dumps(report))
        self.assertEqual(len(self.calls("add-json")), 1)

    def test_remove_failure_reports_unchanged_entry(self):
        _, before = self.old_user_binding()
        env = dict(self.env, FAKE_CLAUDE_FAIL="remove")
        code, report = self.run_setup(*self.replace_args(), env=env)
        self.assertEqual(code, 1)
        self.assertEqual(report["effects"]["mcp"]["status"], "failed")
        self.assertEqual(self.config_path().read_bytes(), before)
        self.assertEqual(self.calls("add-json"), [])

    def test_cli_error_after_write_is_not_reported_as_unchanged(self):
        env = dict(self.env, FAKE_CLAUDE_FAIL="add-json-after-write")
        code, report = self.run_setup("--scope", "user", "--apply", env=env)
        self.assertEqual(code, 1)
        self.assertEqual(report["effects"]["mcp"]["status"], "possibly_changed")
        self.assertIn("matches the plan", report["effects"]["mcp"]["detail"])
        self.assertEqual(report["effects"]["skill"]["status"], "not_attempted")
        self.assertEqual(len(self.calls("add-json")), 1)

    def test_skill_race_after_mcp_change_is_partial(self):
        args = self.namespace(scope="user")
        result = setup.plan(args, self.env)
        real_preflight = setup.preflight

        def racing_preflight(*values):
            real_preflight(*values)
            self.user_skill().parent.mkdir(parents=True)
            self.user_skill().write_text("someone else\n")

        setup.preflight = racing_preflight
        self.addCleanup(setattr, setup, "preflight", real_preflight)
        effects = setup.apply(args, result, self.env)
        self.assertEqual(effects["mcp"]["status"], "changed")
        self.assertEqual(effects["skill"]["status"], "failed")
        self.assertEqual(self.user_skill().read_text(), "someone else\n")

    def test_skill_error_after_publication_is_not_reported_as_unchanged(self):
        args = self.namespace(scope="user")
        result = setup.plan(args, self.env)
        original = setup.write_skill

        def publish_then_fail(path, data):
            original(path, data)
            raise OSError("injected post-publication error")

        setup.write_skill = publish_then_fail
        self.addCleanup(setattr, setup, "write_skill", original)
        effects = setup.apply(args, result, self.env)
        self.assertEqual(effects["skill"]["status"], "possibly_changed")
        self.assertEqual(self.user_skill().read_text(), BOOTSTRAP)

    def test_skill_added_in_another_scope_invalidates_the_plan(self):
        args = self.namespace(scope="user")
        result = setup.plan(args, self.env)
        self.project_skill().parent.mkdir(parents=True)
        self.project_skill().write_text(BOOTSTRAP)
        with self.assertRaises(setup.Refused):
            setup.apply(args, result, self.env)
        self.assertEqual(self.calls("add-json"), [])
        self.assertFalse(self.user_skill().exists())

    def test_writer_between_plan_and_apply_is_refused(self):
        self.write_config({"mcpServers": {"heeler": self.binding()}})
        args = self.namespace()
        result = setup.plan(args, self.env)
        changed = self.binding(args=["--state-dir", "/other"])
        before = self.write_config({"mcpServers": {"heeler": changed}})
        with self.assertRaises(setup.Refused):
            setup.apply(args, result, self.env)
        self.assertEqual(self.config_path().read_bytes(), before)
        self.assertFalse(self.user_skill().exists())


if __name__ == "__main__":
    unittest.main()
