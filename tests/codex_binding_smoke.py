#!/usr/bin/env python3
"""Pair actual native exports/TOML renderer with setup, in owned Python3.9 state."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent


def main():
    binary = Path(sys.argv[1]).resolve()
    interpreter = sys.argv[2] if len(sys.argv) > 2 else sys.executable
    with tempfile.TemporaryDirectory(prefix="heeler-codex-binding-") as directory:
        root = Path(directory).resolve()
        native = root / "native"
        project = root / "project"
        home = root / "home"
        for path in [native / "scripts", project / ".codex", home / ".codex"]:
            path.mkdir(parents=True)
        # Fixture installation check only. Artifact checksums are tested separately.
        (native / "scripts/install.py").write_text(
            "import json\nprint(json.dumps({'binary': " + repr(str(binary)) + "}))\n"
        )
        state = root / "state"
        backups = root / "recovery"
        config = project / ".codex/config.toml"
        secret = "SYNTHETIC-CODEX-PRIVATE"
        initial = f'model = "chosen" # retain\n[mcp_servers.other]\ncommand="/other"\n[model_providers.private]\napi_key="{secret}"\n'
        config.write_text(initial)
        config.chmod(0o640)
        (home / ".codex/config.toml").write_text('model="user preference"\n')
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("HERDR_", "HEELER_", "CODEX_"))
        }
        env.update(HOME=str(home), CODEX_HOME=str(home / ".codex"))
        base = [
            interpreter,
            "-I",
            "-B",
            str(SOURCE / "integrations/codex/setup.py"),
            "--native-root",
            str(native),
            "--project",
            str(project),
            "--state-dir",
            str(state),
            "--mcp-scope",
            "project",
            "--skill-scope",
            "project",
            "--backup-dir",
            str(backups),
        ]

        def setup(*extra):
            result = subprocess.run(
                [*base, *extra], env=env, capture_output=True, timeout=30
            )
            assert not result.stderr, result.stderr
            assert secret.encode() not in result.stdout
            value = json.loads(result.stdout)
            assert result.returncode == 0, value
            return value

        plan = setup()
        assert plan["status"] == "planned"
        assert config.read_text() == initial and not backups.exists()
        applied = setup("--apply", "--expected-plan", plan["expected_plan"])
        assert applied["status"] == "files_verified"
        assert (
            initial.splitlines()[0] in config.read_text()
            and secret in config.read_text()
        )
        assert (config.stat().st_mode & 0o777) == 0o640
        skill = project / ".agents/skills/heeler-lead"
        assert (skill / "SKILL.md").read_bytes() == subprocess.check_output(
            [str(binary), "export", "bootstrap"], env=env
        )
        assert (
            "allow_implicit_invocation: false"
            in (skill / "agents/openai.yaml").read_text()
        )
        assert not state.exists()
        assert not (home / ".agents").exists()
        assert (home / ".codex/config.toml").read_text() == 'model="user preference"\n'
        matching = setup()
        assert matching["status"] == "planned" and not matching["would_replace"]
        # Deliberate synthetic legacy binding: command-only refresh keeps old scope.
        old = "/fixture/legacy/heeler"
        legacy = f'model="chosen" # keep\n[mcp_servers.heeler]\ncommand="{old}" # pin\nenabled=false\n[mcp_servers.heeler.env]\nTOKEN="{secret}"\n'
        config.write_text(legacy)
        flags = ["--replace-command", old, "--keep-args"]
        plan = setup(*flags)
        applied = setup(*flags, "--apply", "--expected-plan", plan["expected_plan"])
        assert applied["status"] == "files_verified"
        assert "enabled=false" in config.read_text() and secret in config.read_text()
        recovery = [
            Path(effect["durable_recovery_file"])
            for effect in applied["effects"]
            if "durable_recovery_file" in effect
        ]
        assert recovery and recovery[-1].read_bytes() == legacy.encode()
        assert (recovery[-1].stat().st_mode & 0o777) == 0o600
        assert not state.exists()
    print(
        "Codex binding smoke: actual native export/render with isolated setup, occupied addition, legacy update, private recovery and canonical manual resources passed"
    )


if __name__ == "__main__":
    main()
