#!/usr/bin/env python3
"""Plan or apply Heeler's Claude Code baseline: one MCP binding and the lead skill.

Reads the JSON printed by `heeler [global options] export mcp`. Without --apply it
only prints the plan. It never removes or reinstalls a server, never edits Claude's
self-managed ~/.claude.json, and refuses anything it does not recognise as its own.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

SOURCE = Path(__file__).resolve().parent.parent.parent
SKILL = SOURCE / "skills/heeler-lead/SKILL.md"
SKILL_NAME = "heeler-lead"
SCOPES = ("user", "local", "project")
LIMITS = [
    "MCP pull, manual lead skill, attention list/bounded wait only",
    "ordinary messages: settled native input to an idle Claude pane; busy refused",
    "no busy delivery, idle wake, receipts or host-persisted delivery",
    "new servers load in the next Claude Code session; nothing is activated live",
]


class Refused(Exception):
    pass


def load_binding(text: str) -> dict:
    try:
        binding = json.loads(text)
    except ValueError as error:
        raise Refused(f"binding is not JSON: {error}") from None
    if not isinstance(binding, dict) or set(binding) != {"command", "args"}:
        raise Refused("binding must be exactly {command, args}")
    command, args = binding["command"], binding["args"]
    if not isinstance(command, str) or not os.path.isabs(command):
        raise Refused("binding command must be an absolute path")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise Refused("binding args must be a list of strings")
    if not (os.path.isfile(command) and os.access(command, os.X_OK)):
        raise Refused("binding command is not an executable file")
    return {"command": command, "args": list(args)}


def read_json(path: Path) -> Optional[dict]:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        value = json.loads(data)
    except ValueError:
        raise Refused(f"cannot parse {path.name}; leaving it untouched") from None
    if not isinstance(value, dict):
        raise Refused(f"unexpected {path.name} structure; leaving it untouched")
    return value


def claude_config(env: dict) -> Path:
    # Documented: with CLAUDE_CONFIG_DIR, .claude.json lives in that directory.
    if env.get("CLAUDE_CONFIG_DIR"):
        return Path(env["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    return Path(env["HOME"]) / ".claude.json"


def skills_dir(scope: str, project: Path, env: dict) -> Path:
    if scope == "project":
        return project / ".claude/skills"
    base = env.get("CLAUDE_CONFIG_DIR") or str(Path(env["HOME"]) / ".claude")
    return Path(base) / "skills"


def servers(container: object) -> dict:
    found = container.get("mcpServers") if isinstance(container, dict) else None
    return found if isinstance(found, dict) else {}


def existing_entries(name: str, project: Path, env: dict) -> dict:
    """Read-only lookup of a server definition with this name in each scope."""
    found = {}
    mcp_json = read_json(project / ".mcp.json") or {}
    if name in servers(mcp_json):
        found["project"] = servers(mcp_json)[name]
    config = read_json(claude_config(env)) or {}
    if name in servers(config):
        found["user"] = servers(config)[name]
    projects = config.get("projects")
    if isinstance(projects, dict):
        for key in dict.fromkeys((str(project), os.path.realpath(project))):
            if name in servers(projects.get(key)):
                found["local"] = servers(projects[key])[name]
                break
    return found


def own_binding(entry: object) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("type", "stdio") == "stdio"
        and isinstance(entry.get("command"), str)
        and os.path.isabs(entry["command"])
        and os.path.basename(entry["command"]) == "heeler"
        and isinstance(entry.get("args"), list)
    )


def plan_mcp(name, binding, scope, existing, claude, project) -> dict:
    entry = existing.get(scope)
    if entry is None:
        definition = json.dumps({"type": "stdio", **binding})
        argv = [claude, "mcp", "add-json", "--scope", scope, name, definition]
        return {"action": "add", "argv": argv, "cwd": str(project)}
    if not own_binding(entry):
        raise Refused(f"existing {scope} server '{name}' is a custom binding")
    if entry.get("args") != binding["args"]:
        raise Refused(
            f"existing {scope} server '{name}' has different args; export with "
            "the same --herdr-bin/--state-dir options or resolve it manually"
        )
    if entry["command"] == binding["command"]:
        return {"action": "unchanged"}
    if scope != "project":
        raise Refused(
            f"Claude Code has no supported in-place update for a {scope}-scope "
            "server and does not support editing ~/.claude.json; not removing "
            "or re-adding it"
        )
    return {
        "action": "update",
        "file": str(project / ".mcp.json"),
        "from": entry["command"],
        "to": binding["command"],
    }


def plan_skill(scope: str, project: Path, env: dict) -> dict:
    target = skills_dir(scope, project, env) / SKILL_NAME
    if not target.exists():
        return {"action": "add", "path": str(target / "SKILL.md")}
    current = target / "SKILL.md"
    if current.is_file() and current.read_bytes() == SKILL.read_bytes():
        return {"action": "unchanged", "path": str(current)}
    raise Refused(f"{target} exists with other content; leaving the custom skill")


def plan(args, env: dict) -> dict:
    project = Path(args.project_dir).resolve()
    binding = load_binding(args.binding_text)
    existing = existing_entries(args.name, project, env)
    if len(existing) > 1:
        raise Refused(f"'{args.name}' is configured in scopes {sorted(existing)}")
    scope = args.scope
    if existing:
        (current,) = existing
        if scope and scope != current:
            raise Refused(f"'{args.name}' already uses {current} scope, not {scope}")
        scope = current
    if not scope:
        raise Refused("no existing binding: choose --scope user, local or project")
    return {
        "scope": scope,
        "mcp": plan_mcp(args.name, binding, scope, existing, args.claude, project),
        "skill": plan_skill(scope, project, env),
        "project": project,
        "binding": binding,
    }


def replace_command(path: Path, name: str, old: str, new: str) -> None:
    before = path.read_bytes()
    data = json.loads(before)
    entry = data["mcpServers"][name]
    if entry.get("command") != old:
        raise Refused(f"{path.name} changed while planning; rerun")
    entry["command"] = new
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".mcp.json.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(temporary, path.stat().st_mode & 0o777)
        # Compare-and-swap: refuse if another writer replaced the file meanwhile.
        if path.read_bytes() != before:
            raise Refused(f"{path.name} changed while updating; rerun")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_skill(path: Path) -> None:
    path.parent.mkdir(parents=True)  # FileExistsError if another writer won.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".SKILL.md.")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(SKILL.read_bytes())
        os.chmod(temporary, 0o644)
        os.link(temporary, path)  # Never clobbers an existing file.
    finally:
        Path(temporary).unlink(missing_ok=True)


def apply(result: dict, name: str, env: dict) -> dict:
    mcp, skill = result["mcp"], result["skill"]
    if mcp["action"] == "add":
        completed = subprocess.run(
            mcp["argv"],
            cwd=mcp["cwd"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"claude mcp add-json failed ({completed.returncode}): "
                + completed.stderr.strip()[:500]
            )
    elif mcp["action"] == "update":
        replace_command(Path(mcp["file"]), name, mcp["from"], mcp["to"])
    if skill["action"] == "add":
        write_skill(Path(skill["path"]))
    return {"mcp": mcp["action"], "skill": skill["action"]}


def main(argv=None, env=None) -> int:
    env = dict(os.environ if env is None else env)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True, help="export JSON file, or -")
    parser.add_argument("--scope", choices=SCOPES)
    parser.add_argument("--project-dir", default=".")
    parser.add_argument("--claude", default="claude", help="Claude Code executable")
    parser.add_argument("--name", default="heeler")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.binding == "-":
            args.binding_text = sys.stdin.read()
        else:
            args.binding_text = Path(args.binding).read_text(encoding="utf-8")
        result = plan(args, env)
        report = {
            "status": "planned",
            "scope": result["scope"],
            "mcp": result["mcp"],
            "skill": result["skill"],
            "limits": LIMITS,
        }
        if args.apply:
            report["applied"] = apply(result, args.name, env)
            report["status"] = "applied"
        print(json.dumps(report, indent=2))
        return 0
    except Refused as error:
        print(json.dumps({"status": "refused", "reason": str(error)}, indent=2))
        return 2
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "error", "reason": str(error)}, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
