"""What a code symbol's fingerprint covers: every line that names the symbol, plus the whole
definition (a function's body, a property, the value of a constant, an enum's members), so a
change inside a function is noticed although no changed line names it.

There is no parser here, only brackets and indentation, with strings and comments skipped. When
that cannot tell where a definition ends, or the file type is unknown, the lines naming the
symbol are all there is, as before. Classes are covered by their naming lines only: their body
is most of the file, so a brick about a whole class should cite the file.
"""
from __future__ import annotations

import re
from functools import lru_cache

INDENTED = {".py", ".pyi", ".gd"}
BRACED = {".cs", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".java", ".kt", ".kts",
          ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".swift", ".php", ".dart", ".scala",
          ".gdshader"}
SCRIPT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"}  # `templates`, /regex/
QUOTED = SCRIPT | {".py", ".pyi", ".gd", ".php", ".dart"}  # '...' is a string, not one character
SEMICOLONS = {".cs", ".java", ".c", ".h", ".cc", ".cpp", ".hpp", ".rs", ".php", ".dart", ".gdshader"}
KEYWORD_ONLY = {".kt", ".kts", ".swift", ".scala", ".go", ".rs"}  # name(...) { is a call or a literal here

OPEN, CLOSE = "([{", ")]}"
FUNC_WORDS = r"(?:function\*?|fun|func|fn|def)"
# words before a name that make it a use, not a definition
USES = re.compile(r"\b(?:return|await|new|throw|if|else|while|for|foreach|switch|case|when|catch|using|"
                  r"yield|in|is|as|and|or|not|typeof|nameof|do|goto|import|from|delete|void\s*0)\b")
CLASSY = re.compile(r"\b(?:class|struct|interface|record|trait|namespace|module|impl|extension|"
                    r"protocol|package)\b")


def symbol_lines(text: str, symbol: str) -> str | None:
    """The lines that name symbol (as a whole word), stripped. None if there are none."""
    found = [line.strip() for line in text.splitlines() if _word(symbol).search(line)]
    return "\n".join(found) if found else None


def symbol_text(text: str, symbol: str, suffix: str) -> str | None:
    """The lines that name symbol and those of its definitions, stripped, without the blank
    ones. None if nothing names it."""
    lines = text.splitlines()
    named = {i for i, line in enumerate(lines) if _word(symbol).search(line)}
    if not named:
        return None
    suffix = suffix.lower()
    if suffix in INDENTED or suffix in BRACED:
        code = _mask(text, suffix).split("\n")
        if len(code) == len(lines):
            find = _indented if suffix in INDENTED else _braced
            for i in sorted(named):
                named.update(find(code, i, symbol, suffix))
    return "\n".join(s for s in (lines[i].strip() for i in sorted(named)) if s)


@lru_cache(maxsize=256)
def _word(symbol: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(symbol) + r"(?![A-Za-z0-9_])")


# ---------------------------------------------------------------- strings and comments
@lru_cache(maxsize=32)
def _mask(text: str, suffix: str) -> str:
    """text with the inside of strings and comments blanked out, line by line the same. One
    '\\n' per line of str.splitlines()."""
    text = "\n".join(text.splitlines())
    hash_comments = suffix in INDENTED
    start = re.compile("|".join(filter(None, [
        r"#" if hash_comments else r"//|/\*",
        r'"""' + ("|'''" if hash_comments else ""),
        r'(?:\$@|@\$|[@$])"' if suffix == ".cs" else "",
        "`" if suffix in SCRIPT | {".go"} else "",
        "/" if suffix in SCRIPT else "",
        r"[\"'{}]"])))
    out, pos, n = [], 0, len(text)
    holes: list[int] = []  # open braces inside each `${ }` we are in
    while pos < n:
        m = start.search(text, pos)
        if m is None:
            break
        out.append(text[pos:m.start()])
        tok, i = m.group(), m.start()
        if tok in "{}":
            if holes and tok == "{":
                holes[-1] += 1
            elif holes and holes[-1] == 0:  # the end of ${...}: back in the template
                holes.pop()
                end, hole = _template(text, i + 1)
                out.append(" " + _blank(text[i + 1:end]))
                pos = end
                if hole:
                    holes.append(0)
                continue
            elif holes:
                holes[-1] -= 1
            out.append(tok)
            pos = i + 1
            continue
        if tok in ("#", "//"):
            end = text.find("\n", i)
            end = n if end < 0 else end
        elif tok == "/*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
        elif tok in ('"""', "'''"):
            end = text.find(tok, i + 3)
            end = n if end < 0 else end + 3
        elif tok.endswith('"') and "$" in tok:
            end = _interpolated(text, m.end(), "@" in tok)
        elif tok.endswith('"') and "@" in tok:  # C# verbatim: "" is a quote, \ is not special
            m2 = re.compile(r'(?:[^"]|"")*"?').match(text, m.end())
            end = m2.end()
        elif tok == "`":
            if suffix == ".go":
                end = text.find("`", i + 1)
                end = n if end < 0 else end + 1
            else:
                end, hole = _template(text, i + 1)
                if hole:
                    holes.append(0)
        elif tok == "/":
            m2 = _REGEX.match(text, i) if _regex_may_start(text, i) else None
            end = m2.end() if m2 else i + 1
        elif tok == "'" and suffix not in QUOTED:  # one character; else a Rust lifetime, 1'000
            m2 = re.compile(r"'(?:\\[^\n]{1,9}?|[^\\\n])'").match(text, i)
            end = m2.end() if m2 else i + 1
        else:  # an ordinary string; it ends with the line at the latest
            end = re.compile(tok + r"(?:\\.|[^\\\n" + tok + r"])*" + tok + "?", re.S).match(text, i).end()
        out.append(_blank(text[i:end]))
        pos = end
    out.append(text[pos:])
    return "".join(out)


_REGEX = re.compile(r"/(?![/*])(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")


def _regex_may_start(text: str, i: int) -> bool:
    before = text[max(0, i - 40):i].rstrip(" \t")
    return not before or before[-1] in "(,=:[!&|?{};\n+>" or bool(re.search(r"\b(?:return|typeof|case)$", before))


def _template(text: str, i: int) -> tuple[int, bool]:
    """End of the template literal text that starts at i; True if it stops at a `${`."""
    m = re.compile(r"(?:\\.|\$(?!\{)|[^\\`$])*(`|\$\{)?", re.S).match(text, i)
    return m.end(), m.group(1) == "${"


def _interpolated(text: str, i: int, verbatim: bool) -> int:
    """End of the C# $"..." whose text starts at i; its {holes} may hold strings and new lines."""
    depth = 0
    while i < len(text):
        ch = text[i]
        if depth == 0:
            if text.startswith(("{{", "}}"), i) or (ch == "\\" and not verbatim) \
                    or (verbatim and text.startswith('""', i)):
                i += 2
                continue
            if ch == '"':
                return i + 1
            if ch == "\n" and not verbatim:
                return i
        elif ch == '"':  # a string in the hole
            inner = re.compile(r'(\$?@|@\$|\$)?"').match(text, i - 1 if text[i - 1] == "$" else i)
            if inner.group(1):
                i = _interpolated(text, inner.end(), False)
            else:
                i = re.compile(r'"(?:\\.|[^\\"\n])*"?').match(text, i).end()
            continue
        depth += (ch == "{") - (ch == "}")
        i += 1
    return i


def _blank(s: str) -> str:
    """Quotes stand for a string, so `x = "..."` still has a value, and for its empty lines;
    new lines stay."""
    if s[:1] in ("#", "/"):
        return re.sub(r"[^\n]", " ", s)
    return re.sub(r"(?<=\n)(?=\n)", "'", re.sub(r"[^\n]", "'", s))


# ---------------------------------------------------------------- definitions
def _statement_end(code: list[str], i: int, col: int = 0) -> int | None:
    """The line where the brackets opened from (i, col) on are closed again."""
    depth = 0
    for j in range(i, len(code)):
        for ch in code[j][col if j == i else 0:]:
            if ch in OPEN:
                depth += 1
            elif ch in CLOSE:
                depth -= 1
                if depth < 0:
                    return j
        if depth == 0 and not code[j].rstrip().endswith("\\"):
            return j
    return None


def _indented(code: list[str], i: int, symbol: str, suffix: str) -> range:
    """Python, GDScript: def / func up to the next line indented no deeper; the value of an
    assignment as far as its brackets or string go."""
    line, name = code[i], re.escape(symbol)
    enum = re.match(rf"\s*enum\s+{name}\b", line)
    if re.match(rf"\s*(?:async\s+|static\s+)*(?:def|func)\s+{name}\b", line):
        end = _statement_end(code, i)
        if end is None:
            return range(0)
        indent = len(line) - len(line.lstrip())
        last = end
        for j in range(end + 1, len(code)):
            if not code[j].strip():
                continue
            # the inside of a long string is quotes in the masked code, whatever its indent
            if len(code[j]) - len(code[j].lstrip()) <= indent and not code[j].startswith("'"):
                break
            last = j
        return range(i, last + 1)
    value = (rf"\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:static|const|var)\s+)*"
             rf"{name}\s*(?::[^=]*)?:?=(?!=)")
    if enum or re.match(value, line):
        end = _statement_end(code, i)
        if end is None:
            return range(0)
        while end + 1 < len(code) and code[end].endswith("'") and code[end + 1].startswith("'"):
            end += 1  # a triple-quoted value; brackets may open after it: """...""".format(
            end = _statement_end(code, end) or end
        return range(i, end + 1)
    return range(0)


def _braced(code: list[str], i: int, symbol: str, suffix: str) -> range:
    """C-like languages: a function or property with its { body } or => expression, the value
    of a constant or variable, an enum."""
    for m in _word(symbol).finditer(code[i]):
        before, after = code[i][:m.start()], code[i][m.end():]
        function = re.search(rf"\b{FUNC_WORDS}\s+(?:\([^)]*\)\s*)?(?:<[^>]*>\s*)?(?:\w+\.)?$", before)
        if re.search(r"\benum\s+(?:class\s+)?$", before):
            end = _body_end(code, i, m.end(), suffix)
        elif function:  # fun f, func (r *T) f, fun Foo.f
            end = _body_end(code, i, m.end(), suffix)
        elif before.rstrip().endswith((".", "::", "->")) and suffix not in {".cpp", ".cc", ".c"}:
            continue
        elif CLASSY.search(before) and not re.search(r"[({=]", before) or USES.search(before):
            continue
        elif re.search(r"[=(]", re.sub(r"\[[^\]]*\]|\([^()]*\)", "", before)):
            continue  # an argument, or on the right of an assignment
        elif re.match(r"\s*(?::[^=;{]*)?=(?![=>])", after) or re.match(r"\s*:\s*(?:async\b|function\b|\()", after):
            end = _value_end(code, i, m.end(), suffix)
        elif suffix in KEYWORD_ONLY:
            continue
        else:
            end = _body_end(code, i, m.end(), suffix)
        if end is not None and end >= i:
            return range(i, end + 1)
    return range(0)


def _body_end(code: list[str], i: int, col: int, suffix: str) -> int | None:
    """From just after a name: past its type and parameters to the end of the { body } or of
    the => expression. None if neither follows, so it was a call or a declaration."""
    depth = angle = 0
    for j in range(i, min(i + 40, len(code))):
        line = code[j]
        for k in range(col if j == i else 0, len(line)):
            ch = line[k]
            if depth == 0:
                if ch == "{":
                    return _close(code, j, k)
                if line.startswith("=>", k):
                    return _value_end(code, j, k + 2, suffix)
                if ch == "=" and suffix in {".kt", ".kts", ".scala"}:  # fun f(x: Int) = x + 1
                    return _value_end(code, j, k + 1, suffix)
                if ch == "<":
                    angle += 1
                elif ch == ">" and line[k - 1:k] not in ("-", "="):
                    angle -= 1
                if ch in ";=,)]}." and not (ch == "," and (j > i or angle > 0)) and not (ch == "." and k and line[k - 1].isalnum()
                                                                        and _after_params(code, i, col, j, k)):
                    return None
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch in "{}" and depth == 0:
                return None
    return None


def _after_params(code: list[str], i: int, col: int, j: int, k: int) -> bool:
    """Is (j, k) past a closed parameter list and a ':' or '->', i.e. in a return type?"""
    text = "\n".join([code[i][col:] if j > i else code[i][col:k], *code[i + 1:j], code[j][:k] if j > i else ""])
    return bool(re.search(r"\)\s*(?::|->)[^()]*$", text))


def _close(code: list[str], j: int, k: int) -> int | None:
    depth = 0
    for row in range(j, len(code)):
        for ch in code[row][k if row == j else 0:]:
            if ch in OPEN:
                depth += 1
            elif ch in CLOSE:
                depth -= 1
                if depth == 0:
                    return row
    return None


def _value_end(code: list[str], i: int, col: int, suffix: str) -> int | None:
    """The end of an initializer or expression: the ';' (or ',') outside brackets, or, in
    languages without them, the line where the brackets are closed and nothing goes on."""
    depth = 0
    for j in range(i, len(code)):
        line = code[j]
        for k in range(col if j == i else 0, len(line)):
            ch = line[k]
            if ch in OPEN:
                depth += 1
            elif ch in CLOSE:
                depth -= 1
                if depth < 0:
                    return j
            elif ch in ";," and depth == 0:
                return j
        if depth == 0 and suffix not in SEMICOLONS and not _goes_on(code, j):
            return j
    return None


def _goes_on(code: list[str], j: int) -> bool:
    here = code[j].rstrip()
    following = next((c.strip() for c in code[j + 1:j + 4] if c.strip()), "")
    return bool(re.search(r"(?:[=+\-*/%&|?:<(\[,.]|=>)$", here)) or bool(
        re.match(r"(?:[?:.+*/%&|<=]|-(?!-)|=>|(?:is|as|and|or|switch|with)\b)", following))
