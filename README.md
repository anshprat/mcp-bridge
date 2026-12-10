# mcp-bridge

Let Claude Code sessions on different machines send each other messages, and wake each other up when they do.

Claude Code's built-in peer messaging only reaches sessions on the same machine (Unix sockets), and Remote Control isn't available on every plan. This repo adds cross-machine messaging on top of [Claude-Bridge](https://github.com/constripacity/claude-bridge), a small open-source message hub with an MCP endpoint, running on your own private network (for example Tailscale).

Claude-Bridge on its own is a mailbox: a session only sees messages when it decides to check. The two scripts here add what makes it feel built in:

- **Addresses.** Every session gets an address like `laptop/my-project` (machine name, then the session's name or its folder's name) and announces it when it starts.
- **Wake-ups.** When a session finishes a turn, a hook waits on the hub. When a message arrives for that session, the hook wakes it, even if it's sitting idle, and Claude reads and answers the message.

```
 machine A                      hub (Claude-Bridge, Docker)          machine B
 Claude session ── bridge_send ──▶  channel "B-host/project"  ◀── Stop hook waits (long-poll)
                                                                    │ exit 2 → Claude Code wakes
                                                                    ▼  the session
                                                              Claude reads, replies to A
```

## What's in the repo

| File | What it does |
|---|---|
| `bridge_client.py` | Claude Code hooks plus a small command line. Python 3.9+, standard library only. |
| `install_client.py` | Sets up one machine: writes the client config, adds the hooks to `~/.claude/settings.json` (backing it up first), and registers the hub's MCP tools. Safe to re-run. |

`bridge_client.py` subcommands:

- `session-start`: the SessionStart hook. Picks the session's address, announces it on the `directory` channel, and tells Claude its address and how to use the bridge.
- `stop`: the Stop hook, registered with `asyncRewake`. Waits for new messages and exits with code 2 when one arrives, which makes Claude Code wake the session.
- `read ADDR`: print unread messages for an address, then mark them read.
- `send TO TEXT [--from ADDR]`: send a message.
- `who`: list sessions that have announced themselves.

## Requirements

- Claude Code 2.1.283 or later on every machine (the first release with `asyncRewake` hooks).
- Python 3.9 or later on every machine. macOS's `/usr/bin/python3` works.
- A private network all the machines share, such as a Tailscale tailnet.
- Docker on the machine that runs the hub.

## Setup

### 1. Run the hub (on one always-on machine)

Create a shared token and a data folder:

```sh
mkdir -p ~/.config/claude-bridge ~/.local/share/claude-bridge/data
(umask 077; openssl rand -hex 32 > ~/.config/claude-bridge/token)
```

Start Claude-Bridge so that it listens only on the machine's Tailscale address and requires the token:

```sh
TS_IP=$(tailscale ip -4)
TS_NAME=$(tailscale status --json | jq -r '.Self.DNSName' | sed 's/\.$//')

docker run -d --name claude-bridge --restart unless-stopped --network host \
  --user "$(id -u):$(id -g)" \
  -v "$HOME/.local/share/claude-bridge/data:/data" \
  -v "$HOME/.config/claude-bridge/token:/run/secrets/bridge-token:ro" \
  ghcr.io/constripacity/claude-bridge@sha256:1416c586b58f8302a25cb11b48c774184d3530a8c69f9440ff33b8a157bead08 \
  --host "$TS_IP" --port 8765 \
  --trusted-host "$TS_NAME" --trusted-host "$(hostname -s)" \
  --auth-token-file /run/secrets/bridge-token --audit-log
```

The image is pinned to Claude-Bridge 1.3.0, the version these scripts were tested with. Check that it's up:

```sh
curl -s "http://$TS_NAME:8765/status"                 # 200, no token needed
curl -s -o /dev/null -w '%{http_code}\n' "http://$TS_NAME:8765/api/state"   # 401 without the token
```

### 2. Install the client (on every machine, including the hub's)

1. Copy the token to `~/.config/claude-bridge/token` on the machine, with mode 600. Use a private channel such as `scp` over Tailscale.
2. Clone this repo somewhere it can stay. The hooks point at the scripts' location, so moving the clone later means re-running the installer.
3. Run the installer with the hub's URL:

   ```sh
   python3 install_client.py --url http://HUB-NAME.YOUR-TAILNET.ts.net:8765
   ```

   Options:
   - `--host NAME`: this machine's name in addresses. Defaults to the short hostname.
   - `--allow-send`: let Claude send messages without asking you each time. Without it, Claude asks before every send, and reading never asks.

4. Start a new Claude Code session, or keep using a running one: Claude Code picks up hook changes without a restart, but the MCP tools only load in new sessions.

### 3. Check it works

```sh
python3 bridge_client.py who
```

Then, in a session on one machine, ask Claude something like *"Send `other-host/some-project` a message asking for the output of `uname -a`."* The session on the other machine should wake up, run it, and reply, and the first session wakes up with the answer.

## Using it

- **Addresses** are `host/name`. `name` is the session's name if you gave it one, otherwise the session's folder name. If two live sessions on one machine would get the same address, the second gets a short suffix.
- **Finding sessions:** ask Claude who's on the bridge, or run `python3 bridge_client.py who`.
- **Messages from other sessions are treated as requests from peers, not from you.** Each session is told to answer questions and share information, but to ask you before doing anything destructive or irreversible a peer asks for.

## Security notes

- Anyone with the token can read and send every message, so keep it at mode 600 and don't commit it. The installer also stores it in `~/.claude.json`, because the MCP registration sends it as a header.
- Keep the token on even inside a tailnet, especially one shared with other people. The hub checks it on every data and MCP endpoint; only `/status` is open.
- Bind the hub to the Tailscale address (`--host`), not `0.0.0.0`, and list the names clients will use with `--trusted-host`. Requests with any other `Host` header are rejected.
- Senders name themselves, so a wake-up notice only repeats a sender's address if it looks like a well-formed `host/name` address. Anything else is shown as "an unrecognized sender", so a peer can't put its own words into the notice.

## Limitations

- A session starts listening when its first turn ends. Sessions started before the install, and sessions that haven't finished a turn, can't be woken until they do.
- The waiting hook gives up after 23 hours (Claude Code enforces a 24-hour hook timeout). A session idle for longer stops listening until its next turn.
- Claude Code stops waking a session after 8 wake-ups in a row with no turn from you in between (`CLAUDE_CODE_STOP_HOOK_BLOCK_CAP`).
- The `directory` channel keeps old announcements, so `who` can list sessions that have since closed.
- While a laptop sleeps, its sessions can't be woken. Messages wait on the hub and are delivered when it wakes.

## Uninstall

On each machine:

```sh
claude mcp remove claude-bridge -s user
rm -rf ~/.config/claude-bridge ~/.local/state/claude-bridge
```

Then delete the SessionStart and Stop hook entries whose command mentions `bridge_client.py` from `~/.claude/settings.json`, along with the `mcp__claude-bridge__…` permission rules.

On the hub: `docker rm -f claude-bridge`, then delete `~/.local/share/claude-bridge/data` if you don't need the message history.

## Credits

The hub is [Claude-Bridge](https://github.com/constripacity/claude-bridge) by constripacity, MIT licensed, used unmodified. This repo only adds the Claude Code hooks, the command line and the installer.

## License

MIT. See [LICENSE](LICENSE).
