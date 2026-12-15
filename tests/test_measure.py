import csv
import json

from graphbrick import hooks
from graphbrick.measure import main, measure


def _assistant(mid, ts, tools=(), out=100, cache_read=1000):
    content = [{"type": "tool_use", "id": f"{mid}-{i}", "name": n, "input": inp} for i, (n, inp) in enumerate(tools)]
    return {"type": "assistant", "timestamp": ts, "message": {
        "id": mid, "content": content,
        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 200, "cache_read_input_tokens": cache_read,
                  "output_tokens": out}}}


def _result(tool_id, ts, text):
    return {"type": "user", "timestamp": ts, "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": text}]}}


def test_measure_counts_a_session(tmp_path):
    lines = [
        {"type": "user", "timestamp": "2026-12-14T10:00:00Z", "message": {"content": "add a gate"}},
        _assistant("m1", "2026-12-14T10:00:05Z", [("mcp__graphbrick__get_context", {"topic": "gate"}),
                                                   ("Bash", {"command": "cd src; grep -n Gate x.cs"})]),
        _assistant("m1", "2026-12-14T10:00:05Z", [("mcp__graphbrick__get_context", {"topic": "gate"})]),  # streamed copy
        _result("m1-1", "2026-12-14T10:00:06Z", "x" * 500),
        _assistant("m2", "2026-12-14T10:01:00Z", [("Read", {"file_path": "x.cs"})]),
        _result("m2-0", "2026-12-14T10:01:01Z", "y" * 300),
        _assistant("m3", "2026-12-14T10:02:00Z", [("Bash", {"command": "sed -i 's/a/b/' x.cs"})]),
        _assistant("m4", "2026-12-14T10:03:00Z", [("Grep", {"pattern": "Gate"}), ("Edit", {})]),
        {"type": "user", "timestamp": "2026-12-14T11:00:00Z", "message": {"content": [{"type": "text", "text": "fix it"}]}},
        _assistant("m5", "2026-12-14T11:00:30Z", [("Agent", {})]),
    ]
    path = tmp_path / "s1.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    m = measure(path)
    assert m["model_calls"] == 5 and m["output"] == 500 and m["cache_read"] == 5000
    assert (m["reads"], m["searches"], m["edits"], m["graphbrick"], m["subagents"]) == (2, 1, 2, 1, 1)
    assert m["read_chars"] == 800
    assert m["reads_before_edit"] == 2  # grep and Read before the sed -i
    assert m["user_turns"] == 2
    assert m["minutes"] == 60.5 and m["active_minutes"] == 3.5  # the hour-long pause is not work
    assert m["input_equiv"] == round(5 * (10 + 1.25 * 200 + 0.1 * 1000 + 5 * 100))

    record = tmp_path / "results.csv"
    assert main([str(path), "--record", str(record), "--task", "gate", "--arm", "on"]) == 0
    main([str(path), "--record", str(record), "--task", "gate", "--arm", "off"])
    rows = list(csv.DictReader(record.open(encoding="utf-8")))
    assert [(r["task"], r["arm"], r["edits"]) for r in rows] == [("gate", "on", "2"), ("gate", "off", "2")]


def test_a_message_split_over_lines_counts_every_tool_call_once(tmp_path):
    # Claude Code writes one line per content block, each carrying the same message id and usage.
    split = [_assistant("m1", "2026-12-14T10:00:05Z", [(n, {})]) for n in
             ("mcp__graphbrick__get_context", "Read", "Edit")]
    for i, line in enumerate(split):
        line["message"]["content"][0]["id"] = f"t{i}"
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in split + split[:1]), encoding="utf-8")
    m = measure(path)
    assert m["model_calls"] == 1 and m["output"] == 100
    assert (m["tools"], m["graphbrick"], m["reads"], m["edits"]) == (3, 1, 1, 1)


def test_hook_is_silent_in_a_session_without_the_graph(tmp_path, monkeypatch, capsys):
    from graphbrick.store import BrickStore
    db = tmp_path / ".graphbrick" / "g.db"
    db.parent.mkdir()
    st = BrickStore(db, root=tmp_path)
    (tmp_path / "a.md").write_text("one", encoding="utf-8")
    st.upsert_brick("A", "body", id="a", source="a.md")
    st.close()
    (tmp_path / "a.md").write_text("two", encoding="utf-8")
    hooks.session_start(["--db", str(db), "--root", str(tmp_path)])
    assert "a.md" in capsys.readouterr().out
    monkeypatch.setenv("GRAPHBRICK_OFF", "1")
    hooks.session_start(["--db", str(db), "--root", str(tmp_path)])
    assert capsys.readouterr().out == ""
