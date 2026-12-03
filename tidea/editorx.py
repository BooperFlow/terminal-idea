"""Editor extras: code folding (brace and indentation blocks) and multiple carets."""
import re
from functools import lru_cache


# ======================================================================== folding
def _code_chars(line, lang):
    """Yield (index, char) of code characters, skipping string/char literals and line comments."""
    i, n = 0, len(line)
    q = None
    while i < n:
        c = line[i]
        if q:
            if c == '\\':
                i += 2
                continue
            if c == q:
                q = None
            i += 1
            continue
        if c == '"' or (c == "'" and lang != 'rust'):
            q = c
        elif lang == 'python' and c == '#':
            return
        elif line.startswith('//', i):
            return
        else:
            yield i, c
        i += 1


def fold_end(b, row, limit=20000):
    """Last row of the foldable block that starts at row, or None."""
    lines = b.lines
    if row >= len(lines):
        return None
    line = lines[row]
    if b.lang == 'python':
        s = line.rstrip()
        code = ''.join(c for _, c in _code_chars(s, 'python')).rstrip()
        if not code.endswith(':'):
            return None
        ind = len(line) - len(line.lstrip())
        end = None
        for r in range(row + 1, min(len(lines), row + limit)):
            t = lines[r]
            if not t.strip():
                continue
            if len(t) - len(t.lstrip()) <= ind:
                break
            end = r
        return end
    depth = 0
    opened = False
    for _, c in _code_chars(line, b.lang):
        if c == '{':
            depth += 1
            opened = True
        elif c == '}':
            depth -= 1
    if not opened or depth <= 0:
        # block comment start
        if line.lstrip().startswith('/*') and '*/' not in line:
            for r in range(row + 1, min(len(lines), row + limit)):
                if '*/' in lines[r]:
                    return r if r > row else None
        return None
    in_comment = False
    for r in range(row + 1, min(len(lines), row + limit)):
        t = lines[r]
        if in_comment:
            k = t.find('*/')
            if k < 0:
                continue
            t = t[k + 2:]
        if '{' not in t and '}' not in t and '/*' not in t:
            in_comment = False
            continue
        braces, in_comment = _braces(t, b.lang)
        for d in braces:
            depth += d
            if depth == 0:
                return r if r > row else None
    return None


@lru_cache(maxsize=20000)
def _braces(line, lang):
    """(+1 / -1 for each brace in the code of the line, does it end inside a block comment)"""
    res = []
    for i, c in _code_chars(line, lang):
        if line.startswith('/*', i) and '*/' not in line[i + 2:]:
            return tuple(res), True
        if c in '{}':
            res.append(1 if c == '{' else -1)
    return tuple(res), False


def foldable(b, row):
    cache = getattr(b, '_fold_cache', None)
    if cache is None or cache[0] != b.version:
        cache = b._fold_cache = (b.version, {})
    d = cache[1]
    if row not in d:
        line = b.lines[row] if row < len(b.lines) else ''
        s = line.rstrip()
        d[row] = fold_end(b, row) if (s.endswith(('{', ':')) or '{' in s or s.lstrip().startswith('/*')) else None
    return d[row]


def folds(b):
    f = getattr(b, 'folds', None)
    if f is None:
        f = b.folds = {}
    return f


def hidden_by(b, row):
    """Start row of the collapsed fold that hides row, or None."""
    for s, e in folds(b).items():
        if s < row <= e:
            return s
    return None


def visible_rows(b, top, count):
    f = folds(b)
    rows = []
    li = top
    s = hidden_by(b, top) if f else None
    if s is not None:
        li = s
    n = len(b.lines)
    while li < n and len(rows) < count:
        rows.append(li)
        e = f.get(li)
        li = e + 1 if e is not None else li + 1
    return rows


def prev_visible(b, li):
    li -= 1
    s = hidden_by(b, li) if li >= 0 else None
    return s if s is not None else li


def enclosing_fold(b, row):
    """Start of the innermost foldable block containing row (or starting at it)."""
    e = foldable(b, row)
    if e is not None:
        return row
    for r in range(row - 1, max(-1, row - 3000), -1):
        e = foldable(b, r)
        if e is not None and e >= row:
            return r
    return None


def collapse(b, row):
    s = enclosing_fold(b, row)
    if s is None:
        return False
    if s in folds(b):            # already collapsed: collapse the next outer block
        s2 = enclosing_fold(b, s - 1) if s > 0 else None
        if s2 is None or foldable(b, s2) < s:
            return False
        s = s2
    folds(b)[s] = foldable(b, s)
    if s < b.row <= folds(b)[s]:
        b.row, b.col, b.anchor = s, min(b.col, len(b.lines[s])), None
    return True


def expand(b, row):
    f = folds(b)
    s = row if row in f else hidden_by(b, row)
    if s is None:
        return False
    del f[s]
    return True


def collapse_all(b):
    n = len(b.lines)
    f = folds(b)
    for r in range(n):
        e = foldable(b, r)
        if e is not None and (e - r) < max(3, int(n * 0.9)) and e - r >= 1:
            if hidden_by(b, r) is None:
                f[r] = e
    if hidden_by(b, b.row) is not None:
        s = hidden_by(b, b.row)
        b.row, b.col, b.anchor = s, 0, None


def expand_all(b):
    folds(b).clear()


def shift_folds(b, row, delta):
    f = folds(b)
    if not f or not delta:
        return
    new = {}
    for s, e in f.items():
        if s > row:
            s2 = s + delta
            if s2 <= row:
                continue
            new[s2] = e + delta
        elif e > row:
            new[s] = e + delta
        else:
            new[s] = e
    n = len(b.lines)
    b.folds = {s: e for s, e in new.items() if 0 <= s < e < n}


def validate_folds(b):
    """Drop folds whose block no longer ends where it did (after edits)."""
    f = folds(b)
    for s in list(f):
        if foldable(b, s) != f[s]:
            e = foldable(b, s)
            if e is None:
                del f[s]
            else:
                f[s] = e


# ======================================================================== multiple carets
MULTI_KEYS = {'Backspace', 'Del', 'Left', 'Right', 'Home', 'End', 'S-Left', 'S-Right', 'S-Home', 'S-End',
              'C-Left', 'C-Right', 'C-S-Left', 'C-S-Right', 'Up', 'Down'}


def carets(b):
    c = getattr(b, 'carets', None)
    if c is None:
        c = b.carets = []
    return c


def _word_at(line, col):
    m = None
    for m in re.finditer(r'[\w$]+', line):
        if m.start() <= col <= m.end():
            return m.start(), m.end()
    return None


def add_next_occurrence(b):
    """Alt+J: select the word at the caret, then add the next occurrence as another caret+selection."""
    s = b.sel()
    if not s:
        w = _word_at(b.lines[b.row], b.col)
        if not w:
            return 'No word at the caret'
        b.anchor = (b.row, w[0])
        b.row, b.col = b.row, w[1]
        return None
    (r1, c1), (r2, c2) = s
    if r1 != r2:
        return 'Multiple carets work with single-line selections'
    text = b.lines[r1][c1:c2]
    taken = {(r1, c1)} | {((a or (r, c))[0], min((a or (r, c))[1], c)) for a, r, c in carets(b)}
    # search after the last caret
    pos = [(r1, c2)] + [(r, c) for a, r, c in carets(b)]
    start = max(pos)
    n = len(b.lines)
    for k in range(n + 1):
        r = (start[0] + k) % n
        line = b.lines[r]
        from_col = start[1] if k == 0 else 0
        i = line.find(text, from_col)
        while i >= 0:
            if (r, i) not in taken:
                carets(b).append([b.anchor, b.row, b.col])
                b.anchor, b.row, b.col = (r, i), r, i + len(text)
                return None
            i = line.find(text, i + 1)
    return 'No more occurrences of "%s"' % text


def select_all_occurrences(b):
    msg = add_next_occurrence(b)
    if msg:
        return msg
    for _ in range(2000):
        if add_next_occurrence(b):
            break
    return None


def remove_last(b):
    c = carets(b)
    if not c:
        return False
    b.anchor, b.row, b.col = c.pop()
    return True


def add_caret(b, row, col):
    carets(b).append([None, b.row, b.col])
    b.anchor, b.row, b.col = None, row, col


def apply(b, op):
    """Run op(b) at every caret (primary last-to-first by position). Single-line edits only."""
    all_c = [[b.anchor, b.row, b.col, True]] + [[a, r, c, False] for a, r, c in carets(b)]
    all_c.sort(key=lambda x: (x[1], x[2]), reverse=True)
    done = []
    b.snapshot('multi')
    b.snapshot = lambda *a, **k: None       # one undo step for the whole multi-caret edit
    try:
        for cur in all_c:
            a, r, c, prim = cur
            if a is not None and a[0] != r:
                a = None
            before = len(b.lines[r])
            nlines = len(b.lines)
            b.anchor, b.row, b.col = a, r, c
            b.clamp()                       # an edit at another caret can shorten the line (typing } unindents it)
            op(b)
            if len(b.lines) != nlines:      # merged / split lines: keep it simple, stop here
                cur[:] = [b.anchor, b.row, b.col, prim]
                done.append(cur)
                break
            delta = len(b.lines[r]) - before
            for d in done:
                if d[1] == r:
                    d[2] += delta
                    if d[0] is not None and d[0][0] == r:
                        d[0] = (r, d[0][1] + delta)
            cur[:] = [b.anchor, b.row, b.col, prim]
            done.append(cur)
    finally:
        del b.snapshot
    prim = next((d for d in done if d[3]), done[-1] if done else None)
    others = []
    seen = set()
    for d in done:
        if d is prim:
            continue
        key = (d[1], d[2])
        if key in seen or key == (prim[1], prim[2]):
            continue
        seen.add(key)
        others.append([d[0], d[1], d[2]])
    b.carets = others
    if prim:
        b.anchor, b.row, b.col = prim[0], prim[1], prim[2]
    b.clamp()
