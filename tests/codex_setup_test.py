#!/usr/bin/env python3
"""Scoped Codex setup checks using owned files and fake native executables."""

import ast
import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional
from unittest.mock import patch

import tomllib

SOURCE = Path(__file__).resolve().parent.parent
SCRIPT = SOURCE / "integrations/codex/setup.py"
spec = importlib.util.spec_from_file_location("codex_setup", SCRIPT)
assert spec is not None and spec.loader is not None
setup = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = setup
spec.loader.exec_module(setup)
BOOTSTRAP = (SOURCE / "skills/heeler-lead/SKILL.md").read_bytes()


class CodexSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="heeler-codex-setup-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / 'project $ with "quotes" and \\ Unicode 🐕'
        self.native = self.root / "native"
        for directory in [
            self.home,
            self.project,
            self.native / "scripts",
            self.native / "bin",
        ]:
            directory.mkdir(parents=True)
        self.codex_home = self.home / ".codex"
        self.state = self.root / 'state " $ \\ \n 🐕 \x7f'
        self.binding = {
            "command": str(self.native / "bin/heeler"),
            "args": ["--herdr-bin", 'herdr " $ \\ 🐕', "--state-dir", str(self.state)],
        }
        self.calls = self.root / "calls.jsonl"
        self.render_cases = {}
        self.renderer_catalog = self.root / "render-cases.json"
        self.environment = {
            **os.environ,
            "HOME": str(self.home),
            "CODEX_HOME": str(self.codex_home),
            "PYTHONDONTWRITEBYTECODE": "1",
            "HEELER_FIXTURE_CALLS": str(self.calls),
            "HEELER_FIXTURE_RENDER_CASES": str(self.renderer_catalog),
        }
        check = self.native / "scripts/install.py"
        check.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "with open(os.environ['HEELER_FIXTURE_CALLS'], 'a') as f:\n"
            "    f.write(json.dumps(['check', *sys.argv[1:]]) + '\\n')\n"
            "assert sys.argv[1:] == ['--check']\n"
            "print(json.dumps({'binary': str(Path(__file__).resolve().parents[1] / 'bin/heeler')}))\n"
        )
        binary = self.native / "bin/heeler"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import base64, json, os, stat, sys\nfrom pathlib import Path\n"
            "with open(os.environ['HEELER_FIXTURE_CALLS'], 'a') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if sys.argv[-2:] == ['export', 'mcp']:\n"
            f"    print({json.dumps(self.binding, ensure_ascii=False)!r})\n"
            "elif sys.argv[1:] == ['export', 'bootstrap']:\n"
            f"    sys.stdout.buffer.write({BOOTSTRAP!r})\n"
            "elif sys.argv[5:7] == ['render', 'codex']:\n"
            "    assert sys.argv[7] == '--input' and sys.argv[9] == '--output'\n"
            "    original = Path(sys.argv[8])\n"
            "    target = Path(sys.argv[10])\n"
            "    assert stat.S_IMODE(original.stat().st_mode) == 0o600\n"
            "    assert stat.S_IMODE(original.parent.stat().st_mode) == 0o700\n"
            "    data = original.read_bytes()\n"
            f"    if data == {setup.config_bytes(self.binding)!r}:\n"
            "        candidate, created = data, False\n"
            "    else:\n"
            "        cases = json.loads(Path(os.environ['HEELER_FIXTURE_RENDER_CASES']).read_text())\n"
            "        case = cases.get(base64.b64encode(data).decode())\n"
            "        if case is None:\n            print('fixture refused', file=sys.stderr)\n            raise SystemExit(2)\n"
            "        assert sys.argv[11:] == case['flags']\n"
            "        candidate = base64.b64decode(case['output'])\n"
            "        created = case['created_entry']\n"
            "    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            "    with os.fdopen(fd, 'wb') as f:\n"
            "        f.write(candidate)\n        f.flush()\n        os.fsync(f.fileno())\n"
            "    print(json.dumps({'changed': data != candidate, 'output_written': True, 'created_entry': created}))\n"
            "else:\n    raise SystemExit(3)\n"
        )
        binary.chmod(0o700)
        self.native_render = setup.render_config
        renderer_patch = patch.object(
            setup, "render_config", side_effect=self.fake_render
        )
        renderer_patch.start()
        self.addCleanup(renderer_patch.stop)

    def fake_render(self, binding, original, replace_command, keep_args):
        self.assertEqual(binding, self.binding)
        if original == setup.config_bytes(binding):
            return setup.Rendered(original, False, False)
        case = self.render_cases.get(original)
        if case is None or case[2:] != (replace_command, keep_args):
            raise setup.BoundaryError("contract fake refused the fixture")
        output, created_entry, _, _ = case
        return setup.Rendered(output, output != original, created_entry)

    def render_case(
        self, original, output, *, created_entry=True, expected=None, keep=False
    ):
        self.render_cases[original] = (output, created_entry, expected, keep)
        catalog = {}
        for data, (candidate, created, command, keep_args) in self.render_cases.items():
            flags = []
            if command is not None:
                flags += ["--replace-command", command]
            if keep_args:
                flags.append("--keep-args")
            catalog[base64.b64encode(data).decode()] = {
                "output": base64.b64encode(candidate).decode(),
                "created_entry": created,
                "flags": flags,
            }
        self.renderer_catalog.write_text(json.dumps(catalog))
        self.renderer_catalog.chmod(0o600)

    def plan(
        self,
        mcp: Optional[str] = "project",
        skill: Optional[str] = "project",
        **options,
    ):
        return setup.make_plan(
            self.project,
            self.home,
            self.codex_home,
            self.binding,
            BOOTSTRAP,
            mcp,
            skill,
            **options,
        )

    def cli(self, *extra):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--native-root",
                str(self.native),
                "--project",
                str(self.project),
                "--herdr-bin",
                self.binding["args"][1],
                "--state-dir",
                str(self.state),
                *extra,
            ],
            env=self.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.stderr, b"")
        return result.returncode, json.loads(result.stdout)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_setup_uses_python_39_syntax_and_no_toml_dependency(self):
        source = SCRIPT.read_text()
        ast.parse(source, feature_version=(3, 9))
        self.assertNotIn("import toml", source)

    def test_exports_check_installation_first_and_keep_structured_special_paths(self):
        with patch.dict(os.environ, self.environment, clear=True):
            binding, bootstrap = setup.exports(
                self.native, self.binding["args"][1], self.state
            )
        self.assertEqual(binding, self.binding)
        self.assertEqual(bootstrap, BOOTSTRAP)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(calls[0], ["check", "--check"])
        self.assertEqual(calls[1], [*self.binding["args"], "export", "mcp"])
        self.assertEqual(calls[2], ["export", "bootstrap"])
        parsed = tomllib.loads(setup.config_bytes(binding).decode())
        self.assertEqual(parsed["mcp_servers"]["heeler"], binding)
        self.assertEqual(
            setup.POLICY.read_bytes(), b"policy:\n  allow_implicit_invocation: false\n"
        )

    def test_native_failure_does_not_repeat_diagnostics_or_attempt_exports(self):
        (self.native / "scripts/install.py").write_text(
            "import sys\nprint('preserved-secret', file=sys.stderr)\nraise SystemExit(1)\n"
        )
        code, result = self.cli("--mcp-scope", "project", "--skill-scope", "project")
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "blocked")
        self.assertNotIn("preserved-secret", json.dumps(result))
        self.assertFalse(self.calls.exists())
        self.assertFalse((self.project / ".codex").exists())

    def test_failed_bootstrap_export_does_not_publish_a_partial_setup(self):
        binary = self.native / "bin/heeler"
        binary.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            "if sys.argv[-2:] == ['export', 'mcp']:\n"
            f"    print({json.dumps(self.binding, ensure_ascii=False)!r})\n"
            "else:\n    print('private diagnostic', file=sys.stderr)\n    raise SystemExit(1)\n"
        )
        code, result = self.cli("--mcp-scope", "project", "--skill-scope", "project")
        self.assertEqual(code, 1)
        self.assertNotIn("private diagnostic", json.dumps(result))
        self.assertFalse((self.project / ".codex").exists())
        self.assertFalse((self.project / ".agents").exists())

    def test_invalid_exports_are_rejected_before_any_setup_write(self):
        variants = [
            {**self.binding, "command": "/some-other/heeler"},
            {**self.binding, "args": ["--state-dir", str(self.state)]},
            {**self.binding, "env": {"SECRET": "preserved-secret"}},
        ]
        checked = json.dumps({"binary": self.binding["command"]}).encode()
        for binding in variants:
            with (
                self.subTest(binding=binding),
                patch.object(
                    setup, "run", side_effect=[checked, json.dumps(binding).encode()]
                ),
            ):
                with self.assertRaises(setup.BoundaryError):
                    setup.exports(self.native, self.binding["args"][1], self.state)
        with self.assertRaises(setup.BoundaryError):
            setup.parse_json(b'{"command":"first", "command":"second"}')
        with patch.object(
            setup,
            "run",
            side_effect=[checked, json.dumps(self.binding).encode(), b"not a skill"],
        ):
            with self.assertRaises(setup.BoundaryError):
                setup.exports(self.native, self.binding["args"][1], self.state)

    def test_dry_run_requires_separate_scopes_and_changes_no_files(self):
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertIsNone(result["scopes"]["config"])
        self.assertIsNone(result["scopes"]["skill"])
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.project / ".codex").exists())
        code, result = self.cli("--apply")
        self.assertEqual(code, 1)
        self.assertIn("both explicit scopes", result["error"])

    def test_split_scopes_create_only_new_private_files_and_are_idempotent(self):
        config = self.home / ".codex/config.toml"
        secret = b'# preserve comments\nmodel = "custom"\n[unknown]\nsecret="preserved-secret"\n'
        self.write(config, secret)
        code, planned = self.cli("--mcp-scope", "project", "--skill-scope", "user")
        self.assertEqual(code, 0)
        self.assertNotIn("preserved-secret", json.dumps(planned))
        self.assertFalse((self.project / ".codex").exists())
        code, result = self.cli(
            "--mcp-scope",
            "project",
            "--skill-scope",
            "user",
            "--apply",
            "--expected-plan",
            planned["expected_plan"],
        )
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "files_verified")
        self.assertEqual(config.read_bytes(), secret)
        installed = self.project / ".codex/config.toml"
        self.assertEqual(
            tomllib.loads(installed.read_text())["mcp_servers"]["heeler"], self.binding
        )
        self.assertEqual(installed.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            (self.home / ".agents/skills/heeler-lead/SKILL.md").read_bytes(), BOOTSTRAP
        )
        self.assertEqual(
            (self.home / ".agents/skills/heeler-lead/agents/openai.yaml").read_bytes(),
            setup.POLICY.read_bytes(),
        )
        again = self.plan(mcp="project", skill="user")
        self.assertEqual(again.writes, [])
        self.assertEqual(again.blockers, [])
        self.assertEqual(setup.apply_plan(again, again.pin())["effects"], [])

    def test_scope_discovery_preserves_each_existing_resource_without_promotion(self):
        self.write(self.project / ".codex/config.toml", b"# custom project config\n")
        self.write(self.home / ".agents/skills/heeler-lead/SKILL.md", b"custom skill")
        plan = self.plan(None, None)
        self.assertEqual(plan.scopes, {"config": None, "skill": "user"})
        self.assertTrue(plan.blockers)
        self.assertFalse(self.codex_home.exists())
        self.assertFalse((self.project / ".agents").exists())

    def test_aliasing_user_and_project_resource_paths_is_ambiguous(self):
        with self.assertRaisesRegex(setup.BoundaryError, "scope is ambiguous"):
            setup.make_plan(
                self.project,
                self.home,
                self.project / ".codex",
                self.binding,
                BOOTSTRAP,
                "project",
                "user",
            )

    def test_same_binary_basename_does_not_authorize_an_existing_binding_update(self):
        previous = {
            **self.binding,
            "command": str(self.root / "previous-generation/bin/heeler"),
        }
        path = self.project / ".codex/config.toml"
        content = setup.config_bytes(previous)
        self.write(path, content)
        plan = self.plan()
        self.assertTrue(plan.blockers)
        self.assertEqual(setup.apply_plan(plan, plan.pin())["effects"], [])
        self.assertEqual(path.read_bytes(), content)

    def test_existing_custom_or_malformed_toml_is_preserved_byte_for_byte(self):
        path = self.project / ".codex/config.toml"
        for content in [
            b'[mcp_servers.heeler]\ncommand="custom"\nargs=["--custom"]\n[mcp_servers.heeler.env]\nSECRET="preserved-secret"\n',
            b'# formatting\n[mcp_servers.other]\ncommand="other"\nunknown=true\n',
            b"not = [valid TOML\n",
            b"\xff\xfe",
        ]:
            with self.subTest(content=content):
                self.write(path, content)
                plan = self.plan()
                result = setup.apply_plan(plan, plan.pin())
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(path.read_bytes(), content)
                self.assertFalse((self.project / ".agents").exists())
                self.assertNotIn("preserved-secret", json.dumps(plan.public()))

    def test_linked_files_directories_hardlinks_and_fifo_are_refused(self):
        source = self.root / "foreign"
        source.write_bytes(b"preserved-secret")
        config = self.project / ".codex/config.toml"
        config.parent.mkdir()
        for create in [
            lambda: config.symlink_to(source),
            lambda: os.link(source, config),
            lambda: os.mkfifo(config),
        ]:
            create()
            with self.assertRaises(setup.BoundaryError):
                self.plan()
            config.unlink()
        config.parent.rmdir()
        config.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(setup.BoundaryError):
            self.plan()
        self.assertEqual(source.read_bytes(), b"preserved-secret")

    def test_custom_skill_policy_and_incomplete_skill_are_not_replaced(self):
        directory = self.project / ".agents/skills/heeler-lead"
        self.write(directory / "SKILL.md", b"custom role instructions")
        first = self.plan()
        self.assertTrue(first.blockers)
        self.assertEqual(setup.apply_plan(first, first.pin())["effects"], [])
        self.assertEqual(
            (directory / "SKILL.md").read_bytes(), b"custom role instructions"
        )
        self.write(directory / "SKILL.md", BOOTSTRAP)
        incomplete = self.plan()
        self.assertIn(
            "existing skill is incomplete; preserve it for explicit review",
            incomplete.blockers,
        )
        self.write(
            directory / "agents/openai.yaml",
            b"policy:\n  allow_implicit_invocation: true\n",
        )
        custom_policy = self.plan()
        self.assertIn(
            "custom skill/policy preserved; no automatic replacement",
            custom_policy.blockers,
        )

    def test_existing_empty_or_custom_skill_directory_is_not_adopted(self):
        directory = self.project / ".agents/skills/heeler-lead"
        directory.mkdir(parents=True)
        for extra in [None, directory / "custom.txt"]:
            if extra is not None:
                extra.write_bytes(b"custom")
            plan = self.plan()
            self.assertIn(
                "existing skill directory preserved; no automatic adoption",
                plan.blockers,
            )
            self.assertEqual(setup.apply_plan(plan, plan.pin())["effects"], [])

    def test_full_prior_state_and_pin_are_rechecked_before_effects(self):
        self.codex_home.mkdir()
        path = self.codex_home / "config.toml"
        path.write_bytes(b'# custom scope\nmodel="original"\n')
        plan = self.plan()
        self.assertEqual(setup.apply_plan(plan, "wrong-pin")["effects"], [])
        path.write_bytes(b'# custom scope\nmodel="raced"\n')
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(result["effects"], [])
        self.assertFalse((self.project / ".codex").exists())

    def test_concurrent_creator_is_never_overwritten(self):
        (self.project / ".codex").mkdir()
        plan = self.plan()
        original = setup.create_file

        def raced(path, data, known, effects):
            path.write_bytes(b"concurrent custom content")
            return original(path, data, known, effects)

        with patch.object(setup, "create_file", side_effect=raced):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(result["effects"], [])
        self.assertEqual(
            (self.project / ".codex/config.toml").read_bytes(),
            b"concurrent custom content",
        )

    def test_matching_selected_entry_is_rechecked_in_full_before_creating_skill(self):
        path = self.project / ".codex/config.toml"
        self.write(path, setup.config_bytes(self.binding))
        plan = self.plan()
        self.assertEqual(plan.blockers, [])
        path.write_bytes(
            path.read_bytes() + b'\n[mcp_servers.heeler.env]\nSECRET="new"\n'
        )
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(result["effects"], [])
        self.assertFalse((self.project / ".agents").exists())

    def test_partial_failure_retains_files_and_reports_effects_without_rollback(self):
        plan = self.plan()
        original = setup.create_file
        count = 0

        def fail_after_config(path, data, known, effects):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("secret diagnostic not repeated")
            return original(path, data, known, effects)

        with patch.object(setup, "create_file", side_effect=fail_after_config):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(
            (self.project / ".codex/config.toml").read_bytes(),
            setup.config_bytes(self.binding),
        )
        self.assertTrue(result["effects"])
        self.assertNotIn("secret diagnostic", json.dumps(result))
        self.assertFalse((self.project / ".agents").exists())

    def test_sync_failure_after_exclusive_creation_is_reported_as_possibly_changed(
        self,
    ):
        (self.project / ".codex").mkdir()
        plan = self.plan()
        with patch.object(setup.os, "fsync", side_effect=OSError("sync failed")):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(
            result["effects"],
            [{"file_created_or_partial": str(self.project / ".codex/config.toml")}],
        )
        self.assertTrue((self.project / ".codex/config.toml").exists())

    def occupied_fixture(self, *, update=False, legacy_args=None):
        path = self.project / ".codex/config.toml"
        backup = self.root / "private recovery"
        old_command = str(self.root / 'previous " $ \\ 🐕/bin/heeler')
        original = b'# keep formatting\nmodel = "chosen-model"\n[future]\noption = { enabled = true }\n'
        if update:
            arguments = legacy_args if legacy_args is not None else self.binding["args"]
            encoded_args = ", ".join(setup.toml_string(value) for value in arguments)
            original += (
                "[mcp_servers.heeler]\n"
                f"command = {setup.toml_string(old_command)} # keep command comment\n"
                f"args = [{encoded_args}]\n"
                "enabled = false\nunknown = { keep = 7 }\n"
                '[mcp_servers.heeler.env]\nTOKEN = "synthetic-preserved-secret"\n'
            ).encode()
            output = original.replace(
                setup.toml_string(old_command).encode(),
                setup.toml_string(self.binding["command"]).encode(),
                1,
            )
        else:
            original += b'[mcp_servers.other]\ncommand = "unrelated"\n[another]\nsecret="synthetic-preserved-secret"\n'
            output = original + b"\n" + setup.config_bytes(self.binding)
        self.write(path, original)
        path.chmod(0o640)
        self.render_case(
            original,
            output,
            created_entry=not update,
            expected=old_command if update else None,
            keep=legacy_args is not None,
        )
        options: dict = {"backup_dir": backup}
        if update:
            options["replace_command"] = old_command
        if legacy_args is not None:
            options["keep_args"] = True
        return path, original, output, backup, options

    def recovery_bytes(self, backup):
        files = list(backup.glob("codex-config-*.toml"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        return files[0].read_bytes()

    def test_occupied_unrelated_config_addition_preserves_bytes_mode_and_recovery(self):
        path, original, output, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        self.assertEqual(plan.blockers, [])
        self.assertEqual(plan.discovery["project"]["config"], "entry_absent")
        self.assertEqual(plan.public()["would_replace"], [str(path)])
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "files_verified", result)
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.recovery_bytes(backup), original)
        self.assertNotIn("synthetic-preserved-secret", json.dumps(result))
        self.assertFalse(list(path.parent.glob(".heeler-codex-*")))

    def test_command_update_requires_exact_explicit_prior_scope_and_private_backup(
        self,
    ):
        path, original, output, backup, options = self.occupied_fixture(update=True)
        for bad in [
            {"backup_dir": backup},
            {**options, "replace_command": str(self.root / "same-basename/bin/heeler")},
            {"replace_command": options["replace_command"]},
        ]:
            plan = self.plan(**bad)
            self.assertTrue(plan.blockers)
            self.assertEqual(setup.apply_plan(plan, plan.pin())["effects"], [])
            self.assertEqual(path.read_bytes(), original)
        implicit = self.plan(mcp=None, **options)
        self.assertEqual(implicit.scopes["config"], "project")
        self.assertIn(
            "occupied config update requires explicit --mcp-scope", implicit.blockers
        )
        plan = self.plan(**options)
        self.assertEqual(plan.blockers, [])
        self.assertNotIn(options["replace_command"], json.dumps(plan.public()))
        self.assertNotIn(options["replace_command"], repr(plan))
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "files_verified")
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(self.recovery_bytes(backup), original)
        self.assertFalse(
            tomllib.loads(output.decode())["mcp_servers"]["heeler"]["enabled"]
        )

    def test_legacy_args_need_deliberate_keep_and_never_enter_child_argv(self):
        path, original, output, backup, options = self.occupied_fixture(
            update=True,
            legacy_args=[
                "--state-dir",
                "/synthetic/legacy",
                "--legacy",
                "synthetic-preserved-secret",
            ],
        )
        no_keep = {key: value for key, value in options.items() if key != "keep_args"}
        self.assertTrue(self.plan(**no_keep).blockers)
        with patch.dict(os.environ, self.environment, clear=True):
            rendered = self.native_render(
                self.binding, original, options["replace_command"], True
            )
        self.assertEqual(rendered.data, output)
        calls = self.calls.read_text()
        self.assertNotIn("synthetic-preserved-secret", calls)
        self.assertIn("--keep-args", calls)
        native_call = json.loads(calls.splitlines()[-1])
        self.assertEqual(native_call[:6], [*self.binding["args"], "render", "codex"])
        staged_input = Path(native_call[native_call.index("--input") + 1])
        self.assertFalse(staged_input.parent.exists())
        result = setup.apply_plan(self.plan(**options), self.plan(**options).pin())
        self.assertEqual(result["status"], "files_verified")
        parsed = tomllib.loads(path.read_text())
        self.assertEqual(
            parsed["mcp_servers"]["heeler"]["args"],
            tomllib.loads(original.decode())["mcp_servers"]["heeler"]["args"],
        )
        self.assertEqual(self.recovery_bytes(backup), original)

    def test_unchanged_custom_args_and_disabled_binding_are_reused_without_repair(self):
        path = self.project / ".codex/config.toml"
        original = (
            "[mcp_servers.heeler]\n"
            f"command = {setup.toml_string(self.binding['command'])}\n"
            'args = ["--legacy", "synthetic-preserved-secret"]\n'
            'enabled = false\nunknown_option = "keep"\n'
        ).encode()
        self.write(path, original)
        before = path.stat()
        self.render_case(original, original, created_entry=False, keep=True)
        self.assertTrue(self.plan().blockers)
        plan = self.plan(keep_args=True)
        self.assertEqual(plan.blockers, [])
        self.assertEqual(plan.public()["would_replace"], [])
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "files_verified")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(path.stat().st_ino, before.st_ino)
        self.assertFalse(
            tomllib.loads(path.read_text())["mcp_servers"]["heeler"]["enabled"]
        )

    def test_scope_discovery_uses_renderer_entry_evidence_separately_from_file_presence(
        self,
    ):
        self.write(self.codex_home / "config.toml", setup.config_bytes(self.binding))
        project_original = b'# unrelated but valid project config\nmodel="custom"\n'
        self.write(self.project / ".codex/config.toml", project_original)
        self.render_case(
            project_original, project_original + setup.config_bytes(self.binding)
        )
        plan = self.plan(mcp=None, skill="project")
        self.assertEqual(plan.scopes["config"], "user")
        self.assertEqual(plan.blockers, [])
        self.assertEqual(plan.discovery["project"]["config"], "entry_absent")
        self.assertEqual(plan.public()["would_replace"], [])

    def test_existing_recovery_filename_is_not_overwritten_or_retried(self):
        path, original, _, backup, options = self.occupied_fixture()
        backup.mkdir(mode=0o700)
        collision = backup / "codex-config-collision.toml"
        collision.write_bytes(b"existing recovery")
        plan = self.plan(**options)
        with patch.object(setup.uuid, "uuid4") as nonce:
            nonce.return_value.hex = "collision"
            result = setup.apply_plan(plan, plan.pin())
            nonce.assert_called_once()
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(collision.read_bytes(), b"existing recovery")
        self.assertEqual(path.read_bytes(), original)

    def test_inline_dotted_and_omitted_args_are_native_renderer_responsibility(self):
        for original in [
            b'# inline\nmcp_servers.heeler = { command="/previous/heeler", env={TOKEN="synthetic-preserved-secret"}, enabled=false }\n',
            b'# dotted\nmcp_servers.heeler.command="/previous/heeler"\nmcp_servers.heeler.future=9\n',
        ]:
            output = original.replace(
                b'"/previous/heeler"',
                setup.toml_string(self.binding["command"]).encode(),
            )
            self.render_case(
                original,
                output,
                created_entry=False,
                expected="/previous/heeler",
                keep=True,
            )
            with patch.dict(os.environ, self.environment, clear=True):
                rendered = self.native_render(
                    self.binding, original, "/previous/heeler", True
                )
            self.assertEqual(rendered.data, output)
            self.assertNotIn(
                "args", tomllib.loads(output.decode())["mcp_servers"]["heeler"]
            )

    def test_contract_renderer_receipt_and_private_output_are_validated(self):
        original = b"# synthetic-preserved-secret\n"

        def returned(data, receipt=None, mode=0o600, linked=False):
            def fake_run(argv, _cwd):
                self.assertNotIn("synthetic-preserved-secret", repr(argv))
                source = Path(argv[argv.index("--input") + 1])
                target = Path(argv[argv.index("--output") + 1])
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(source.stat().st_mode & 0o777, 0o600)
                if linked:
                    target.symlink_to(source)
                else:
                    target.write_bytes(data)
                    target.chmod(mode)
                return json.dumps(
                    receipt
                    or {"changed": True, "output_written": True, "created_entry": True}
                ).encode()

            return fake_run

        for fake in [
            returned(b"candidate", mode=0o644),
            returned(b"candidate", linked=True),
            returned(
                b"candidate",
                {"changed": 1, "output_written": True, "created_entry": True},
            ),
            returned(
                b"candidate",
                {"changed": False, "output_written": True, "created_entry": False},
            ),
            returned(
                b"candidate",
                {"changed": True, "output_written": False, "created_entry": True},
            ),
            returned(
                b"candidate",
                {
                    "changed": True,
                    "output_written": True,
                    "created_entry": True,
                    "secret": "synthetic-preserved-secret",
                },
            ),
            returned(b"\xff"),
        ]:
            with patch.object(setup, "run", side_effect=fake):
                with self.assertRaises(setup.BoundaryError) as failure:
                    self.native_render(self.binding, original, None, False)
                self.assertNotIn("synthetic-preserved-secret", str(failure.exception))

    def test_native_contract_fake_cli_addition_and_update_round_trip(self):
        path, original, output, backup, options = self.occupied_fixture(update=True)
        arguments = [
            "--mcp-scope",
            "project",
            "--skill-scope",
            "project",
            "--replace-command",
            options["replace_command"],
            "--backup-dir",
            str(backup),
        ]
        code, plan = self.cli(*arguments)
        self.assertEqual(code, 0, plan)
        self.assertEqual(path.read_bytes(), original)
        code, result = self.cli(
            *arguments, "--apply", "--expected-plan", plan["expected_plan"]
        )
        self.assertEqual(code, 0, result)
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(self.recovery_bytes(backup), original)
        self.assertNotIn("synthetic-preserved-secret", json.dumps(result))
        self.assertNotIn("synthetic-preserved-secret", self.calls.read_text())

    def test_backup_directory_links_or_public_mode_are_refused(self):
        path, original, _, backup, options = self.occupied_fixture()
        backup.mkdir(mode=0o755)
        backup.chmod(0o755)
        with self.assertRaises(setup.BoundaryError):
            self.plan(**options)
        backup.rmdir()
        private = self.root / "other-private"
        private.mkdir(mode=0o700)
        backup.symlink_to(private, target_is_directory=True)
        with self.assertRaises(setup.BoundaryError):
            self.plan(**options)
        self.assertEqual(path.read_bytes(), original)

    def test_backup_change_or_config_replacement_after_planning_aborts_before_effects(
        self,
    ):
        path, original, _, backup, options = self.occupied_fixture()
        backup.mkdir(mode=0o700)
        plan = self.plan(**options)
        backup.chmod(0o755)
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(result["effects"], [])
        backup.chmod(0o700)
        plan = self.plan(**options)
        raced = path.with_name("raced.toml")
        raced.write_bytes(original)
        raced.chmod(0o640)
        os.replace(raced, path)
        result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "no_setup_writes")
        self.assertEqual(list(backup.iterdir()), [])

    def test_changes_after_backup_and_before_publication_are_refused(self):
        path, _, _, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        original_check = setup.require_original
        calls = 0

        def raced(original):
            nonlocal calls
            calls += 1
            if calls == 3:
                path.write_bytes(b"concurrent data after candidate write")
            return original_check(original)

        with patch.object(setup, "require_original", side_effect=raced):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(path.read_bytes(), b"concurrent data after candidate write")
        self.assertTrue(list(backup.glob("*.toml")))
        self.assertFalse(
            any("config_replace_attempted" in effect for effect in result["effects"])
        )

    def test_backup_failure_prevents_config_replacement_and_preserves_recovery(self):
        path, original, _, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        create = setup.create_file

        def fail_after_backup(path, data, known, effects):
            create(path, data, known, effects)
            raise OSError("sync may have failed")

        with patch.object(setup, "create_file", side_effect=fail_after_backup):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.recovery_bytes(backup), original)
        self.assertFalse(
            any("config_replace_attempted" in effect for effect in result["effects"])
        )

    def test_rename_error_after_effect_is_uncertain_and_never_rolled_back(self):
        path, original, output, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        rename = setup.os.replace

        def uncertain(*args, **kwargs):
            rename(*args, **kwargs)
            raise OSError("after effect")

        with patch.object(setup.os, "replace", side_effect=uncertain):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(self.recovery_bytes(backup), original)
        self.assertTrue(
            any("config_replace_attempted" in effect for effect in result["effects"])
        )

    def test_post_replace_sync_failure_is_reported_without_retry(self):
        path, original, output, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        rename, sync = setup.os.replace, setup.os.fsync
        replaced = False

        def publish(*args, **kwargs):
            nonlocal replaced
            rename(*args, **kwargs)
            replaced = True

        def fail_after_publish(descriptor):
            if replaced:
                raise OSError("post replacement sync failure")
            sync(descriptor)

        with (
            patch.object(setup.os, "replace", side_effect=publish),
            patch.object(setup.os, "fsync", side_effect=fail_after_publish),
        ):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(self.recovery_bytes(backup), original)

    def test_read_back_failure_keeps_backup_and_reports_possible_change(self):
        path, original, output, backup, options = self.occupied_fixture()
        plan = self.plan(**options)
        rename, observe = setup.os.replace, setup.snapshot
        replaced = False

        def publish(*args, **kwargs):
            nonlocal replaced
            rename(*args, **kwargs)
            replaced = True

        def inconsistent(selected):
            result = observe(selected)
            if replaced and selected == path:
                result.data = b"inconsistent read-back"
            return result

        with (
            patch.object(setup.os, "replace", side_effect=publish),
            patch.object(setup, "snapshot", side_effect=inconsistent),
        ):
            result = setup.apply_plan(plan, plan.pin())
        self.assertEqual(result["status"], "partial_or_possibly_changed")
        self.assertEqual(path.read_bytes(), output)
        self.assertEqual(self.recovery_bytes(backup), original)

    def test_malformed_remote_and_non_string_entries_refused_without_disclosing_content(
        self,
    ):
        path = self.project / ".codex/config.toml"
        for original in [
            b'[mcp_servers.heeler]\nurl="https://synthetic.invalid/mcp?token=synthetic-preserved-secret"\n',
            b"[mcp_servers.heeler]\ncommand=42\n",
            b'[mcp_servers.heeler]\nargs="synthetic-preserved-secret"\n',
            b'broken = ["synthetic-preserved-secret"\n',
        ]:
            self.write(path, original)
            plan = self.plan(backup_dir=self.root / "recovery")
            self.assertTrue(plan.blockers)
            self.assertEqual(setup.apply_plan(plan, plan.pin())["effects"], [])
            self.assertEqual(path.read_bytes(), original)
            self.assertNotIn("synthetic-preserved-secret", json.dumps(plan.public()))


if __name__ == "__main__":
    unittest.main()
