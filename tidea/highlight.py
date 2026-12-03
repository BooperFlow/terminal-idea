"""Incremental Java lexer for syntax highlighting."""
import re
from functools import lru_cache

from . import asm, markup

KEYWORDS = frozenset('''abstract assert boolean break byte case catch char class const continue default do double
else enum extends final finally float for goto if implements import instanceof int interface long native new package
private protected public return short static strictfp super switch synchronized this throw throws transient try void
volatile while var record yield sealed permits true false null'''.split())
PRIMITIVES = frozenset('boolean byte char short int long float double void var'.split())
NOT_DECL_PREV = frozenset('new return throw else case yield assert'.split())

NORMAL, COMMENT, DOC, TEXTBLOCK, PY_SQ3, PY_DQ3 = 0, 1, 2, 3, 4, 5
# Rust multi-line states: RS_STR (normal string), RS_RAW + n (raw string with n '#'), RS_CMT + depth (nested /* */)
RS_STR, RS_RAW, RS_CMT = 10, 100, 200

_NUM = re.compile(r'0[xX][0-9a-fA-F_]+[lL]?|0[bB][01_]+[lL]?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[fFdDlL]?')
_IDENT = re.compile(r'(?:[^\W\d]|\$)[\w$]*')  # Unicode letters: Cyrillic identifiers


def tokenize(line, state, lang='java'):
    """Return ([(start, end, kind)], end_state). The list is shared between callers: do not change it."""
    if len(line) > 400:                  # remembering every version of a huge line would cost too much memory
        return tokenize_line(line, state, lang)
    return _tokenize_cached(line, state, lang)


def tokenize_line(line, state, lang='java'):
    if lang == 'python':
        return tokenize_py(line, state)
    if lang in ('c', 'cpp'):
        return tokenize_c(line, state, lang == 'cpp')
    if lang == 'rust':
        return tokenize_rust(line, state)
    if lang in CLIKE:
        return tokenize_clike(line, state, lang)
    if lang in ('asm', 'gas'):
        return asm.tokenize(line, state, lang == 'gas')
    if lang in markup.TOKENIZERS:
        return markup.tokenize(line, state, lang)
    return tokenize_java(line, state)


# an edit changes one line; the others keep their tokens
_tokenize_cached = lru_cache(maxsize=40000)(tokenize_line)


def tokenize_java(line, state):
    toks = []
    n = len(line)
    i = 0
    if state in (COMMENT, DOC):
        j = line.find('*/')
        kind = 'doc' if state == DOC else 'comment'
        if j < 0:
            return [(0, n, kind)], state
        toks.append((0, j + 2, kind))
        i = j + 2
        state = NORMAL
    elif state == TEXTBLOCK:
        j = _find_tb_end(line, 0)
        if j < 0:
            return [(0, n, 'string')], state
        toks.append((0, j + 3, 'string'))
        i = j + 3
        state = NORMAL
    prev = None  # (kind, text) of previous significant token
    while i < n:
        c = line[i]
        if c == ' ' or c == '\t':
            i += 1
            continue
        if c == '/' and i + 1 < n:
            nx = line[i + 1]
            if nx == '/':
                toks.append((i, n, 'comment'))
                break
            if nx == '*':
                is_doc = line.startswith('/**', i) and not line.startswith('/**/', i)
                j = line.find('*/', i + 2)
                kind = 'doc' if is_doc else 'comment'
                if j < 0:
                    toks.append((i, n, kind))
                    return toks, DOC if is_doc else COMMENT
                toks.append((i, j + 2, kind))
                i = j + 2
                continue
        if c == '"':
            if line.startswith('"""', i):
                j = _find_tb_end(line, i + 3)
                if j < 0:
                    toks.append((i, n, 'string'))
                    return toks, TEXTBLOCK
                toks.append((i, j + 3, 'string'))
                i = j + 3
                prev = ('string', '')
                continue
            i = _string(line, i, '"', toks)
            prev = ('string', '')
            continue
        if c == "'":
            i = _string(line, i, "'", toks)
            prev = ('string', '')
            continue
        if c.isdigit() or (c == '.' and i + 1 < n and line[i + 1].isdigit()):
            m = _NUM.match(line, i)
            e = m.end() if m and m.end() > i else i + 1
            toks.append((i, e, 'number'))
            prev = ('number', line[i:e])
            i = e
            continue
        if c == '@' and i + 1 < n and (line[i + 1].isalpha() or line[i + 1] == '_'):
            m = _IDENT.match(line, i + 1)
            e = m.end()
            while e < n - 1 and line[e] == '.' and (line[e + 1].isalpha()):
                e = _IDENT.match(line, e + 1).end()
            toks.append((i, e, 'annotation'))
            i = e
            prev = ('annotation', '')
            continue
        m = _IDENT.match(line, i)
        if m:
            w = m.group()
            e = m.end()
            if w in KEYWORDS:
                kind = 'keyword'
            else:
                k = e
                while k < n and line[k] in ' \t':
                    k += 1
                if k < n and line[k] == '(':
                    if prev and ((prev[0] == 'ident' and prev[1] not in NOT_DECL_PREV) or
                                 (prev[0] == 'keyword' and prev[1] in PRIMITIVES) or prev[1] in ('>', ']')):
                        kind = 'method_decl'
                    else:
                        kind = 'call'
                elif len(w) > 1 and w.isupper():
                    kind = 'constant'
                elif i >= 5 and line[i - 5:i] == 'this.':
                    kind = 'field'
                else:
                    kind = 'ident'
            toks.append((i, e, kind))
            prev = ('keyword' if kind == 'keyword' else 'ident', w)
            i = e
            continue
        if c in ';,':
            toks.append((i, i + 1, 'punct'))
        else:
            toks.append((i, i + 1, 'op'))
        prev = ('op', c)
        i += 1
    return toks, state


def _find_tb_end(line, start):
    j = start
    while True:
        j = line.find('"""', j)
        if j < 0:
            return -1
        bs = 0
        k = j - 1
        while k >= 0 and line[k] == '\\':
            bs += 1
            k -= 1
        if bs % 2 == 0:
            return j
        j += 1


def _string(line, i, q, toks):
    n = len(line)
    j = i + 1
    seg = i
    while j < n:
        c = line[j]
        if c == '\\':
            if j > seg:
                toks.append((seg, j, 'string'))
            e = min(n, j + 2)
            if line.startswith('\\u', j):
                e = min(n, j + 6)
            toks.append((j, e, 'escape'))
            j = e
            seg = j
            continue
        if c == q:
            j += 1
            break
        j += 1
    if j > seg:
        toks.append((seg, j, 'string'))
    return j


_C_NUM = re.compile(r"0[xX][0-9a-fA-F']+[uUlL]*|0[bB][01']+[uUlL]*|(?:\d[\d']*\.?[\d']*|\.\d[\d']*)(?:[eE][+-]?\d+)?[fFlLuU]*")
_PY_NUM = re.compile(r'0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[jJ]?')
_PY_STR_PREFIX = re.compile(r'(?i)(rb|br|fr|rf|r|b|f|u)?(\'\'\'|"""|\'|")')


def tokenize_c(line, state, cpp):
    from .languages import C_KEYWORDS, CPP_KEYWORDS
    kws = CPP_KEYWORDS if cpp else C_KEYWORDS
    toks = []
    n = len(line)
    i = 0
    if state == COMMENT:
        j = line.find('*/')
        if j < 0:
            return [(0, n, 'comment')], COMMENT
        toks.append((0, j + 2, 'comment'))
        i = j + 2
    stripped = line.lstrip()
    if i == 0 and stripped.startswith('#'):
        s0 = n - len(stripped)
        m = re.match(r'#\s*\w*', stripped)
        e = s0 + m.end()
        toks.append((s0, e, 'annotation'))
        i = e
        inc = re.match(r'\s*(<[^>]*>)', line[i:])
        if 'include' in m.group() and inc:
            toks.append((i + inc.start(1), i + inc.end(1), 'string'))
            i += inc.end()
    prev = None
    while i < n:
        c = line[i]
        if c in ' \t':
            i += 1
            continue
        if line.startswith('//', i):
            toks.append((i, n, 'comment'))
            break
        if line.startswith('/*', i):
            j = line.find('*/', i + 2)
            kind = 'doc' if line.startswith('/**', i) else 'comment'
            if j < 0:
                toks.append((i, n, kind))
                return toks, COMMENT
            toks.append((i, j + 2, kind))
            i = j + 2
            continue
        rm = re.match(r'(?:u8|[uUL])?R"([^(\s]{0,16})\(', line[i:]) if cpp and c in 'uUL R' else None
        if rm:
            end = line.find(')' + rm.group(1) + '"', i + rm.end())
            e = n if end < 0 else end + len(rm.group(1)) + 2
            toks.append((i, e, 'string'))
            i = e
            prev = ('string', '')
            continue
        if c in '"\'' or (c in 'uUL' and i + 1 < n and line[i + 1] in '"\'') or line.startswith('u8"', i):
            k = i
            while line[k] not in '"\'':
                k += 1
            if k > i:
                toks.append((i, k, 'keyword'))
            i = _string(line, k, line[k], toks)
            prev = ('string', '')
            continue
        if c.isdigit() or (c == '.' and i + 1 < n and line[i + 1].isdigit()):
            m = _C_NUM.match(line, i)
            e = m.end() if m and m.end() > i else i + 1
            toks.append((i, e, 'number'))
            i = e
            prev = ('number', '')
            continue
        m = _IDENT.match(line, i)
        if m:
            w, e = m.group(), m.end()
            if w in kws:
                kind = 'keyword'
            else:
                k = e
                while k < n and line[k] in ' \t':
                    k += 1
                if k < n and line[k] == '(':
                    decl = prev and (prev[0] in ('ident', 'keyword') and prev[1] not in ('return', 'else', 'case', 'new', 'delete', 'sizeof')
                                     or prev[1] in ('*', '&', '>', '::') and False)
                    kind = 'method_decl' if decl and line[:i].strip() and not line[:i].rstrip().endswith(('=', '(', ',', 'return')) else 'call'
                elif len(w) > 1 and w.isupper():
                    kind = 'constant'
                else:
                    kind = 'ident'
            toks.append((i, e, kind))
            prev = ('keyword' if kind == 'keyword' else 'ident', w)
            i = e
            continue
        toks.append((i, i + 1, 'punct' if c in ';,' else 'op'))
        prev = ('op', c)
        i += 1
    return toks, NORMAL


def tokenize_py(line, state):
    from .languages import PY_KEYWORDS, PY_BUILTINS
    toks = []
    n = len(line)
    i = 0
    if state in (PY_SQ3, PY_DQ3):
        q = "\'\'\'" if state == PY_SQ3 else '"""'
        j = line.find(q)
        if j < 0:
            return [(0, n, 'string')], state
        toks.append((0, j + 3, 'string'))
        i = j + 3
    prev = None
    while i < n:
        c = line[i]
        if c in ' \t':
            i += 1
            continue
        if c == '#':
            toks.append((i, n, 'comment'))
            break
        sm = _PY_STR_PREFIX.match(line, i) if (c in '\'"' or c.isalpha()) else None
        if sm and (c in '\'"' or sm.group(1)):
            q = sm.group(2)
            start = i
            j = sm.end()
            if len(q) == 3:
                k = line.find(q, j)
                if k < 0:
                    toks.append((start, n, 'doc' if prev is None and not sm.group(1) else 'string'))
                    return toks, PY_SQ3 if q == "\'\'\'" else PY_DQ3
                toks.append((start, k + 3, 'doc' if prev is None and not sm.group(1) else 'string'))
                i = k + 3
            else:
                if sm.group(1):
                    toks.append((start, sm.start(2), 'keyword'))
                i = _string(line, sm.start(2), q, toks)
            prev = ('string', '')
            continue
        if c.isdigit() or (c == '.' and i + 1 < n and line[i + 1].isdigit()):
            m = _PY_NUM.match(line, i)
            e = m.end() if m and m.end() > i else i + 1
            toks.append((i, e, 'number'))
            i = e
            prev = ('number', '')
            continue
        if c == '@' and (prev is None) and i + 1 < n and (line[i + 1].isalpha() or line[i + 1] == '_'):
            m = re.match(r'@[\w.]+', line[i:])
            toks.append((i, i + m.end(), 'annotation'))
            i += m.end()
            prev = ('annotation', '')
            continue
        m = _IDENT.match(line, i)
        if m:
            w, e = m.group(), m.end()
            if prev and prev[1] in ('def', 'class'):
                kind = 'method_decl'
            elif w in PY_KEYWORDS:
                kind = 'keyword'
            elif w in ('self', 'cls'):
                kind = 'self'
            elif w in PY_BUILTINS and not (prev and prev[1] == '.'):
                kind = 'builtin'
            elif len(w) > 1 and w.isupper():
                kind = 'constant'
            else:
                k = e
                while k < n and line[k] in ' \t':
                    k += 1
                kind = 'call' if k < n and line[k] == '(' else 'ident'
            toks.append((i, e, kind))
            prev = ('keyword' if kind == 'keyword' else 'ident', w)
            i = e
            continue
        toks.append((i, i + 1, 'op'))
        prev = ('op', c)
        i += 1
    return toks, NORMAL


class Highlighter:
    """Caches lexer state at the start of each line; buffers call invalidate(row) on edits."""

    def __init__(self, buf):
        self.buf = buf
        self.states = [NORMAL]
        self.cache = {}

    @property
    def lang(self):
        lang = getattr(self.buf, 'lang', None) or getattr(self.buf, 'syntax', None) or 'java'
        return 'gas' if lang == 'asm' and asm.is_gas(self.buf.path) else lang

    def invalidate(self, row):
        if row + 1 < len(self.states):
            del self.states[row + 1:]
        for k in [k for k in self.cache if k >= row]:
            del self.cache[k]

    def state_at(self, row):
        lines = self.buf.lines
        while len(self.states) <= row and len(self.states) <= len(lines):
            r = len(self.states) - 1
            _, st = tokenize(lines[r], self.states[r], self.lang)
            self.states.append(st)
        return self.states[min(row, len(self.states) - 1)]

    def tokens(self, row):
        hit = self.cache.get(row)
        line = self.buf.lines[row]
        if hit is not None and hit[0] == line:
            return hit[1]
        toks, _ = tokenize(line, self.state_at(row), self.lang)
        if len(self.cache) > 4000:
            self.cache.clear()
        self.cache[row] = (line, toks)
        return toks

    def kind_at(self, row, col):
        """Token kind covering (row, col) – used to suppress completion in strings/comments."""
        line = self.buf.lines[row]
        for s, e, k in self.tokens(row):
            if k in ('comment', 'doc') and (s < col <= e or (s == 0 and col == 0 and self.state_at(row) != NORMAL)):
                return k
            if k in ('string', 'escape') and s < col:
                closed = e - s >= 2 and line[e - 1] in '"\''
                if col < e or (col == e and not closed):
                    return 'string'
        return None


_RS_NUM = re.compile(r'0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|\d[\d_]*(?:\.(?!\.)[\d_]*)?(?:[eE][+-]?\d+)?')
_RS_SUFFIX = re.compile(r'(?:[iu](?:8|16|32|64|128|size)|f32|f64)')
_RS_TYPES = frozenset('i8 i16 i32 i64 i128 isize u8 u16 u32 u64 u128 usize f32 f64 bool char str Self'.split())


def _rs_string_body(line, i, toks):
    """Scan a normal "..." body starting at i (after the quote). Returns (end, closed)."""
    n = len(line)
    seg = j = i
    while j < n:
        c = line[j]
        if c == '\\':
            if j > seg:
                toks.append((seg, j, 'string'))
            e = min(n, j + 2)
            if line.startswith('\\u{', j):
                k = line.find('}', j)
                e = k + 1 if k > 0 else e
            elif line.startswith('\\x', j):
                e = min(n, j + 4)
            toks.append((j, e, 'escape'))
            j = seg = e
            continue
        if c == '"':
            toks.append((seg, j + 1, 'string'))
            return j + 1, True
        j += 1
    if n > seg:
        toks.append((seg, n, 'string'))
    return n, False


def tokenize_rust(line, state):
    from .languages import RUST_KEYWORDS
    toks = []
    n = len(line)
    i = 0
    if state >= RS_CMT:
        depth = state - RS_CMT
        j = 0
        while j < n and depth:
            if line.startswith('/*', j):
                depth += 1
                j += 2
            elif line.startswith('*/', j):
                depth -= 1
                j += 2
            else:
                j += 1
        toks.append((0, j, 'comment'))
        if depth:
            return toks, RS_CMT + depth
        i = j
    elif state >= RS_RAW:
        close = '"' + '#' * (state - RS_RAW)
        j = line.find(close)
        if j < 0:
            return [(0, n, 'string')], state
        toks.append((0, j + len(close), 'string'))
        i = j + len(close)
    elif state == RS_STR:
        i, closed = _rs_string_body(line, 0, toks)
        if not closed:
            return toks, RS_STR
    prev = None
    while i < n:
        c = line[i]
        if c in ' \t':
            i += 1
            continue
        if line.startswith('//', i):
            toks.append((i, n, 'doc' if line.startswith(('///', '//!'), i) else 'comment'))
            break
        if line.startswith('/*', i):
            depth, j = 1, i + 2
            while j < n and depth:
                if line.startswith('/*', j):
                    depth += 1
                    j += 2
                elif line.startswith('*/', j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            toks.append((i, j, 'doc' if line.startswith('/**', i) else 'comment'))
            if depth:
                return toks, RS_CMT + depth
            i = j
            continue
        if c == '#' and (line.startswith('#[', i) or line.startswith('#![', i)):
            depth, j = 0, i
            while j < n:
                if line[j] == '[':
                    depth += 1
                elif line[j] == ']':
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
                j += 1
            toks.append((i, j, 'annotation'))
            i = j
            continue
        rm = re.match(r'b?r(#*)"', line[i:]) if c in 'br' else None
        if rm:
            hashes = rm.group(1)
            close = '"' + hashes
            j = line.find(close, i + rm.end())
            if j < 0:
                toks.append((i, n, 'string'))
                return toks, RS_RAW + len(hashes)
            toks.append((i, j + len(close), 'string'))
            i = j + len(close)
            prev = ('string', '')
            continue
        if c == '"' or (c in 'bc' and line.startswith('"', i + 1)):
            if c != '"':
                toks.append((i, i + 1, 'keyword'))
                i += 1
            toks.append((i, i + 1, 'string'))
            i, closed = _rs_string_body(line, i + 1, toks)
            if not closed:
                return toks, RS_STR
            prev = ('string', '')
            continue
        if c == "'" or (c == 'b' and line.startswith("'", i + 1)):
            k = i + (2 if c == 'b' else 1)
            m = re.match(r"(?:\\(?:u\{[0-9a-fA-F]+\}|x[0-9a-fA-F]{2}|.)|[^\\'])'", line[k:])
            if m:
                toks.append((i, k + m.end(), 'string'))
                i = k + m.end()
                prev = ('string', '')
                continue
            lm = _IDENT.match(line, i + 1) if c == "'" else None
            if lm:          # lifetime / loop label
                toks.append((i, lm.end(), 'constant'))
                i = lm.end()
                continue
        if c.isdigit():
            m = _RS_NUM.match(line, i)
            e = m.end() if m and m.end() > i else i + 1
            sm = _RS_SUFFIX.match(line, e)
            if sm:
                e = sm.end()
            toks.append((i, e, 'number'))
            i = e
            prev = ('number', '')
            continue
        m = _IDENT.match(line, i)
        if m:
            w, e = m.group(), m.end()
            if line.startswith('r#', i) and m.end() == i + 1:
                pass
            if e < n and line[e] == '!' and not line.startswith('!=', e) and w not in RUST_KEYWORDS:
                toks.append((i, e + 1, 'builtin'))
                i = e + 1
                prev = ('ident', w)
                continue
            if w in RUST_KEYWORDS:
                kind = 'keyword'
            elif prev and prev[1] == 'fn':
                kind = 'method_decl'
            else:
                k = e
                while k < n and line[k] in ' \t':
                    k += 1
                if k < n and line[k] == '(' or line.startswith('::<', k):
                    kind = 'call'
                elif len(w) > 1 and w.isupper():
                    kind = 'constant'
                elif w[0].isupper():
                    kind = 'builtin' if w in ('Some', 'None', 'Ok', 'Err') else 'ident'
                else:
                    kind = 'ident'
            toks.append((i, e, kind))
            prev = ('keyword' if kind == 'keyword' else 'ident', w)
            i = e
            continue
        toks.append((i, i + 1, 'punct' if c in ';,' else 'op'))
        prev = ('op', c)
        i += 1
    return toks, NORMAL


# ---------------------------------------------------------------- Go, JavaScript, TypeScript, Kotlin
BACKTICK, KT_RAW = 6, 7
CLIKE = ('go', 'javascript', 'typescript', 'kotlin')
_CL_NUM = re.compile(r'0[xX][0-9a-fA-F_]+[nLuU]*|0[bB][01_]+[nL]*|0[oO][0-7_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[nLfFuUi]*')
_CL_WORDS = {}


def _clike_words(lang):
    w = _CL_WORDS.get(lang)
    if w is None:
        from . import languages as L
        kw = {'go': L.GO_KEYWORDS, 'javascript': L.JS_KEYWORDS, 'typescript': L.TS_KEYWORDS, 'kotlin': L.KOTLIN_KEYWORDS}[lang]
        types = {'go': L.GO_TYPES, 'kotlin': L.KOTLIN_TYPES}.get(lang, frozenset())
        decl = {'go': ('func',), 'javascript': ('function',), 'typescript': ('function',), 'kotlin': ('fun',)}[lang]
        w = _CL_WORDS[lang] = (kw, types, decl)
    return w


def tokenize_clike(line, state, lang):
    toks = []
    n = len(line)
    i = 0
    if state == COMMENT:
        j = line.find('*/')
        if j < 0:
            return [(0, n, 'comment')], COMMENT
        toks.append((0, j + 2, 'comment'))
        i = j + 2
        state = NORMAL
    elif state == BACKTICK:
        j = _find_unescaped(line, 0, '`', lang != 'go')
        if j < 0:
            return [(0, n, 'string')], BACKTICK
        toks.append((0, j + 1, 'string'))
        i = j + 1
        state = NORMAL
    elif state == KT_RAW:
        j = line.find('"""')
        if j < 0:
            return [(0, n, 'string')], KT_RAW
        toks.append((0, j + 3, 'string'))
        i = j + 3
        state = NORMAL
    kw, types, decl = _clike_words(lang)
    prev = None
    while i < n:
        c = line[i]
        if c in ' \t':
            i += 1
            continue
        if c == '/' and i + 1 < n and line[i + 1] == '/':
            toks.append((i, n, 'comment'))
            break
        if c == '/' and i + 1 < n and line[i + 1] == '*':
            j = line.find('*/', i + 2)
            kind = 'doc' if line.startswith('/**', i) else 'comment'
            if j < 0:
                toks.append((i, n, kind))
                return toks, COMMENT
            toks.append((i, j + 2, kind))
            i = j + 2
            continue
        if c == '`' and lang != 'kotlin':
            j = _find_unescaped(line, i + 1, '`', lang != 'go')
            if j < 0:
                toks.append((i, n, 'string'))
                return toks, BACKTICK
            toks.append((i, j + 1, 'string'))
            i = j + 1
            prev = ('string', '')
            continue
        if c == '"' and lang == 'kotlin' and line.startswith('"""', i):
            j = line.find('"""', i + 3)
            if j < 0:
                toks.append((i, n, 'string'))
                return toks, KT_RAW
            toks.append((i, j + 3, 'string'))
            i = j + 3
            continue
        if c in '"\'':
            i = _string(line, i, c, toks)
            prev = ('string', '')
            continue
        if c.isdigit() or (c == '.' and i + 1 < n and line[i + 1].isdigit()):
            m = _CL_NUM.match(line, i)
            e = m.end() if m and m.end() > i else i + 1
            toks.append((i, e, 'number'))
            i = e
            prev = ('number', '')
            continue
        if c == '@' and i + 1 < n and (line[i + 1].isalpha() or line[i + 1] == '_'):
            m = _IDENT.match(line, i + 1)
            e = m.end()
            toks.append((i, e, 'annotation'))
            i = e
            continue
        m = _IDENT.match(line, i)
        if m:
            w = m.group()
            e = m.end()
            k = e
            while k < n and line[k] in ' \t':
                k += 1
            if w in kw:
                kind = 'self' if w in ('this', 'super') else 'keyword'
            elif w in types:
                kind = 'builtin'
            elif prev and prev[0] == 'keyword' and prev[1] in decl:
                kind = 'method_decl'
            elif k < n and line[k] == '(':
                kind = 'call'
            elif len(w) > 1 and w.isupper():
                kind = 'constant'
            else:
                kind = 'ident'
            toks.append((i, e, kind))
            prev = ('keyword' if kind == 'keyword' else 'ident', w)
            i = e
            continue
        toks.append((i, i + 1, 'op'))
        prev = ('op', c)
        i += 1
    return toks, NORMAL


def _find_unescaped(line, start, q, escapes=True):
    i = start
    while i < len(line):
        ch = line[i]
        if escapes and ch == '\\':
            i += 2
            continue
        if ch == q:
            return i
        i += 1
    return -1
