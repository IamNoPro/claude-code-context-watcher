# claude-ctx

Token-usage watcher for Claude Code sessions. Reads `~/.claude/projects/**/*.jsonl` and notifies you when your context spikes — plus an on-demand snapshot showing the per-category breakdown of your main session and any active subagent contexts.

Two modes: default is a silent background watcher (zero CPU when idle, fires desktop notifications on token spikes), and `--snapshot` is an on-demand snapshot.

---

## Quick reference

```bash
claude-ctx               # silent watcher + alerts  → "ping me when something happens"
claude-ctx --snapshot    # one snapshot, exits      → "where did my context go?"
```

---

## Platform support

| Platform | Min version | Native notifications | Notes |
|---|---|---|---|
| **Linux** | Any modern distro (~Ubuntu 18.04+, Fedora 30+) | `notify-send` (install `libnotify-bin`) | Tested on Ubuntu 24.04 |
| **macOS** | 10.15 Catalina or newer (2019+) | `osascript` (built-in) | All recent Macs work out of the box |
| **Windows** | Windows 10 1909+ / Windows 11 | PowerShell balloon tip (built-in) | Use `uv run` directly; shebangs don't work natively |
| **WSL** | WSL2 with Ubuntu/Debian | `notify-send` (install in WSL) | Treats as Linux |

**Common requirements all platforms:**
- Python 3.10+ (Python 3.11+ recommended)
- [`uv`](https://docs.astral.sh/uv/) **OR** plain Python with `rich` and `watchdog` installed manually — see "Without uv" below
- Claude Code installed in any form — CLI (`claude`), VS Code extension, JetBrains plugin, or desktop app. They all write session JSONL files to `~/.claude/projects/`, which is what this script reads.

The Python `rich` and `watchdog` dependencies are declared inline in the script (PEP 723) and installed automatically by `uv` on first run — no manual `pip install` needed when using uv.

### Without uv (plain Python alternative)

The script's PEP 723 metadata block is just a Python comment — non-uv interpreters ignore it. So the same script file works with plain `python`, you just need to install the deps yourself and invoke via `python` instead of the shebang.

```bash
# One-time setup
pip install rich watchdog     # or: pipx install, or: in a venv

# Daily use — replace the alias from your install section below with:
alias claude-ctx='python ~/.claude/scripts/token-breakdown.py'
```

| Tool | Install effort | Daily invocation | Why pick it |
|---|---|---|---|
| **uv** (recommended) | One curl install | `claude-ctx [flags]` | Fastest, auto-handles deps, future-proof |
| **pip + Python** | One `pip install rich watchdog` | `python ~/.claude/scripts/token-breakdown.py [flags]` | If you don't want another runtime |
| **pipx** | One `pipx install` per dep | Same as pip path | If you already use pipx for other tools |

The script behavior is identical across all three.

---

## Installation

### Linux

```bash
# 1. Install uv if you don't have it
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Make sure libnotify is available (for desktop notifications)
sudo apt install libnotify-bin     # Debian/Ubuntu
sudo dnf install libnotify          # Fedora
sudo pacman -S libnotify            # Arch

# 3. Drop the script in a stable location
mkdir -p ~/.claude/scripts
cp token-breakdown.py ~/.claude/scripts/
chmod +x ~/.claude/scripts/token-breakdown.py

# 4. Add an alias to your shell rc
echo "alias claude-ctx='~/.claude/scripts/token-breakdown.py'" >> ~/.bashrc
source ~/.bashrc      # or open a new terminal
```

### macOS

```bash
# 1. Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Drop the script
mkdir -p ~/.claude/scripts
cp token-breakdown.py ~/.claude/scripts/
chmod +x ~/.claude/scripts/token-breakdown.py

# 3. Add an alias (macOS default shell is zsh)
echo "alias claude-ctx='~/.claude/scripts/token-breakdown.py'" >> ~/.zshrc
source ~/.zshrc

# (osascript is built into macOS — no notification setup needed)
```

### Windows (PowerShell)

Shebangs don't work on Windows, so we invoke `uv run` directly via a function.

```powershell
# 1. Install uv (run in PowerShell as administrator)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 2. Drop the script
New-Item -ItemType Directory -Force -Path "$HOME\.claude\scripts"
Copy-Item token-breakdown.py "$HOME\.claude\scripts\"

# 3. Add a function to your PowerShell profile
notepad $PROFILE
# Paste this line, save, close:
function claude-ctx { uv run "$HOME\.claude\scripts\token-breakdown.py" $args }

# 4. Reload
. $PROFILE
```

Then `claude-ctx` and `claude-ctx --snapshot` work in PowerShell.

> **Note:** Windows notifications use the legacy NotifyIcon balloon-tip API (Win10/11 will render it as a toast in Action Center). For modern toast styling, install [BurntToast](https://github.com/Windos/BurntToast) and modify the `fire_notification` function. Default behavior works fine for "did something spike?" use cases.

### WSL

Treat as Linux (use `notify-send`). One quirk: WSL2 needs the notification daemon running in your Linux distro, and modern WSL forwards notifications to Windows automatically. If notifications don't appear, check that `dbus` is running.

---

## Usage

### Default — silent background watcher

No dashboard. Uses inotify (via `watchdog`) to react instantly to JSONL writes from Claude Code, fires a desktop notification on token spikes, and logs a one-line entry to the terminal. Run in a dedicated terminal tab and forget about it.

```bash
claude-ctx
```

Output looks like:
```
watching /home/you/.claude/projects for token spikes (Ctrl+C to stop · run 'claude-ctx --snapshot' to inspect)
17:42:15 subagent_call +80k  ·  read +35k  ·  total 320k (32%)
17:51:02 crossed 80% (805k)  ·  total 805k (81%)
```

CPU: effectively zero when idle — the watcher sleeps inside the kernel waiting for filesystem events, no polling.

### `--snapshot` — on-demand inspection

Prints one full breakdown and exits. Output stays in your terminal scrollback. Best when you want to study context after a notification.

```bash
claude-ctx --snapshot
```

---

## Flags

| Flag | Default | Purpose |
|---|---|---|
| `--snapshot` | — | Single snapshot, exit |
| `--project NAME` | — | Filter to a project by substring match in path |
| `--window N` | auto | Override context window size in tokens (e.g. `--window 200000`) |
| `--alert-category-delta N` | 50000 | Alert if any category jumps by N tokens between events |
| `--alert-total-delta N` | 100000 | Alert if total context jumps by N tokens between events |
| `--alert-pct LIST` | "80,95" | Comma-separated %% thresholds to alert when crossed |
| `--alert-cooldown N` | 60 | Suppress repeat alerts of the same type for N seconds |

### Context window auto-detection

The script picks the right window size for the percentage display:

- **Opus models** → 1M default (most Opus users on Max plan have the 1M variant)
- **Sonnet / Haiku / others** → 200k default
- If the observed total exceeds the default, the window bumps up to the next standard tier (1M → 2M → 5M)
- Override anytime with `--window N` (e.g. `--window 200000` if you're on Opus standard 200k variant)

### Tuning thresholds

What each alert flag means in plain words:

| Flag | What it watches | When to raise it | When to lower it |
|---|---|---|---|
| `--alert-category-delta` | "Did one specific category (read/bash/subagent_call/etc.) jump a lot?" | Notifications fire too often during normal work | You want to catch smaller spikes |
| `--alert-total-delta` | "Did the whole context jump a lot, regardless of category?" | Same as above, for total | You want hair-trigger sensitivity |
| `--alert-pct` | "Did I cross a context % milestone?" | You only want a late warning (`95`) | You want milestone alerts at multiple points (`25,50,80,95`) |
| `--alert-cooldown` | "How long after firing alert X should I suppress firing it again?" | Spammy during sustained heavy work | You want every spike, even back-to-back |

**Presets — copy one into your terminal:**

```bash
# Hair-trigger — catch everything, useful for short Claude sessions
claude-ctx \
  --alert-category-delta 20000 \
  --alert-total-delta 50000 \
  --alert-pct 25,50,80,95 \
  --alert-cooldown 30

# Balanced (current default) — good for normal coding work
claude-ctx

# Quiet — only big events, useful for long autonomous agent runs
claude-ctx \
  --alert-category-delta 100000 \
  --alert-total-delta 250000 \
  --alert-pct 95 \
  --alert-cooldown 300
```

**How to find your preference:** start with the balanced default for a few sessions. If you find yourself ignoring most notifications, raise the thresholds. If you're surprised by spikes you didn't get notified about, lower them.

---

## Recommended workflow

1. Start a long Claude Code session in your main terminal.
2. In a second terminal tab: `claude-ctx`. Leave it.
3. Work normally. Ignore the watcher.
4. Notification pops → glance at it → decide if it matters.
5. If it does, in any terminal: `claude-ctx --snapshot` for the full breakdown.
6. End of day: Ctrl+C the watcher.

---

## How it works

The script reads `~/.claude/projects/**/*.jsonl`, which Claude Code writes for every session (one JSONL file per session, one line per message). It parses message metadata (role, content, usage tokens), classifies each user message into a category (text, paste, screenshot, tool result, etc.), and computes the delta of input tokens introduced by each user turn.

It also detects subagent sessions (`projects/<id>/subagents/*.jsonl`) and shows them as separate panels in `--snapshot` output — their context is isolated from the main session.

For the default watcher, the script uses `watchdog` (inotify on Linux, FSEvents on macOS, ReadDirectoryChangesW on Windows) to react instantly when Claude Code appends to a JSONL. It keeps a small bit of state (last total + last per-category counts) and compares each event against the previous to detect deltas exceeding the configured thresholds. When a fresh session starts (newer JSONL appears), the watcher resets baseline so deltas don't compare across sessions.

### Categories explained

Most are self-explanatory by tool name (`bash`, `read`, `edit_write`, `grep_glob`, `subagent_call`, `tool_search`, `web_fetch`, `screenshot`, `mcp:<server>`). Two need a note:

- **`msg` vs `paste`**: a plain user text turn is `msg` if its content is ≤ 4000 characters, `paste` if longer. The 4000-char threshold is a heuristic — short turns are conversation, long ones are usually pasted code/logs/docs. (Hardcoded in `classify_user`; not user-configurable today.)
- **`baseline`**: the very first context load — system prompt, tool definitions, memory files. Appears once per session, near the top of the table. Large `baseline` is normal; only worry if other categories balloon.
- **`compacted`**: appears only after Claude Code compacts the session (drops older content to free room). The category resets and `compacted` shows the size of what survived. Subsequent activity gets attributed normally on top.

---

## Troubleshooting

**"command not found: claude-ctx"**
The alias didn't load. Run `source ~/.bashrc` (or `~/.zshrc` on Mac, or `. $PROFILE` on Windows). Open a new terminal as a fallback.

**"No session found"**
You haven't run Claude Code on this machine yet, or `~/.claude/projects/` doesn't exist. Start a Claude Code session first; the JSONL files appear automatically.

**Notifications don't appear (Linux)**
Confirm `notify-send` is installed (`which notify-send`) and that your desktop environment is running a notification daemon. Test with `notify-send "test"`. WSL users: ensure `dbus` is running.

**Notifications don't appear (Mac)**
Check System Settings → Notifications → "Script Editor" or "Terminal" — make sure they're allowed to post notifications.

On **macOS Sonoma / Sequoia (14+)**, Script Editor often won't appear in the Notifications list until you've explicitly run a notification from inside the app once. If you don't see it listed:
1. Open **Script Editor** (Cmd+Space → "Script Editor" → Enter).
2. New document (Cmd+N), paste: `display notification "test" with title "test"`
3. Press Cmd+R to run, then click **Allow** on the permission dialog.
4. Script Editor will now appear in System Settings → Notifications, and `claude-ctx` banners will work.

**Notifications don't appear (Windows)**
Check the Action Center icon (bottom-right of taskbar). If notifications are silenced, toggle Focus Assist off. PowerShell execution policy can also block — run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once.

**Cross-machine sessions**
Sessions are local to each machine — `~/.claude/projects/` is not synced. If you want unified visibility across machines, sync that directory yourself (Syncthing, Dropbox, etc.) — but that's outside this script's scope.

---

## License

MIT — see [LICENSE](LICENSE).
