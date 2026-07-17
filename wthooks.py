#!/usr/bin/env python3
"""herdr plugin: run user-configured commands when a worktree is created or removed.

Subcommands (wired up in herdr-plugin.toml):
  event-created      worktree.created hook -> opens the setup pane
  event-opened       worktree.opened hook -> opens the setup pane
  event-removed      worktree.removed hook -> runs teardown inline
  run-setup [hook]   setup pane entrypoint; cwd is the worktree checkout
  action-run-setup   workspace action -> re-opens the setup pane on demand
"""

import json
import os
import re
import subprocess
import sys

if sys.version_info < (3, 11):  # tomllib landed in 3.11
    sys.exit(f"worktree-hooks: needs python 3.11+, found {sys.version.split()[0]}")

import tomllib
from pathlib import Path

HERDR = os.environ.get("HERDR_BIN_PATH", "herdr")
PLUGIN_ID = os.environ.get("HERDR_PLUGIN_ID", "worktree-hooks")

CYAN, RED, GREEN, DIM, RESET = "\033[36m", "\033[31m", "\033[32m", "\033[2m", "\033[0m"


def log(msg):
    print(msg, flush=True)


def load_config():
    cfg_dir = os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if not cfg_dir:
        return {}
    path = Path(cfg_dir) / "config.toml"
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        log(f"{RED}worktree-hooks: cannot read {path}: {exc}{RESET}")
        return {}


def repo_section(cfg, repo_root, repo_name):
    """Full path wins over bare name, so same-named repos stay distinguishable."""
    repos = cfg.get("repo", {})
    for key in (repo_root, repo_name):
        if key and key in repos:
            return repos[key]
    return cfg.get("default", {})


def commands_for(cfg, hook, repo_root, repo_name):
    section = repo_section(cfg, repo_root, repo_name)
    return list(section.get(hook) or [])


def slugify(branch):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-")


def build_vars(worktree_path, branch, repo_root, repo_name, workspace_id):
    return {
        "worktree_path": worktree_path,
        "branch": branch,
        "branch_slug": slugify(branch),
        "repo_root": repo_root,
        "repo_name": repo_name,
        "workspace_id": workspace_id,
    }


def expand(command, variables):
    """Token-substitute {name} only for known keys; str.format would choke on jq braces."""
    for key, value in variables.items():
        command = command.replace("{" + key + "}", value)
    return command


def run_env(variables):
    env = dict(os.environ)
    # herdr launches plugin commands with a minimal PATH; user commands expect a login-ish one.
    extra = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    seen, parts = set(), []
    for entry in extra + env.get("PATH", "").split(":"):
        if entry and entry not in seen:
            seen.add(entry)
            parts.append(entry)
    env["PATH"] = ":".join(parts)
    for key, value in variables.items():
        env["WT_" + key.upper()] = value
    return env


def run_commands(commands, variables, cwd):
    env = run_env(variables)
    for raw in commands:
        command = expand(raw, variables)
        log(f"{CYAN}+ {command}{RESET}")
        code = subprocess.call(["bash", "-c", command], cwd=cwd, env=env)
        if code != 0:
            log(f"{RED}✗ command failed (exit {code}): {command}{RESET}")
            return code
    return 0


def herdr_json(args):
    try:
        out = subprocess.run(
            [HERDR, *args], capture_output=True, text=True, timeout=10, check=False
        ).stdout
        return json.loads(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def first_pane(workspace_id):
    panes = herdr_json(["pane", "list", "--workspace", workspace_id]).get("result", {}).get("panes") or []
    return panes[0]["pane_id"] if panes else None


def open_setup_pane(workspace_id, cwd, target_pane=None, entrypoint="setup"):
    target_pane = target_pane or first_pane(workspace_id)
    if not target_pane:
        log("worktree-hooks: no pane to split; skipping setup pane")
        return 1
    subprocess.call(
        [
            HERDR, "plugin", "pane", "open",
            "--plugin", PLUGIN_ID,
            "--entrypoint", entrypoint,
            "--placement", "split",
            "--direction", "down",
            "--target-pane", target_pane,
            "--cwd", cwd,
            "--no-focus",
        ]
    )
    return 0


def event_data():
    raw = os.environ.get("HERDR_PLUGIN_EVENT_JSON")
    if not raw:
        return {}
    try:
        return json.loads(raw).get("data", {})
    except ValueError:
        return {}


def git(args, cwd):
    try:
        result = subprocess.run(
            ["git", "-C", cwd, *args], capture_output=True, text=True, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except OSError:
        return ""


def repo_facts(checkout):
    """Derive repo root/name/branch from a checkout path (the setup pane's cwd)."""
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], checkout)
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], checkout)
    repo_root = str(Path(common).parent) if common else ""
    return repo_root, (Path(repo_root).name if repo_root else ""), branch


def checkout_event(hook, entrypoint):
    """Shared path for created/opened: both hand us a live checkout and its workspace."""
    data = event_data()
    worktree = data.get("worktree") or {}
    workspace = data.get("workspace") or {}
    ws_worktree = workspace.get("worktree") or {}

    checkout = ws_worktree.get("checkout_path") or worktree.get("path")
    workspace_id = workspace.get("workspace_id") or worktree.get("open_workspace_id")
    if not checkout or not workspace_id:
        return 0

    repo_root = ws_worktree.get("repo_root") or ""
    repo_name = ws_worktree.get("repo_name") or ""
    cfg = load_config()
    commands = commands_for(cfg, hook, repo_root, repo_name)
    if not commands:
        return 0

    # Fast hooks (a bare `cp .env`) do not deserve a pane; run them inline instead.
    if repo_section(cfg, repo_root, repo_name).get("silent"):
        variables = build_vars(checkout, worktree.get("branch") or "", repo_root, repo_name, workspace_id)
        return run_commands(commands, variables, checkout)

    return open_setup_pane(workspace_id, checkout, entrypoint=entrypoint)


def cmd_event_created():
    return checkout_event("created", "setup")


def cmd_event_opened():
    # already_open means herdr only re-focused an existing workspace; nothing to set up.
    if event_data().get("already_open"):
        return 0
    return checkout_event("opened", "setup-opened")


def cmd_event_removed():
    data = event_data()
    worktree = data.get("worktree") or {}
    workspace = data.get("workspace") or {}
    ws_worktree = workspace.get("worktree") or {}

    checkout = ws_worktree.get("checkout_path") or worktree.get("path") or ""
    repo_root = ws_worktree.get("repo_root") or ""
    # The workspace may already be gone; fall back to the <dir>/<repo>/<slug> layout.
    repo_name = ws_worktree.get("repo_name") or (Path(checkout).parent.name if checkout else "")

    cfg = load_config()
    commands = commands_for(cfg, "removed", repo_root, repo_name)
    if not commands:
        return 0

    variables = build_vars(
        checkout,
        worktree.get("branch") or "",
        repo_root,
        repo_name,
        data.get("workspace_id") or "",
    )
    # The checkout is deleted by now, so teardown runs from the main repo.
    cwd = repo_root if repo_root and Path(repo_root).is_dir() else str(Path.home())
    return run_commands(commands, variables, cwd)


def cmd_run_setup():
    hook = sys.argv[2] if len(sys.argv) > 2 else "created"
    checkout = os.getcwd()
    repo_root, repo_name, branch = repo_facts(checkout)
    cfg = load_config()
    commands = commands_for(cfg, hook, repo_root, repo_name)
    if not commands:
        log(f"{DIM}worktree-hooks: no `{hook}` commands for {repo_name or checkout}{RESET}")
        return 0

    variables = build_vars(checkout, branch, repo_root, repo_name, os.environ.get("HERDR_WORKSPACE_ID", ""))
    log(f"{DIM}worktree-hooks: {hook} · {repo_name} · {branch}{RESET}")
    code = run_commands(commands, variables, checkout)
    if code == 0:
        log(f"{GREEN}✓ setup finished{RESET}")
    else:
        # Hold the pane open so the failure is readable instead of vanishing.
        log(f"{DIM}press Enter to close{RESET}")
        try:
            input()
        except EOFError:
            pass
    return code


def cmd_action_run_setup():
    raw = os.environ.get("HERDR_PLUGIN_CONTEXT_JSON") or "{}"
    try:
        context = json.loads(raw)
    except ValueError:
        context = {}
    cwd = context.get("workspace_cwd") or context.get("focused_pane_cwd")
    workspace_id = os.environ.get("HERDR_WORKSPACE_ID") or context.get("workspace_id")
    if not cwd or not workspace_id:
        log("worktree-hooks: no workspace context")
        return 1
    return open_setup_pane(workspace_id, cwd, target_pane=os.environ.get("HERDR_PANE_ID"))


COMMANDS = {
    "event-created": cmd_event_created,
    "event-opened": cmd_event_opened,
    "event-removed": cmd_event_removed,
    "run-setup": cmd_run_setup,
    "action-run-setup": cmd_action_run_setup,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        log(f"usage: wthooks.py <{'|'.join(COMMANDS)}>")
        return 2
    return COMMANDS[sys.argv[1]]() or 0


if __name__ == "__main__":
    sys.exit(main())
