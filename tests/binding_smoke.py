#!/usr/bin/env python3
"""Client-neutral binding export: selected scope, literal argv, no native/state IO."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="heeler-binding-") as directory:
        root = Path(directory).resolve()
        native = root / "native tool"
        calls = root / "called"
        native.write_text(f"#!/bin/sh\nprintf called > '{calls}'\nexit 1\n")
        native.chmod(0o700)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("HERDR_", "HEELER_"))
        }
        env.update(
            HOME=str(root / "home"),
            XDG_DATA_HOME=str(root / "data"),
            PRIVATE_TEST_TOKEN="must-not-be-exported",
        )

        def export(*args, environment=None):
            result = subprocess.run(
                [str(binary), *args, "export", "mcp"],
                cwd=root,
                env=environment or env,
                capture_output=True,
                check=True,
            )
            assert not result.stderr, result.stderr
            assert result.stdout.endswith(b"\n")
            assert b"must-not-be-exported" not in result.stdout
            value = json.loads(result.stdout)
            assert set(value) == {"command", "args"}, value
            assert value["command"] == str(binary), value
            return value

        state = root / 'selected profile "literal"'
        value = export("--herdr-bin", str(native), "--state-dir", str(state))
        assert value["args"] == [
            "--herdr-bin",
            str(native),
            "--state-dir",
            str(state),
        ], value
        assert not state.exists() and not calls.exists()
        selected = {
            **env,
            "HEELER_HERDR_BIN": str(native),
            "HEELER_STATE_DIR": str(state),
        }
        assert export(environment=selected) == value
        override = root / "override"
        assert export("--state-dir", str(override), environment=selected)["args"][
            -1
        ] == str(override)
        assert not override.exists()

        # Rendering is not profile verification: do not read/lock/rewrite it.
        state.write_bytes(b"untouched existing state file")
        assert export("--herdr-bin", str(native), "--state-dir", str(state)) == value
        assert state.read_bytes() == b"untouched existing state file"
        bootstrap = subprocess.run(
            [
                str(binary),
                "--herdr-bin",
                str(native),
                "--state-dir",
                str(state),
                "export",
                "bootstrap",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            check=True,
        )
        assert not bootstrap.stderr
        assert b"disable-model-invocation: true" in bootstrap.stdout
        assert b"heeler://lead" in bootstrap.stdout
        assert b"# You are the lead" not in bootstrap.stdout
        assert (
            state.read_bytes() == b"untouched existing state file"
            and not calls.exists()
        )
        relative = export(
            "--herdr-bin", "./relative/native", "--state-dir", "relative/state"
        )
        assert relative["args"][1] == str(root / "relative/native")
        assert relative["args"][-1] == str(root / "relative/state")
        assert not (root / "relative").exists()
        defaults = export()
        assert defaults["args"][:2] == ["--herdr-bin", "herdr"]
        assert Path(defaults["args"][-1]).is_absolute()
        assert not (root / "home").exists() and not (root / "data").exists()
        assert not calls.exists()
        for pane, session_id in [("bad/pane", "pi-one"), ("w1:p1", "bad\nidentity")]:
            invalid_state = root / "invalid-profile"
            result = subprocess.run(
                [
                    str(binary),
                    "--herdr-bin",
                    str(native),
                    "--state-dir",
                    str(invalid_state),
                    "receiver",
                    "register",
                    "--pane-id",
                    pane,
                    "--pi-session-id",
                    session_id,
                ],
                cwd=root,
                env=env,
                capture_output=True,
            )
            assert result.returncode != 0
            assert not invalid_state.exists() and not calls.exists()
    print(
        "binding export smoke: neutral definition, selected scope/env precedence, literal argv and no native/state writes passed"
    )


if __name__ == "__main__":
    main()
