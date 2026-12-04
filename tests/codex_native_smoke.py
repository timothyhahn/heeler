#!/usr/bin/env python3
"""Optional isolated Codex admin reads; no server, model, auth or trust changes."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "codex_setup", SOURCE / "integrations/codex/setup.py"
)
assert spec is not None and spec.loader is not None
setup = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = setup
spec.loader.exec_module(setup)


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: codex_native_smoke.py ABSOLUTE_CODEX ABSOLUTE_HEELER")
    codex, heeler = [str(Path(value).resolve(strict=True)) for value in sys.argv[1:]]
    with tempfile.TemporaryDirectory(prefix="heeler-codex-native-") as temporary:
        root = Path(temporary).resolve()
        home = root / "home"
        project = root / "project"
        codex_home = home / ".codex"
        codex_home.mkdir(parents=True)
        project.mkdir()
        environment = {
            **os.environ,
            "HOME": str(home),
            "CODEX_HOME": str(codex_home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        # No inherited credentials or alternate endpoints are needed by these reads.
        for name in list(environment):
            if (
                name.startswith(("OPENAI_", "CODEX_", "CHATGPT_"))
                and name != "CODEX_HOME"
            ):
                environment.pop(name)

        def run(argv):
            return subprocess.run(
                argv,
                cwd=project,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )

        version = run([codex, "--version"])
        if version.returncode != 0 or version.stdout.strip() != b"codex-cli 0.173.0":
            raise SystemExit(
                "native admin check requires the reviewed stock Codex 0.173.0"
            )
        exported = run(
            [
                heeler,
                "--herdr-bin",
                'synthetic herdr " $ \\ 🐕',
                "--state-dir",
                str(root / 'state " $ \\ 🐕'),
                "export",
                "mcp",
            ]
        )
        if exported.returncode != 0:
            raise SystemExit(
                "shared MCP export failed; no native config check attempted"
            )
        binding = setup.parse_json(exported.stdout)
        user_config = codex_home / "config.toml"
        user_config.write_bytes(setup.config_bytes(binding))
        inspected = run([codex, "mcp", "get", "heeler", "--json"])
        if inspected.returncode != 0:
            raise SystemExit(
                "isolated native user-config read denied/failed; no bypass attempted"
            )
        transport = json.loads(inspected.stdout)["transport"]
        if any(transport.get(key) != value for key, value in binding.items()):
            raise SystemExit(
                "native user-config read did not match the full exported binding"
            )
        print("Codex 0.173.0: isolated user config matches shared MCP export.")
        user_config.unlink()
        project_config = project / ".codex/config.toml"
        project_config.parent.mkdir()
        content = setup.config_bytes(binding)
        project_config.write_bytes(content)
        inspected = run([codex, "mcp", "get", "heeler", "--json"])
        if inspected.returncode == 0:
            transport = json.loads(inspected.stdout)["transport"]
            if any(transport.get(key) != value for key, value in binding.items()):
                raise SystemExit(
                    "native project-config read returned a different binding"
                )
            print("Isolated project config recognized; no trust setting changed.")
        else:
            print(
                f"Isolated project config read failed (exit {inspected.returncode}); "
                "no trust setting changed or bypass attempted."
            )
        if project_config.read_bytes() != content or user_config.exists():
            raise SystemExit(
                "native admin read unexpectedly changed the scoped config files"
            )
        print(
            "No model sessions, queue input, owner connections or live activation tested."
        )
        print("The native preserving renderer is not exercised by this admin smoke.")


if __name__ == "__main__":
    main()
