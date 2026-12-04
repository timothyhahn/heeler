#!/usr/bin/env python3
"""Plan or explicitly create a scoped Codex MCP binding and manual lead skill."""

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

LIMIT = 512 * 1024
POLICY = Path(__file__).parent / "agents/openai.yaml"


class BoundaryError(Exception):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def absolute(path: str) -> Path:
    return Path(os.path.abspath(os.path.expanduser(path)))


def identity(info) -> tuple:
    return (
        info.st_dev,
        info.st_ino,
        stat.S_IMODE(info.st_mode),
        info.st_uid,
        info.st_gid,
    )


def file_identity(info) -> tuple:
    return (
        *identity(info),
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@dataclass
class Snapshot:
    path: Path
    parents: dict
    data: Optional[bytes] = field(repr=False)
    metadata: Optional[tuple] = None

    def pin(self) -> dict:
        return {
            "path": str(self.path),
            "parents": self.parents,
            "metadata": self.metadata,
            "sha256": None if self.data is None else digest(self.data),
        }


def snapshot(path: Path) -> Snapshot:
    """Read only regular, singly linked files through unlinked directory paths."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    parents = {path.anchor: identity(os.fstat(descriptor))}
    current = Path(path.anchor)
    try:
        for component in path.parts[1:-1]:
            current /= component
            try:
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                return Snapshot(path, parents, None)
            os.close(descriptor)
            descriptor = next_descriptor
            parents[str(current)] = identity(os.fstat(descriptor))
        try:
            file_descriptor = os.open(
                path.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=descriptor,
            )
        except FileNotFoundError:
            return Snapshot(path, parents, None)
        with os.fdopen(file_descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise BoundaryError(
                    "config/skill paths must be singly linked regular files"
                )
            data = stream.read(LIMIT + 1)
            after = os.fstat(stream.fileno())
        if len(data) > LIMIT or file_identity(before) != file_identity(after):
            raise BoundaryError(
                "config/skill file is oversized or changed during inspection"
            )
        return Snapshot(path, parents, data, file_identity(before))
    except OSError:
        raise BoundaryError(
            "config/skill path is inaccessible, linked or not a directory"
        ) from None
    finally:
        os.close(descriptor)


def run(argv: list, cwd: Path) -> bytes:
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            result = subprocess.run(
                argv,
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                timeout=10,
                check=False,
            )
            output.seek(0)
            data = output.read(LIMIT + 1)
    except (OSError, subprocess.SubprocessError):
        raise BoundaryError(
            "native check/export failed or timed out; no setup writes attempted"
        ) from None
    # Native diagnostics may contain environment values. Do not repeat them.
    if result.returncode != 0 or len(data) > LIMIT:
        raise BoundaryError("native check/export failed; no setup writes attempted")
    return data


def parse_json(data: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result

    try:
        result = json.loads(data, object_pairs_hook=unique)
        if not isinstance(result, dict):
            raise ValueError("not an object")
        return result
    except (ValueError, UnicodeError):
        raise BoundaryError(
            "native check/export returned an invalid JSON object"
        ) from None


def exports(native_root: Path, herdr: str, state_dir: Optional[Path]) -> tuple:
    # Freeze a relative executable against the installing caller, not the plugin cwd.
    if not os.path.isabs(herdr) and "/" in herdr:
        herdr = str(absolute(herdr))
    checked = parse_json(
        run(
            [sys.executable, str(native_root / "scripts/install.py"), "--check"],
            native_root,
        )
    )
    binary_value = checked.get("binary")
    if not isinstance(binary_value, str) or not Path(binary_value).is_absolute():
        raise BoundaryError("installation check did not return an absolute binary")
    binary = Path(binary_value)
    try:
        info = binary.lstat()
        if not stat.S_ISREG(info.st_mode) or not os.access(binary, os.X_OK):
            raise OSError()
    except OSError:
        raise BoundaryError("checked binary must be a regular executable") from None
    arguments = [str(binary), "--herdr-bin", herdr]
    if state_dir is not None:
        arguments += ["--state-dir", str(state_dir)]
    binding = parse_json(run([*arguments, "export", "mcp"], native_root))
    argv = binding.get("args")
    if (
        set(binding) != {"command", "args"}
        or binding["command"] != str(binary.resolve())
        or not isinstance(argv, list)
        or len(argv) != 4
        or any(not isinstance(item, str) or "\0" in item for item in argv)
        or argv[:3] != ["--herdr-bin", herdr, "--state-dir"]
        or not Path(argv[3]).is_absolute()
        or (state_dir is not None and argv[3] != str(state_dir))
    ):
        raise BoundaryError("MCP export does not match the selected native binding")
    bootstrap = run([str(binary), "export", "bootstrap"], native_root)
    try:
        text = bootstrap.decode("utf-8")
    except UnicodeError:
        raise BoundaryError("bootstrap export is not UTF-8") from None
    if not text.startswith("---\nname: heeler-lead\n") or "heeler://lead" not in text:
        raise BoundaryError(
            "canonical bootstrap export is missing its skill identity/resource"
        )
    return binding, bootstrap


def toml_string(value: str) -> str:
    # JSON basic-string escapes are also TOML escapes; DEL needs an explicit escape.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def config_bytes(binding: dict) -> bytes:
    arguments = ", ".join(toml_string(item) for item in binding["args"])
    return (
        "# Heeler Codex binding; created without merging existing configuration.\n"
        "[mcp_servers.heeler]\n"
        f"command = {toml_string(binding['command'])}\n"
        f"args = [{arguments}]\n"
    ).encode("utf-8")


@dataclass
class Rendered:
    data: bytes = field(repr=False)
    changed: bool
    created_entry: bool


def render_config(
    binding: dict, original: bytes, replace_command: Optional[str], keep_args: bool
) -> Rendered:
    """Only the native renderer parses/edits existing TOML; bytes stay private."""
    with tempfile.TemporaryDirectory(prefix="heeler-codex-render-") as temporary:
        root = Path(temporary).resolve()
        source = root / "original.toml"
        target = root / "candidate.toml"
        with source.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        argv = [
            binding["command"],
            *binding["args"],
            "render",
            "codex",
            "--input",
            str(source),
            "--output",
            str(target),
        ]
        if replace_command is not None:
            argv += ["--replace-command", replace_command]
        if keep_args:
            argv.append("--keep-args")
        response = parse_json(run(argv, root))
        if (
            set(response) != {"changed", "output_written", "created_entry"}
            or any(type(value) is not bool for value in response.values())
            or not response["output_written"]
        ):
            raise BoundaryError("native renderer returned invalid receipt metadata")
        candidate = snapshot(target)
        if (
            candidate.data is None
            or candidate.metadata is None
            or candidate.metadata[2] != 0o600
            or candidate.metadata[3] != os.geteuid()
            or response["changed"] != (candidate.data != original)
            or (response["created_entry"] and not response["changed"])
        ):
            raise BoundaryError("native renderer output/receipt/private mode mismatch")
        try:
            candidate.data.decode("utf-8")
        except UnicodeError:
            raise BoundaryError("native renderer output is not UTF-8") from None
        return Rendered(candidate.data, response["changed"], response["created_entry"])


def directory_state(path: Path) -> dict:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    current = Path(path.anchor)
    parents = {str(current): identity(os.fstat(descriptor))}
    try:
        for component in path.parts[1:]:
            current /= component
            try:
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                return {"exists": False, "parents": parents}
            os.close(descriptor)
            descriptor = next_descriptor
            parents[str(current)] = identity(os.fstat(descriptor))
        info = os.fstat(descriptor)
        if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.geteuid():
            raise BoundaryError(
                "backup directory must be private and owned by this user"
            )
        return {"exists": True, "parents": parents}
    except OSError:
        raise BoundaryError("backup directory is inaccessible or linked") from None
    finally:
        os.close(descriptor)


@dataclass
class Plan:
    snapshots: dict
    writes: list = field(repr=False)
    scopes: dict
    discovery: dict
    blockers: list
    occupied: Optional[Snapshot] = field(default=None, repr=False)
    replace_command: Optional[str] = field(default=None, repr=False)
    keep_args: bool = False
    backup_dir: Optional[Path] = None
    backup_state: Optional[dict] = None
    config_created_entry: Optional[bool] = None

    def pin(self) -> str:
        value = {
            "snapshots": {name: item.pin() for name, item in self.snapshots.items()},
            "writes": [(str(path), digest(data)) for path, data in self.writes],
            "scopes": self.scopes,
            "blockers": self.blockers,
            "replace_command_sha256": (
                digest(self.replace_command.encode())
                if self.replace_command is not None
                else None
            ),
            "keep_args": self.keep_args,
            "backup_dir": str(self.backup_dir) if self.backup_dir is not None else None,
            "backup_state": self.backup_state,
            "config_created_entry": self.config_created_entry,
        }
        return digest(json.dumps(value, sort_keys=True).encode())

    def public(self) -> dict:
        return {
            "status": "blocked" if self.blockers else "planned",
            "expected_plan": self.pin(),
            "scopes": self.scopes,
            "discovery": self.discovery,
            "would_create": [
                str(path)
                for path, _ in self.writes
                if self.occupied is None or path != self.occupied.path
            ],
            "would_replace": [str(self.occupied.path)]
            if self.occupied is not None
            else [],
            "recovery_directory": str(self.backup_dir)
            if self.backup_dir is not None
            else None,
            "config_created_entry": self.config_created_entry,
            "keep_existing_args": self.keep_args,
            "blockers": self.blockers,
            "preflight": "fingerprint comparison, not a cross-file CAS or transaction",
            "connection": "not checked; installation never selects the lead",
        }


def make_plan(
    project: Path,
    home: Path,
    codex_home: Path,
    binding: dict,
    bootstrap: bytes,
    mcp_scope: Optional[str],
    skill_scope: Optional[str],
    replace_command: Optional[str] = None,
    keep_args: bool = False,
    backup_dir: Optional[Path] = None,
) -> Plan:
    desired = {
        "config": config_bytes(binding),
        "skill": bootstrap,
        "policy": POLICY.read_bytes(),
    }
    roots = {
        "user": {"config": codex_home, "skill": home / ".agents/skills/heeler-lead"},
        "project": {
            "config": project / ".codex",
            "skill": project / ".agents/skills/heeler-lead",
        },
    }
    if (
        roots["user"]["config"] == roots["project"]["config"]
        or roots["user"]["skill"] == roots["project"]["skill"]
    ):
        raise BoundaryError(
            "user and project resource paths coincide; scope is ambiguous"
        )
    snapshots = {}
    discovery = {}
    rendered = {}
    for scope, locations in roots.items():
        paths = {
            "config": locations["config"] / "config.toml",
            "skill": locations["skill"] / "SKILL.md",
            "policy": locations["skill"] / "agents/openai.yaml",
        }
        discovery[scope] = {}
        for kind, path in paths.items():
            inspected = snapshot(path)
            snapshots[f"{scope}:{kind}"] = inspected
            discovery[scope][kind] = (
                "absent"
                if inspected.data is None
                else "matches_export"
                if inspected.data == desired[kind]
                else "occupied_preserved"
            )
        inspected = snapshots[f"{scope}:config"]
        if inspected.data is not None:
            try:
                candidate = render_config(
                    binding, inspected.data, replace_command, keep_args
                )
                rendered[scope] = candidate
                discovery[scope]["config"] = (
                    "entry_absent"
                    if candidate.created_entry
                    else "binding_update"
                    if candidate.changed
                    else "binding_preserved"
                )
            except (BoundaryError, OSError, ValueError):
                discovery[scope]["config"] = "renderer_refused_or_unavailable"
    scopes = {"config": mcp_scope, "skill": skill_scope}
    blockers = []
    writes = []
    occupied = None
    created_entry = None
    for kind in scopes:
        existing = [
            scope
            for scope in roots
            if discovery[scope][kind] != "absent"
            or (kind == "skill" and discovery[scope]["policy"] != "absent")
        ]
        if kind == "config":
            existing = [
                scope
                for scope in roots
                if discovery[scope][kind] in {"binding_update", "binding_preserved"}
            ]
        if scopes[kind] is None:
            unresolved = kind == "config" and any(
                discovery[scope][kind] == "renderer_refused_or_unavailable"
                for scope in roots
            )
            if len(existing) == 1 and not unresolved:
                scopes[kind] = existing[0]
            else:
                blockers.append(
                    f"select explicit {kind} scope; discovery is absent or ambiguous"
                )
                continue
        selected = scopes[kind]
        if selected is None:
            continue
        if kind == "config":
            inspected = snapshots[f"{selected}:config"]
            if inspected.data is None:
                writes.append((inspected.path, desired["config"]))
                created_entry = True
            elif selected not in rendered:
                blockers.append(
                    "selected config refused by native renderer or renderer unavailable"
                )
            else:
                candidate = rendered[selected]
                created_entry = candidate.created_entry
                if candidate.changed:
                    occupied = inspected
                    if not mcp_scope:
                        blockers.append(
                            "occupied config update requires explicit --mcp-scope"
                        )
                    if backup_dir is None:
                        blockers.append(
                            "occupied config update requires a private --backup-dir"
                        )
                    if not candidate.created_entry and replace_command is None:
                        blockers.append(
                            "binding update requires explicit --replace-command"
                        )
                    if inspected.metadata[3] != os.geteuid():
                        blockers.append("occupied config is owned by another user")
                    writes.append((inspected.path, candidate.data))
            continue
        kinds = ["config"] if kind == "config" else ["skill", "policy"]
        if (
            kind == "skill"
            and all(discovery[selected][item] == "absent" for item in kinds)
            and os.path.lexists(roots[selected]["skill"])
        ):
            blockers.append("existing skill directory preserved; no automatic adoption")
            continue
        for resource in kinds:
            inspected = snapshots[f"{selected}:{resource}"]
            if inspected.data is None:
                # A partial/custom skill must not be silently adopted or repaired.
                if kind == "skill" and any(
                    discovery[selected][item] != "absent" for item in kinds
                ):
                    blockers.append(
                        "existing skill is incomplete; preserve it for explicit review"
                    )
                else:
                    writes.append((inspected.path, desired[resource]))
            elif inspected.data != desired[resource]:
                blockers.append(
                    "custom skill/policy preserved; no automatic replacement"
                )
    backup_state = directory_state(backup_dir) if backup_dir is not None else None
    return Plan(
        snapshots,
        writes,
        scopes,
        discovery,
        sorted(set(blockers)),
        occupied,
        replace_command,
        keep_args,
        backup_dir,
        backup_state,
        created_entry,
    )


def create_file(path: Path, data: bytes, known: dict, effects: list) -> None:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    current = Path(path.anchor)
    try:
        if identity(os.fstat(descriptor)) != known[str(current)]:
            raise BoundaryError("parent changed after preflight")
        for component in path.parts[1:-1]:
            current /= component
            if str(current) not in known:
                # mkdir and O_EXCL below never replace a concurrent creator.
                os.mkdir(component, mode=0o700, dir_fd=descriptor)
                effects.append({"directory_created": str(current)})
                info = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
                known[str(current)] = identity(info)
                os.fsync(descriptor)
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
            if identity(os.fstat(descriptor)) != known[str(current)]:
                raise BoundaryError("parent changed after preflight")
        file_descriptor = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=descriptor,
        )
        effects.append({"file_created_or_partial": str(path)})
        with os.fdopen(file_descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def require_original(original: Snapshot) -> None:
    if snapshot(original.path).pin() != original.pin():
        raise BoundaryError("full occupied config state changed before replacement")


def replace_file(original: Snapshot, data: bytes, known: dict, effects: list) -> None:
    """A pinned recheck precedes rename, but cannot make filesystem replacement CAS."""
    metadata = original.metadata
    if metadata is None or original.data is None:
        raise BoundaryError("replacement requires an occupied regular file")
    require_original(original)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(original.path.anchor, flags)
    current = Path(original.path.anchor)
    stage = None
    try:
        if identity(os.fstat(parent)) != known[str(current)]:
            raise BoundaryError("parent changed after preflight")
        for component in original.path.parts[1:-1]:
            current /= component
            next_descriptor = os.open(component, flags, dir_fd=parent)
            os.close(parent)
            parent = next_descriptor
            if identity(os.fstat(parent)) != known[str(current)]:
                raise BoundaryError("parent changed after preflight")
        name = ".heeler-codex-" + uuid.uuid4().hex
        os.mkdir(name, mode=0o700, dir_fd=parent)
        effects.append({"private_candidate_directory_created": str(current / name)})
        stage = os.open(name, flags, dir_fd=parent)
        candidate_path = current / name / "config.toml"
        descriptor = os.open(
            "config.toml",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=stage,
        )
        effects.append({"candidate_file_created_or_partial": str(candidate_path)})
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            # The containing directory remains private while metadata is restored.
            info = os.fstat(stream.fileno())
            if info.st_gid != metadata[4]:
                os.fchown(stream.fileno(), -1, metadata[4])
            os.fchmod(stream.fileno(), metadata[2])
            os.fsync(stream.fileno())
        os.fsync(stage)
        require_original(original)
        # Record the uncertain boundary before rename; an error must never invite retry.
        effects.append({"config_replace_attempted": str(original.path)})
        os.replace(
            "config.toml", original.path.name, src_dir_fd=stage, dst_dir_fd=parent
        )
        os.fsync(parent)
        os.fsync(stage)
        observed = snapshot(original.path)
        if (
            observed.data != data
            or observed.metadata is None
            or observed.metadata[2:5] != metadata[2:5]
        ):
            raise BoundaryError(
                "replacement failed data/mode/owner read-back verification"
            )
        os.rmdir(name, dir_fd=parent)
        os.fsync(parent)
    finally:
        if stage is not None:
            os.close(stage)
        os.close(parent)


def retain_backup(plan: Plan, known: dict, effects: list) -> None:
    original = plan.occupied
    directory = plan.backup_dir
    if original is None or original.data is None or directory is None:
        raise BoundaryError("recovery requires an occupied file and private directory")
    target = directory / ("codex-config-" + uuid.uuid4().hex + ".toml")
    create_file(target, original.data, known, effects)
    saved = snapshot(target)
    if (
        saved.data != original.data
        or saved.metadata is None
        or saved.metadata[2] != 0o600
        or saved.metadata[3] != os.geteuid()
    ):
        raise BoundaryError("private recovery bytes failed verification")
    effects.append({"durable_recovery_file": str(target)})
    require_original(original)


def apply_plan(plan: Plan, expected: str) -> dict:
    result = plan.public()
    effects = []
    result["effects"] = effects
    if plan.blockers or expected != plan.pin():
        result.update(
            status="blocked", error="plan blocked or expected plan no longer matches"
        )
        return result
    try:
        for inspected in plan.snapshots.values():
            if snapshot(inspected.path).pin() != inspected.pin():
                raise BoundaryError("full planned state changed before writes")
        if (
            plan.backup_dir is not None
            and directory_state(plan.backup_dir) != plan.backup_state
        ):
            raise BoundaryError("backup directory changed after planning")
        known = {}
        for inspected in plan.snapshots.values():
            known.update(inspected.parents)
        if plan.backup_state is not None:
            known.update(plan.backup_state["parents"])
        # The side-effect boundary: all exports and full-state preflight passed.
        if plan.occupied is not None:
            retain_backup(plan, known, effects)
        for path, data in plan.writes:
            if plan.occupied is not None and path == plan.occupied.path:
                replace_file(plan.occupied, data, known, effects)
            else:
                create_file(path, data, known, effects)
        for path, data in plan.writes:
            if snapshot(path).data != data:
                raise BoundaryError("created file failed read-back verification")
        result["status"] = "files_verified"
    except (BoundaryError, OSError):
        result.update(
            status="partial_or_possibly_changed" if effects else "no_setup_writes",
            error="preflight/write/verification failed; inspect effects before any new plan; no rollback or retry",
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--native-root", required=True, help="verified herdr plugin_root"
    )
    parser.add_argument("--project", required=True, help="explicit project root")
    parser.add_argument("--herdr-bin", default="herdr")
    parser.add_argument("--state-dir")
    parser.add_argument("--mcp-scope", choices=("user", "project"))
    parser.add_argument("--skill-scope", choices=("user", "project"))
    parser.add_argument(
        "--replace-command", help="explicit expected previous command; never inferred"
    )
    parser.add_argument(
        "--keep-args",
        action="store_true",
        help="deliberately preserve prior args, including omission",
    )
    parser.add_argument(
        "--backup-dir",
        help="private durable recovery directory for occupied config updates",
    )
    parser.add_argument(
        "--apply", action="store_true", help="apply reviewed files; default is dry-run"
    )
    parser.add_argument(
        "--expected-plan", help="opaque fingerprint from the reviewed dry-run"
    )
    args = parser.parse_args()
    try:
        if not hasattr(os, "O_NOFOLLOW") or os.name != "posix":
            raise BoundaryError(
                "this setup path currently requires Unix no-follow file operations"
            )
        if args.apply and not (
            args.mcp_scope and args.skill_scope and args.expected_plan
        ):
            raise BoundaryError(
                "apply requires both explicit scopes and --expected-plan"
            )
        project = absolute(args.project).resolve(strict=True)
        home = absolute(os.environ["HOME"]).resolve(strict=True)
        codex_home = absolute(os.environ.get("CODEX_HOME", str(home / ".codex")))
        binding, bootstrap = exports(
            absolute(args.native_root),
            args.herdr_bin,
            absolute(args.state_dir) if args.state_dir else None,
        )
        plan = make_plan(
            project,
            home,
            codex_home,
            binding,
            bootstrap,
            args.mcp_scope,
            args.skill_scope,
            args.replace_command,
            args.keep_args,
            absolute(args.backup_dir) if args.backup_dir else None,
        )
        result = apply_plan(plan, args.expected_plan) if args.apply else plan.public()
    except BoundaryError as error:
        result = {"status": "blocked", "error": str(error)}
    except (OSError, KeyError, ValueError):
        # Keep native output and preserved file contents out of diagnostics.
        result = {
            "status": "blocked",
            "error": "setup validation failed; no config/skill writes attempted; check paths, native check/exports and explicit scope/plan requirements",
        }
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in {"planned", "files_verified"} else 1


if __name__ == "__main__":
    sys.exit(main())
