"""`graphbrick measure`: what a Claude Code session cost, from its transcript.

  graphbrick measure [TRANSCRIPT ...] [--project DIR] [--last N]
                     [--record CSV --task NAME --arm on|off]

For each session (a .jsonl transcript, by default the newest of the current folder's
project): wall time, model calls, tokens, tool calls, and how much the session read and
searched before its first edit. With --record, one row per session is appended to a CSV,
for comparing sessions with and without the graph (see experiments/README.md).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

READS = {"Read", "Grep", "Glob", "NotebookRead"}
EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SEARCH_CMD = re.compile(r"(^|[|;&(]\s*)(cat|head|tail|sed -n|grep|rg|find|ls|wc|Get-Content|Select-String)\b")
# Shell commands that write files: sessions often edit with sed -i, heredoc scripts or redirects.
EDIT_CMD = re.compile(r"sed -i|\bcat\s*>|\btee\b|Set-Content|Out-File|Add-Content|write_text\(|"
                      r"open\([^)]*['\"][wa]['\"]|\.write\(|(?<![>&2])>\s*(?!/dev/null|&|\$null)[\w./\\:-]+\.\w+")
IDLE = 300  # seconds: longer gaps between transcript entries count as waiting, not work
# Relative price of a token, input = 1 (Opus-class pricing: cache write 1.25x, cache read 0.1x, output 5x).
WEIGHTS = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0}

FIELDS = ["task", "arm", "session", "start", "minutes", "active_minutes", "user_turns", "model_calls", "input",
          "cache_write", "cache_read", "output", "input_equiv", "tools", "reads", "searches",
          "edits", "graphbrick", "subagents", "read_chars", "reads_before_edit", "input_equiv_before_edit"]


def project_dir(folder: Path) -> Path:
    """~/.claude/projects/<folder with every non-alphanumeric character as '-'>."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder.resolve()))


def _time(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _kind(name: str, tool_input: dict) -> str:
    """read | search | edit | subagent | other."""
    if name in READS:
        return "read"
    if name in EDITS:
        return "edit"
    if name in ("Agent", "Task"):
        return "subagent"
    if name in ("Bash", "PowerShell"):
        cmd = str(tool_input.get("command", ""))
        if EDIT_CMD.search(cmd):
            return "edit"
        if SEARCH_CMD.search(cmd):
            return "search"
    return "other"


def measure(path: Path) -> dict:
    """Totals of one transcript. Tokens count once per message id, tool calls once per call id."""
    seen: set[str] = set()
    tool_ids: set[str] = set()
    stamps: list[str] = []
    m = dict.fromkeys(["model_calls", "input", "cache_write", "cache_read", "output", "tools",
                       "reads", "searches", "edits", "graphbrick", "subagents", "user_turns", "read_chars"], 0)
    kinds: dict[str, str] = {}
    before_edit = {"reads": 0, "equiv": 0.0}
    edited = False
    for line in path.open(encoding="utf-8"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("timestamp"):
            stamps.append(e["timestamp"])
        msg = e.get("message") if isinstance(e.get("message"), dict) else {}
        if e.get("type") == "user" and isinstance(msg.get("content"), list):
            for c in msg["content"]:
                if isinstance(c, dict) and c.get("type") == "tool_result" and \
                        kinds.pop(c.get("tool_use_id"), None) in ("read", "search"):
                    body = c.get("content")
                    m["read_chars"] += len(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        if e.get("type") == "user" and not e.get("isSidechain"):
            content = msg.get("content")
            human = isinstance(content, str) or (isinstance(content, list) and any(
                isinstance(c, dict) and c.get("type") == "text" for c in content))
            if human and not e.get("isMeta") and not e.get("toolUseResult"):
                m["user_turns"] += 1
        if e.get("type") != "assistant" or not msg.get("usage"):
            continue
        mid = msg.get("id") or e.get("uuid")
        if mid not in seen:
            seen.add(mid)
            u = msg["usage"]
            tokens = {"input": u.get("input_tokens", 0), "cache_write": u.get("cache_creation_input_tokens", 0),
                      "cache_read": u.get("cache_read_input_tokens", 0), "output": u.get("output_tokens", 0)}
            for k, v in tokens.items():
                m[k] += v
            m["model_calls"] += 1
            if not edited:
                before_edit["equiv"] += sum(WEIGHTS[k] * v for k, v in tokens.items())
        # One message is written as several lines, one content block each: tool calls are
        # spread over them, so they count once per tool_use id, not per message.
        for c in msg.get("content") or []:
            if not isinstance(c, dict) or c.get("type") != "tool_use" or c.get("id") in tool_ids:
                continue
            tool_ids.add(c.get("id"))
            name, tool_input = c.get("name", ""), c.get("input") or {}
            m["tools"] += 1
            kind = _kind(name, tool_input)
            kinds[c.get("id", "")] = kind
            if kind in ("read", "search"):
                m["reads" if kind == "read" else "searches"] += 1
                before_edit["reads"] += 0 if edited else 1
            elif kind == "edit":
                m["edits"] += 1
                edited = True
            elif kind == "subagent":
                m["subagents"] += 1
            if "graphbrick" in name:
                m["graphbrick"] += 1
    stamps.sort()
    m["session"] = path.stem
    m["start"] = stamps[0][:16] if stamps else ""
    m["minutes"] = round((_time(stamps[-1]) - _time(stamps[0])).total_seconds() / 60, 1) if stamps else 0
    gaps = [(_time(b) - _time(a)).total_seconds() for a, b in zip(stamps, stamps[1:])]
    m["active_minutes"] = round(sum(g for g in gaps if g <= IDLE) / 60, 1)
    m["input_equiv"] = round(sum(WEIGHTS[k] * m[k] for k in WEIGHTS))
    m["reads_before_edit"] = before_edit["reads"]
    m["input_equiv_before_edit"] = round(before_edit["equiv"])
    return m


def _show(m: dict) -> str:
    k = lambda n: f"{n / 1000:.0f}k"
    return (f"{m['session'][:8]}  {m['start']}  {m['active_minutes']} active min ({m['minutes']} wall), "
            f"{m['user_turns']} user turns, "
            f"{m['model_calls']} model calls\n"
            f"  tokens: in {k(m['input'])}, cache write {k(m['cache_write'])}, cache read "
            f"{k(m['cache_read'])}, out {k(m['output'])}  = {k(m['input_equiv'])} input-equivalent\n"
            f"  tools: {m['tools']} ({m['reads']} reads, {m['searches']} shell searches, {m['edits']} edits, "
            f"{m['graphbrick']} graphbrick, {m['subagents']} subagents); read {m['read_chars'] // 1000}k chars\n"
            f"  before the first edit: {m['reads_before_edit']} reads/searches, "
            f"{k(m['input_equiv_before_edit'])} input-equivalent")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="graphbrick measure", description=__doc__.split("\n\n")[0])
    ap.add_argument("transcripts", nargs="*", type=Path, help=".jsonl files (default: newest of --project)")
    ap.add_argument("--project", type=Path, default=Path("."), help="project folder (default: current)")
    ap.add_argument("--last", type=int, default=1, help="how many of the newest sessions (default 1)")
    ap.add_argument("--record", type=Path, help="append the results to this CSV")
    ap.add_argument("--task", default="", help="task name, for --record")
    ap.add_argument("--arm", choices=["on", "off", ""], default="", help="graph on or off, for --record")
    a = ap.parse_args(argv)
    paths = a.transcripts
    if not paths:
        folder = project_dir(a.project)
        paths = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)[-a.last:]
        if not paths:
            print(f"No transcripts in {folder}", file=sys.stderr)
            return 1
    rows = [measure(p) for p in paths]
    for r in rows:
        print(_show(r))
    if a.record:
        new = not a.record.exists()
        with a.record.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            for r in rows:
                w.writerow(dict(r, task=a.task, arm=a.arm))
        print(f"recorded {len(rows)} row(s) in {a.record}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
