#!/usr/bin/env python3
"""
Google AI Mode activity (Google Takeout "My Activity/AI Mode/MyActivity.html") -> Pi session JSONL (format v3),
so that AI Mode threads show up in the pi coding agent (pi-web, `pi --resume`) like any other session.

Examples
  ai-mode-to-pi.py                                   # dry run of all threads into ./out (+ manifest.csv)
  ai-mode-to-pi.py --match "pandas" --dump         # dry run of one thread, print its Markdown
  ai-mode-to-pi.py --match "pandas" --install      # write that one thread into Pi's sessions folder
  ai-mode-to-pi.py --install                         # import every thread
  ai-mode-to-pi.py --cwd ~/projects/foo --install  # sessions show up under that project in pi-web
  (other Takeout products, e.g. "Gemini Apps" chats, are not supported yet -- see README)

Pipeline
  1. parse activity entries (one <div class="outer-cell"> = one thread snapshot)
  2. collapse the export's repeated first turn (byte-identical prefix pairs)
  3. merge snapshots of the same thread (same first prompt, prefix-compatible prompt list)
  4. HTML -> Markdown (custom converter for the small tag set Google emits)
  5. emit one Pi session file per thread: header, session_info, custom provenance, user/assistant messages

Default is a DRY RUN into <takeout>/out/. Use --install to write into Pi's sessions folder.
Output is deterministic: the same export always produces byte-identical files and the same
session ids (uuid5), so re-running never creates duplicates.
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

TOOL_VERSION = "1.0.0"
PROVIDER = "google"
MODEL = "gemini-ai-mode"
API = "google-ai-mode-takeout"
NS = uuid.NAMESPACE_URL  # stable ids across runs
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join("unpacked", "Takeout", "My Activity", "AI Mode", "MyActivity.html")
DEFAULT_OUT = "out"


def pi_session_dir(cwd):
    """Pi stores sessions of <cwd> in ~/.pi/agent/sessions/--<path with / \\ : replaced by ->--"""
    enc = re.sub(r"[\\/:]", "-", os.path.normpath(os.path.expanduser(cwd)).lstrip("/\\"))
    return os.path.expanduser(f"~/.pi/agent/sessions/--{enc}--")


TZ = None  # IANA zone of the Takeout timestamps (set from --tz in main())
PAIR_CAP = 100  # Google exports at most 100 prompt/response pairs per snapshot

P_MARK = '<p><strong>Your prompt:</strong><br>'
R_MARK = '<p><strong>Search&#39;s response:</strong><br>'

# ----------------------------------------------------------------------------------------------------------------------
# HTML -> Markdown
# ----------------------------------------------------------------------------------------------------------------------
VOID = {"br", "hr", "img", "meta", "link", "input"}
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "pre", "blockquote", "hr", "div", "li"}


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        n = Node(tag, dict(attrs))
        self.stack[-1].children.append(n)
        if tag not in VOID:
            self.stack.append(n)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, dict(attrs)))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_html(s):
    tb = TreeBuilder()
    tb.feed(s)
    tb.close()
    return tb.root


def _wrap(inner, marks):
    core = inner.strip()
    if not core:
        return inner
    lead = " " if inner[:1].isspace() else ""
    trail = " " if inner[-1:].isspace() else ""
    return f"{lead}{marks}{core}{marks}{trail}"


def _inline(node, out, keep_nl):
    if isinstance(node, str):
        s = re.sub(r"[ \t\r\xa0]+", " ", node)
        if not keep_nl:
            s = re.sub(r"\s+", " ", s)
        out.append(s)
        return
    tag = node.tag
    if tag == "br":
        out.append("\n")
    elif tag in ("strong", "b"):
        out.append(_wrap(_collect(node.children, keep_nl), "**"))
    elif tag in ("em", "i"):
        out.append(_wrap(_collect(node.children, keep_nl), "*"))
    elif tag == "code":
        core = _collect(node.children, False).strip()
        core = re.sub(r"\s+", " ", core)
        if "`" in core:
            out.append(f"`` {core} ``")
        elif core:
            out.append(f"`{core}`")
    elif tag == "a":
        href = (node.attrs.get("href") or "").strip()
        inner = _collect(node.children, keep_nl)
        if not href or href.startswith("javascript:"):
            out.append(inner)
        else:
            text = (inner.strip() or href).replace("]", "\\]")
            url = f"<{href}>" if re.search(r"[\s()<>]", href) else href
            out.append(f"[{text}]({url})")
    elif tag == "img":
        alt = node.attrs.get("alt", "")
        src = node.attrs.get("src", "")
        out.append(f"![{alt}]({src})" if src else alt)
    else:
        for c in node.children:
            _inline(c, out, keep_nl)


def _collect(children, keep_nl=False):
    out = []
    for c in children:
        _inline(c, out, keep_nl)
    s = "".join(out)
    s = re.sub(r" {2,}", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    if not keep_nl:
        s = s.replace("\n", " ")  # <br> inside prose -> space (paragraph breaks come from <p>)
        s = re.sub(r" {2,}", " ", s)
    # a bare "<" directly before a letter would be read as an HTML tag by Markdown renderers
    s = re.sub(r"(?<!\\)<(?=[A-Za-z/!?])", r"\\<", s)
    return s


def get_text(node):
    """Plain text of a node (entities decoded, <br> -> newline)."""
    if isinstance(node, str):
        return node
    if node.tag == "br":
        return "\n"
    return "".join(get_text(c) for c in node.children)


def _indent(text, prefix):
    return "\n".join((prefix + l) if l.strip() else "" for l in text.split("\n"))


def _render_list(node, ordered, depth):
    indent = "    " * depth
    start = int(node.attrs.get("start", 1) or 1)
    lines = []
    idx = start
    for li in node.children:
        if isinstance(li, str):
            if li.strip():
                lines.append(indent + li.strip())
            continue
        if li.tag in ("ul", "ol"):
            lines.append(_render_list(li, li.tag == "ol", depth + 1))
            continue
        if li.tag != "li":
            continue
        marker = f"{idx}. " if ordered else "- "
        idx += 1
        parts = _render_blocks(li, depth + 1)
        if not parts:
            lines.append(indent + marker.rstrip())
            continue
        first, rest = parts[0], parts[1:]
        head, _, tail = first.partition("\n")
        lines.append(indent + marker + head)
        if tail:
            lines.append(_indent(tail, indent + " " * len(marker)))
        for b in rest:
            lines.append(_indent(b, indent + "    "))
    return "\n".join(lines)


def _render_table(node):
    rows, header_flags = [], []
    for tr in _find_all(node, "tr"):
        cells, is_th = [], False
        for c in tr.children:
            if isinstance(c, Node) and c.tag in ("td", "th"):
                txt = _collect(c.children, False).strip().replace("|", "\\|")
                cells.append(txt)
                is_th = is_th or c.tag == "th"
        if cells:
            rows.append(cells)
            header_flags.append(is_th)
    if not rows:
        return ""
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    if not header_flags[0]:
        rows.insert(0, [""] * ncol)  # Markdown needs a header row
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * ncol]
    for r in rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _render_pre(node):
    text = get_text(node).strip("\n")
    fence = "````" if "```" in text else "```"
    return f"{fence}\n{text}\n{fence}"


def _find_all(node, tag):
    for c in node.children:
        if isinstance(c, Node):
            if c.tag == tag:
                yield c
            yield from _find_all(c, tag)


def _render_blocks(node, depth=0):
    blocks, buf = [], []

    def flush():
        s = _collect(buf, False).strip()
        buf.clear()
        if s:
            blocks.append(s)

    for child in node.children:
        if isinstance(child, str) or child.tag not in BLOCK_TAGS:
            buf.append(child)
            continue
        flush()
        tag = child.tag
        if tag in ("p", "div", "li"):
            blocks.extend(_render_blocks(child, depth))
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = _collect(child.children, False).strip()
            blocks.append("#" * int(tag[1]) + " " + text)
        elif tag in ("ul", "ol"):
            # depth 0: when this list is nested inside an <li>, the parent adds the indentation
            blocks.append(_render_list(child, tag == "ol", 0))
        elif tag == "table":
            blocks.append(_render_table(child))
        elif tag == "pre":
            blocks.append(_render_pre(child))
        elif tag == "blockquote":
            inner = "\n\n".join(_render_blocks(child, depth))
            blocks.append("\n".join(("> " + l) if l.strip() else ">" for l in inner.split("\n")))
        elif tag == "hr":
            blocks.append("---")
    flush()
    return blocks


_MATH_SPAN = re.compile(r"(?<!\\)(\$\$[^$]+(?<!\\)\$\$|\$[^$\n]+(?<!\\)\$)")

# ---- math restoration ----------------------------------------------------------------------------------------------
# Google's export rendered the answers as Markdown. That unescaped the math delimiters \( \) \[ \] (and \, \; \{),
# and even turned some _{...} subscripts into <em> emphasis. What is left is plain text like "(t \ge \tau)".
# remark-math + KaTeX (pi-web) only render $...$ / $$...$$, so we rebuild the math spans conservatively:
#   * a balanced (...) span is math when it looks like math (LaTeX commands, sub/superscripts, relations, function
#     application) and contains no prose words;  bare single letters/digits only inside a paragraph that has math;
#   * a bracketed span whose brackets balance and that contains LaTeX commands was display math  ->  $$...$$;
#   * inline code that merely wraps \( ... \) is unwrapped.
LATEX_WORDS = {
    "frac", "dfrac", "tfrac", "sqrt", "sum", "prod", "int", "iint", "oint", "lim", "sup", "inf", "max", "min",
    "arg", "det", "dim", "ker", "gcd", "exp", "log", "ln", "lg", "sin", "cos", "tan", "cot", "sec", "csc",
    "sinh", "cosh", "tanh", "coth", "arcsin", "arccos", "arctan", "operatorname", "quad", "qquad", "left", "right",
    "middle", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "cdot", "ldots", "cdots", "dots",
    "vdots", "ddots", "infty", "partial", "nabla", "pm", "mp", "times", "div", "le", "leq", "ge", "geq", "ne",
    "neq", "approx", "sim", "simeq", "cong", "equiv", "propto", "to", "rightarrow", "leftarrow", "Rightarrow",
    "Leftarrow", "leftrightarrow", "Leftrightarrow", "mapsto", "in", "ni", "notin", "subset", "supset",
    "subseteq", "supseteq", "cup", "cap", "wedge", "vee", "setminus", "emptyset", "varnothing", "forall",
    "exists", "nexists", "neg", "land", "lor", "oplus", "otimes", "perp", "parallel", "angle", "triangle",
    "langle", "rangle", "lfloor", "rfloor", "lceil", "rceil", "vert", "Vert", "mid", "hat", "bar", "tilde",
    "vec", "dot", "ddot", "mathbb", "mathcal", "mathfrak", "mathscr", "mathbf", "mathrm", "mathit", "mathsf",
    "mathtt", "boldsymbol", "text", "textrm", "textbf", "textit", "operatorname", "top", "bot", "prime", "star",
    "ast", "circ", "bullet", "uplus", "sqcup", "sqcap", "veebar", "barwedge", "therefore", "because", "colon",
    "semi", "iff", "degree", "Vert", "wr", "amalg", "odot", "ominus", "oplus", "oslash", "sqsubset", "sqsubseteq",
}
PROSE_2LETTER = {"or", "vs", "if", "of", "in", "on", "to", "at", "by", "is", "as", "an", "we", "it", "be", "no", "so",
                 "do", "up", "vs", "ie", "eg", "cf", "pp", "al"}
_TEX_GROUP = re.compile(r"\\(?:text|textrm|textbf|textit|mathrm|mathbf|mathit|mathsf|operatorname)\{([^{}]*)\}")
_PROSE_WORD = re.compile(r"(?<![\\\w])([A-Za-z]{2,})(?![\w])")
_CMD = re.compile(r"\\[A-Za-z]+")
_SUBSUP = re.compile(r"(?:[A-Za-z0-9}\)])[_^][{\\\w(]")
_MATH_CHARS = re.compile(r"^[\w\s\\^_{}() [\]+\-=<>.,;:'|/&%*~!@?§±−–—×÷·…°]*$")
_REL = re.compile(r"[=<>]")
_STRUCTURAL = re.compile(r"[()=<>^_\\\[\]]")   # structure, not digits: 'g(x)', 'F(t,x)', 'u^*_t' but not years/dates
_WEAK = re.compile(r"^[A-Za-z]$|^[0-9]{1,3}$|^[A-Za-z][0-9]$")
_LINK_URL = re.compile(r"\]\((<[^>\n]*>|[^)\s]+)\)")


def _prose_words(s):
    masked = _TEX_GROUP.sub(lambda m: "\\text{" + " " * len(m.group(1)) + "}", s)  # words inside \text{..} are fine
    words = _PROSE_WORD.findall(masked)
    return [w for w in words if w not in LATEX_WORDS and (len(w) >= 3 or w in PROSE_2LETTER)]  # 2-letter prose words are lowercase; 'SO', 'GP' are acronyms


def _is_math(s, mathy_block):
    """Decide whether a parenthesized span (without its delimiters) is LaTeX."""
    s = s.strip()
    if not s or len(s) > 400 or "\n" in s:
        return False
    if not _MATH_CHARS.match(s) or "http" in s or "www." in s or "$" in s or "`" in s:
        return False
    if _prose_words(s):
        return False
    if _CMD.search(s) or _SUBSUP.search(s) or _REL.search(s):
        return True
    compact = s.replace(" ", "")
    if " " not in s and len(compact) <= 40 and _STRUCTURAL.search(compact) and re.search(r"[A-Za-z]", compact):
        return True  # e.g. 'g(x)', 'F(t,x)', 'u^*_t' -- but not years, date ranges or versions
    # weak: bare single letter / short number ('w', 'z', 'F', '1', '0', 'dt'-like) -> only in a paragraph with math
    return mathy_block and _WEAK.match(compact) is not None


def _has_math(s):
    return bool(_CMD.search(s) or _SUBSUP.search(s))


def _scan_groups(text, open_ch, close_ch):
    """Balanced groups of open_ch..close_ch as (start, end) pairs, in textual order."""
    stack, out = [], []
    for i, ch in enumerate(text):
        if ch == open_ch:
            stack.append(i)
        elif ch == close_ch and stack:
            a = stack.pop()
            out.append((a, i + 1))
    return out


def _restore_inline_math(text):
    groups = _scan_groups(text, "(", ")")
    # half-open intervals: '([0, \tau))' was '\([0, \tau)\)' -- the ')' belongs to the math
    extended = []
    for a, b in groups:
        inner = text[a + 1:b - 1]
        if inner.startswith("[") and inner.count("[") > inner.count("]") and b < len(text) and text[b] == ")":
            extended.append((a, b + 1))
        else:
            extended.append((a, b))
    mathy = _has_math(text)
    taken = []
    # largest spans first: a span that passes wins as a whole; inner spans are only considered when the outer is prose
    for a, b in sorted(extended, key=lambda g: -(g[1] - g[0])):
        if any(c <= a and b <= d for c, d in taken):
            continue
        if _is_math(text[a + 1:b - 1], mathy):
            taken.append((a, b))
    if not taken:
        return text, 0
    out, last = [], 0
    for a, b in sorted(taken):
        out.append(text[last:a])
        out.append("$" + text[a + 1:b - 1].strip() + "$")
        last = b
    out.append(text[last:])
    return "".join(out), len(taken)


def _balanced(s):
    return s.count("[") == s.count("]") and s.count("(") == s.count(")")


def _restore_display_math(text):
    """[...] spans that were \\[ ... \\]: whole paragraph -> $$...$$; inline after ':' / ';' / '—' / '**' when balanced.
    Brackets may nest ('J[u] = ...\\right]' was '\\[J[u] = ...\\right]\\]')."""
    def is_disp(inner):
        return bool(_CMD.search(inner)) and _balanced(inner) and not _prose_words(inner) and "$" not in inner

    text = re.sub(r"(?m)^\s*\[(.+)\]\s*$", lambda m: "$$" + m.group(1).strip() + "$$" if is_disp(m.group(1)) else m.group(0), text)
    # inline display math only right after ': ' / '; ' / '— ' / '** ' or at the start (an interval like [0, t] is not)
    out, last = [], 0
    for m in re.finditer(r"(?:(?<=: )|(?<=; )|(?<=\u2014 )|(?<=\*\* )|^)\[", text):
        a = m.end() - 1
        if a < last:
            continue
        depth, b = 0, None
        for i in range(a, len(text)):
            if text[i] == "[":
                depth += 1
            elif text[i] == "]":
                depth -= 1
                if depth == 0:
                    b = i + 1
                    break
            elif text[i] == "\n":
                break
        if b is None or (b < len(text) and re.match(r"[\w(\[]", text[b])) or not is_disp(text[a + 1:b - 1]):
            continue
        out.append(text[last:a])
        out.append("$$" + text[a + 1:b - 1].strip() + "$$")
        last = b
    out.append(text[last:])
    return "".join(out)


def _protect(text, extra=(), mark="\x00"):
    """Replace fenced code, inline code, link URLs (and optionally already-built math) with placeholders."""
    store = []

    def keep(s):
        store.append(s)
        return f"{mark}{len(store) - 1}{mark}\n" if "\n" in s else f"{mark}{len(store) - 1}{mark}"

    text = re.sub(r"(?ms)^[ \t]*(`{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$", lambda m: keep(m.group(0)), text)  # also inside list items
    text = re.sub(r"(`+)[^`\n]+\1", lambda m: keep(m.group(0)), text)
    text = _LINK_URL.sub(lambda m: "](" + keep(m.group(1)) + ")", text)
    for pat in extra:
        text = re.sub(pat, lambda m: keep(m.group(0)), text)
    return text, store


def _unprotect(text, store, mark="\x00"):
    return re.compile(re.escape(mark) + r"(\d+)" + re.escape(mark) + r"\n?").sub(lambda m: store[int(m.group(1))], text)


_NOARG_CMDS = {"inf", "sup", "max", "min", "lim", "liminf", "limsup", "argmax", "argmin", "arg", "log", "ln",
               "exp", "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "det", "dim", "Pr", "gcd",
               "deg", "ker", "hom"}
_TWOARG_CMDS = {"frac", "dfrac", "tfrac", "binom", "dbinom", "tbinom", "underbrace", "overbrace"}
_TEXT_CMDS = {"text", "mathrm", "mathbf", "textbf", "textit", "textrm", "mathit", "mathsf", "mathtt",
              "operatorname", "boldsymbol"}
_REL_IN = re.compile(r"[=<>]|\\(?:le|ge|ne|leq|geq|neq|in|ni|subset|subseteq|approx|equiv|propto)(?![A-Za-z])")


def _blank_groups(s):
    """Blank nested {...} / (...) / [...] groups so that only top-level structure remains."""
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\\[{}()\[\]]", "X", s)  # escaped delimiters are not structure
        s = re.sub(r"\{[^{}]*\}", "G", s)
        s = re.sub(r"\([^()]*\)", "P", s)
        s = re.sub(r"\[[^\[\]]*\]", "B", s)
    return s


def _looks_like_set(inner, before=""):
    top = _blank_groups(inner.strip())
    if _REL_IN.search(top) or re.search(r"(?<!\\):", top) or re.search(r"\\(?:dots|cdots|ldots)(?![A-Za-z])", top):
        return True
    if "," in top:
        return True  # '{z_1, z_2}', '{1, 2}'
    return bool(re.search(r"\\(?:in|ni)(?![A-Za-z])\s*$", before.strip()))  # 'x \in {S}'


def _restore_braces(s):
    r"""Google's renderer unescaped \{ \} -> '{' '}'. Inside math a brace group is either an argument (after _, ^,
    \frac, \text, \mathbb, the second argument of \frac...) or a literal set/event brace that must become \{ \}."""
    groups, opens, parent = [], [], []
    for i, ch in enumerate(s):
        if ch == "{" and (i == 0 or s[i - 1] != "\\"):
            parent.append(opens[-1] if opens else -1)
            opens.append(len(groups))
            groups.append([i, None])
        elif ch == "}" and opens and (i == 0 or s[i - 1] != "\\"):
            groups[opens.pop()][1] = i
    closed_by = {g[1]: gi for gi, g in enumerate(groups) if g[1] is not None}

    def cmd_before(pos):
        m = re.search(r"\\([A-Za-z]+)$", s[:pos])
        return m.group(1) if m else None

    def in_text(gi):
        while gi >= 0:
            if cmd_before(groups[gi][0]) in _TEXT_CMDS:
                return True
            gi = parent[gi]
        return False

    def is_set(gi):
        a, b = groups[gi]
        if b is None or in_text(gi):
            return False
        if a > 0:
            pre = s[a - 1]
            if pre in "_^":
                return False  # argument of a sub/superscript
            cmd = cmd_before(a)
            if cmd:
                return cmd in _NOARG_CMDS and _looks_like_set(s[a + 1:b], s[max(0, a - 8):a])  # '\inf{t : ...}'
            if pre == "}" and a - 1 in closed_by:
                if cmd_before(groups[closed_by[a - 1]][0]) in _TWOARG_CMDS:
                    return False  # second argument of \frac etc.
        return _looks_like_set(s[a + 1:b], s[max(0, a - 8):a])

    for gi in sorted((gi for gi in range(len(groups)) if is_set(gi)), key=lambda g: -groups[g][0]):
        a, b = groups[gi]
        s = s[:a] + "\\{" + s[a + 1:b] + "\\}" + s[b + 1:]
    return s


def _restore_semis(s):
    r"""'\;' lost its backslash -> ';'. Inside an argument list with commas ('p(t, X_t; \tau, Z)') a ';' is literal,
    elsewhere in math it was a thick space."""
    out, stack = [], []
    for i, ch in enumerate(s):
        if ch in "([{":
            # brackets of \left[ / \big( etc. delimit a block, not an argument list
            stack.append(i if not (i > 0 and re.search(r"\\(?:left|right|[Bb]ig[lgr]?|Bigg[lgr]?)$", s[:i])) else -1)
        elif ch in ")]}" and stack:
            stack.pop()
        elif ch == ";" and (i == 0 or s[i - 1] != "\\"):
            if stack and stack[-1] >= 0 and "," in _blank_groups(s[stack[-1] + 1:i]):
                out.append(";")  # argument separator
            else:
                out.append("\\;")
            continue
        out.append(ch)
    return "".join(out).replace(", \\;", ",\\;")


def _fix_left_right(s):
    r"""'\left(' / '\right)' whose parenthesis Google dropped: '\leftF(' -> '\left(F(', '\right dt' -> '\right) dt'."""
    s = re.sub(r"\\left(?![A-Za-z])(?![()\[\]|\\.])", r"\\left(", s)
    s = re.sub(r"\\right(?![A-Za-z])(?![()\[\]|\\.])", r"\\right)", s)
    return s


def _fix_math_inner(m):
    s = m.group(0)
    s = s.replace("*{", "_{")  # '_{...}' that Google rendered as <em> -> '*{...}'
    s = re.sub(r", ,", ",\\,", s)  # '\,' lost its backslash: ', ,' or ',x'
    s = re.sub(r",(?=[A-Za-z])", r"\\,", s)
    s = re.sub(r" +, +", r" \\, ", s)  # 'u_t^2 , dt': a thin space with spaces around it
    s = _restore_braces(s)
    s = _restore_semis(s)
    s = _fix_left_right(s)
    if "\\begin" not in s:
        s = re.sub(r"(?<!\\)&", r"\\&", s)  # '&' in \\text{..}: special in KaTeX outside alignments
    return s


def restore_math(md):
    """Re-create $...$ / $$...$$ math from Google's delimiter-stripped export. Returns (markdown, number_of_spans)."""
    # inline code that only wraps \( ... \): `\(x\)` -> $x$;  long code spans wrapping prose with \( \) -> unwrapped
    md = re.sub(r"`\\\(([^`\n]+)\\\)`", r"$\1$", md)

    def _unwrap_code(m):
        c = m.group(1)
        words = c.split()
        has_delims = "\\(" in c and "\\)" in c
        # Google strips citation chips ([n]) from the export but each chip toggles a backtick: the prose between
        # two chips ends up inside one <code> span (single line, starts with '. ' or ends with a space).
        spurious = c.startswith(". ") or (c.endswith(" ") and len(words) >= 3)
        if (has_delims and len(words) >= 3) or spurious:
            return c.strip().replace("\\(", "$").replace("\\)", "$")
        return m.group(0)

    md = re.sub(r"`([^`\n]+)`", _unwrap_code, md)
    # Google's internal linkifier turned e.g. \(\sigma/T\) into a link to sigma.corp.google.com -> back to math
    md = re.sub(r"\[(\\?[A-Za-z]+(?:/[^\]\s]*)?)\]\(https://[a-z.]*corp\.google\.com/[^)\s]*\)", r"$\1$", md)
    md, store = _protect(md)
    out, n = [], 0
    for p in md.split("\n\n"):
        p = _restore_display_math(p)
        p, s_store = _protect(p, extra=[r"(?<!\\)\$\$[^$]+(?<!\\)\$\$", r"(?<!\\)\$[^$\n]+(?<!\\)\$"], mark="\x01")  # built math: hands off
        p, k = _restore_inline_math(p)
        p = _unprotect(p, s_store, mark="\x01")
        out.append(p)
        n += k
    md = "\n\n".join(out)
    md = _MATH_SPAN.sub(_fix_math_inner, md)
    md = _unprotect(md, store)
    md, k = _clean_chip_traces(md)
    return md, len(_MATH_SPAN.findall(md))


def _clean_chip_traces(md):
    r"""Remains of citation chips that Google stripped from the export: a space before the next punctuation
    ('occurred . In' -> 'occurred. In') and a literal '``' where the last chip of a paragraph sat.  Only outside
    code and math (inside math ' , ' is a lost thin space, handled by _fix_math_inner)."""
    store = []

    def keep(m):
        store.append(m.group(0))
        return f"\x01{len(store) - 1}\x01"  # no newline handling here: the surrounding blank lines must survive

    plain = re.sub(r"(?ms)^[ \t]*(`{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$|(`+)[^`\n]+\1|" + _MATH_SPAN.pattern, keep, md)
    plain = plain.replace("``", "")
    plain, k = re.subn(r"(?<=[^\s]) +([.,;:])(?=\s|$|[*_)])", r"\1", plain)
    return re.sub(r"\x01(\d+)\x01", lambda m: store[int(m.group(1))], plain), k


def find_holes(md):
    """'()' or '( )' left in prose (outside code and math) = a token Google dropped (typically a citation chip like [0,1])."""
    plain, store = _protect(md, extra=[_MATH_SPAN])
    return [plain[max(0, m.start() - 40):m.end() + 25].replace("\n", " ") for m in re.finditer(r"\(\s*\)", plain)]


def html_to_markdown(s):
    blocks = _render_blocks(parse_html(s))
    md = "\n\n".join(b for b in blocks if b.strip()).strip()
    return md.replace("$", "\\$")  # the export holds no $-math; bare $ are currency and must not pair up as math


def html_to_text_keep_nl(s):
    """Prompt text: Markdown inline rendering but line breaks preserved."""
    s = re.sub(r"</p>\s*$", "", s)
    text = _collect(parse_html(s).children, True)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ----------------------------------------------------------------------------------------------------------------------
# Takeout parsing
# ----------------------------------------------------------------------------------------------------------------------
def norm(s):
    return re.sub(r"\s+", " ", s).casefold().strip()


SEEN_TZ = set()


def parse_time(s):
    """'Nov 24, 2026, 10:57:26 AM CET' -> aware datetime (account zone = Europe/Berlin)."""
    s = s.replace("\u202f", " ").replace("\xa0", " ").strip()
    m = re.match(r"^([A-Za-z]{3}) (\d{1,2}), (\d{4}), (\d{1,2}):(\d{2}):(\d{2}) (AM|PM) ([A-Za-z]+)$", s)
    if not m:
        raise ValueError(f"unparseable timestamp: {s!r}")
    mon, day, year, hh, mm, ss, ampm, zone = m.groups()
    dt = datetime.strptime(f"{mon} {day} {year} {hh}:{mm}:{ss} {ampm}", "%b %d %Y %I:%M:%S %p")
    SEEN_TZ.add(zone)
    return dt.replace(tzinfo=TZ)  # Takeout prints the account's zone; assume it is the one given by --tz


def content_cell(c):
    m = re.search(
        r'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">(.*?)'
        r'</div><div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 mdl-typography--text-right">',
        c, re.S)
    return m.group(1) if m else ""


def split_pairs(body):
    i = body.find(P_MARK)
    if i < 0:
        return []
    parts = re.split("(" + re.escape(P_MARK) + "|" + re.escape(R_MARK) + ")", body[i:])
    out, cur = [], None
    for part in parts:
        if part == P_MARK:
            if cur and cur[1] is not None:
                out.append(tuple(cur))
            cur = ["", None]
        elif part == R_MARK:
            if cur:
                cur[1] = ""
        elif cur is not None:
            if cur[1] is None:
                cur[0] += part
            else:
                cur[1] += part
    if cur and cur[1] is not None:
        out.append(tuple(cur))
    return out


def parse_entries(path):
    if path.lower().endswith(".json"):
        return parse_entries_json(path), ""
    s = open(path, encoding="utf-8").read()
    raw_cells = re.split(r'<div class="outer-cell', s)[1:]
    entries = []
    for idx, c in enumerate(raw_cells):
        body = content_cell(c)
        q = re.search(r'(?:&amp;|[?&])q=([^&"]+)', body)
        from urllib.parse import unquote
        q = unquote(html_unescape(q.group(1))) if q else None
        href = re.search(r'Searched for\xa0<a href="([^"]*)"', body)
        href = html_unescape(href.group(1)) if href else None
        lt = re.search(r'Searched for\xa0<a href="[^"]*"[^>]*>(.*?)</a>', body, re.S)
        if lt:
            lt = html_unescape(re.sub(r"<[^>]+>", "", lt.group(1))).strip()
        else:  # no link: plain-text query (entries without saved thread content)
            lt = re.search(r'Searched for\xa0([^<]*)<br>', body)
            lt = lt.group(1).strip() if lt else None
        t = re.search(r"<br>([A-Z][a-z]{2} \d+, \d{4}, [^<]+?)<br>", body)
        pairs = split_pairs(body)
        entries.append(dict(idx=idx, time=parse_time(t.group(1)) if t else None, q=q, href=href, link_text=lt,
                            pairs=pairs, raw_len=len(c)))
    return entries, s


def parse_entries_json(path):
    """Takeout 'My Activity' in JSON format: one record per activity; safeHtmlItem[].html holds the same rendered
    thread HTML as the HTML export, but the timestamp is exact (ISO 8601, milliseconds) and nothing is scraped."""
    from urllib.parse import parse_qs, urlparse
    recs = json.load(open(path, encoding="utf-8"))
    entries = []
    for idx, r in enumerate(recs):
        body = "\n".join(it.get("html", "") for it in r.get("safeHtmlItem", []))
        href = r.get("titleUrl")
        q = parse_qs(urlparse(href).query).get("q", [None])[0] if href else None
        lt = re.sub(r"^Searched for\s+", "", re.sub(r"\s+", " ", r.get("title", "")).strip())
        t = r.get("time")
        tm = datetime.fromisoformat(t.replace("Z", "+00:00")) if t else None
        entries.append(dict(idx=idx, time=tm, q=q, href=href, link_text=lt or None, pairs=split_pairs(body),
                            raw_len=len(body)))
    return entries


def html_unescape(x):
    import html as _h
    return _h.unescape(x)


def collapse_duplicates(pairs):
    """Remove byte-identical consecutive pairs. Returns (distinct, removed, non_prefix)."""
    distinct, removed, non_prefix = [], 0, False
    for p in pairs:
        if distinct and p == distinct[-1]:
            removed += 1
            if len(distinct) > 1:
                non_prefix = True
        else:
            distinct.append(p)
    return distinct, removed, non_prefix


# ----------------------------------------------------------------------------------------------------------------------
# Thread assembly
# ----------------------------------------------------------------------------------------------------------------------
def build_threads(entries, src_path, src_sha):
    groups = {}
    order = []
    for e in entries:
        distinct, removed, non_prefix = collapse_duplicates(e["pairs"])
        e.update(distinct=distinct, dups=removed, non_prefix=non_prefix)
        if not distinct:
            continue
        key = norm(html_to_text_keep_nl(distinct[0][0]))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(e)

    threads = []
    for key in order:
        snaps = sorted(groups[key], key=lambda e: (e["time"] or datetime.min.replace(tzinfo=timezone.utc)))
        # primary = most turns; ties -> latest
        primary = max(snaps, key=lambda e: (len(e["distinct"]), e["time"] or 0))
        prim_prompts = [norm(html_to_text_keep_nl(p)) for p, _ in primary["distinct"]]
        merged, branched = [], []
        for s in snaps:
            if s is primary:
                merged.append(s)
                continue
            sp = [norm(html_to_text_keep_nl(p)) for p, _ in s["distinct"]]
            if sp == prim_prompts[:len(sp)]:
                merged.append(s)
            else:
                branched.append(s)
        threads.append(make_thread(primary, merged, key, src_path, src_sha, len(branched)))
        for s in branched:  # same opening question but a different conversation -> its own thread
            threads.append(make_thread(s, [s], key + "@" + s["time"].isoformat(), src_path, src_sha, 0, branch=True))

    # entries with no thread content ("Searched for ..." only) -> single user turn
    for e in entries:
        if e["distinct"] or not e["link_text"]:
            continue
        threads.append(make_thread(e, [e], norm(e["link_text"]) + "@query@" + (e["time"] or datetime.min.replace(tzinfo=timezone.utc)).isoformat(),
                                   src_path, src_sha, 0, empty=True))
    return threads


def make_thread(primary, merged, key, src_path, src_sha, n_branched, branch=False, empty=False):
    snaps = sorted(merged, key=lambda e: e["time"])
    earliest = snaps[0]["time"]
    sid = str(uuid.uuid5(NS, f"google-ai-mode:{key}"))
    turns = []
    if empty:
        turns.append(dict(role="user", text=html_to_text_keep_nl(primary["link_text"]), ts=earliest, html_len=0))
    else:
        for j, (p_html, r_html) in enumerate(primary["distinct"]):
            # timestamp = time of the earliest snapshot that already contained this turn
            src = next((s for s in snaps if len(s["distinct"]) > j), primary)
            ts = (src["time"] or earliest) + timedelta(seconds=j)
            md, n_math = restore_math(html_to_markdown(r_html))
            turns.append(dict(role="user", text=html_to_text_keep_nl(p_html), ts=ts, html_len=len(p_html)))
            turns.append(dict(role="assistant", text=md, ts=ts + timedelta(seconds=1), html_len=len(r_html), math=n_math,
                              holes=find_holes(md)))
    title = (turns[0]["text"].split("\n")[0] if turns else key).strip()
    if len(title) > 80:
        title = title[:77].rstrip() + "..."
    n_user = sum(1 for t in turns if t["role"] == "user")
    return dict(
        id=sid, key=key, title=title, created=earliest, turns=turns, empty=empty, branch=branch,
        n_user=n_user, n_assistant=len(turns) - n_user,
        capped=any(len(s["pairs"]) >= PAIR_CAP for s in snaps),
        non_prefix=any(s["non_prefix"] for s in snaps),
        dups_removed=sum(s["dups"] for s in snaps),
        snapshots=[dict(entry=s["idx"], time=s["time"], query=s["link_text"], href=s["href"], pairs=len(s["pairs"]),
                        distinct=len(s["distinct"])) for s in snaps],
        n_branched=n_branched, src=os.path.basename(src_path), src_sha=src_sha,
        ts_approximate=not src_path.lower().endswith(".json"),
        chars=sum(len(t["text"]) for t in turns), math_spans=sum(t.get("math", 0) for t in turns),
        holes=[h for t in turns for h in t.get("holes", [])], patches_applied=[],
    )


# ----------------------------------------------------------------------------------------------------------------------
# Pi session emission
# ----------------------------------------------------------------------------------------------------------------------
def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%f")[:-3] + "Z"


def iso_ms(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def emit_session(th, imported_at):
    sid = th["id"]
    lines = [json.dumps({"type": "session", "version": 3, "id": sid, "timestamp": iso_ms(th["created"]), "cwd": PI_CWD},
                        ensure_ascii=False)]
    parent = None
    n = 0

    def entry_id():
        nonlocal n
        n += 1
        return hashlib.sha1(f"{sid}:{n}".encode()).hexdigest()[:8]

    def add(obj):
        nonlocal parent
        obj = dict(obj)
        obj["id"] = entry_id()
        obj["parentId"] = parent
        parent = obj["id"]
        lines.append(json.dumps(obj, ensure_ascii=False))

    add({"type": "session_info", "timestamp": iso_ms(th["created"]), "name": th["title"]})
    add({"type": "custom", "timestamp": iso_ms(th["created"]), "customType": "google-ai-mode.import",
         "data": {"importer": "ai-mode-to-pi.py", "version": TOOL_VERSION, "importedAt": imported_at,
                  "source": th["src"], "sourceSha256": th["src_sha"], "threadKey": th["key"],
                  "snapshots": [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in s.items()} for s in th["snapshots"]],
                  "duplicatesRemoved": th["dups_removed"], "possiblyTruncatedAt100Pairs": th["capped"],
                  "timestampsApproximate": th["ts_approximate"], "suspectedHoles": th["holes"],
                  "patchesApplied": th["patches_applied"]}})
    zero_usage = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0,
                  "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}}
    for t in th["turns"]:
        ts = iso_ms(t["ts"])
        if t["role"] == "user":
            add({"type": "message", "timestamp": ts, "message": {"role": "user", "content": t["text"], "timestamp": int(t["ts"].timestamp() * 1000)}})
        else:
            add({"type": "message", "timestamp": ts,
                 "message": {"role": "assistant", "content": [{"type": "text", "text": t["text"]}], "api": API,
                             "provider": PROVIDER, "model": MODEL, "usage": zero_usage, "stopReason": "stop",
                             "timestamp": int(t["ts"].timestamp() * 1000)}})
    return "\n".join(lines) + "\n"


def filename_for(th):
    return f"{iso(th['created'])}_{th['id']}.jsonl"


KATEX_DIR = os.environ.get("KATEX_DIR") or os.path.expanduser("~/.cache/ai-mode-to-pi/node_modules/katex")


def katex_demote(threads):
    """Render every math span with pi-web's KaTeX; spans that would show as a red error go back to plain text."""
    if not os.path.isdir(KATEX_DIR):
        print("WARNING: KaTeX not installed at", KATEX_DIR, "-> math validation skipped", file=sys.stderr)
        return None
    spans = set()
    for th in threads:
        for t in th["turns"]:
            if t["role"] == "assistant":
                spans.update(_MATH_SPAN.findall(t["text"]))
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "in.json"), os.path.join(d, "out.json")
        json.dump(sorted(spans), open(src, "w"), ensure_ascii=False)
        r = subprocess.run(["node", os.path.join(HERE, "katex-check.js"), src, dst], capture_output=True, text=True)
        if r.returncode == 2 or not os.path.exists(dst):
            print("WARNING: KaTeX check unavailable -> skipped", file=sys.stderr)
            return None
        failing = set(json.load(open(dst)))
        print(r.stderr.strip())
    for span in sorted(failing)[:10]:
        print("  demoted (KaTeX error):", span[:140].replace("\n", " "))
    demoted = 0
    for th in threads:
        th["math_demoted"] = 0
        for t in th["turns"]:
            if t["role"] != "assistant":
                continue
            for span in failing:
                if span in t["text"]:
                    inner = span[2:-2] if span.startswith("$$") else span[1:-1]
                    t["text"] = t["text"].replace(span, inner)
                    th["math_demoted"] += 1
                    demoted += 1
    return demoted


def apply_patches(threads, path):
    """Manual repairs for tokens Google dropped (see patches.example.json). 'old' must occur exactly once in a turn."""
    patches = json.load(open(path, encoding="utf-8"))
    n_ok = n_missed = 0
    for p in patches:
        rx = re.compile(p["thread"], re.I)
        hit = False
        for th in threads:
            if not (rx.search(th["title"]) or rx.search(th["key"])):
                continue
            for t in th["turns"]:
                if t["role"] != "assistant" or p["old"] not in t["text"]:
                    continue
                k = t["text"].count(p["old"])
                if k != 1:
                    print(f"WARNING: patch {p['thread']!r}: 'old' occurs {k}x in one turn -> not applied", file=sys.stderr)
                    continue
                t["text"] = t["text"].replace(p["old"], p["new"])
                th["patches_applied"].append({k: p[k] for k in ("thread", "old", "new") if k in p} | {"note": p.get("note", "")})
                hit = True
        n_ok += hit
        n_missed += not hit
        if not hit:
            print(f"WARNING: patch for {p['thread']!r} did not match any turn -> not applied", file=sys.stderr)
    print(f"patches: {n_ok} applied, {n_missed} not matched ({os.path.basename(path)})")


def validate(text):
    lines = text.splitlines()
    first = json.loads(lines[0])
    problems = []
    if first.get("type") != "session" or first.get("version") != 3:
        problems.append("bad header")
    ids, parent, n_user, n_asst = set(), None, 0, 0
    for ln in lines[1:]:
        e = json.loads(ln)
        if "id" not in e or "parentId" not in e or "timestamp" not in e:
            problems.append(f"entry missing id/parentId/timestamp: {e.get('type')}")
        if e.get("parentId") != parent:
            problems.append(f"non-linear chain at {e.get('id')}")
        if e["id"] in ids:
            problems.append(f"duplicate id {e['id']}")
        ids.add(e["id"])
        parent = e["id"]
        role = e.get("message", {}).get("role")
        n_user += role == "user"
        n_asst += role == "assistant"
    return problems, n_user, n_asst


# ----------------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=DEFAULT_SRC,
                    help="Takeout 'My Activity/AI Mode' file: .json (preferred, exact timestamps) or .html "
                         "(default: unpacked/Takeout/My Activity/AI Mode/MyActivity.html)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="folder for dry-run output and manifest.csv (default: ./out)")
    ap.add_argument("--cwd", default=os.getcwd(),
                    help="project folder the sessions should belong to (pi-web groups sessions by it); default: current dir")
    ap.add_argument("--tz", default=None, help="IANA time zone of the Takeout timestamps (default: this machine's zone)")
    ap.add_argument("--match", help="only threads whose text matches this (case-insensitive regex)")
    ap.add_argument("--install", action="store_true", help="write into Pi's sessions folder of --cwd instead of --out")
    ap.add_argument("--include-empty", action="store_true",
                    help="also convert 'Searched for' items that have no thread content (skipped by default)")
    ap.add_argument("--dump", action="store_true", help="print the converted Markdown of each selected thread")
    ap.add_argument("--limit", type=int, help="only the first N selected threads (for the pilot)")
    ap.add_argument("--patches", help="JSON file with manual repairs for tokens Google dropped (see patches.example.json)")
    args = ap.parse_args()
    global TZ, PI_SESSIONS, PI_CWD
    TZ = ZoneInfo(args.tz) if args.tz else datetime.now().astimezone().tzinfo
    PI_CWD = os.path.abspath(os.path.expanduser(args.cwd))
    PI_SESSIONS = pi_session_dir(PI_CWD)

    src = os.path.abspath(args.src)
    src_sha = hashlib.sha256(open(src, "rb").read()).hexdigest()
    entries, _ = parse_entries(src)
    threads = build_threads(entries, src, src_sha)
    imported_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    sel = threads
    if args.match:
        rx = re.compile(args.match, re.I)
        sel = [t for t in sel if rx.search(t["title"]) or any(rx.search(x["text"]) for x in t["turns"])]
    if not args.include_empty:
        sel = [t for t in sel if not t["empty"]]
    if args.limit:
        sel = sel[:args.limit]
    demoted = katex_demote(sel)
    if demoted is not None:
        print(f"KaTeX validation: {demoted} span(s) demoted to plain text")
    if args.patches:
        apply_patches(sel, args.patches)
    for th in sel:  # holes are reported on the final text
        for t in th["turns"]:
            if t["role"] == "assistant":
                t["holes"] = find_holes(t["text"])
        th["holes"] = [h for t in th["turns"] for h in t.get("holes", [])]

    out_dir = PI_SESSIONS if args.install else os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = os.path.join(args.out, "manifest-install.csv" if args.install else "manifest.csv")
    os.makedirs(args.out, exist_ok=True)

    rows, total_problems = [], []
    for th in sel:
        text = emit_session(th, imported_at)
        problems, nu, na = validate(text)
        if nu != th["n_user"] or na != th["n_assistant"]:
            problems.append("turn count mismatch after validation")
        fn = filename_for(th)
        if args.install:  # same session id, older file name (e.g. imported from the HTML export: no milliseconds)
            for old in glob.glob(os.path.join(out_dir, f"*_{th['id']}.jsonl")):
                if os.path.basename(old) != fn:
                    os.remove(old)
        with open(os.path.join(out_dir, fn), "w", encoding="utf-8") as f:
            f.write(text)
        total_problems += [(fn, p) for p in problems]
        rows.append(dict(file=fn, id=th["id"], title=th["title"], created=iso_ms(th["created"]), user_turns=nu,
                         assistant_turns=na, chars=th["chars"], snapshots=len(th["snapshots"]),
                         dups_removed=th["dups_removed"], capped_possibly_truncated=th["capped"], math_spans=th["math_spans"],
                         math_demoted=th.get("math_demoted", ""), suspected_holes=len(th["holes"]),
                         patches=len(th["patches_applied"]),
                         no_response=th["empty"], branch=th["branch"], non_prefix_dups=th["non_prefix"],
                         bytes=len(text.encode()), problems="; ".join(problems)))
        if args.dump:
            print("=" * 100)
            print(f"# {th['title']}   [{th['id']}]  created {iso_ms(th['created'])}  turns {nu}u/{na}a")
            for t in th["turns"]:
                print("-" * 100)
                print(("USER: " if t["role"] == "user" else "ASSISTANT: ") + t["text"])

    if rows:
        with open(manifest_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    print(f"source: {src}")
    print(f"entries: {len(entries)}   threads: {len(threads)}   selected: {len(sel)}")
    print(f"output: {out_dir}")
    if SEEN_TZ:
        print(f"time zone: {TZ.key if hasattr(TZ, 'key') else TZ}  (abbreviations in export: {', '.join(sorted(SEEN_TZ))})")
    holes = [(th["title"], h) for th in sel for h in th["holes"]]
    if holes:
        print(f"SUSPECTED HOLES ({len(holes)}) -- '()' left in prose = a token Google dropped (compare with AI Mode in the browser):")
        for title, h in holes[:40]:
            print(f"   {title[:40]!r}: ...{h}...")
    print(f"manifest: {manifest_path}")
    for r in rows:
        flags = (" [CAPPED@100]" if r["capped_possibly_truncated"] else "") + (" [no response]" if r["no_response"] else "") \
                + (" [branch]" if r["branch"] else "") + (" [non-prefix dups]" if r["non_prefix_dups"] else "")
        print(f"  {r['file']}  {r['user_turns']:3d}u/{r['assistant_turns']:<3d}a  {r['chars']:7d} chars  "
              f"snapshots={r['snapshots']} dups={r['dups_removed']:3d}  {r['title'][:50]!r}{flags}")
    if total_problems:
        print("\nVALIDATION PROBLEMS:")
        for fn, p in total_problems:
            print("  ", fn, p)
        sys.exit(1)
    print("\nvalidation: OK (header, linear id chain, unique ids, turn counts)")


if __name__ == "__main__":
    main()
