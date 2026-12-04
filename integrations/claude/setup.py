#!/usr/bin/env python3
"""Plan or apply Heeler's Claude Code baseline: one MCP binding and the lead skill.

Runs the already-checked Heeler executable's `export mcp` and `export bootstrap`
with structured argv. Without --apply it only prints a plan. MCP configuration is
changed only through Claude Code's documented `claude mcp` CLI; this helper never
edits Claude's own configuration files. Anything unrecognised is refused.
"""

import argparse
import copy
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

SKILL_NAME = "heeler-lead"
SCOPES = ("user", "local", "project")
SKILL_SCOPES = ("user", "project")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
REMOTE_FIELDS = ("url", "headers", "headersHelper", "oauth")
MIN_CLAUDE = (2, 1, 327)  # `claude mcp add-json NAME -` reads JSON from stdin.
MAX_CONFIG = 32 * 1024 * 1024
MAX_EXPORT = 1024 * 1024
LIMITS = [
    "MCP pull, manual lead skill, attention list/bounded wait only",
    "ordinary messages: settled native input to an idle Claude pane; busy refused",
    "no busy delivery, idle wake, receipts or host-persisted delivery",
    "new servers and skills load in the next Claude Code session",
]


class Refused(Exception):
    """Nothing was changed."""


def plain(value: object, what: str) -> str:
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Refused(f"{what} must be a string without control characters")
    return value


def read_bounded(path: Path, limit: int, follow: bool = False) -> Optional[bytes]:
    """Return None when absent; refuse dangling links and non-regular files."""
    if not os.path.lexists(path):
        return None
    if not path.exists():
        raise Refused(f"{path} is a dangling symlink")
    if path.is_symlink() and not follow:
        raise Refused(f"{path} is a symlink")
    if not path.is_file():
        raise Refused(f"{path} is not a regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Refused(f"{path} is too large")
    return data


def parse_object(data: Optional[bytes], where: str) -> dict:
    if data is None:
        return {}
    try:
        value = json.loads(data)
    except ValueError:
        raise Refused(f"cannot parse {where}; leaving it untouched") from None
    if not isinstance(value, dict):
        raise Refused(f"{where} is not a JSON object")
    return value


def member(container: dict, key: str, where: str) -> dict:
    if key not in container:
        return {}
    value = container[key]
    if not isinstance(value, dict):
        raise Refused(f"{where} is not an object; leaving it untouched")
    return value


def claude_config(env: dict) -> Path:
    # Documented: with CLAUDE_CONFIG_DIR, .claude.json lives in that directory.
    if env.get("CLAUDE_CONFIG_DIR"):
        return Path(env["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    return Path(env["HOME"]) / ".claude.json"


def skill_bases(project: Path, env: dict) -> dict:
    user = env.get("CLAUDE_CONFIG_DIR") or str(Path(env["HOME"]) / ".claude")
    return {"user": Path(user) / "skills", "project": project / ".claude/skills"}


def mcp_entries(name: str, project: Path, env: dict) -> dict:
    """Read-only snapshot of the named server in every scope, with type checks."""
    found = {}
    mcp_json = read_bounded(project / ".mcp.json", MAX_CONFIG)
    sources = {
        "project": member(
            parse_object(mcp_json, ".mcp.json"), "mcpServers", ".mcp.json mcpServers"
        )
    }
    config = parse_object(read_bounded(claude_config(env), MAX_CONFIG), ".claude.json")
    sources["user"] = member(config, "mcpServers", ".claude.json mcpServers")
    projects = member(config, "projects", ".claude.json projects")
    for key in dict.fromkeys((str(project), os.path.realpath(project))):
        entry = member(projects, key, "project entry")
        local = member(entry, "mcpServers", "project mcpServers")
        if name in local:
            sources["local"] = local
            break
    for scope, servers in sources.items():
        if name in servers:
            if not isinstance(servers[name], dict):
                raise Refused(f"{scope} server '{name}' is not an object")
            found[scope] = copy.deepcopy(servers[name])
    return found


def skill_state(base: Path) -> Optional[bytes]:
    for parent in (base, *base.parents):
        if os.path.lexists(parent):
            if not parent.exists():
                raise Refused(f"{parent} is a dangling symlink")
            if not parent.is_dir():
                raise Refused(f"{parent} is not a directory")
            break
    target = base / SKILL_NAME
    if not os.path.lexists(target):
        return None
    if target.is_symlink() or not target.is_dir():
        raise Refused(f"{target} is not a plain directory; leaving it")
    data = read_bounded(target / "SKILL.md", MAX_EXPORT, follow=False)
    if data is None:
        raise Refused(f"{target} exists without SKILL.md; leaving it")
    return data


def capture(argv, env, timeout, limit, cwd=None, stdin=None):
    # Trusted native programs, bounded memory/time. Never log raw config CLI output.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        done = subprocess.run(
            argv,
            env=env,
            cwd=cwd,
            timeout=timeout,
            input=None if stdin is None else stdin.encode("utf-8"),
            stdin=subprocess.DEVNULL if stdin is None else None,
            stdout=output,
            stderr=errors,
        )
        output.seek(0)
        errors.seek(0)
        return done.returncode, output.read(limit + 1), errors.read(limit + 1)


def export(heeler: str, options: list, kind: str, env: dict) -> bytes:
    try:
        code, output, _ = capture(
            [heeler, *options, "export", kind], env, 15, MAX_EXPORT
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise Refused(f"export {kind} could not run: {error}") from None
    if code != 0:
        raise Refused(f"export {kind} failed with status {code}")
    if len(output) > MAX_EXPORT:
        raise Refused(f"export {kind} output is too large")
    return output


def load_binding(data: bytes, heeler: str) -> dict:
    binding = parse_object(data, "export mcp output")
    if set(binding) != {"command", "args"}:
        raise Refused("export mcp must be exactly {command, args}")
    command = plain(binding["command"], "binding command")
    if not (
        os.path.isabs(command)
        and os.path.exists(command)
        and os.path.samefile(command, heeler)
    ):
        raise Refused("exported command is not the checked Heeler executable")
    if not isinstance(binding["args"], list):
        raise Refused("binding args must be a list")
    args = [plain(a, "binding argument") for a in binding["args"]]
    return {"type": "stdio", "command": command, "args": args}


def load_bootstrap(data: bytes) -> bytes:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("export bootstrap is not UTF-8") from None
    header = text.split("\n---\n", 1)[0]
    if not text.startswith("---\n") or f"\nname: {SKILL_NAME}\n" not in header + "\n":
        raise Refused("export bootstrap is not the heeler-lead skill")
    if "\ndisable-model-invocation: true" not in header:
        raise Refused("export bootstrap is not manual-only")
    return data


def plan_mcp(args, binding: dict, existing: dict) -> dict:
    if len(existing) > 1:
        raise Refused(f"'{args.name}' is configured in scopes {sorted(existing)}")
    if not existing:
        if args.keep_args:
            raise Refused(
                "--keep-args requires an existing, explicitly pinned replacement"
            )
        if not args.scope:
            raise Refused("no existing binding: choose --scope user, local or project")
        if args.replace_command:
            raise Refused("--replace-command given but no existing binding was found")
        return {"scope": args.scope, "action": "add", "entry": binding, "before": None}
    ((scope, entry),) = existing.items()
    if args.scope and args.scope != scope:
        raise Refused(f"'{args.name}' already uses {scope} scope, not {args.scope}")
    result = {"scope": scope, "before": entry}
    if entry.get("type", "stdio") != "stdio" or any(f in entry for f in REMOTE_FIELDS):
        raise Refused(f"existing {scope} server '{args.name}' is not a stdio binding")
    prior_args = entry.get("args", [])
    if not isinstance(entry.get("command"), str) or not entry["command"]:
        raise Refused("existing stdio command is invalid")
    if not isinstance(prior_args, list) or not all(
        isinstance(value, str) for value in prior_args
    ):
        raise Refused("existing stdio arguments are invalid")
    if args.keep_args and not args.replace_command:
        raise Refused("--keep-args requires an explicitly pinned --replace-command")
    if args.replace_command is not None and (
        args.replace_command != entry.get("command") or args.scope != scope
    ):
        raise Refused(
            "pinned --replace-command/--scope do not match the existing entry"
        )
    if prior_args != binding["args"] and not args.keep_args:
        raise Refused(
            f"existing {scope} server '{args.name}' has different arguments; "
            "export with its options or explicitly keep the current arguments"
        )
    if entry.get("command") == binding["command"]:
        return dict(result, action="unchanged", entry=entry)
    if args.replace_command is None:
        raise Refused(
            f"existing {scope} server '{args.name}' runs a different command; to "
            "replace only its command pass --scope, --replace-command with the "
            "current command, and --backup-dir"
        )
    if not args.backup_dir:
        raise Refused("replacing a binding needs --backup-dir for a recovery copy")
    replacement = dict(copy.deepcopy(entry), command=binding["command"])
    return dict(result, action="replace", entry=replacement)


def plan_skill(
    args, mcp_scope: str, bootstrap: bytes, project: Path, env, states
) -> dict:
    bases = skill_bases(project, env)
    found = {s: data for s, data in states.items() if data is not None}
    if len(found) > 1:
        raise Refused("a heeler-lead skill exists in both user and project scope")
    if found:
        ((scope, data),) = found.items()
        if args.skill_scope and args.skill_scope != scope:
            raise Refused(f"heeler-lead skill already uses {scope} scope")
        if data != bootstrap:
            raise Refused(
                f"{scope} heeler-lead skill differs from the export; leaving it"
            )
        action = "unchanged"
    else:
        scope = args.skill_scope or {"user": "user", "project": "project"}.get(
            mcp_scope
        )
        if not scope:
            raise Refused(
                "local MCP scope needs an explicit --skill-scope user|project"
            )
        action = "add"
    return {
        "scope": scope,
        "action": action,
        "path": str(bases[scope] / SKILL_NAME / "SKILL.md"),
    }


def plan(args, env: dict) -> dict:
    plain(args.name, "server name")
    if not NAME.match(args.name):
        raise Refused("server name must be letters, digits, '-' or '_'")
    heeler = plain(args.heeler, "--heeler")
    if not (
        os.path.isabs(heeler) and os.path.isfile(heeler) and os.access(heeler, os.X_OK)
    ):
        raise Refused("--heeler must be the absolute path of the checked executable")
    options = []
    for flag, value in (
        ("--herdr-bin", args.herdr_bin),
        ("--state-dir", args.state_dir),
    ):
        if value is not None:
            options += [flag, plain(value, flag)]
    binding = load_binding(export(heeler, options, "mcp", env), heeler)
    bootstrap = load_bootstrap(export(heeler, options, "bootstrap", env))
    project = Path(args.project_dir).resolve()
    existing = mcp_entries(args.name, project, env)
    mcp = plan_mcp(args, binding, existing)
    states = {
        scope: skill_state(base) for scope, base in skill_bases(project, env).items()
    }
    skill = plan_skill(args, mcp["scope"], bootstrap, project, env, states)
    return {
        "project": project,
        "existing": existing,
        "mcp": mcp,
        "skill": skill,
        "bootstrap": bootstrap,
        "skill_snapshot": states,
    }


def describe(result: dict, args) -> dict:
    mcp = result["mcp"]
    shown = {
        "scope": mcp["scope"],
        "action": mcp["action"],
        "command": mcp["entry"]["command"],
    }
    if mcp["action"] == "add":
        shown["args"] = mcp["entry"]["args"]
    elif mcp["action"] == "replace":
        shown["arguments"] = "preserved, not displayed"
    if mcp["before"] is not None:
        shown["existing_fields"] = sorted(mcp["before"])  # names only, never values
        shown["existing_command"] = mcp["before"].get("command")
    if mcp["action"] == "replace":
        shown["backup_dir"] = args.backup_dir
    return {"mcp": shown, "skill": result["skill"], "limits": LIMITS}


def claude(args, argv: list, project: Path, env: dict, stdin=None):
    try:
        code, output, _ = capture(
            [args.claude, *argv], env, 60, 4096, cwd=project, stdin=stdin
        )
    except (OSError, subprocess.SubprocessError):
        return None, ""
    # Only --version output is consumed; mutation output is deliberately withheld.
    return code, output.decode("utf-8", errors="replace") if argv == [
        "--version"
    ] else ""


def preflight(args, result: dict, env: dict) -> None:
    if result["mcp"]["action"] in ("add", "replace"):
        if env.get("CLAUDECODE") == "1":
            raise Refused(
                "claude mcp add-json with stdin must run outside a Claude Code "
                "session; run this from an ordinary shell"
            )
        code, output = claude(args, ["--version"], result["project"], env)
        found = re.match(r"(\d+)\.(\d+)\.(\d+)", output or "")
        if code != 0 or not found or tuple(map(int, found.groups())) < MIN_CLAUDE:
            raise Refused("Claude Code 2.1.327 or later is required")
    # Best-effort recheck only: the client offers no compare-and-swap.
    if mcp_entries(args.name, result["project"], env) != result["existing"]:
        raise Refused("Claude MCP configuration changed since planning; plan again")
    bases = skill_bases(result["project"], env)
    current = {scope: skill_state(base) for scope, base in bases.items()}
    if current != result["skill_snapshot"]:
        raise Refused("heeler-lead skill changed since planning; plan again")


def retain(args, result: dict) -> str:
    """Private exclusive recovery copy of the one definition being replaced."""
    directory = Path(args.backup_dir)
    try:
        if not directory.is_absolute():
            raise Refused("--backup-dir must be absolute")
        if os.path.lexists(directory):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise Refused("--backup-dir must be a directory you own, not a link")
            if info.st_mode & 0o077:
                raise Refused("--backup-dir must not be accessible to others")
        else:
            directory.mkdir(mode=0o700, parents=True)
            os.chmod(directory, 0o700)  # Only the directory created here.
        stamp = time.strftime("%Y%m%dT%H%M%S")
        path = (
            directory / f"{args.name}-{result['mcp']['scope']}-{stamp}-"
            f"{secrets.token_hex(4)}.json"
        )
        record = {
            "scope": result["mcp"]["scope"],
            "name": args.name,
            "project": str(result["project"]),
            "definition": result["mcp"]["before"],
        }
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        handle = os.open(path, flags, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        directory_handle = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_handle)
        finally:
            os.close(directory_handle)
        return str(path)
    except OSError as error:
        raise Refused(f"cannot retain a recovery copy: {error.strerror}") from None


def observed(args, result: dict, env: dict):
    try:
        return mcp_entries(args.name, result["project"], env).get(
            result["mcp"]["scope"]
        )
    except (Refused, OSError) as error:
        return error


def change_mcp(args, result: dict, env: dict, outcome: dict) -> bool:
    mcp, project = result["mcp"], result["project"]
    scope = mcp["scope"]
    if mcp["action"] == "replace":
        outcome["recovery_copy"] = retain(args, result)
        code, _ = claude(
            args, ["mcp", "remove", "--scope", scope, args.name], project, env
        )
        now = observed(args, result, env)
        if code != 0 or now is not None:
            kept = now == mcp["before"]
            outcome["mcp"] = {
                "status": "failed" if kept else "possibly_changed",
                "detail": f"remove exited {code}; entry "
                + ("unchanged" if kept else "absent, altered or unreadable")
                + "; not re-added",
            }
            return False
    definition = json.dumps(mcp["entry"])
    code, _ = claude(
        args,
        ["mcp", "add-json", "--scope", scope, args.name, "-"],
        project,
        env,
        stdin=definition,
    )
    now = observed(args, result, env)
    if code == 0 and now == mcp["entry"]:
        outcome["mcp"] = {"status": "changed", "detail": f"{mcp['action']} verified"}
        return True
    state = (
        "absent"
        if now is None
        else ("matches the plan" if now == mcp["entry"] else "unexpected or unreadable")
    )
    removed = mcp["action"] == "replace"
    outcome["mcp"] = {
        "status": "failed" if now is None and not removed else "possibly_changed",
        "detail": f"add-json exited {code}; entry now {state}"
        + ("; the original was removed" if removed else ""),
    }
    return False


def write_skill(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True)  # FileExistsError if another writer won.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".SKILL.md.")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.chmod(temporary, 0o644)
        os.link(temporary, path)  # Never clobbers an existing file.
    finally:
        os.unlink(temporary)


def apply(args, result: dict, env: dict) -> dict:
    """Two separate effects; report each one's actual state."""
    preflight(args, result, env)
    outcome: dict = {"mcp": {"status": "unchanged"}, "skill": {"status": "unchanged"}}
    if result["mcp"]["action"] != "unchanged" and not change_mcp(
        args, result, env, outcome
    ):
        outcome["skill"] = {"status": "not_attempted"}
        return outcome
    if result["skill"]["action"] == "add":
        try:
            write_skill(Path(result["skill"]["path"]), result["bootstrap"])
            outcome["skill"] = {"status": "changed"}
        except OSError as error:
            try:
                current = read_bounded(Path(result["skill"]["path"]), MAX_EXPORT)
                status = (
                    "possibly_changed" if current == result["bootstrap"] else "failed"
                )
            except (OSError, Refused):
                status = "possibly_changed"
            outcome["skill"] = {
                "status": status,
                "detail": error.strerror or str(error),
                "inspect": result["skill"]["path"],
            }
    return outcome


def main(argv=None, env=None) -> int:
    env = dict(os.environ if env is None else env)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--heeler", required=True, help="checked Heeler executable")
    parser.add_argument("--herdr-bin", help="Heeler global option to export with")
    parser.add_argument("--state-dir", help="Heeler global option to export with")
    parser.add_argument("--scope", choices=SCOPES, help="MCP configuration scope")
    parser.add_argument("--skill-scope", choices=SKILL_SCOPES)
    parser.add_argument("--project-dir", default=".")
    parser.add_argument("--claude", default="claude", help="Claude Code executable")
    parser.add_argument("--name", default="heeler")
    parser.add_argument("--replace-command", help="pinned current command to replace")
    parser.add_argument("--backup-dir", help="private directory for a recovery copy")
    parser.add_argument(
        "--keep-args",
        action="store_true",
        help="explicitly preserve existing arguments during a pinned command-only update",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = plan(args, env)
        report: dict = dict(status="planned", **describe(result, args))
        if not args.apply:
            print(json.dumps(report, indent=2))
            return 0
        report["effects"] = apply(args, result, env)
        states = {report["effects"][k]["status"] for k in ("mcp", "skill")}
        report["status"] = (
            "applied"
            if states <= {"changed", "unchanged"}
            else ("partial" if states & {"changed", "possibly_changed"} else "failed")
        )
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "applied" else 1
    except Refused as error:
        print(
            json.dumps(
                {"status": "refused", "reason": str(error), "changed": "nothing"},
                indent=2,
            )
        )
        return 2
    except OSError as error:  # Raised only before any effect is attempted.
        print(
            json.dumps(
                {"status": "error", "reason": error.strerror, "changed": "nothing"},
                indent=2,
            )
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
