"""Offline retrieval eval: does graphbrick find the right bricks for real questions?

No LLM involved, so it is fast, free and repeatable. Run it after any change to search
or get_context ranking and compare the summary line.

Questions file (JSON list):
  [{"id": "q01", "question": "...", "relevant": ["brick-id", ...],
    "category": "lookup", "in_graph": true, "expected": "..."}]
`relevant` lists the bricks that hold the answer. `in_graph: false` marks questions the
graph cannot answer; they are reported apart.

Metrics per question:
  hit@1      the first search hit is relevant
  recall@5   share of relevant bricks in the top 5 search hits
  full       share of relevant bricks whose full text get_context returned
  seen       share of relevant bricks get_context at least named (full or "Not shown")
  chars      size of the get_context answer

Usage:
  uv run python evals/retrieval.py --db path/to/graphbrick.db --questions questions.json
  [--root project/dir] [--budget 3000] [--json results.json] [--verbose]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from graphbrick.store import BrickStore


def listed_not_shown(ctx: str) -> set[str]:
    """Brick ids get_context named in its "Not shown" line."""
    for line in ctx.splitlines():
        if line.startswith("## Not shown"):
            return {p.strip() for p in line.split(":", 1)[1].split(",") if not p.strip().startswith("+")}
    return set()


def evaluate(store: BrickStore, questions: list[dict], budget: int) -> list[dict]:
    known = {r[0] for r in store.conn.execute("SELECT id FROM bricks")}
    results = []
    for q in questions:
        relevant = [r for r in q["relevant"] if r in known]
        missing = [r for r in q["relevant"] if r not in known]
        query = q.get("query") or q["question"]  # an LLM-written search query, if given
        hits = [h["id"] for h in store.search(query, limit=5)]
        ctx = store.get_context(query, max_chars=budget)
        full = set(store.last_ids or [])
        named = full | listed_not_shown(ctx)
        n = len(relevant) or 1
        results.append({
            "id": q["id"],
            "category": q.get("category", ""),
            "in_graph": q.get("in_graph", True),
            "hit@1": bool(hits) and hits[0] in relevant,
            "recall@5": sum(r in hits for r in relevant) / n,
            "full": sum(r in full for r in relevant) / n,
            "seen": sum(r in named for r in relevant) / n,
            "chars": len(ctx),
            "weak": "WEAK MATCH" in ctx or ctx.startswith("Nothing found"),
            "top_hits": hits,
            "missing_ids": missing,
        })
    return results


def summary(rows: list[dict]) -> dict:
    if not rows:
        return {}
    n = len(rows)
    return {
        "questions": n,
        "hit@1": round(sum(r["hit@1"] for r in rows) / n, 3),
        "recall@5": round(sum(r["recall@5"] for r in rows) / n, 3),
        "full": round(sum(r["full"] for r in rows) / n, 3),
        "seen": round(sum(r["seen"] for r in rows) / n, 3),
        "avg_chars": round(sum(r["chars"] for r in rows) / n),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--questions", required=True)
    ap.add_argument("--root", default=None, help="project folder for source paths")
    ap.add_argument("--budget", type=int, default=3000, help="get_context max_chars")
    ap.add_argument("--json", help="also write the full results here")
    ap.add_argument("--verbose", action="store_true", help="show the top search hits")
    a = ap.parse_args()

    questions = json.loads(Path(a.questions).read_text(encoding="utf-8"))
    store = BrickStore(a.db, root=a.root)
    rows = evaluate(store, questions, a.budget)

    print(f"{'id':5} {'category':12} {'hit@1':5} {'rec@5':>5} {'full':>5} {'seen':>5} {'chars':>6}")
    for r in rows:
        mark = ("" if r["in_graph"] else "  (not in graph)") + ("  [weak]" if r["weak"] else "")
        print(f"{r['id']:5} {r['category'][:12]:12} {'yes' if r['hit@1'] else '-':5} "
              f"{r['recall@5']:5.2f} {r['full']:5.2f} {r['seen']:5.2f} {r['chars']:6}{mark}")
        if a.verbose:
            print(f"      top: {', '.join(r['top_hits'])}")
        if r["missing_ids"]:
            print(f"      WARNING: unknown brick ids in 'relevant': {', '.join(r['missing_ids'])}")

    in_graph = [r for r in rows if r["in_graph"]]
    s = summary(in_graph)
    print(f"\nSUMMARY (in-graph, budget {a.budget}): " + "  ".join(f"{k}={v}" for k, v in s.items()))
    out = [r for r in rows if not r["in_graph"]]
    print(f"WEAK MATCH / Nothing found: not-in-graph {sum(r['weak'] for r in out)}/{len(out)} flagged (good), "
          f"in-graph {sum(r['weak'] for r in in_graph)}/{len(in_graph)} flagged (false alarms)")
    if a.json:
        Path(a.json).write_text(json.dumps({"budget": a.budget, "summary": s, "rows": rows},
                                           ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
