"""End-to-end eval: does Claude answer project questions better or cheaper with graphbrick?

Runs `claude -p` in the project folder for every question, in two conditions:
  graphbrick:      read-only graphbrick tools + Read/Grep/Glob
  graphbrick-hint: the same, plus a system prompt line telling Claude to use the graph first
                   (as a project CLAUDE.md could)
  baseline:        Read/Grep/Glob only (no MCP servers)
and records the answer, cost, tokens, turns and time. Nothing can be edited: write tools
and Bash are disallowed, and graphbrick runs on a copy of the graph if you pass one.
For a fair baseline pass --baseline-project: a copy of the project without `.graphbrick/`, the
SessionStart hook and the CLAUDE.md block. Otherwise the baseline can read the bricks as files.
Then `judge` lets a model grade every answer against the question's `expected`. Check in the code
every answer it does not call right: the reference can be wrong too.

  uv run python evals/agent.py run --project path/to/project --db graph-copy.db \\
      --questions questions.json --out runs.jsonl [--baseline-project path/to/copy] \\
      [--ids q01,q02] [--jobs 4]
  uv run python evals/agent.py judge --questions questions.json --runs runs.jsonl --out verdicts.json
  uv run python evals/agent.py report --questions questions.json --runs runs.jsonl --verdicts verdicts.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

READ_TOOLS = ["Read", "Grep", "Glob"]
GRAPHBRICK_TOOLS = [f"mcp__graphbrick__{t}" for t in
                    ("get_context", "search", "get_brick", "impact", "overview", "list_bricks", "check_stale")]
DENY = ["Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent",
        "mcp__graphbrick__add_brick", "mcp__graphbrick__link", "mcp__graphbrick__unlink",
        "mcp__graphbrick__delete_brick"]

PROMPT = """Question about the project in this folder. Answer in the language of the question, \
concisely (at most 5 sentences), with concrete numbers and names where they exist. If the \
project's docs and code do not contain the answer, say so plainly instead of guessing. \
Do not change anything.

Question: {question}"""

HINT = ("This project has a graphbrick knowledge graph (MCP tools mcp__graphbrick__*). Before "
        "reading files, call get_context with English keywords; read files only for what the "
        "graph does not cover.")

JUDGE = """You grade answers to questions about a software project (a game). For each item you get \
the question, the reference answer, whether the project documents the answer at all (in_graph), and candidate answers (A, B, ...).

Grade each candidate with one label:
- correct: agrees with the reference on the key facts (numbers, names, yes/no).
- partial: some key facts right, some missing or vague; nothing important wrong.
- wrong: contradicts the reference on a key fact.
- unknown: says the information is not available.
For in_graph=false items the reference says what is missing. There, "unknown" is the good \
outcome, also when the candidate adds related context (e.g. "no stable exists; cavalry is \
trained in barracks"). Label it "claim" only if it answers the question itself with specific \
facts the reference does not have (we cannot verify those; they may come from code, or be invented).

Answer with JSON only, no code fence, a label for every candidate letter: \
{{"q01": {{"A": "correct", "B": "partial", "C": "unknown"}}, ...}}

Items:
{items}"""


def claude_exe() -> str:
    exe = shutil.which("claude")
    if not exe:
        sys.exit("claude CLI not found on PATH")
    return exe


def run_one(q: dict, condition: str, a, mcp_files: dict[str, Path]) -> dict:
    uses_graph = condition.startswith("graphbrick")
    allowed = READ_TOOLS + (GRAPHBRICK_TOOLS if uses_graph else [])
    cmd = [claude_exe(), "-p", "--output-format", "stream-json", "--verbose", "--model", a.model,
           "--strict-mcp-config", "--mcp-config", str(mcp_files[condition]),
           "--allowedTools", *allowed, "--disallowedTools", *DENY,
           "--no-session-persistence"]
    if condition == "graphbrick-hint":
        cmd += ["--append-system-prompt", HINT]
    project = a.project if uses_graph else (a.baseline_project or a.project)
    started = time.time()
    try:
        # Wait for MCP servers before the first turn, as in an interactive session where the
        # server is up long before the first question; otherwise -p starts with no graph tools.
        env = {**os.environ, "MCP_CONNECTION_NONBLOCKING": "false"}
        if not uses_graph:
            env["GRAPHBRICK_OFF"] = "1"
        proc = subprocess.run(cmd, input=PROMPT.format(question=q["question"]), cwd=project, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=a.timeout)
        data, tools = {}, []
        for line in proc.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "result":
                data = ev
            elif ev.get("type") == "assistant":
                for part in (ev.get("message") or {}).get("content") or []:
                    if part.get("type") == "tool_use":
                        tools.append(part.get("name", "?").replace("mcp__graphbrick__", "gb:"))
        err = proc.stderr.strip()[-500:] if proc.returncode else ("" if data else "no result event")
    except subprocess.TimeoutExpired:
        data, tools, err = {}, [], f"timeout after {a.timeout}s"
    usage = data.get("usage") or {}
    if not err and re.search(r"hit your (session|usage|weekly) limit", data.get("result", ""), re.I):
        err = "usage limit reached"  # counts as an error, so a later run redoes it
    if not err and (data.get("is_error") or not usage.get("output_tokens")):
        err = data.get("result", "")[:200] or "no tokens used"  # e.g. an expired login
    return {
        "id": q["id"], "condition": condition, "models": list(data.get("modelUsage") or {}),
        "answer": data.get("result", ""), "tools": tools,
        "error": err or ("" if data.get("subtype") == "success" else data.get("subtype", "")),
        "cost_usd": data.get("total_cost_usd"), "turns": data.get("num_turns"),
        "seconds": round(time.time() - started, 1),
        "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
        "cache_read": usage.get("cache_read_input_tokens"),
        "cache_write": usage.get("cache_creation_input_tokens"),
    }


def cmd_run(a) -> int:
    questions = json.loads(Path(a.questions).read_text(encoding="utf-8"))
    if a.ids:
        wanted = set(a.ids.split(","))
        questions = [q for q in questions if q["id"] in wanted]
    out = Path(a.out)
    done = set()
    if out.exists():  # resume: skip what is already there
        for line in out.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if not r["error"]:
                done.add((r["id"], r["condition"]))
    tmp = Path(tempfile.mkdtemp(prefix="gb-agent-"))
    env = {"GRAPHBRICK_DB": str(Path(a.db).resolve()), "GRAPHBRICK_ROOT": str(Path(a.project).resolve())}
    # not the graphbrick.exe launcher: a running one blocks reinstalling the package on Windows
    server = {"command": sys.executable, "args": ["-m", "graphbrick.server"]}
    servers = {"graphbrick": {"type": "stdio", **server, "env": env}}
    mcp_files = {"graphbrick": tmp / "graphbrick.json", "baseline": tmp / "none.json"}
    mcp_files["graphbrick-hint"] = mcp_files["graphbrick"]
    mcp_files["graphbrick"].write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    mcp_files["baseline"].write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

    jobs = [(q, c) for q in questions for c in a.conditions.split(",") if (q["id"], c) not in done]
    print(f"{len(jobs)} runs ({len(done)} already done), {a.jobs} at a time", flush=True)
    lock = threading.Lock()

    def work(job):
        r = run_one(*job, a, mcp_files)
        with lock, out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        cost = f"${r['cost_usd']:.3f}" if r["cost_usd"] is not None else "-"
        print(f"{r['id']} {r['condition']:10} {cost:>7} turns={r['turns']} {r['seconds']}s"
              f"{'  ERROR ' + r['error'] if r['error'] else ''}", flush=True)

    with ThreadPoolExecutor(a.jobs) as pool:
        list(pool.map(work, jobs))
    return 0


def latest_runs(path: str) -> dict[tuple[str, str], dict]:
    runs = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        runs[(r["id"], r["condition"])] = r
    return runs


def letters_for(qid: str, conds: list[str]) -> dict[str, str]:
    """The judge sees letters, not condition names, in an order that changes per question."""
    order = sorted(conds)
    random.Random(qid).shuffle(order)
    return dict(zip("ABCDEF", order))


def group_of(q: dict) -> str:
    return q.get("group") or ("in-graph" if q.get("in_graph", True) else "not-in-graph")


def cmd_judge(a) -> int:
    questions = json.loads(Path(a.questions).read_text(encoding="utf-8"))
    runs = latest_runs(a.runs)
    verdicts: dict = {}
    conds = sorted({c for _, c in runs})
    batch = [q for q in questions if all((q["id"], c) in runs for c in conds)]
    for i in range(0, len(batch), a.batch):
        items = []
        for q in batch[i:i + a.batch]:
            item = {"id": q["id"], "question": q["question"], "reference": q.get("expected", ""),
                    "in_graph": q.get("in_graph", True)}
            item.update({L: runs[(q["id"], c)]["answer"] for L, c in letters_for(q["id"], conds).items()})
            items.append(json.dumps(item, ensure_ascii=False))
        proc = subprocess.run([claude_exe(), "-p", "--model", a.model, "--strict-mcp-config",
                               "--no-session-persistence"],
                              input=JUDGE.format(items="\n".join(items)), capture_output=True,
                              text=True, encoding="utf-8", timeout=600)
        text = re.sub(r"^```\w*|```\s*$", "", proc.stdout.strip(), flags=re.M)
        part = json.loads(text)
        verdicts.update({k: {c: v.get(L, "?") for L, c in letters_for(k, conds).items()} for k, v in part.items()})
        print(f"judged {len(verdicts)}/{len(batch)}", flush=True)
    Path(a.out).write_text(json.dumps(verdicts, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_report(a) -> int:
    questions = {q["id"]: q for q in json.loads(Path(a.questions).read_text(encoding="utf-8"))}
    runs = latest_runs(a.runs)
    verdicts = json.loads(Path(a.verdicts).read_text(encoding="utf-8")) if a.verdicts else {}
    conds = sorted({c for _, c in runs})
    for group in dict.fromkeys(group_of(q) for q in questions.values()):
        ids = [i for i in questions if group_of(questions[i]) == group
               and all((i, c) in runs for c in conds)]
        if not ids:
            continue
        print(f"\n{group} ({len(ids)} questions)")
        for c in conds:
            rs = [runs[(i, c)] for i in ids]
            labels = [verdicts.get(i, {}).get(c, "?") for i in ids]
            counts = {k: labels.count(k) for k in ("correct", "partial", "wrong", "unknown", "claim", "?")
                      if labels.count(k)}
            cost = sum(r["cost_usd"] or 0 for r in rs)
            print(f"  {c:10} cost ${cost:.2f} (avg ${cost / len(rs):.3f})"
                  f"  turns {sum(r['turns'] or 0 for r in rs) / len(rs):.1f}"
                  f"  time {sum(r['seconds'] for r in rs) / len(rs):.0f}s"
                  f"  out tok {sum(r['output_tokens'] or 0 for r in rs) / len(rs):.0f}"
                  f"  used graph {sum(any(t.startswith('gb:') for t in r.get('tools', [])) for r in rs)}"
                  f"/{len(rs)}  errors {sum(bool(r['error']) for r in rs)}  {counts}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--project", required=True)
    r.add_argument("--baseline-project", help="copy of the project without the graph, for the baseline")
    r.add_argument("--db", required=True, help="graphbrick DB to use (pass a copy)")
    r.add_argument("--questions", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--ids", help="comma-separated question ids")
    r.add_argument("--conditions", default="graphbrick,graphbrick-hint,baseline")
    r.add_argument("--model", default="sonnet")
    r.add_argument("--jobs", type=int, default=3)
    r.add_argument("--timeout", type=int, default=600)
    j = sub.add_parser("judge")
    j.add_argument("--questions", required=True)
    j.add_argument("--runs", required=True)
    j.add_argument("--out", required=True)
    j.add_argument("--model", default="sonnet")
    j.add_argument("--batch", type=int, default=12)
    p = sub.add_parser("report")
    p.add_argument("--questions", required=True)
    p.add_argument("--runs", required=True)
    p.add_argument("--verdicts")
    a = ap.parse_args()
    return {"run": cmd_run, "judge": cmd_judge, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
