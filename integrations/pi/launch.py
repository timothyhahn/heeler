#!/usr/bin/env python3
"""Resolve Heeler's current native installation, then replace this process with it."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def herdr_binary(environment, arguments=()):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--herdr-bin")
    options, _ = parser.parse_known_args(arguments)
    return options.herdr_bin or environment.get("HEELER_HERDR_BIN") or environment.get("HERDR_BIN_PATH") or "herdr"


def find_binary(package_root, herdr):
    bundled = package_root / "bin/heeler"
    if bundled.is_file():
        return bundled
    # The Pi Git package has a stable path; herdr owns the changing payload generations.
    result = subprocess.run([herdr, "plugin", "list", "--plugin", "heeler", "--json"],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=5, check=True)
    response = json.loads(result.stdout)
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
        raise ValueError("invalid herdr plugin-list response")
    value = response["result"]
    if value.get("type") != "plugin_list" or not isinstance(value.get("plugins"), list):
        raise ValueError("invalid herdr plugin-list result")
    matches = [p for p in value["plugins"] if isinstance(p, dict) and p.get("plugin_id") == "heeler"]
    if len(matches) != 1 or matches[0].get("enabled") is not True:
        raise ValueError("Heeler's native plugin is missing or disabled; follow INSTALL.md")
    root = Path(matches[0]["plugin_root"])
    if not root.is_absolute():
        raise ValueError("herdr returned a non-absolute plugin root")
    return root / "dist/bin/heeler"


def main():
    try:
        herdr = herdr_binary(os.environ, sys.argv[1:])
        binary = find_binary(Path(__file__).resolve().parents[2], herdr)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError("Heeler's prebuilt executable is missing; follow INSTALL.md")
        environment = dict(os.environ)
        environment["HEELER_HERDR_BIN"] = herdr
        # No shell, intermediary daemon, output prelude or detached child. Preserve MCP stdio.
        os.execve(binary, [str(binary), *sys.argv[1:]], environment)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Heeler could not start: {error}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
