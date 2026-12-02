"""Incremental Java lexer for syntax highlighting."""
import re

KEYWORDS = frozenset('''abstract assert boolean break byte case catch char class const continue default do double
else enum extends final finally float for goto if implements import instanceof int interface long native new package
private protected public return short static strictfp super switch synchronized this throw throws transient try void
volatile while var record yield sealed permits true false null'''.split())
PRIMITIVES = frozenset('boolean byte char short int long float double void var'.split())
NOT_DECL_PREV = frozenset('new return throw else case yield assert'.split())

NORMAL, COMMENT, DOC, TEXTBLOCK = 0, 1, 2, 3

_NUM = re.compile(r'0[xX][0-9a-fA-F_]+[lL]?|0[bB][01_]+[lL]?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[fFdDlL]?')
_IDENT = re.compile(r'(?:[^\W\d]|\$)[\w$]*')  # Unicode letters: Cyrillic identifiers


def tokenize(line, state):
    """Return ([(start, end, kind)], end_state)."""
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


class Highlighter:
    """Caches lexer state at the start of each line; buffers call invalidate(row) on edits."""

    def __init__(self, buf):
        self.buf = buf
        self.states = [NORMAL]
        self.cache = {}

    def invalidate(self, row):
        if row + 1 < len(self.states):
            del self.states[row + 1:]
        for k in [k for k in self.cache if k >= row]:
            del self.cache[k]

    def state_at(self, row):
        lines = self.buf.lines
        while len(self.states) <= row and len(self.states) <= len(lines):
            r = len(self.states) - 1
            _, st = tokenize(lines[r], self.states[r])
            self.states.append(st)
        return self.states[min(row, len(self.states) - 1)]

    def tokens(self, row):
        hit = self.cache.get(row)
        line = self.buf.lines[row]
        if hit is not None and hit[0] == line:
            return hit[1]
        toks, _ = tokenize(line, self.state_at(row))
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
