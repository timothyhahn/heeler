#!/usr/bin/env python3
"""Prebuilt installer checks using owned files and in-memory downloads."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent.parent
def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


package = load_module("package", SOURCE / "scripts/package.py")
installer = load_module("install", SOURCE / "scripts/install.py")
launcher = load_module("heeler_launcher", SOURCE / "integrations/pi/launch.py")

TRIPLE = "x86_64-unknown-linux-musl"


def release(version=None, *, extra=None, omit=None, corrupt_manifest=False):
    version = version or installer.source_version()
    data = {p: ("fixture " + p).encode() for p in package.PAYLOAD}
    data["package.json"] = json.dumps({"name": "heeler", "version": version}).encode()
    manifest = "".join(f"{hashlib.sha256(data[p]).hexdigest()}  {p}\n" for p in package.PAYLOAD)
    data["SHA256SUMS"] = b"wrong" if corrupt_manifest else manifest.encode()
    output = io.BytesIO()
    top = f"heeler-{version}-{TRIPLE}"
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content in data.items():
            if name == omit:
                continue
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        if extra:
            archive.addfile(extra)
    blob = output.getvalue()
    checksum = f"{hashlib.sha256(blob).hexdigest()}  {top}.tar.gz\n".encode()
    return blob, checksum


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="heeler-install-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.destination = self.root / "dist"
        self.calls = []
        self.blob, self.checksum = release()

    def fetch(self, url):
        self.calls.append(url)
        return self.checksum if url.endswith(".sha256") else self.blob

    def install(self, destination=None, version=None):
        return installer.install(destination or self.destination, TRIPLE, self.fetch, version)

    def test_native_platform_selection(self):
        for system, machine, expected in [
            ("Linux", "x86_64", TRIPLE), ("Linux", "arm64", "aarch64-unknown-linux-musl"),
            ("Darwin", "x86_64", "x86_64-apple-darwin"), ("Darwin", "arm64", "aarch64-apple-darwin"),
        ]:
            self.assertEqual(installer.target(system, machine), expected)
        for system, arch in [("Windows", "x86_64"), ("Linux", "riscv64")]:
            with self.assertRaisesRegex(ValueError, "no source-build fallback"):
                installer.target(system, arch)

    def test_native_manifest_matches_cargo_version(self):
        manifest = (SOURCE / "herdr-plugin.toml").read_text()
        version = re.search(r'^version = "([^"]+)"$', manifest, re.M)
        assert version is not None
        self.assertEqual(version[1], installer.source_version())
        self.assertFalse((SOURCE / "package.json").exists(), "Git installation must not require npm")
        self.assertTrue((SOURCE / "extensions/heeler.ts").is_file())

    def test_payload_is_installed_only_inside_new_generation(self):
        result = self.install()
        self.assertEqual(result["payload"], str(self.destination))
        self.assertEqual(result["binary"], str(self.destination / "bin/heeler"))
        self.assertEqual(installer.status(self.destination, installer.source_version()), result)
        self.assertEqual((self.destination / "bin/heeler").stat().st_mode & 0o777, 0o755)
        self.assertEqual(set(p.relative_to(self.destination).as_posix() for p in self.destination.rglob("*") if p.is_file()),
                         set((*package.PAYLOAD, "SHA256SUMS")))
        self.assertEqual(len(self.calls), 2)

    def test_existing_payload_is_not_updated_in_place(self):
        self.install()
        binary = self.destination / "bin/heeler"
        binary.write_bytes(b"keep changed file")
        with self.assertRaisesRegex(ValueError, "payload already exists"):
            self.install()
        self.assertEqual(binary.read_bytes(), b"keep changed file")
        self.assertEqual(len(self.calls), 2)
        with self.assertRaisesRegex(ValueError, "checksum"):
            installer.status(self.destination, installer.source_version())

    def test_new_generation_does_not_change_previous_payload_or_notes(self):
        first = self.install()
        original = Path(first["binary"]).read_bytes()
        notes = self.root / "workstreams.json"
        notes.write_bytes(b"user notes")
        second = self.root / "another-generation"
        second.mkdir()
        self.blob, self.checksum = release("0.1.2")
        result = self.install(second / "dist", "0.1.2")
        self.assertNotEqual(first["payload"], result["payload"])
        self.assertEqual(Path(first["binary"]).read_bytes(), original)
        self.assertEqual(notes.read_bytes(), b"user notes")

    def test_network_and_checksum_failure_create_no_payload(self):
        def offline(_):
            raise OSError("offline")
        with self.assertRaises(OSError):
            installer.install(self.destination, TRIPLE, offline)
        self.checksum = b"0" * 64 + b"  wrong.tar.gz\n"
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.install()
        self.assertFalse(self.destination.exists())

    def test_links_traversal_duplicates_and_incomplete_archives_are_rejected(self):
        top = f"heeler-{installer.source_version()}-{TRIPLE}"
        link = tarfile.TarInfo(f"{top}/LICENSE")
        link.type = tarfile.SYMTYPE
        link.linkname = "/outside"
        for member in [tarfile.TarInfo("../escape"), tarfile.TarInfo(f"{top}/bin/heeler"), link]:
            blob, checksum = release(extra=member)
            with self.assertRaises(ValueError):
                installer.unpack(blob, checksum, TRIPLE, installer.source_version())
        for options in [{"omit": "bin/heeler"}, {"corrupt_manifest": True}]:
            blob, checksum = release(**options)
            with self.assertRaises(ValueError):
                installer.unpack(blob, checksum, TRIPLE, installer.source_version())

    def test_foreign_directory_and_symlink_are_not_replaced(self):
        foreign = self.root / "keep"
        foreign.mkdir()
        sentinel = foreign / "notes"
        sentinel.write_bytes(b"unchanged")
        self.destination.symlink_to(foreign)
        with self.assertRaisesRegex(ValueError, "payload already exists"):
            self.install()
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertEqual(self.calls, [])


class LauncherTests(unittest.TestCase):
    def test_configured_native_executable_precedes_inherited_context(self):
        self.assertEqual(launcher.herdr_binary({"HEELER_HERDR_BIN": "/chosen/herdr", "HERDR_BIN_PATH": "/context/herdr"}), "/chosen/herdr")
        self.assertEqual(launcher.herdr_binary({"HERDR_BIN_PATH": "/context/herdr"}), "/context/herdr")
        self.assertEqual(launcher.herdr_binary({}), "herdr")
        settings = {"HEELER_HERDR_BIN": "/configured/herdr"}
        self.assertEqual(launcher.herdr_binary(settings, ["--herdr-bin", "/explicit/herdr"]), "/explicit/herdr")
        self.assertEqual(launcher.herdr_binary(settings, ["--herdr-bin=/explicit/herdr"]), "/explicit/herdr")

    def test_launcher_follows_native_generations_without_changing_its_package_path(self):
        with tempfile.TemporaryDirectory(prefix="heeler-launcher-") as directory:
            root = Path(directory)
            metadata = root / "plugins.json"
            fake = root / "herdr"
            fake.write_text(f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
                            "assert sys.argv[1:] == ['plugin', 'list', '--plugin', 'heeler', '--json']\n"
                            f"print(Path({str(metadata)!r}).read_text())\n")
            fake.chmod(0o700)
            source = root / "pi-package"
            source.mkdir()
            for generation in ["first", "second"]:
                native = root / generation
                metadata.write_text(json.dumps({"result": {"type": "plugin_list", "plugins": [
                    {"plugin_id": "heeler", "enabled": True, "plugin_root": str(native)}]}}))
                self.assertEqual(launcher.find_binary(source, str(fake)), native / "dist/bin/heeler")
            for plugins in [[], [{"plugin_id": "heeler", "enabled": False, "plugin_root": str(root)}]]:
                metadata.write_text(json.dumps({"result": {"type": "plugin_list", "plugins": plugins}}))
                with self.assertRaisesRegex(ValueError, "missing or disabled"):
                    launcher.find_binary(source, str(fake))
            metadata.write_text('{"result":{"type":"other"}}')
            with self.assertRaisesRegex(ValueError, "plugin-list"):
                launcher.find_binary(source, str(fake))
            (source / "bin").mkdir()
            (source / "bin/heeler").write_bytes(b"bundled")
            self.assertEqual(launcher.find_binary(source, str(root / "missing-herdr")), source / "bin/heeler")


if __name__ == "__main__":
    unittest.main()
