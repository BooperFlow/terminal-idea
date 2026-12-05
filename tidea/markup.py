"""Syntax highlighting of data and markup files: JSON, YAML, TOML/INI, CSS, HTML/XML. These files have colors but no
"language" in the sense of languages.py (no compiler, completion or run target).

Every tokenizer takes (line, state) and returns ([(start, end, kind)], end state); state 0 is the normal one."""
import re

SYNTAX = {
    'json': ('.json', '.jsonc', '.json5', '.webmanifest', '.ipynb', '.geojson'),
    'yaml': ('.yaml', '.yml', '.clang-format', '.clang-tidy'),
    'toml': ('.toml', 'cargo.lock', 'poetry.lock', 'uv.lock'),
    'ini': ('.ini', '.cfg', '.conf', '.properties', '.editorconfig', '.gitconfig', '.env', '.desktop', '.service'),
    'css': ('.css',),
    'sql': ('.sql', '.ddl', '.psql'),
    'scss': ('.scss', '.less'),
    'html': ('.html', '.htm', '.xhtml', '.xml', '.svg', '.vue', '.svelte', '.xsl', '.xsd', '.fxml', '.plist', '.csproj', '.iml', '.xaml'),
    'log': ('.log',),
    'text': ('.txt', '.md', '.markdown', '.rst', '.csv', '.tsv'),
}
COMMENTS = {'sql': ('--', ''), 'json': ('//', ''), 'yaml': ('#', ''), 'toml': ('#', ''), 'ini': ('#', ''), 'css': ('/*', '*/'), 'scss': ('//', ''),
            'html': ('<!--', '-->')}

COMMENT = 1
_NUMBER = re.compile(r'[+-]?(?:0x[\da-fA-F_]+|0o[0-7_]+|0b[01_]+|(?:\d[\d_]*)?\.?\d[\d_]*(?:[eE][+-]?\d+)?|\d+\.)')


def syntax_of(path):
    name = path.replace('\\', '/').rsplit('/', 1)[-1].lower() if path else ''
    for syntax, ends in SYNTAX.items():
        if name.endswith(ends):
            return syntax
    return None


def tokenize(line, state, syntax):
    return TOKENIZERS[syntax](line, state)


def _log(line, state):
    from .bigfile import tokenize_log
    return tokenize_log(line, state)


def _text(line, state):
    return [], 0


def _quoted(line, i, q, toks, kind='string', escapes=True):
    """Body of a quoted string from i (after the quote, or 0 on a continuation line): -> (end, closed)."""
    n, seg = len(line), i
    while i < n:
        if escapes and line[i] == '\\':
            if i > seg:
                toks.append((seg, i, kind))
            seg = min(n, i + 2)
            toks.append((i, seg, 'escape'))
            i = seg
        elif line.startswith(q, i):
            i += len(q)
            toks.append((seg, i, kind))
            return i, True
        else:
            i += 1
    if n > seg:
        toks.append((seg, n, kind))
    return n, False


# ======================================================================== JSON
def _json(line, state):
    toks, i, n = [], 0, len(line)
    if state == COMMENT:
        j = line.find('*/')
        if j < 0:
            return ([(0, n, 'comment')] if n else []), COMMENT
        toks.append((0, j + 2, 'comment'))
        i = j + 2
    while i < n:
        c = line[i]
        if c in '"\'':
            e = i + 1
            while e < n and line[e] != c:
                e += 2 if line[e] == '\\' else 1
            key = line[e + 1:].lstrip().startswith(':')
            at = len(toks)
            i, _ = _quoted(line, i + 1, c, toks, 'field' if key else 'string')
            if len(toks) > at and toks[at][2] != 'escape':
                toks[at] = (toks[at][0] - 1,) + toks[at][1:]
        elif line.startswith('//', i):
            toks.append((i, n, 'comment'))
            break
        elif line.startswith('/*', i):
            j = line.find('*/', i + 2)
            if j < 0:
                toks.append((i, n, 'comment'))
                return toks, COMMENT
            toks.append((i, j + 2, 'comment'))
            i = j + 2
        elif c.isalpha() or c in '_$':
            m = re.compile(r'[\w$]+').match(line, i)
            w = m.group()
            kind = 'field' if line[m.end():].lstrip().startswith(':') else 'keyword' if w in ('true', 'false', 'null') else 'ident'
            toks.append((i, m.end(), kind))
            i = m.end()
        else:
            m = _NUMBER.match(line, i)
            if m:
                toks.append((i, m.end(), 'number'))
                i = m.end()
            else:
                if not c.isspace():
                    toks.append((i, i + 1, 'op'))
                i += 1
    return toks, 0


# ======================================================================== YAML
_Y_KEY = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s#"'\[\]{},&*!|>%@`](?:[^#:]|:(?=\S)|(?<=\S)\#)*?)\s*:(?=\s|$)''')
_Y_WORD = re.compile(r'(?:true|false|null|yes|no|on|off|~)$', re.I)
_Y_BLOCK = re.compile(r'[|>][+\-\d]{0,2}\s*(#.*)?$')


def _yaml(line, state):
    """States: ('block', indent) inside | or > text, ('quote', q) inside a quoted string."""
    toks, i, n = [], 0, len(line)
    ind = len(line) - len(line.lstrip(' '))
    if isinstance(state, tuple) and state[0] == 'block':
        if not line.strip() or ind > state[1]:
            return ([(ind, n, 'string')] if n > ind else []), state
    elif isinstance(state, tuple):
        i, closed = _quoted(line, 0, state[1], toks, escapes=state[1] == '"')
        if not closed:
            return toks, state
    elif re.match(r'(---|\.\.\.)(\s|$)', line):
        toks.append((0, 3, 'annotation'))
        i = 3
    elif line.startswith('%'):
        return [(0, n, 'annotation')], 0
    parent = -1 if i else ind - 1                  # a block text is indented more than the key or the dash it belongs to
    flow = 0
    start = True                                   # a key may start here
    while i < n:
        c = line[i]
        if c in ' \t':
            i += 1
            continue
        if c == '#' and (i == 0 or line[i - 1] in ' \t'):
            toks.append((i, n, 'comment'))
            break
        if c in '-?' and start and (i + 1 == n or line[i + 1] == ' ') and not flow:
            toks.append((i, i + 1, 'op'))
            parent = i
            i += 1
            continue
        m = _Y_KEY.match(line, i) if start or flow else None
        if m and not (flow and re.search(r'[,\[\]{}]', m.group(1)) and c not in '"\''):
            toks.append((i, m.end(1), 'field'))
            toks.append((m.end() - 1, m.end(), 'op'))
            parent = i
            i = m.end()
            start = False
            continue
        start = False
        if c in '|>' and not flow and _Y_BLOCK.match(line, i):
            m = _Y_BLOCK.match(line, i)
            e = m.start(1) if m.group(1) else n
            toks.append((i, e, 'op'))
            if m.group(1):
                toks.append((e, n, 'comment'))
            return toks, ('block', parent)
        if c in '"\'':
            at = len(toks)
            i, closed = _quoted(line, i + 1, c, toks, escapes=c == '"')
            if len(toks) > at and toks[at][2] != 'escape':
                toks[at] = (toks[at][0] - 1,) + toks[at][1:]
            if not closed:
                return toks, ('quote', c)
            continue
        if c in '&*!' and i + 1 < n and line[i + 1] not in ' \t':
            m = re.compile(r'[^\s,\[\]{}]+').match(line, i)
            e = m.end() if m else i + 1
            toks.append((i, e, 'annotation'))
            i = e
            continue
        if c in '[]{},' and (flow or c in '[{'):
            flow = max(0, flow + (c in '[{') - (c in ']}'))
            toks.append((i, i + 1, 'op'))
            i += 1
            continue
        m = re.compile(r'(?:[^\s,\[\]{}#]|(?<=\S)#|[ \t]+(?=[^\s#,\[\]{}]))+' if flow else r'(?:[^\s#]|(?<=\S)#|[ \t]+(?=[^\s#]))+').match(line, i)
        e = m.end() if m else i + 1
        w = line[i:e]
        num = _NUMBER.match(w)
        toks.append((i, e, 'keyword' if _Y_WORD.match(w) else 'number' if num and num.end() == len(w) else 'ident'))
        i = e
    return toks, 0


# ======================================================================== TOML, INI
_T_KEY = re.compile(r'''\s*((?:"[^"]*"|'[^']*'|[\w\-]+)(?:\s*\.\s*(?:"[^"]*"|'[^']*'|[\w\-]+))*)\s*=''')


def _toml(line, state):
    """State: the closing quotes of a multi-line string."""
    toks, i, n = [], 0, len(line)
    if state:
        i, closed = _quoted(line, 0, state, toks, escapes=state[0] == '"')
        if not closed:
            return toks, state
    else:
        m = re.match(r'\s*(\[\[?[^\[\]]*\]\]?)\s*(?=#|$)', line)
        if m and re.match(r'\s*\[\[?\s*[^\W\d][^,]*$', m.group()):
            toks.append((m.start(1), m.end(1), 'keyword'))
            i = m.end(1)
        else:
            m = _T_KEY.match(line)
            if m:
                toks += [(m.start(1), m.end(1), 'field'), (m.end() - 1, m.end(), 'op')]
                i = m.end()
    while i < n:
        c = line[i]
        if c.isspace():
            i += 1
        elif c == '#':
            toks.append((i, n, 'comment'))
            break
        elif c in '"\'':
            q = c * 3 if line.startswith(c * 3, i) else c
            at = len(toks)
            i, closed = _quoted(line, i + len(q), q, toks, escapes=c == '"')
            if len(toks) > at and toks[at][2] != 'escape':
                toks[at] = (toks[at][0] - len(q),) + toks[at][1:]
            if not closed and len(q) == 3:
                return toks, q
        else:
            m = re.compile(r'[\w+\-.:]+').match(line, i)
            if m:
                w = m.group()
                key = re.match(r'\s*=', line[m.end():])
                toks.append((i, m.end(), 'field' if key else 'keyword' if w in ('true', 'false') else
                             'number' if re.match(r'[+-]?(\d|inf$|nan$|\.\d)', w) else 'ident'))
                i = m.end()
            else:
                toks.append((i, i + 1, 'op'))
                i += 1
    return toks, 0


def _ini(line, state):
    s = line.strip()
    a = len(line) - len(line.lstrip())
    if not s:
        return [], 0
    if s[0] in '#;!':
        return [(a, len(line), 'comment')], 0
    if s[0] == '[':
        return [(a, a + len(s), 'keyword')], 0
    m = re.match(r'\s*([^=:]+?)\s*([=:])', line)
    if not m:
        return [], 0
    v = m.end() + len(line[m.end():]) - len(line[m.end():].lstrip())
    return [(m.start(1), m.end(1), 'field'), (m.start(2), m.end(2), 'op')] + ([(v, len(line), 'string')] if v < len(line) else []), 0


# ======================================================================== SQL
SQL_WORDS = frozenset('''ADD ALL ALTER ANALYZE AND ANY AS ASC BEGIN BETWEEN BY CASCADE CASE CAST CHECK COLLATE COLUMN COMMIT CONFLICT CONSTRAINT CREATE CROSS
CURRENT_DATE CURRENT_TIMESTAMP DATABASE DEFAULT DELETE DESC DISTINCT DO DROP ELSE END ESCAPE EXCEPT EXECUTE EXISTS EXPLAIN FALSE FETCH FOR FOREIGN FROM FULL FUNCTION GRANT
GROUP HAVING IF ILIKE IN INDEX INNER INSERT INTERSECT INTO IS JOIN KEY LEFT LIKE LIMIT MATERIALIZED NATURAL NOT NOTHING NULL OFFSET ON OR ORDER OUTER OVER PARTITION
PRIMARY PROCEDURE RECURSIVE REFERENCES RENAME REPLACE RETURNING RETURNS REVOKE RIGHT ROLLBACK ROW ROWS SAVEPOINT SCHEMA SELECT SET SHOW TABLE TEMPORARY THEN TO TRANSACTION
TRIGGER TRUE TRUNCATE UNION UNIQUE UPDATE USE USING VALUES VIEW WHEN WHERE WINDOW WITH'''.split())
SQL_TYPES = frozenset('''BIGINT BIGSERIAL BINARY BLOB BOOL BOOLEAN BYTEA CHAR CHARACTER DATE DATETIME DECIMAL DOUBLE ENUM FLOAT INT INTEGER INTERVAL JSON JSONB LONGTEXT
MEDIUMTEXT NUMERIC PRECISION REAL SERIAL SMALLINT TEXT TIME TIMESTAMP TIMESTAMPTZ TINYINT UNSIGNED UUID VARCHAR'''.split())
_SQL = re.compile(r"--.*|/\*.*?(?:\*/|$)|(?:'(?:[^']|'')*(?:'|$))|\"[^\"]*(?:\"|$)|`[^`]*(?:`|$)|[^\W\d]\w*|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[^\w\s]")
IN_STRING = 2


def _sql(line, state):
    toks, i, n = [], 0, len(line)
    if state == COMMENT:
        j = line.find('*/')
        if j < 0:
            return ([(0, n, 'comment')] if n else []), COMMENT
        toks.append((0, j + 2, 'comment'))
        i = j + 2
    elif state == IN_STRING:
        m = re.match(r"(?:[^']|'')*", line)
        i = min(n, m.end() + 1)
        if n:
            toks.append((0, i, 'string'))
        if m.end() == n:
            return toks, IN_STRING
    for m in _SQL.finditer(line, i):
        s, word = m.group(), m.group().upper()
        if s.startswith('--'):
            kind = 'comment'
        elif s.startswith('/*'):
            kind = 'comment'
            if len(s) < 4 or not s.endswith('*/'):
                return toks + [(m.start(), n, kind)], COMMENT
        elif s[0] == "'":
            kind = 'string'
            if s.count("'") % 2:
                return toks + [(m.start(), n, kind)], IN_STRING
        elif s[0] in '"`':
            kind = 'field'
        elif s[0].isdigit():
            kind = 'number'
        elif word in SQL_WORDS:
            kind = 'keyword'
        elif word in SQL_TYPES:
            kind = 'builtin'
        elif re.match(r'\w', s):
            kind = 'method_decl' if line[m.end():m.end() + 1] == '(' else None
        else:
            kind = 'op'
        if kind:
            toks.append((m.start(), m.end(), kind))
    return toks, 0


# ======================================================================== CSS
_C_NAME = re.compile(r'-{0,2}[^\W\d][\w\-]*|--[\w\-]+')


def _css(line, state, slashes=False):
    toks, i, n = [], 0, len(line)
    if state == COMMENT:
        j = line.find('*/')
        if j < 0:
            return ([(0, n, 'comment')] if n else []), COMMENT
        toks.append((0, j + 2, 'comment'))
        i = j + 2
    value = False                # after "property:"
    first = True                 # a property may start here
    while i < n:
        c = line[i]
        if c.isspace():
            i += 1
            continue
        if line.startswith('/*', i):
            j = line.find('*/', i + 2)
            if j < 0:
                toks.append((i, n, 'comment'))
                return toks, COMMENT
            toks.append((i, j + 2, 'comment'))
            i = j + 2
            continue
        if slashes and line.startswith('//', i):
            toks.append((i, n, 'comment'))
            break
        was_first, first = first, False
        m = _C_NAME.match(line, i)
        if c in '"\'':
            at = len(toks)
            i, _ = _quoted(line, i + 1, c, toks)
            if len(toks) > at and toks[at][2] != 'escape':
                toks[at] = (toks[at][0] - 1,) + toks[at][1:]
        elif c == '@' or (c == '$' and slashes):
            m = _C_NAME.match(line, i + 1)
            e = m.end() if m else i + 1
            toks.append((i, e, 'annotation' if c == '@' else 'constant'))
            i = e
        elif m:
            e = m.end()
            rest = line[e:]
            if value:
                kind = 'call' if rest.startswith('(') else 'constant' if m.group().startswith('--') else 'ident'
                if rest.startswith('(') and m.group().lower() == 'url' and rest[1:2] not in ('"', "'"):
                    toks.append((i, e, 'call'))
                    j = line.find(')', e)
                    j = n if j < 0 else j
                    toks.append((e, e + 1, 'op'))
                    if j > e + 1:
                        toks.append((e + 1, j, 'string'))
                    i = j
                    continue
            elif was_first and re.match(r'\s*:', rest) and ('{' not in rest or re.search(r'[;}]', rest.split('{')[0])):
                kind = 'field'
                value = True
                e += len(rest) - len(rest.lstrip())
                toks.append((i, m.end(), kind))
                toks.append((e, e + 1, 'op'))
                i = e + 1
                continue
            else:
                kind = 'keyword'
            toks.append((i, e, kind))
            i = e
        elif c in '.#' and not value and i + 1 < n and _C_NAME.match(line, i + 1):
            e = _C_NAME.match(line, i + 1).end()
            toks.append((i, e, 'method_decl' if c == '.' else 'constant'))
            i = e
        elif c == '#':
            e = re.compile(r'#[\da-fA-F]*').match(line, i).end()
            toks.append((i, e, 'number'))
            i = e
        elif _NUMBER.match(line, i):
            e = re.compile(r'(?:%|[a-zA-Z]+)?').match(line, _NUMBER.match(line, i).end()).end()
            toks.append((i, e, 'number'))
            i = e
        elif c == '!':
            e = re.compile(r'!\s*\w*').match(line, i).end()
            toks.append((i, e, 'keyword'))
            i = e
        else:
            toks.append((i, i + 1, 'op'))
            if c in ';{}':
                value, first = False, True
            i += 1
    return toks, 0


# ======================================================================== HTML, XML
_H_ATTR = re.compile(r'[^\s"\'<>/=]+')
_H_END = {'comment': '-->', 'cdata': ']]>', 'pi': '?>'}


def _html(line, state):
    """States: ('comment'|'cdata'|'pi',), ('tag', name, closing quote or ''), ('js'|'css', inner state) in <script> and <style>."""
    from .highlight import tokenize as tokenize_code
    toks, i, n = [], 0, len(line)
    while i < n or (n == 0 and i == 0):
        mode = state[0] if state else ''
        if mode in _H_END:
            kind = {'comment': 'comment', 'cdata': 'string', 'pi': 'annotation'}[mode]
            j = line.find(_H_END[mode], i)
            e = n if j < 0 else j + 3 - (mode == 'pi')
            if e > i:
                toks.append((i, e, kind))
            if j < 0:
                return toks, state
            i, state = e, 0
        elif mode in ('js', 'css'):
            m = re.compile(r'</(?:script|style)\b', re.I).search(line, i)
            e = m.start() if m else n
            part = line[i:e]
            inner, st = tokenize_code(part, state[1], 'javascript') if mode == 'js' else _css(part, state[1])
            toks += [(a + i, z + i, k) for a, z, k in inner if z > a]
            if not m:
                return toks, (mode, st)
            i, state = e, 0
        elif mode == 'tag':
            name, q = state[1], state[2]
            if q:
                i, closed = _quoted(line, i, q, toks, escapes=False)
                if not closed:
                    return toks, state
                state = ('tag', name, '')
                continue
            c = line[i] if i < n else ''
            if not c:
                return toks, state
            if c == '>':
                toks.append((i, i + 1, 'keyword'))
                closed_tag = i > 0 and line[i - 1] == '/'
                state = 0 if closed_tag else {'script': ('js', 0), 'style': ('css', 0)}.get(name, 0)
                i += 1
            elif c in '"\'':
                toks.append((i, i + 1, 'string'))
                state = ('tag', name, c)
                i += 1
            elif c == '<':                       # the tag before was never closed
                state = 0
            else:
                m = _H_ATTR.match(line, i)
                if m:
                    after_eq = line[:i].rstrip().endswith('=')
                    toks.append((i, m.end(), 'string' if after_eq else 'field'))
                    i = m.end()
                else:
                    if not c.isspace():
                        toks.append((i, i + 1, 'keyword' if c == '/' else 'op'))
                    i += 1
        else:
            if n == 0:
                return toks, 0
            j = min([k for k in (line.find('<', i), line.find('&', i)) if k >= 0], default=-1)
            if j < 0:
                return toks, 0
            i = j
            if line[i] == '&':
                m = re.compile(r'&#?\w+;').match(line, i)
                if m:
                    toks.append((i, m.end(), 'escape'))
                i = m.end() if m else i + 1
            elif line.startswith('<!--', i):
                toks.append((i, i + 4, 'comment'))
                i, state = i + 4, ('comment',)
            elif line.startswith('<![CDATA[', i):
                toks.append((i, i + 9, 'annotation'))
                i, state = i + 9, ('cdata',)
            elif line.startswith('<?', i):
                toks.append((i, i + 2, 'annotation'))
                i, state = i + 2, ('pi',)
            else:
                m = re.compile(r'</?([^\W\d][\w:.\-]*)|<!\w+').match(line, i)
                if m:
                    toks.append((i, m.end(), 'annotation' if m.group().startswith('<!') else 'keyword'))
                    name = (m.group(1) or '').lower() if not m.group().startswith('</') else ''
                    state = ('tag', name, '')
                i = m.end() if m else i + 1
        if n == 0:
            break
    return toks, state


TOKENIZERS = {'sql': _sql, 'json': _json, 'yaml': _yaml, 'toml': _toml, 'ini': _ini, 'css': _css, 'scss': lambda l, s: _css(l, s, True), 'html': _html, 'text': _text, 'log': lambda l, s: _log(l, s)}
