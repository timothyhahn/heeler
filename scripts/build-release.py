#!/usr/bin/env python3
"""Build, test and package a native release. Never an end-user install fallback."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

import install as installer
import package as packager

SOURCE = Path(__file__).resolve().parent.parent


def compiler_artifacts(args: list[str]):
    result = subprocess.run(
        ["cargo", *args, "--locked", "--offline", "--message-format=json"],
        cwd=SOURCE,
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    )
    messages = [
        json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")
    ]
    if not any(
        m.get("reason") == "build-finished" and m.get("success") for m in messages
    ):
        raise RuntimeError("compiler did not report success")
    return [
        m
        for m in messages
        if m.get("reason") == "compiler-artifact" and m.get("executable")
    ]


def native_target_args(target: str) -> list[str]:
    compiler = subprocess.check_output(["rustc", "-vV"], text=True)
    host = next(
        line.removeprefix("host: ")
        for line in compiler.splitlines()
        if line.startswith("host: ")
    )
    return [] if target == host else ["--target", target]


def build_binary(target: str, target_args: list[str]) -> Path:
    artifacts = compiler_artifacts(["build", "--release", *target_args])
    binaries = [
        Path(m["executable"])
        for m in artifacts
        if m["target"]["name"] == "heeler" and "bin" in m["target"]["kind"]
    ]
    if len(binaries) != 1:
        raise RuntimeError("expected one compiler-returned Heeler executable")
    binary = binaries[0]
    if target.endswith("linux-musl"):
        headers = subprocess.check_output(["readelf", "-l", str(binary)], text=True)
        if "INTERP" in headers:
            raise RuntimeError("Linux release unexpectedly needs a dynamic loader")
    return binary


def run_checks(
    binary: Path,
    target_args: list[str],
    scratch: Path,
    env: dict[str, str],
    pi_package: Optional[Path],
) -> None:
    artifacts = compiler_artifacts(["test", "--no-run", *target_args])
    tests = [m["executable"] for m in artifacts if m.get("profile", {}).get("test")]
    if not tests:
        raise RuntimeError("compiler returned no test executables")
    for executable in tests:
        subprocess.run(
            [executable, "--test-threads=1"], cwd=scratch, env=env, check=True
        )

    for name in [
        "installer_test",
        "stdio_smoke",
        "delegation_smoke",
        "packaging_smoke",
        "binding_smoke",
        "codex_render_smoke",
        "codex_binding_smoke",
        "codex_setup_test",
        "claude_setup_test",
        "handoff_smoke",
    ]:
        command = [sys.executable, "-B", str(SOURCE / f"tests/{name}.py")]
        if name not in ("installer_test", "claude_setup_test", "codex_setup_test"):
            command.append(str(binary))
        subprocess.run(
            command,
            cwd=scratch,
            env={**env, "HEELER_TEST_BIN": str(binary)},
            check=True,
        )
    subprocess.run(
        ["node", "--test", str(SOURCE / "tests/pi_mcp_registration.test.mjs")],
        cwd=scratch,
        env=env,
        check=True,
    )
    if pi_package:
        subprocess.run(
            ["node", "--test", str(SOURCE / "tests/pi_messages.test.mjs")],
            cwd=scratch,
            env={
                **env,
                "PI_PACKAGE_JSON": str(pi_package.resolve() / "package.json"),
                "HEELER_TEST_BIN": str(binary),
                "HEELER_TEST_PYTHON": sys.executable,
            },
            check=True,
            timeout=120,
        )
        subprocess.run(
            [
                "node",
                str(SOURCE / "tests/pi_package_install.mjs"),
                str(pi_package.resolve()),
                str(SOURCE),
            ],
            cwd=scratch,
            env=env,
            check=True,
            timeout=120,
        )


def check_packaged_install(
    archive: Path,
    target: str,
    version: str,
    scratch: Path,
    env: dict[str, str],
    pi_package: Optional[Path],
) -> None:
    checksum = archive.with_name(archive.name + ".sha256")

    def owned_download(url):
        return (
            checksum.read_bytes() if url.endswith(".sha256") else archive.read_bytes()
        )

    # Exercise the shipped payload, without a network or user installation.
    status = installer.install(scratch / "installed-app", target, owned_download)
    checked = subprocess.run(
        [status["binary"], "--version"],
        cwd=scratch,
        env=env,
        capture_output=True,
        check=True,
    )
    if checked.stdout != f"heeler {version}\n".encode() or checked.stderr:
        raise RuntimeError(
            "cold-installed executable did not report its release version"
        )
    if pi_package:
        subprocess.run(
            [
                "node",
                str(SOURCE / "tests/pi_package_install.mjs"),
                str(pi_package.resolve()),
                status["payload"],
            ],
            cwd=scratch,
            env=env,
            check=True,
            timeout=120,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--pi-package", type=Path, help="stock Pi package for isolated discovery checks"
    )
    args = parser.parse_args()
    version = installer.source_version()
    if args.target != installer.target():
        parser.error("release smoke checks require a native matching host")
    if (
        os.environ.get("GITHUB_REF_TYPE") == "tag"
        and os.environ.get("GITHUB_REF_NAME") != "v" + version
    ):
        parser.error("release tag and package version disagree")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)

    # CI warms Cargo's locked registry first. Builds and tests here stay offline.
    target_args = native_target_args(args.target)
    binary = build_binary(args.target, target_args)
    with tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as directory:
        scratch = Path(directory).resolve()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("HERDR_", "HEELER_"))
        }
        env.update(
            HOME=str(scratch / "home"), TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1"
        )
        if args.pi_package:
            env["PI_PACKAGE_JSON"] = str(args.pi_package.resolve() / "package.json")
        run_checks(binary, target_args, scratch, env, args.pi_package)
        archive = packager.build(binary, args.target, output)
        check_packaged_install(
            archive, args.target, version, scratch, env, args.pi_package
        )
    print(archive)


if __name__ == "__main__":
    main()
