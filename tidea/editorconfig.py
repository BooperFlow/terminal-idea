""".editorconfig: which rules are for a file, and the indentation of a text that has none."""
import os
import re
import time
from collections import Counter

from . import textfile
from .util import TAB

CHARSETS = {'utf-8': ('utf-8', False), 'utf-8-bom': ('utf-8', True), 'latin1': ('iso-8859-1', False)}
EOLS = {'lf': '\n', 'crlf': '\r\n', 'cr': '\r'}
_files, _rules = {}, {}               # {path: (stamp, sections)}, {path: (time, rules)}


def to_regex(glob):
    """A section name -> a regular expression for the path below the folder of the .editorconfig."""
    out, i, n = '', 0, len(glob)
    braces = []
    while i < n:
        c = glob[i]
        i += 1
        if c == '\\' and i < n:
            out += re.escape(glob[i])
            i += 1
        elif c == '*':
            if glob[i:i + 1] == '*':
                i += 1
                if glob[i:i + 1] == '/' and (i == 2 or glob[i - 3] == '/'):       # a/**/b is also a/b
                    i += 1
                    out += '(?:.*/)?'
                else:
                    out += '.*'
            else:
                out += '[^/]*'
        elif c == '?':
            out += '[^/]'
        elif c == '[':
            end = glob.find(']', i + 1)
            if end < 0 or '/' in glob[i:end]:
                out += r'\['
            else:
                body = glob[i:end]
                out += '[%s%s]' % ('^' if body[0] == '!' else '', re.sub(r'([\\\[^&~|])', r'\\\1', body[body[0] == '!':]))
                i = end + 1
        elif c == '{':
            end = glob.find('}', i)
            numbers = re.fullmatch(r'([+-]?\d+)\.\.([+-]?\d+)', glob[i:end]) if end > 0 else None
            if numbers:
                a, b = sorted(map(int, numbers.groups()))
                out += '(?:%s)' % '|'.join(map(str, range(a, min(b, a + 5000) + 1)))
                i = end + 1
            elif end < 0 or (',' not in glob[i:end] and '{' not in glob[i:end]):        # {one} is meant literally
                out += r'\{'
                braces.append(None)
            else:
                out += '(?:'
                braces.append('')
        elif c == '}' and braces:
            out += r'\}' if braces.pop() is None else ')'
        elif c == ',' and braces and braces[-1] is not None:
            out += '|'
        else:
            out += re.escape(c)
    out += ')' * sum(b is not None for b in braces)
    return out


def parse(text):
    """-> (is it the root, [(regular expression, {key: value})])"""
    root, sections, now = False, [], None
    for line in text.split('\n'):
        line = line.strip()
        if not line or line[0] in '#;':
            continue
        m = re.fullmatch(r'\[(.+)\]', line)
        if m:
            glob = m.group(1)
            rx = to_regex(glob.lstrip('/'))
            now = {}
            try:
                sections.append((re.compile(rx if '/' in glob else '(?:.*/)?' + rx, re.S), now))
            except re.error:
                continue
            continue
        key, eq, value = line.partition('=')
        key, value = key.strip().lower(), re.sub(r'\s[#;].*', '', value).strip().lower()
        if eq and now is None:
            root = root or (key == 'root' and value == 'true')
        elif eq:
            now[key] = value
    return root, sections


def _load(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = (st.st_mtime_ns, st.st_size)
    if path not in _files or _files[path][0] != stamp:
        _files[path] = (stamp, parse(textfile.read_text(path)))
    return _files[path][1]


def rules(path):
    """{key: value} for a file; what is nearest to it wins."""
    if not path:
        return {}
    hit = _rules.get(path)
    if hit and time.time() - hit[0] < 2:
        return hit[1]
    found, d = [], os.path.dirname(path)
    while True:
        one = _load(os.path.join(d, '.editorconfig'))
        if one:
            below = os.path.relpath(path, d).replace(os.sep, '/')
            found.append([values for rx, values in one[1] if rx.fullmatch(below)])
            if one[0]:
                break
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    res = {}
    for sections in reversed(found):
        for values in sections:
            res.update(values)
    res = {k: v for k, v in res.items() if v != 'unset'}
    if len(_rules) > 500:
        _rules.clear()
    _rules[path] = (time.time(), res)
    return res


def configured_indent(path):
    """The indentation the rules ask for, or None."""
    r = rules(path)
    size, style = r.get('indent_size', ''), r.get('indent_style')
    if style == 'tab' or (style is None and size == 'tab'):
        return '\t'
    size = r.get('tab_width', '') if not size.isdigit() else size
    if size.isdigit() and int(size) and (style or 'indent_size' in r):
        return ' ' * min(16, int(size))
    return ' ' * TAB if style == 'space' else None


def found_indent(lines):
    """The indentation a text already has, or None."""
    steps, tabs, last = Counter(), 0, 0
    for line in lines[:600]:
        body = line.lstrip(' \t')
        if not body or body[0] == '*':
            continue
        if line[0] == '\t':
            tabs += 1
            continue
        n = len(line) - len(body)
        if n - last in (2, 3, 4, 8):
            steps[n - last] += 1
        last = n
    if tabs > sum(steps.values()):
        return '\t'
    if not steps or (steps.most_common(1)[0][0] == 8 and steps[8] < 3):
        return None
    best = max(steps.values())
    return ' ' * min(n for n in steps if steps[n] == best)


def usual_indent(path):
    name = os.path.basename(path or '').lower()
    if name.endswith(('.go', '.mk')) or name in ('makefile', 'gnumakefile', 'go.mod'):
        return '\t'
    return '  ' if name.endswith(('.yml', '.yaml')) else ' ' * TAB


def indented(text, unit):
    """A template written with four spaces, with another indentation."""
    if unit == '    ':
        return text
    return re.sub(r'^(?:    )+', lambda m: unit * (len(m.group()) // 4), text, flags=re.M)


def new_format(path):
    """How a new file is stored."""
    r = rules(path)
    fmt = textfile.Format()
    fmt.encoding, fmt.bom = CHARSETS.get(r.get('charset'), ('utf-8', False))
    fmt.eol = EOLS.get(r.get('end_of_line'), '\n')
    return fmt


def create(path, text):
    """Write a new file; text is written with four spaces and \\n."""
    unit = configured_indent(path) or usual_indent(path)
    textfile.write_bytes(path, new_format(path).encode(indented(text, unit).split('\n'))[0])
