#!/usr/bin/env python3
"""Private staged TOML transforms through the actual binary; never user config."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="heeler-render-") as directory:
        root = Path(directory).resolve()
        original = root / "original.toml"
        output = root / "candidate.toml"
        state = root / "profile"
        native = root / "herdr"
        calls = root / "native-called"
        native.write_text(f"#!/bin/sh\nprintf called > '{calls}'\nexit 1\n")
        native.chmod(0o700)
        secret = "SYNTHETIC-PRIVATE-DO-NOT-PRINT"
        source = (
            '# keep comments\nmodel = "chosen"\n[mcp_servers.other]\n'
            'command = "/other" # retain\n[model_providers.private]\n'
            f'api_key = "{secret}"\n'
        ).encode()
        original.write_bytes(source)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("HERDR_", "HEELER_"))
        }

        def render(input_path, output_path, *flags, success=True):
            result = subprocess.run(
                [
                    str(binary),
                    "--herdr-bin",
                    str(native),
                    "--state-dir",
                    str(state),
                    "render",
                    "codex",
                    "--input",
                    str(input_path),
                    "--output",
                    str(output_path),
                    *flags,
                ],
                env=env,
                capture_output=True,
                timeout=10,
            )
            assert secret.encode() not in result.stdout + result.stderr
            assert (result.returncode == 0) == success, result.stderr
            if success:
                assert not result.stderr
                metadata = json.loads(result.stdout)
                assert set(metadata) == {"changed", "created_entry", "output_written"}
                assert metadata["output_written"]
                return metadata
            assert not result.stdout
            return None

        metadata = render(original, output)
        assert metadata is not None
        assert metadata["changed"] and metadata["created_entry"]
        assert original.read_bytes() == source
        candidate = output.read_bytes()
        assert (
            b'command = "/other" # retain' in candidate and secret.encode() in candidate
        )
        assert not state.exists() and not calls.exists()
        second = root / "unchanged.toml"
        unchanged = render(output, second)
        assert unchanged is not None and not unchanged["changed"]
        assert second.read_bytes() == candidate
        render(original, output, success=False)
        assert output.read_bytes() == candidate

        legacy = root / "legacy.toml"
        old = "/old/native/heeler"
        legacy.write_text(
            f'[mcp_servers.heeler]\ncommand = "{old}" # keep\nenabled = false\n[ mcp_servers.heeler.env ]\nTOKEN = "{secret}"\n'
        )
        render(legacy, root / "refused", success=False)
        assert not (root / "refused").exists()
        updated = root / "updated.toml"
        render(legacy, updated, "--replace-command", old, "--keep-args")
        assert (
            b"enabled = false" in updated.read_bytes()
            and b"# keep" in updated.read_bytes()
        )
        assert secret.encode() in updated.read_bytes()
        malformed = root / "malformed.toml"
        malformed.write_text(f'secret = "{secret}"\ninvalid = [')
        render(malformed, root / "bad", success=False)
        assert not (root / "bad").exists()
        assert not calls.exists() and not state.exists()
    print(
        "Codex render smoke: private exclusive staging, preserving occupied/legacy config, exact no-op, sanitized failures and zero native/state effects passed"
    )


if __name__ == "__main__":
    main()
