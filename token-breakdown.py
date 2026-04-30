#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["rich", "watchdog"]
# ///
"""Context-usage watcher for Claude Code sessions + subagents.

Usage:
  claude-ctx                 # silent background watcher, notifies on spikes
  claude-ctx --snapshot      # single snapshot of current state, then exit
  claude-ctx --project NAME  # filter to a project (substring match)
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from collections import defaultdict
from datetime import datetime

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

PROJECTS = Path.home() / ".claude" / "projects"
WINDOW_TIERS = (200_000, 1_000_000, 2_000_000, 5_000_000)
_WINDOW_OVERRIDE = None

def detect_window(total, by_model=None):
    if _WINDOW_OVERRIDE:
        return _WINDOW_OVERRIDE
    base = 200_000
    if by_model and any("opus" in m.lower() for m in by_model):
        base = 1_000_000
    if total <= base:
        return base
    for t in WINDOW_TIERS:
        if total <= t:
            return t
    return WINDOW_TIERS[-1]

CAT_COLORS = {
    "baseline": "dim",
    "compacted": "dim",
    "msg": "cyan",
    "paste": "red",
    "screenshot": "yellow",
    "bash": "yellow",
    "read": "blue",
    "edit_write": "green",
    "grep_glob": "blue",
    "subagent_call": "bright_magenta",
    "tool_search": "dim",
    "web_fetch": "blue",
}

CAT_TIPS = {
    "baseline": "system + tools + memory",
    "compacted": "context compacted; prior breakdown reset",
    "msg": "short text turns",
    "paste": "user paste >4K chars",
    "screenshot": "image attachment",
    "bash": "Bash tool output",
    "read": "Read tool (file content)",
    "edit_write": "Edit/Write tool calls",
    "grep_glob": "Grep/Glob output",
    "subagent_call": "Agent tool result",
    "tool_search": "ToolSearch result",
    "web_fetch": "WebFetch result",
}

def cat_tip(cat):
    if cat in CAT_TIPS:
        return CAT_TIPS[cat]
    if cat.startswith("mcp:"):
        return "MCP tool result"
    if cat.startswith("tool:"):
        return "tool result"
    return ""

def cat_color(cat):
    if cat in CAT_COLORS:
        return CAT_COLORS[cat]
    if cat.startswith("mcp:"):
        return "magenta"
    if cat.startswith("tool:"):
        return "white"
    return "white"

def find_latest_main(filter_str=None):
    if not PROJECTS.exists():
        return None
    latest = None
    latest_mtime = -1.0
    for p in PROJECTS.rglob("*.jsonl"):
        if "subagents" in p.parts:
            continue
        if filter_str and filter_str not in str(p):
            continue
        m = p.stat().st_mtime
        if m > latest_mtime:
            latest_mtime = m
            latest = p
    return latest

def find_subagents(main):
    sub_dir = main.parent / main.stem / "subagents"
    return sorted(sub_dir.glob("*.jsonl")) if sub_dir.exists() else []

def classify_user(content, tools_by_id):
    if isinstance(content, str):
        return "paste" if len(content) > 4000 else "msg"
    if not isinstance(content, list):
        return "other"
    for block in content:
        if not isinstance(block, dict):
            continue
        t = block.get("type")
        if t == "tool_result":
            name = tools_by_id.get(block.get("tool_use_id"), "?")
            if name.startswith("mcp__"):
                seg = name.split("__")[1] if "__" in name else name
                return f"mcp:{seg}"
            if name == "Bash": return "bash"
            if name == "Read": return "read"
            if name in ("Edit", "Write"): return "edit_write"
            if name in ("Grep", "Glob"): return "grep_glob"
            if name == "Agent": return "subagent_call"
            if name == "ToolSearch": return "tool_search"
            if name == "WebFetch": return "web_fetch"
            return f"tool:{name}"
        if t == "image":
            return "screenshot"
        if t == "text":
            text = block.get("text", "")
            if len(text) > 4000:
                return "paste"
    return "msg"

def parse(path):
    entries = []
    try:
        with open(path) as f:
            for line in f:
                try: entries.append(json.loads(line))
                except: continue
    except FileNotFoundError:
        return {}, {}, 0, {}
    tools = {}
    meta = {"cwd": None, "branch": None, "entrypoint": None}
    for e in entries:
        if not meta["cwd"] and e.get("cwd"):
            meta["cwd"] = e.get("cwd")
            meta["branch"] = e.get("gitBranch")
            meta["entrypoint"] = e.get("entrypoint")
    for e in entries:
        msg = e.get("message", {})
        if msg.get("role") == "assistant" and isinstance(msg.get("content"), list):
            for b in msg["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tools[b["id"]] = b.get("name", "?")
    bd = defaultdict(lambda: {"tokens": 0, "count": 0, "last": None})
    by_model = defaultdict(lambda: {"in": 0, "out": 0, "turns": 0})
    prev = 0
    pending = "init"
    for e in entries:
        msg = e.get("message", {})
        role = msg.get("role")
        ts = e.get("timestamp")
        if role == "user":
            pending = classify_user(msg.get("content"), tools)
        elif role == "assistant" and msg.get("usage"):
            u = msg["usage"]
            total = (u.get("input_tokens", 0)
                     + u.get("cache_read_input_tokens", 0)
                     + u.get("cache_creation_input_tokens", 0))
            if prev and total < prev:
                # context shrank (compaction/reset) — clear breakdown and treat
                # the surviving compacted tokens as a new "compacted" baseline.
                # Preserve by_model keys (zeroed) so window auto-detection still
                # knows which models have been seen this session.
                bd.clear()
                for m in list(by_model.keys()):
                    by_model[m] = {"in": 0, "out": 0, "turns": 0}
                if total > 0:
                    bd["compacted"] = {"tokens": total, "count": 1, "last": ts}
                prev = total
                continue
            delta = total - prev if prev else total
            cat = "baseline" if prev == 0 else pending
            bd[cat]["tokens"] += delta
            bd[cat]["count"] += 1
            bd[cat]["last"] = ts
            model = msg.get("model", "?")
            by_model[model]["in"] += delta
            by_model[model]["out"] += u.get("output_tokens", 0)
            by_model[model]["turns"] += 1
            prev = total
    return bd, by_model, prev, meta

def fmt(n):
    if n >= 1_000_000: return f"{n/1_000_000:.1f}M"
    if n >= 1_000: return f"{n/1_000:.1f}k"
    return str(n)

def panel_for(path, label, accent):
    bd, by_model, total, meta = parse(path)
    body = []
    if meta.get("cwd"):
        proj_name = Path(meta["cwd"]).name
        line = Text.assemble(
            ("project ", "bold"),
            (proj_name, "bright_cyan"),
        )
        if meta.get("branch"):
            line.append("  ")
            line.append(Text.assemble(("branch ", "bold"), (meta["branch"], "green")))
        if meta.get("entrypoint"):
            line.append("  ")
            line.append(Text.assemble(("via ", "bold"), (meta["entrypoint"], "dim")))
        body.append(line)
        body.append(Text(""))
    window = detect_window(total, by_model)
    pct = total * 100 / window if total else 0
    bar_len = 40
    filled = min(bar_len, int(bar_len * total / window)) if total else 0
    bar = "█" * filled + "░" * (bar_len - filled)
    pct_color = "green" if pct < 50 else "yellow" if pct < 80 else "red"
    body.append(Text.assemble(
        ("Context  ", "bold"),
        (bar, pct_color),
        (f"  {fmt(total)} / {fmt(window)}  ({pct:.1f}%)", pct_color),
    ))
    body.append(Text(""))
    visible_models = [(m, d) for m, d in by_model.items() if d["turns"] > 0]
    if visible_models:
        mt = Table.grid(padding=(0, 2))
        mt.add_column(style="bold")
        mt.add_column(justify="right")
        mt.add_column(justify="right")
        mt.add_column(justify="right")
        mt.add_row("Model", "Turns", "In", "Out")
        for m, d in visible_models:
            mt.add_row(m, str(d["turns"]), fmt(d["in"]), fmt(d["out"]))
        body.append(mt)
        body.append(Text(""))
    if bd and total > 0:
        ct = Table(show_header=True, header_style="bold", padding=(0, 1), expand=True)
        ct.add_column("Category", style="bold", no_wrap=True)
        ct.add_column("Tok", justify="right", no_wrap=True)
        ct.add_column("%", justify="right", no_wrap=True)
        ct.add_column("n", justify="right", no_wrap=True)
        ct.add_column("Avg", justify="right", no_wrap=True)
        ct.add_column("Last", justify="right", no_wrap=True)
        ct.add_column("What it means", style="dim", no_wrap=True)
        cats = sorted(((k, v) for k, v in bd.items() if v["tokens"] > 0),
                      key=lambda x: -x[1]["tokens"])
        for cat, d in cats:
            tok, cnt = d["tokens"], d["count"]
            cat_pct = tok * 100 // total
            avg = tok // cnt if cnt else 0
            if d["last"]:
                try:
                    dt = datetime.fromisoformat(d["last"].replace("Z", "+00:00"))
                    last = dt.astimezone().strftime("%H:%M")
                except Exception:
                    last = d["last"][11:16]
            else:
                last = "—"
            color = cat_color(cat)
            ct.add_row(
                Text(cat, style=color),
                fmt(tok),
                f"{cat_pct}%",
                str(cnt),
                fmt(avg),
                last,
                cat_tip(cat),
            )
        body.append(ct)
    body.append(Text(""))
    body.append(Text(f"file: {path.name}", style="dim"))
    return Panel(Group(*body), title=f"[bold {accent}]{label}[/]", border_style=accent)

def render(filter_str):
    main = find_latest_main(filter_str)
    if not main:
        return Panel(Text("No session found"), title="error", border_style="red")
    panels = [panel_for(main, "MAIN SESSION", "cyan")]
    subs = find_subagents(main)
    if subs:
        for s in subs:
            panels.append(panel_for(s, f"SUBAGENT: {s.stem[:30]}", "magenta"))
        sub_total = sum(parse(s)[2] for s in subs)
        panels.append(Panel(
            Text(f"{len(subs)} subagent session(s) — {fmt(sub_total)} tokens (NOT in main context)",
                 style="bold magenta"),
            border_style="dim"))
    else:
        panels.append(Panel(Text("no subagents spawned", style="dim"), border_style="dim"))
    header = Text.assemble(
        ("Claude Code Token Snapshot  ", "bold"),
        (datetime.now().strftime("%H:%M:%S"), "dim"),
    )
    return Group(header, *panels)

def empty_state():
    return {"prev_total": 0, "prev_by_cat": {}, "prev_pct": 0,
            "last_fired": {}, "initialized": False}

def detect_alerts(state, main_path, args):
    bd, by_model, total, _ = parse(main_path)
    by_cat_now = {k: v["tokens"] for k, v in bd.items()}
    pct_now = total * 100 / detect_window(total, by_model) if total else 0
    alerts = []
    now = time.time()
    if not state["initialized"]:
        state["prev_by_cat"] = by_cat_now
        state["prev_total"] = total
        state["prev_pct"] = pct_now
        state["initialized"] = True
        return [], total, pct_now
    for cat, tokens in by_cat_now.items():
        delta = tokens - state["prev_by_cat"].get(cat, 0)
        if delta >= args.alert_category_delta:
            key = f"cat:{cat}"
            if now - state["last_fired"].get(key, 0) >= args.alert_cooldown:
                alerts.append(f"{cat} +{fmt(delta)}")
                state["last_fired"][key] = now
    total_delta = total - state["prev_total"]
    if total_delta >= args.alert_total_delta:
        if now - state["last_fired"].get("total", 0) >= args.alert_cooldown:
            alerts.append(f"total +{fmt(total_delta)}")
            state["last_fired"]["total"] = now
    for threshold in args.alert_pct_thresholds:
        if state["prev_pct"] < threshold <= pct_now:
            key = f"pct:{threshold}"
            if now - state["last_fired"].get(key, 0) >= args.alert_cooldown:
                alerts.append(f"crossed {threshold}% ({fmt(total)})")
                state["last_fired"][key] = now
    state["prev_by_cat"] = by_cat_now
    state["prev_total"] = total
    state["prev_pct"] = pct_now
    return alerts, total, pct_now

def fire_notification(alerts, total, pct):
    if not alerts:
        return
    title = "Claude Code — token spike"
    body = "  ·  ".join(alerts) + f"  →  now {fmt(total)} ({pct:.0f}%)"
    try:
        if sys.platform == "darwin":
            safe_body = body.replace('\\', '\\\\').replace('"', '\\"')
            safe_title = title.replace('\\', '\\\\').replace('"', '\\"')
            subprocess.Popen(
                ["osascript", "-e",
                 f'display notification "{safe_body}" with title "{safe_title}"'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        elif sys.platform == "win32":
            ps = (
                f"[reflection.assembly]::LoadWithPartialName('System.Windows.Forms') | Out-Null; "
                f"$n = New-Object System.Windows.Forms.NotifyIcon; "
                f"$n.Icon = [System.Drawing.SystemIcons]::Information; "
                f"$n.Visible = $true; "
                f"$n.ShowBalloonTip(5000, '{title}', '{body}', 'Info')"
            )
            subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                ["notify-send", "-u", "normal", "-a", "claude-ctx", title, body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
    except FileNotFoundError:
        pass

class TokenWatcher(FileSystemEventHandler):
    def __init__(self, args, console):
        self.args = args
        self.console = console
        self.state = empty_state()
        self.current_main = None
        self.last_check = 0.0

    def _check(self):
        now = time.time()
        if now - self.last_check < 0.5:
            return
        self.last_check = now
        main_path = find_latest_main(self.args.project)
        if not main_path:
            return
        if main_path != self.current_main:
            self.state = empty_state()
            self.current_main = main_path
        alerts, total, pct = detect_alerts(self.state, main_path, self.args)
        if alerts:
            fire_notification(alerts, total, pct)
            self.console.print(
                f"[red]{datetime.now():%H:%M:%S}[/] "
                f"{'  ·  '.join(alerts)}  ·  total {fmt(total)} ({pct:.0f}%)"
            )

    def on_modified(self, event):
        if event.is_directory:
            return
        path = str(event.src_path)
        if not path.endswith(".jsonl"):
            return
        if "subagents" in Path(path).parts:
            return
        self._check()

    def on_created(self, event):
        self.on_modified(event)

def watch_mode(args):
    console = Console()
    notify_tool = {
        "darwin": "osascript",
        "win32": "powershell",
    }.get(sys.platform, "notify-send")
    if not shutil.which(notify_tool):
        hint = {
            "darwin": "built-in on macOS — should always exist",
            "win32": "built-in on Windows — should always exist",
        }.get(sys.platform, "install libnotify-bin")
        console.print(
            f"[yellow]warning:[/] desktop notifications require {notify_tool} "
            f"({hint}); alerts will be no-ops."
        )
    if not PROJECTS.exists():
        console.print(f"[red]error:[/] {PROJECTS} does not exist")
        return
    handler = TokenWatcher(args, console)
    handler._check()
    observer = Observer()
    observer.schedule(handler, str(PROJECTS), recursive=True)
    observer.start()
    console.print(
        f"[dim]watching {PROJECTS} for token spikes "
        f"(Ctrl+C to stop · run 'claude-ctx --snapshot' to inspect)[/]"
    )
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        observer.join()

def main():
    ap = argparse.ArgumentParser(
        description="Claude Code context watcher (default: silent background, notifies on spikes)"
    )
    ap.add_argument("--snapshot", action="store_true",
                    help="single snapshot of current state, then exit")
    ap.add_argument("--project", help="filter by project name substring")
    ap.add_argument("--window", type=int,
                    help="override context window size in tokens (default: auto-detect from model)")
    ap.add_argument("--alert-category-delta", type=int, default=50_000,
                    help="alert if any category jumps by N tokens (default: 50000)")
    ap.add_argument("--alert-total-delta", type=int, default=100_000,
                    help="alert if total jumps by N tokens (default: 100000)")
    ap.add_argument("--alert-pct", default="80,95",
                    help="comma-separated %% thresholds to alert when crossed (default: 80,95)")
    ap.add_argument("--alert-cooldown", type=int, default=60,
                    help="suppress repeated alerts of the same type for N seconds (default: 60)")
    args = ap.parse_args()
    try:
        args.alert_pct_thresholds = [int(x) for x in args.alert_pct.split(",") if x.strip()]
    except ValueError:
        ap.error(f"--alert-pct must be comma-separated integers (got: {args.alert_pct!r})")
    if args.window is not None:
        if args.window <= 0:
            ap.error(f"--window must be a positive integer (got: {args.window})")
        global _WINDOW_OVERRIDE
        _WINDOW_OVERRIDE = args.window
    if args.snapshot:
        Console().print(render(args.project))
        return
    watch_mode(args)

if __name__ == "__main__":
    main()
