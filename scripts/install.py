#!/usr/bin/env python3
"""Populate a fresh herdr-managed installation with a matching prebuilt payload."""

import argparse
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse
from urllib.request import urlopen

from package import PAYLOAD, SOURCE, binary_version, regular_bytes

RELEASES = "https://github.com/timothyhahn/heeler/releases/download"
LIMIT = 128 * 1024 * 1024


def source_version() -> str:
    match = re.search(
        r'^version = "([^"]+)"$', (SOURCE / "Cargo.toml").read_text(), re.M
    )
    if not match:
        raise ValueError("missing package version in Cargo.toml")
    return match[1]


def target(system: Optional[str] = None, machine: Optional[str] = None) -> str:
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    arch = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
    }.get(machine)
    suffix = {"Linux": "unknown-linux-musl", "Darwin": "apple-darwin"}.get(system)
    if not arch or not suffix:
        raise ValueError(
            f"no Heeler prebuilt for {system}/{machine}; no source-build fallback"
        )
    return f"{arch}-{suffix}"


def download(url: str) -> bytes:
    limit = 512 if url.endswith(".sha256") else LIMIT
    with urlopen(url, timeout=60) as response:
        if urlparse(response.geturl()).scheme != "https":
            raise ValueError("release download redirected away from HTTPS")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("release download exceeds size limit")
    return data


def verify_payload(data: dict[str, bytes], version: str) -> None:
    if set(data) != set((*PAYLOAD, "SHA256SUMS")):
        raise ValueError("incomplete or unexpected release payload")
    manifest = "".join(f"{hashlib.sha256(data[p]).hexdigest()}  {p}\n" for p in PAYLOAD)
    if data["SHA256SUMS"] != manifest.encode("ascii"):
        raise ValueError("release payload checksum mismatch")
    package = json.loads(data["package.json"])
    if package.get("name") != "heeler" or package.get("version") != version:
        raise ValueError("Pi package identity/version does not match release")


def unpack(
    archive: bytes, checksum: bytes, triple: str, version: str
) -> dict[str, bytes]:
    name = f"heeler-{version}-{triple}.tar.gz"
    match = re.fullmatch(
        r"([a-f0-9]{64})  " + re.escape(name) + r"\n?", checksum.decode("ascii")
    )
    if not match or match[1] != hashlib.sha256(archive).hexdigest():
        raise ValueError("release archive checksum mismatch")
    top = name.removesuffix(".tar.gz")
    expected = {f"{top}/{p}": p for p in (*PAYLOAD, "SHA256SUMS")}
    data = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as opened:
        total = 0
        for member in opened:
            if member.name not in expected or not member.isfile() or member.size < 0:
                raise ValueError("unexpected archive member or file type")
            relative = expected[member.name]
            if relative in data:
                raise ValueError("duplicate archive member")
            total += member.size
            if total > LIMIT:
                raise ValueError("expanded release exceeds size limit")
            stream = opened.extractfile(member)
            if stream is None:
                raise ValueError("missing archive file")
            data[relative] = stream.read(member.size + 1)
            if len(data[relative]) != member.size:
                raise ValueError("truncated archive member")
    verify_payload(data, version)
    return data


def status(destination: Path, version: str) -> dict[str, str]:
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("prebuilt payload is not installed")
    data = {p: regular_bytes(destination / p) for p in (*PAYLOAD, "SHA256SUMS")}
    verify_payload(data, version)
    if not os.access(destination / "bin/heeler", os.X_OK):
        raise ValueError("installed binary is not executable")
    return {
        "version": version,
        "binary": str(destination / "bin/heeler"),
        "payload": str(destination),
        "lead_instructions": str(destination / "roles/lead/AGENTS.md"),
        "optional_pi_model_tools": str(
            destination / "integrations/pi/model-controls.ts"
        ),
    }


def install(
    destination: Path,
    triple: str,
    fetch: Callable[[str], bytes] = download,
    version: Optional[str] = None,
) -> dict[str, str]:
    version = version or source_version()
    if destination.exists() or destination.is_symlink():
        raise ValueError(
            "payload already exists; use --check or install a fresh herdr generation"
        )
    name = f"heeler-{version}-{triple}.tar.gz"
    url = f"{RELEASES}/v{version}/{name}"
    data = unpack(fetch(url), fetch(url + ".sha256"), triple, version)
    # Herdr registers this new generation only after the build step succeeds.
    # Never update an older generation, clean another directory, or touch user notes.
    destination.mkdir(mode=0o700)
    for name, content in data.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)
        path.chmod(0o755 if name == "bin/heeler" else 0o644)
    return status(destination, version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--status",
        action="store_true",
        help="print installed paths as JSON; no download",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="verify the installed payload and static binary version",
    )
    args = parser.parse_args()
    try:
        version = source_version()
        destination = SOURCE / "dist"
        if args.status or args.check:
            result = status(destination, version)
        else:
            result = install(destination, target())
        if not args.status and binary_version(Path(result["binary"])) != version:
            raise ValueError("installed executable version mismatch")
        print(json.dumps(result, indent=2))
    except (
        OSError,
        ValueError,
        KeyError,
        UnicodeError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(
            1,
            f"Heeler installation failed: {error}\n"
            "No compiler fallback or automatic retry. Existing installations and workstream notes are unchanged.\n",
        )


if __name__ == "__main__":
    main()
