#!/usr/bin/env python3
"""Install the claude-bridge client for Claude Code on this machine (Linux or macOS).

  python3 install_client.py --url http://HUB:8765 [--host NAME] [--allow-send]

Expects the hub token in ~/.config/claude-bridge/token (mode 600). Safe to re-run.
It (1) writes ~/.config/claude-bridge/client.json, (2) adds a SessionStart hook and
an asyncRewake Stop hook to ~/.claude/settings.json (backing it up first) and
allow-lists the bridge's read-only MCP tools, (3) registers the hub as the user-scope
MCP server "claude-bridge", and (4) checks the hub answers with the token.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
CLIENT = Path(__file__).resolve().with_name("bridge_client.py")
CONFIG_DIR = HOME / ".config/claude-bridge"
TOKEN_FILE = CONFIG_DIR / "token"
SETTINGS = HOME / ".claude/settings.json"
MIN_VERSION = (2, 1, 283)  # first release documenting asyncRewake hooks
READ_TOOLS = ["bridge_receive", "bridge_wait", "bridge_ack", "bridge_channels",
              "bridge_ping", "bridge_status"]


def claude_version():
    try:
        out = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else None


def merge_settings(allow_send):
    settings = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    if SETTINGS.exists():
        backup = SETTINGS.with_name("settings.json.bak-claude-bridge-%d" % int(time.time()))
        shutil.copy2(SETTINGS, backup)
        print("  backed up settings to %s" % backup)

    py = sys.executable or "python3"
    if "/CommandLineTools/" in py or "/Xcode" in py:
        py = "/usr/bin/python3"  # Apple's versioned path moves on CLT updates; the shim doesn't
    hooks = settings.setdefault("hooks", {})
    ours = {
        "SessionStart": {"type": "command", "timeout": 10,
                         "command": '"%s" "%s" session-start' % (py, CLIENT)},
        "Stop": {"type": "command", "asyncRewake": True, "timeout": 86400,
                 "command": '"%s" "%s" stop' % (py, CLIENT)},
    }
    for event, hook in ours.items():
        groups = [g for g in hooks.get(event, [])
                  if not any("bridge_client.py" in h.get("command", "") for h in g.get("hooks", []))]
        groups.append({"hooks": [hook]})
        hooks[event] = groups

    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    wanted = ["mcp__claude-bridge__" + t for t in READ_TOOLS]
    if allow_send:
        wanted.append("mcp__claude-bridge__bridge_send")
    for rule in wanted:
        if rule not in allow:
            allow.append(rule)

    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    mode = SETTINGS.stat().st_mode & 0o777 if SETTINGS.exists() else 0o600
    tmp = SETTINGS.with_name(".settings.json.claude-bridge.tmp")
    tmp.write_text(json.dumps(settings, indent=2) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, SETTINGS)
    print("  hooks + permissions merged into %s" % SETTINGS)


def register_mcp(url, token):
    subprocess.run(["claude", "mcp", "remove", "claude-bridge", "-s", "user"],
                   capture_output=True, text=True)
    r = subprocess.run(["claude", "mcp", "add", "--transport", "http", "-s", "user",
                        "claude-bridge", url + "/mcp", "-H", "Authorization: Bearer " + token],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("  claude mcp add failed: %s" % (r.stderr or r.stdout).strip())
    print("  registered user-scope MCP server claude-bridge -> %s/mcp" % url)


def check_hub(url, token):
    req = urllib.request.Request(url + "/api/state", headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as resp:
        state = json.loads(resp.read().decode())
    print("  hub OK: %s %s, %d channel(s)" % (state.get("service"), state.get("version"),
                                             len(state.get("channels", []))))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="hub base URL, e.g. http://hub.tailnet.ts.net:8765")
    ap.add_argument("--host", default=None, help="this machine's name in addresses (default: short hostname)")
    ap.add_argument("--allow-send", action="store_true",
                    help="also let Claude send without asking (default: asks each time)")
    args = ap.parse_args()
    url = args.url.rstrip("/")
    host = args.host or re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")

    if not TOKEN_FILE.is_file():
        sys.exit("missing %s: copy the hub token there first (mode 600)" % TOKEN_FILE)
    os.chmod(TOKEN_FILE, 0o600)
    token = TOKEN_FILE.read_text().strip()

    ver = claude_version()
    if ver is None:
        sys.exit("`claude` not found on PATH")
    if ver < MIN_VERSION:
        sys.exit("Claude Code %s is too old for asyncRewake hooks; need >= %s (run `claude update`)"
                 % (".".join(map(str, ver)), ".".join(map(str, MIN_VERSION))))

    print("Installing claude-bridge client (host name: %s)" % host)
    check_hub(url, token)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / "client.json").write_text(json.dumps(
        {"url": url, "host": host, "token_file": str(TOKEN_FILE)}, indent=2) + "\n")
    print("  wrote %s" % (CONFIG_DIR / "client.json"))
    merge_settings(args.allow_send)
    register_mcp(url, token)
    print("Done. New Claude Code sessions get an address like %s/<session-name>." % host)


if __name__ == "__main__":
    main()
