#!/usr/bin/env python3
"""Maintainer/CI build and smoke checks. This is never an end-user install fallback."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import install as installer
import package as packager

SOURCE = Path(__file__).resolve().parent.parent


def compiler_artifacts(args):
    result = subprocess.run(["cargo", *args, "--locked", "--offline", "--message-format=json"],
                            cwd=SOURCE, stdout=subprocess.PIPE, check=True, text=True)
    messages = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    if not any(m.get("reason") == "build-finished" and m.get("success") for m in messages):
        raise RuntimeError("compiler did not report success")
    return [m for m in messages if m.get("reason") == "compiler-artifact" and m.get("executable")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--pi-package", type=Path, help="optional stock Pi package directory for isolated install/discovery checks")
    args = parser.parse_args()
    version = installer.source_version()
    if args.target != installer.target():
        parser.error("release smoke checks require a native matching host")
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and os.environ.get("GITHUB_REF_NAME") != "v" + version:
        parser.error("release tag and package version disagree")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    # CI warms Cargo's locked registry first. Everything below is offline/fake-native.
    compiler = subprocess.check_output(["rustc", "-vV"], text=True)
    host = next(line.removeprefix("host: ") for line in compiler.splitlines() if line.startswith("host: "))
    target_args = [] if args.target == host else ["--target", args.target]
    artifacts = compiler_artifacts(["build", "--release", *target_args])
    binaries = [m["executable"] for m in artifacts if m["target"]["name"] == "heeler" and "bin" in m["target"]["kind"]]
    if len(binaries) != 1:
        raise RuntimeError("expected one compiler-returned Heeler executable")
    binary = binaries[0]
    if args.target.endswith("linux-musl"):
        headers = subprocess.check_output(["readelf", "-l", binary], text=True)
        if "INTERP" in headers:
            raise RuntimeError("Linux release unexpectedly needs a dynamic loader")
    tests = compiler_artifacts(["test", "--no-run", *target_args])
    test_executables = [m["executable"] for m in tests if m.get("profile", {}).get("test")]
    if not test_executables:
        raise RuntimeError("compiler returned no test executables")
    with tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as directory:
        scratch = Path(directory)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "HEELER_"))}
        env.update(HOME=str(scratch / "home"), TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1")
        for executable in test_executables:
            subprocess.run([executable, "--test-threads=1"], cwd=scratch, env=env, check=True)
        for name in ["installer_test", "stdio_smoke", "delegation_smoke", "packaging_smoke"]:
            command = [sys.executable, "-B", str(SOURCE / f"tests/{name}.py")]
            if name != "installer_test":
                command.append(binary)
            subprocess.run(command, cwd=scratch, env=env, check=True)
        subprocess.run(["node", "--test", str(SOURCE / "tests/pi_mcp_registration.test.mjs")],
                       cwd=scratch, env=env, check=True)
        # Exercise the actual packaged payload through the installer without a network or user install.
        archive = packager.build(Path(binary), args.target, output)
        checksum = archive.with_name(archive.name + ".sha256")
        def owned_download(url):
            return checksum.read_bytes() if url.endswith(".sha256") else archive.read_bytes()
        status = installer.install(scratch / "installed-app", args.target, owned_download)
        checked = subprocess.run([status["binary"], "--version"], cwd=scratch, env=env,
                                 capture_output=True, check=True)
        if checked.stdout != f"heeler {version}\n".encode() or checked.stderr:
            raise RuntimeError("cold-installed executable did not report its release version")
        if args.pi_package:
            subprocess.run(["node", str(SOURCE / "tests/pi_package_install.mjs"),
                            str(args.pi_package.resolve()), str(SOURCE)],
                           cwd=scratch, env=env, check=True, timeout=120)
    print(archive)


if __name__ == "__main__":
    main()
