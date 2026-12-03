"""Lightweight Java structure parser (no full grammar – enough for navigation, completion, generation)."""
import bisect
import re

MODIFIERS = r'(?:public|protected|private|static|final|abstract|synchronized|native|default|strictfp|transient|volatile|sealed|non-sealed)'
_TYPE = r'[\w$.]+(?:\s*<[^;{}()]*>)?(?:\s*\[\s*\])*'
_ANNOT = re.compile(r'@(?!interface\b)[\w$.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?')
_TYPE_DECL = re.compile(r'^\s*(?P<mods>(?:' + MODIFIERS + r'\s+)*)(?P<kind>class|interface|enum|record|@interface)\s+(?P<name>[\w$]+)(?P<rest>.*)$', re.S)
_METHOD = re.compile(r'^\s*(?P<mods>(?:' + MODIFIERS + r'\s+)*)(?:<[^()]*?>\s*)?(?:(?P<type>' + _TYPE + r')\s+)?(?P<name>[\w$]+)\s*\((?P<params>.*)\)\s*(?:\[\s*\]\s*)*(?:throws\s+(?P<throws>[\w$.,\s]+))?\s*(?:default\s+.*)?$', re.S)
_FIELD = re.compile(r'^\s*(?P<mods>(?:' + MODIFIERS + r'\s+)*)(?P<type>' + _TYPE + r')\s+(?P<name>[\w$]+)\s*(?:\[\s*\]\s*)*$', re.S)
_PACKAGE = re.compile(r'^\s*package\s+([\w.]+)\s*;', re.M)
_IMPORT = re.compile(r'^\s*import\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;', re.M)
_KW_NOT_METHOD = {'if', 'for', 'while', 'switch', 'catch', 'synchronized', 'return', 'new', 'else', 'try', 'do'}


def clean(text):
    """Blank out comments and string/char literal contents (keeping quotes, newlines and offsets)."""
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        c = text[i]
        if c == '/' and i + 1 < n and text[i + 1] == '/':
            j = text.find('\n', i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = ' '
            i = j
        elif c == '/' and i + 1 < n and text[i + 1] == '*':
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != '\n':
                    out[k] = ' '
            i = j
        elif c == '"' and text.startswith('"""', i):
            j = text.find('"""', i + 3)
            while j > 0 and text[j - 1] == '\\':
                j = text.find('"""', j + 1)
            j = n if j < 0 else j
            for k in range(i + 3, j):
                if out[k] != '\n':
                    out[k] = ' '
            i = j + 3
        elif c == '"' or c == "'":
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                if text[j] == '\\':
                    out[j] = ' '
                    j += 1
                    if j < n and text[j] != '\n':
                        out[j] = ' '
                    j += 1
                    continue
                out[j] = ' '
                j += 1
            i = j + 1
        else:
            i += 1
    return ''.join(out)


class Member:
    __slots__ = ('kind', 'name', 'type', 'params', 'mods', 'off', 'line', 'col', 'open', 'close', 'owner', 'throws', 'annots')

    def __init__(self, kind, name, type_='', params='', mods=(), off=0):
        self.kind, self.name, self.type, self.params = kind, name, type_, params
        self.mods = set(mods)
        self.off = off
        self.line = self.col = 0
        self.open = self.close = None
        self.owner = None
        self.throws = ''
        self.annots = []   # annotation texts of a field

    @property
    def static(self):
        return 'static' in self.mods

    def param_count(self):
        return 0 if not self.params.strip() else len(split_top(self.params, ','))

    def label(self):
        if self.kind in ('method', 'ctor'):
            sig = '%s(%s)' % (self.name, compact(self.params))
            return sig + (': ' + compact(self.type) if self.kind == 'method' else '')
        return '%s: %s' % (self.name, compact(self.type)) if self.type else self.name


class TypeInfo:
    def __init__(self, kind, name, off):
        self.kind, self.name, self.off = kind, name, off
        self.line = self.col = 0
        self.open = self.close = None
        self.extends = []
        self.implements = []
        self.members = []
        self.types = []
        self.outer = None
        self.mods = set()
        self.annots = []
        self.enum_done = False
        self.implicit = False  # Java 25 compact source file: top-level methods form an implicit class

    @property
    def qualified(self):
        return (self.outer.qualified + '.' if self.outer else '') + self.name

    @property
    def binary(self):
        return (self.outer.binary + '$' if self.outer else '') + self.name

    def has_main(self):
        """static main(String[]) or, since Java 25, an instance / no-argument main()."""
        for m in self.members:
            if m.kind == 'method' and m.name == 'main':
                p = m.params.strip()
                if m.static and 'String' in p:
                    return True
                if not p or re.match(r'^(final\s+)?String\s*(\[\s*\]|\.\.\.)', p):
                    if 'private' not in m.mods and m.type == 'void':
                        return True
        return False

    def main_method(self):
        for m in self.members:
            if m.kind == 'method' and m.name == 'main':
                return m
        return None

    def fields(self, include_static=False):
        return [m for m in self.members if m.kind == 'field' and (include_static or not m.static)]

    def methods(self):
        return [m for m in self.members if m.kind == 'method']


class FileInfo:
    def __init__(self):
        self.package = ''
        self.imports = []  # (name, static, line)
        self.types = []
        self.line_starts = [0]
        self.cleaned = ''

    def all_types(self):
        out = []

        def walk(ts):
            for t in ts:
                out.append(t)
                walk(t.types)
        walk(self.types)
        return out

    def pos(self, off):
        line = bisect.bisect_right(self.line_starts, off) - 1
        return line, off - self.line_starts[line]

    def offset(self, row, col):
        if row >= len(self.line_starts):
            return len(self.cleaned)
        return self.line_starts[row] + col

    def type_at(self, off):
        best = None
        for t in self.all_types():
            if t.open is not None and t.open < off and (t.close is None or off <= t.close):
                if best is None or t.open > best.open:
                    best = t
        return best

    def member_at(self, off):
        t = self.type_at(off)
        if not t:
            return None
        for m in t.members:
            if m.open is not None and m.open < off and (m.close is None or off <= m.close):
                return m
        return None

    def mains(self):
        return [t for t in self.all_types() if t.has_main()]


def compact(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def split_top(s, sep=','):
    parts, depth, cur = [], 0, []
    for ch in s:
        if ch in '<([{':
            depth += 1
        elif ch in '>)]}':
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(''.join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append(''.join(cur))
    return [p for p in parts if p.strip()]


def _blank_annotations(h):
    return _ANNOT.sub(lambda m: ' ' * len(m.group()), h)


def parse(text, name='Main'):
    """name: class name for a compact source file (the file name without .java)."""
    info = FileInfo()
    c = clean(text)
    info.cleaned = c
    for i, ch in enumerate(text):
        if ch == '\n':
            info.line_starts.append(i + 1)
    m = _PACKAGE.search(c)
    if m:
        info.package = m.group(1)
    for m in _IMPORT.finditer(c):
        info.imports.append((m.group(2), bool(m.group(1)), info.pos(m.start(2))[0]))

    stack = []  # entries: [kind, obj, saved_paren]
    seg = 0
    paren = 0
    n = len(c)

    def ctx():
        return stack[-1] if stack else None

    implicit = []

    def implicit_type():
        if not implicit:
            t = TypeInfo('class', name, 0)
            t.implicit = True
            t.open = -1
            t.close = len(c)
            t.mods = {'final'}
            info.types.append(t)
            implicit.append(t)
        return implicit[0]

    def top_level_member(h):
        s = h.strip()
        return s and not s.startswith(('import ', 'import\t', 'package ', 'module ', 'open module'))

    def place(obj, off):
        obj.line, obj.col = info.pos(off)

    def add_field_decl(t, header, hoff):
        annots = _ANNOT.findall(header)
        h = _blank_annotations(header)
        parts = split_top(h, ',')
        if not parts:
            return
        first = parts[0].split('=')[0]
        fm = _FIELD.match(first)
        if not fm:
            return
        mods = fm.group('mods').split()
        typ = compact(fm.group('type'))
        if typ in ('return', 'throw', 'new', 'package', 'import'):
            return
        names = [(fm.group('name'), hoff + fm.start('name'))]
        off = hoff + len(parts[0]) + 1
        for p in parts[1:]:
            mm = re.match(r'\s*([\w$]+)', p)
            if mm:
                names.append((mm.group(1), off + mm.start(1)))
            off += len(p) + 1
        for name, noff in names:
            f = Member('field', name, typ, '', mods, noff)
            f.owner = t
            f.annots = annots
            place(f, noff)
            t.members.append(f)

    def enum_constants(t, header, hoff, done=True):
        t.enum_done = done
        off = hoff
        for p in split_top(header, ','):
            mm = re.match(r'\s*(?:@[\w.]+\s*)*([\w$]+)', p)
            if mm:
                m = Member('const', mm.group(1), t.name, '', ('public', 'static', 'final'), off + mm.start(1))
                m.owner = t
                place(m, off + mm.start(1))
                t.members.append(m)
            off += len(p) + 1

    def make_method(t, h, hoff, mm):
        name = mm.group('name')
        typ = mm.group('type')
        kind = 'ctor' if (not typ and name == t.name) else 'method'
        m = Member(kind, name, compact(typ or ''), compact(mm.group('params')), mm.group('mods').split(), hoff + mm.start('name'))
        m.throws = compact(mm.group('throws') or '')
        if t.kind == 'interface' and 'default' not in m.mods and 'static' not in m.mods and 'private' not in m.mods:
            m.mods.add('abstract')
        m.owner = t
        place(m, m.off)
        t.members.append(m)
        return m

    i = 0
    while i < n:
        ch = c[i]
        if ch == '(':
            paren += 1
        elif ch == ')':
            paren = max(0, paren - 1)
        elif ch == '{':
            header, hoff = c[seg:i], seg
            top = ctx()
            entry = ['block', None, paren]
            if paren == 0 and (top is None or top[0] == 'type'):
                h = _blank_annotations(header)
                tm = _TYPE_DECL.match(h)
                t_outer = top[1] if top else None
                if tm and '=' not in h[:tm.start('kind')] and 'new ' not in h[:tm.start('kind')]:
                    t = TypeInfo(tm.group('kind').lstrip('@'), tm.group('name'), hoff + tm.start('name'))
                    t.mods = set(tm.group('mods').split())
                    t.annots = _ANNOT.findall(header)
                    place(t, t.off)
                    t.open = i
                    rest = tm.group('rest')
                    if t.kind == 'record':
                        pm = re.match(r'\s*(?:<[^>]*>)?\s*\((.*?)\)', rest, re.S)
                        if pm:
                            poff = hoff + tm.start('rest') + pm.start(1)
                            for p in split_top(pm.group(1), ','):
                                fm = re.match(r'\s*(.*\S)\s+([\w$]+)\s*$', p, re.S)
                                if fm:
                                    for kind in ('field', 'method'):
                                        mem = Member(kind, fm.group(2), compact(fm.group(1)), '', ('private', 'final') if kind == 'field' else ('public',), poff + fm.start(2))
                                        mem.owner = t
                                        place(mem, mem.off)
                                        t.members.append(mem)
                                poff += len(p) + 1
                    em = re.search(r'\bextends\s+([\w$.<>,\s]+?)(?=\bimplements\b|$)', rest, re.S)
                    if em:
                        t.extends = [compact(re.sub(r'<.*>', '', x)) for x in split_top(em.group(1), ',')]
                    im = re.search(r'\bimplements\s+([\w$.<>,\s]+?)(?=\bpermits\b|$)', rest, re.S)
                    if im:
                        t.implements = [compact(re.sub(r'<.*>', '', x)) for x in split_top(im.group(1), ',')]
                    if t_outer:
                        t.outer = t_outer
                        t_outer.types.append(t)
                    else:
                        info.types.append(t)
                    entry = ['type', t, paren]
                elif t_outer is None and top_level_member(h):
                    mm = _METHOD.match(h)
                    if mm and mm.group('name') not in _KW_NOT_METHOD and mm.group('type'):
                        m = make_method(implicit_type(), h, hoff, mm)
                        m.open = i
                        entry = ['method', m, paren]
                    elif '=' in h.split('(')[0]:
                        add_field_decl(implicit_type(), h, hoff)
                elif t_outer is not None:
                    if t_outer.kind == 'enum' and not t_outer.enum_done:
                        enum_constants(t_outer, h, hoff, done=False)
                    elif '=' in h.split('(')[0]:
                        add_field_decl(t_outer, header, hoff)
                    else:
                        mm = _METHOD.match(h)
                        if mm and mm.group('name') not in _KW_NOT_METHOD:
                            m = make_method(t_outer, h, hoff, mm)
                            m.open = i
                            entry = ['method', m, paren]
            stack.append(entry)
            seg = i + 1
        elif ch == '}':
            if stack:
                kind, obj, saved = stack.pop()
                if kind == 'type':
                    if obj.kind == 'enum' and not obj.enum_done:
                        enum_constants(obj, c[seg:i], seg)
                    obj.close = i
                elif kind == 'method':
                    obj.close = i
                paren = saved
            seg = i + 1
        elif ch == ';':
            top = ctx()
            if paren == 0 and top is None and top_level_member(c[seg:i]):
                h = _blank_annotations(c[seg:i])
                if _FIELD.match(h.split('=')[0]) or _METHOD.match(h):
                    t = implicit_type()
                    mm = _METHOD.match(h)
                    if '=' not in h.split('(')[0] and mm and mm.group('type'):
                        make_method(t, h, seg, mm)
                    else:
                        add_field_decl(t, h, seg)
            if paren == 0 and top is not None and top[0] == 'type':
                t = top[1]
                header, hoff = c[seg:i], seg
                if t.kind == 'enum' and not t.enum_done:
                    enum_constants(t, header, hoff)
                else:
                    h = _blank_annotations(header)
                    if '=' in h.split('(')[0]:
                        add_field_decl(t, header, hoff)
                    else:
                        mm = _METHOD.match(h)
                        if mm and mm.group('name') not in _KW_NOT_METHOD and mm.group('type'):
                            make_method(t, h, hoff, mm)
                        else:
                            add_field_decl(t, header, hoff)
            if paren == 0:
                seg = i + 1
        i += 1
    return info


_cache = {}


def parse_cached(key, version, text_fn, name='Main'):
    hit = _cache.get(key)
    if hit and hit[0] == version:
        return hit[1]
    info = parse(text_fn(), name)
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (version, info)
    return info
