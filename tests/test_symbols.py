import subprocess

import pytest

from graphbrick.commands import main
from graphbrick.store import BrickStore, fingerprint, is_current
from graphbrick.symbols import _mask, symbol_text


def covers(text, symbol, suffix, inside, outside=()):
    got = symbol_text(text, symbol, suffix)
    for part in inside:
        assert part in got, (symbol, part, got)
    for part in outside:
        assert part not in got, (symbol, part, got)


CS = '''class Sim : Base {
    public Dictionary<string, object?> Build(int x,
        string note = "}")
    {
        if (x > 2) { Log($"{(x == 3 ? "}" : "{")} built // no comment"); }
        // a stray } in a comment
        return Make('}', x);  // build end
    }
    int After() => 1;
    static string Boss(string theme) => theme switch
    {
        "ice" => "Yeti",
        _ => "Troll",
    };
    public bool Busy => State == 1
        || State == 2;
    public int Seed { get; set; } = 7;
    (string, int)[] loot =
    {
        ("gold", 5),
    };
    enum Kind { Wolf,
        Bear }
    void Run() {
        if (Build(1, "") != null)
        {
            Unrelated();
        }
        var made = Build(2, "");
        Other();
    }
}
'''


def test_c_sharp_definitions():
    covers(CS, "Build", ".cs", ["string note", "built // no comment", "return Make", "if (Build(1"],
           ["After", "Unrelated", "Other"])
    covers(CS, "Boss", ".cs", ['"ice" => "Yeti"', "};"], ["Busy"])
    covers(CS, "Busy", ".cs", ["|| State == 2;"], ["Seed"])
    covers(CS, "Seed", ".cs", ["= 7;"], ["loot"])
    covers(CS, "loot", ".cs", ['("gold", 5),'], ["Kind"])
    covers(CS, "Kind", ".cs", ["Bear }"], ["Run"])
    # a class is covered by the lines naming it, not by its whole body
    assert symbol_text(CS, "Sim", ".cs") == symbol_text(CS, "Base", ".cs") == "class Sim : Base {"
    assert symbol_text(CS, "Nope", ".cs") is None


JS = '''export const CMD = {
  READ: 0x04,
};
export async function scan(ftdi, { only } = {}) {
  const re = /[{"]/g;
  const s = `a ${only ? `{${only}` : '}'} b`;
  return re.test(s);
}
const pick = (x) =>
  x.map((y) => y + 1)
   .filter(Boolean)
const next = 1
class Port {
  async read(ms = 800) {
    return ms;
  }
}
port.read(5);
after();
'''


def test_javascript_definitions():
    covers(JS, "CMD", ".js", ["READ: 0x04"], ["scan"])
    covers(JS, "scan", ".js", ["const re", "return re.test"], ["pick"])
    covers(JS, "pick", ".js", [".filter(Boolean)"], ["next"])
    covers(JS, "read", ".js", ["return ms;", "port.read(5);"], ["after"])


PY = '''LIMIT = 5
TEXT = """first

last {word}
""".format(
    word="x",
)
def run(a,
        b=")"):
    """Doc.

unindented text in a string
    """
    if a:
        return LIMIT

    return b


def other():
    run(1)
    done()
'''


def test_python_definitions():
    covers(PY, "LIMIT", ".py", ["LIMIT = 5", "return LIMIT"], ["TEXT"])
    covers(PY, "TEXT", ".py", ["last {word}", 'word="x",'], ["def run"])
    covers(PY, "run", ".py", ["unindented", "return b", "run(1)"], ["def other", "done"])


def test_other_languages():
    gd = 'const BIOMES := {\n\t"a": 1,\n}\nstatic func f(x: int) -> int:\n\t# note\n\treturn x\n\nfunc g():\n\tpass\n'
    covers(gd, "BIOMES", ".gd", ['"a": 1,'], ["func"])
    covers(gd, "f", ".gd", ["return x"], ["pass"])
    kt = "fun add(a: Int) =\n    a + 1\nfun Foo.go(m: Map<A, B>): Map<A, B> {\n    stop()\n}\nadd(2) {\n    lambda()\n}\n"
    covers(kt, "add", ".kt", ["a + 1"], ["lambda"])
    covers(kt, "go", ".kt", ["stop()"], ["lambda"])
    rs = "fn get<'a, T>(x: &'a str) -> Result<A, B> {\n    ok()\n}\nfn z() {}\n"
    covers(rs, "get", ".rs", ["ok()"], ["fn z"])
    # an unknown type, or brackets that do not close: the naming lines, as before
    assert symbol_text("a = [\n 1\n]", "a", ".txt") == "a = ["
    assert symbol_text("void a() {\n x();\n", "a", ".c") == "void a() {"


@pytest.mark.parametrize("suffix", [".cs", ".js", ".py", ".go", ".rs", ".kt"])
@pytest.mark.parametrize("text", ['"', "'", "`", "`${", '$"{', '$"{"', '@"', '"""', "/*", "/", "\\", "}", "`${}}", '"a\nb"', "\r\n\r"])
def test_unfinished_code_keeps_its_lines(text, suffix):
    assert len(_mask(text, suffix).split("\n")) == max(1, len(text.splitlines()))
    symbol_text("x = " + text, "x", suffix)


def test_indentation_and_blank_lines_do_not_count():
    a = symbol_text("def f():\n    a()\n    b()\n", "f", ".py")
    assert a == symbol_text("class C:\n    def f():\n        a()\n\n        b()\n", "f", ".py")


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


OLD = "int F(int x)\n{\n    return x;\n}\nint G()\n{\n    return 1;\n}\n"


def _lines_only(st, id, source):
    """A brick as saved before definitions were covered."""
    st.upsert_brick(id.title(), "text", id=id, source=source)
    data = (st.root / "a.cs").read_bytes()
    old = fingerprint(data, "a.cs", source.split("#")[1], lines_only=True)[0]
    with st.conn:
        st.conn.execute("UPDATE bricks SET source_hash=? WHERE id=?", (old, id))
    st._write_files([id])


def test_a_change_in_the_body_is_noticed_and_old_fingerprints_stay_valid(tmp_path):
    (tmp_path / "a.cs").write_text(OLD, encoding="utf-8")
    st = BrickStore(tmp_path / "g.db", root=tmp_path)
    st.upsert_brick("New", "text", id="new", source="a.cs#F")
    data = OLD.encode()
    old = fingerprint(data, "a.cs", "F", lines_only=True)[0]
    assert is_current(old, data, "a.cs", "F") == (True, "")
    assert is_current(old, data.replace(b"int F(int x)", b"int F(long x)"), "a.cs", "F") == (False, "")
    assert is_current(old, b"", "a.cs", "F") == (False, "anchor")
    (tmp_path / "a.cs").write_text(OLD.replace("return 1", "return 2"), encoding="utf-8")
    assert st.check_stale() == []  # another function
    (tmp_path / "a.cs").write_text(OLD.replace("return x", "return -x"), encoding="utf-8")
    assert [x["id"] for x in st.check_stale()] == ["new"]
    st.close()


def test_upgrade_only_where_the_definition_did_not_change(tmp_path, capsys):
    _git(tmp_path, "init", "-q")
    for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false")):
        _git(tmp_path, "config", k, v)
    (tmp_path / "a.cs").write_text(OLD, encoding="utf-8")
    (tmp_path / ".graphbrick" / "bricks").mkdir(parents=True)
    st = BrickStore(tmp_path / ".graphbrick" / "graphbrick.db", root=tmp_path)
    _lines_only(st, "f", "a.cs#F")
    _lines_only(st, "g", "a.cs#G")
    _git(tmp_path, "add", "a.cs", ".graphbrick/bricks")
    _git(tmp_path, "commit", "-q", "-m", "x")
    _lines_only(st, "h", "a.cs#G")  # not committed
    (tmp_path / "a.cs").write_text(OLD.replace("return x", "return -x"), encoding="utf-8")
    assert st.check_stale() == []  # what the old fingerprints cannot see
    before = {p.name: p.read_bytes() for p in (tmp_path / ".graphbrick" / "bricks").iterdir()}

    root = ["--root", str(tmp_path), "--db", str(tmp_path / ".graphbrick" / "graphbrick.db")]
    assert main(["check", *root]) == 0
    assert "3 symbol source(s) do not cover" in capsys.readouterr().out
    assert main(["upgrade", "--dry-run", *root]) == 0
    assert "1 symbol source(s) can be upgraded." in capsys.readouterr().out
    assert before == {p.name: p.read_bytes() for p in (tmp_path / ".graphbrick" / "bricks").iterdir()}
    assert main(["upgrade", *root]) == 0
    out = capsys.readouterr().out
    assert "1 symbol source(s) were upgraded" in out
    assert out.index("changed after") < out.index("  f (a.cs#F)") < out.index("Not in git") < out.index("  h (a.cs#G)")
    assert [i for i, _ in st.lines_only_symbols()] == ["f", "h"]
    st.sync()
    assert [i for i, _ in st.lines_only_symbols()] == ["f", "h"] and st.get_brick("g")["body"] == "text"
    st.close()
