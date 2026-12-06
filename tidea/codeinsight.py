"""Code insight: type resolution, completion, postfix/live templates, declaration lookup."""
import os
import re
import threading
import time

from . import asm, javaparse, lombok
from .highlight import KEYWORDS, PRIMITIVES
from .javaparse import split_top, compact
from .javatools import Helper
from .util import fuzzy, strip_packages
from . import errlog

PKG_ORDER = ['java.lang', 'java.util', 'java.io', 'java.nio.file', 'java.time', 'java.util.function',
             'java.util.stream', 'java.math', 'java.util.concurrent', 'java.net', 'java.text', 'java.nio',
             'java.util.regex', 'java.net.http', 'java.sql', 'javax.swing', 'java.awt', 'java.awt.event']
NUMERIC = {'int', 'long', 'short', 'byte', 'double', 'float', 'char'}
BOXES = {'int': 'java.lang.Integer', 'long': 'java.lang.Long', 'double': 'java.lang.Double', 'float': 'java.lang.Float',
         'boolean': 'java.lang.Boolean', 'char': 'java.lang.Character', 'short': 'java.lang.Short', 'byte': 'java.lang.Byte'}
OBJECT_METHODS = {'wait', 'notify', 'notifyAll', 'getClass', 'hashCode', 'equals', 'toString', 'clone', 'finalize'}
KW_SPACE = set(KEYWORDS) - {'true', 'false', 'null', 'this', 'super', 'break', 'continue', 'default'}

LIVE_TEMPLATES = {
    'psvm': ('main() method declaration', 'public static void main(String[] args) {\n    $END$\n}'),
    'main': ('main() method declaration', 'public static void main(String[] args) {\n    $END$\n}'),
    'sout': ('Prints a string to System.out', 'System.out.println($END$);'),
    'souf': ('Prints a formatted string to System.out', 'System.out.printf("$END$%n");'),
    'serr': ('Prints a string to System.err', 'System.err.println($END$);'),
    'soutm': ('Prints current class and method names', 'System.out.println("$CLASS$.$METHOD$");$END$'),
    'soutv': ('Prints a value to System.out', 'System.out.println("$VAR$ = " + $VAR$);$END$'),
    'fori': ('Create iteration loop', 'for (int i = 0; i < $END$; i++) {\n    \n}'),
    'iter': ('Iterate Iterable or array', 'for (var item : $END$) {\n    \n}'),
    'itar': ('Iterate elements of array', 'for (int i = 0; i < $ARR$.length; i++) {\n    var e = $ARR$[i];\n    $END$\n}'),
    'ifn': ('Inserts "if null" statement', 'if ($END$ == null) {\n    \n}'),
    'inn': ('Inserts "if not null" statement', 'if ($END$ != null) {\n    \n}'),
    'psf': ('public static final', 'public static final $END$'),
    'psfs': ('public static final String', 'public static final String $END$'),
    'psfi': ('public static final int', 'public static final int $END$'),
    'prsf': ('private static final', 'private static final $END$'),
    'thr': ('throw new', 'throw new $END$'),
    'St': ('String', 'String $END$'),
    'lst': ('Fetches last element of an array', '$ARR$[$ARR$.length - 1]$END$'),
    'try': ('try/catch block', 'try {\n    $END$\n} catch (Exception e) {\n    throw new RuntimeException(e);\n}'),
    'sw': ('switch statement', 'switch ($END$) {\n    case 1 -> {\n    }\n    default -> {\n    }\n}'),
    'scan': ('Scanner reading System.in', 'Scanner scanner = new Scanner(System.in);\n$END$'),
}

POSTFIX = {
    'var': 'Introduce local variable', 'sout': 'System.out.println(expr)', 'serr': 'System.err.println(expr)',
    'for': 'Iterate over elements', 'iter': 'Iterate over elements', 'fori': 'Iterate with index',
    'forr': 'Iterate with index in reverse order', 'if': 'if (expr)', 'else': 'if (!expr)',
    'not': 'Negate boolean expression', 'nn': 'if (expr != null)', 'notnull': 'if (expr != null)',
    'null': 'if (expr == null)', 'return': 'return expr', 'par': 'Parenthesize expression',
    'while': 'while (expr)', 'throw': 'throw expr', 'try': 'try { expr } catch', 'cast': '((SomeType) expr)',
    'field': 'Introduce field', 'new': 'new Type()', 'opt': 'Optional.ofNullable(expr)', 'stream': 'Arrays.stream(expr)',
}


class Item:
    __slots__ = ('label', 'kind', 'detail', 'right', 'insert', 'fqcn', 'params', 'score', 'prio', 'template', 'postfix', 'expr_start', 'lsp')

    def __init__(self, label, kind, detail='', right='', insert=None, fqcn=None, params=-1, prio=5):
        self.label, self.kind, self.detail, self.right = label, kind, detail, right
        self.insert = insert if insert is not None else label
        self.fqcn, self.params, self.prio = fqcn, params, prio
        self.score = 0
        self.template = None
        self.postfix = None
        self.expr_start = None
        self.lsp = None


class TypeRef:
    __slots__ = ('name', 'args', 'dims', 'proj', 'static')

    def __init__(self, name, args=(), dims=0, proj=None, static=False):
        self.name, self.args, self.dims, self.proj, self.static = name, list(args), dims, proj, static

    @property
    def simple(self):
        return self.name.rsplit('.', 1)[-1].split('$')[-1]

    def display(self):
        s = self.simple
        if self.args:
            s += '<' + ', '.join(a.display() if a else '?' for a in self.args) + '>'
        return s + '[]' * self.dims

    def element(self):
        if self.dims:
            return TypeRef(self.name, self.args, self.dims - 1, self.proj)
        if len(self.args) == 1:
            return self.args[0]
        return None


class MemberInfo:
    __slots__ = ('kind', 'name', 'params', 'ret', 'ret_erasure', 'static', 'count', 'owner_ref', 'decl', 'ctx')

    def __init__(self, kind, name, params='', ret='', ret_erasure='', static=False, count=0, owner_ref=None, decl=None, ctx=None):
        self.kind, self.name, self.params, self.ret, self.ret_erasure = kind, name, params, ret, ret_erasure
        self.static, self.count, self.owner_ref, self.decl, self.ctx = static, count, owner_ref, decl, ctx


def backward_expr(text, end):
    """Find start of a Java expression chain ending at index end (exclusive)."""
    i = end - 1
    while i >= 0:
        c = text[i]
        if c.isalnum() or c in '_$.':
            i -= 1
        elif c in ')]>':
            opener = {')': '(', ']': '[', '>': '<'}[c]
            depth = 0
            j = i
            while j >= 0:
                if text[j] == c:
                    depth += 1
                elif text[j] == opener:
                    depth -= 1
                    if depth == 0:
                        break
                elif text[j] == '"':
                    k = text.rfind('"', 0, j)
                    j = k if k >= 0 else j
                elif c == '>' and text[j] in ';{}()=':
                    return i + 1
                j -= 1
            if j < 0:
                break
            i = j - 1
        elif c == '"':
            k = i - 1
            while k >= 0 and (text[k] != '"' or (k > 0 and text[k - 1] == '\\')):
                k -= 1
            if k < 0:
                break
            i = k - 1
        elif c in ' \t\n':
            k = i
            while k >= 0 and text[k] in ' \t\n':
                k -= 1
            if k >= 2 and text[k - 2:k + 1] == 'new' and (k < 3 or not (text[k - 3].isalnum() or text[k - 3] in '_$')):
                i = k - 3
                break
            if k >= 0 and text[k] == '.':
                i = k
                continue
            break
        else:
            break
    start = i + 1
    while start < end and text[start] in ' \t\n.':
        start += 1
    return start


def split_chain(expr):
    parts, depth, cur, q = [], 0, [], None
    for i, ch in enumerate(expr):
        if q:
            cur.append(ch)
            if ch == q and expr[i - 1] != '\\':
                q = None
            continue
        if ch in '"\'':
            q = ch
        elif ch in '([<':
            depth += 1
        elif ch in ')]>':
            depth -= 1
        if ch == '.' and depth == 0 and not (cur and ''.join(cur).strip().isdigit()):
            parts.append(''.join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append(''.join(cur).strip())
    return parts


class Intel:
    def __init__(self, app):
        self.app = app
        self.helper = Helper()
        self.jdk = {}           # simple -> [fqcn]
        self.jdk_set = set()
        self.packages = set()
        self.loaded = False
        self.loading = False        # the classes of the JDK are being read (Java is started only for Java and Kotlin)
        self.members_cache = {}
        self.lock = threading.Lock()
        self._lazy = {}
        self.jedi_lock = threading.Lock()

    def start(self):
        """The classes of the JDK are read when the project has Java or Kotlin: a project of other languages starts no Java."""
        threading.Thread(target=lambda: self.wanted() and self.need(), daemon=True).start()

    def wanted(self):
        p = self.app.project
        if not p:
            return False
        if p.config.get('lang') in ('java', 'kotlin') or any(b.lang in ('java', 'kotlin') for b in list(self.app.buffers)):
            return True
        return bool(p.java_files())

    def need(self):
        """Read the classes of the JDK now (a Java or Kotlin file was opened), once."""
        if self.loaded or self.loading:
            return
        self.loading = True
        self.app.wake()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            cp = self.app.project.compile_classpath() if self.app.project else ''
            rows = self.helper.request('CLASSES', cp)
            jdk, s, pk = {}, set(), set()
            for r in rows:
                if r[0] == 'C':
                    fq = r[1]
                    s.add(fq)
                    pkg, _, simple = fq.rpartition('.')
                    jdk.setdefault(simple, []).append(fq)
                    while pkg:
                        pk.add(pkg)
                        pkg = pkg.rpartition('.')[0]
            for lst in jdk.values():
                lst.sort(key=lambda f: (class_prio(f), f))
            self.jdk, self.jdk_set, self.packages = jdk, s, pk
            self.loaded = True
            self.app.wake()
        except Exception as e:  # noqa: BLE001
            self.app.post(lambda e=e: self.app.status('JDK index unavailable: %s' % e, error=True))
        finally:
            self.loading = False
            self.app.wake()

    def close(self):
        self.helper.close()

    # ---------------- class resolution ----------------
    def project_types(self, name):
        return self.app.project.index.get(name, []) if self.app.project else []

    def resolve_class(self, name, finfo, owner=None):
        name = re.sub(r'<.*>', '', name).replace('[]', '').replace('...', '').strip()
        if not name or name in PRIMITIVES:
            return None
        if '.' in name:
            first, rest = name.split('.', 1)
            base = self.resolve_class(first, finfo, owner)
            if base:
                if base.proj:
                    for t in base.proj[1].types:
                        if t.name == rest.split('.')[0]:
                            return TypeRef(base.name + '.' + t.name, proj=(base.proj[0], t, base.proj[2]))
                cand = base.name + '$' + rest.replace('.', '$')
                return TypeRef(cand)
            if name in self.jdk_set:
                return TypeRef(name)
            for q, f, t, fi in self.app.project.classes_by_qualified(name) if self.app.project else []:
                return TypeRef(q, proj=(f, t, fi))
            return None
        if owner is not None:
            # nested classes of the owner JDK type
            info = self.jdk_members(owner.name) if not owner.proj else None
            if info and name in info['inner']:
                return TypeRef(info['inner'][name])
        if finfo is not None:
            for t in finfo.all_types():
                if t.name == name:
                    q = (finfo.package + '.' if finfo.package else '') + t.qualified
                    path = self._path_of(finfo)
                    return TypeRef(q, proj=(path, t, finfo))
            for imp, static, _ in finfo.imports:
                if not static and imp.endswith('.' + name):
                    ref = self._by_fqcn(imp)
                    if ref:
                        return ref
        if finfo is not None:
            for owner_ref, member in self.static_imports(finfo):
                if member not in (None, name):
                    continue
                for m in self.members(owner_ref):
                    if m.kind == 'class' and m.name == name:
                        return self.member_type(m)
        pkg = finfo.package if finfo else ''
        lst = self.project_types(name)
        if lst:
            lst = sorted(lst, key=lambda x: x[3].package != pkg)
            q, f, t, fi = lst[0]
            return TypeRef(q, proj=(f, t, fi))
        if 'java.lang.' + name in self.jdk_set:
            return TypeRef('java.lang.' + name)
        if finfo is not None:
            for imp, static, _ in finfo.imports:
                if imp.endswith('.*') and not static:
                    cand = imp[:-2] + '.' + name
                    if cand in self.jdk_set:
                        return TypeRef(cand)
                    for q, f, t, fi in self.project_types(name):
                        if q == cand:
                            return TypeRef(q, proj=(f, t, fi))
        if name.endswith('Builder') and len(name) > 7:   # generated by Lombok's @Builder
            ref = self.resolve_class(name[:-7], finfo)
            b = lombok.builder_type(ref.proj[1], ref.proj[2]) if ref and ref.proj else None
            if b:
                return TypeRef(ref.name + '.' + name, proj=(ref.proj[0], b, ref.proj[2]))
        return None

    def by_qualified(self, fq):
        """Resolve a fully qualified (possibly nested, dotted) class name without simple-name lookup."""
        if self.app.project:
            for q, f, t, fi in self.app.project.classes_by_qualified(fq):
                return TypeRef(q, proj=(f, t, fi))
        if fq in self.jdk_set:
            return TypeRef(fq)
        parts = fq.split('.')
        for i in range(len(parts) - 1, 0, -1):
            outer = '.'.join(parts[:i])
            if outer in self.jdk_set:
                return TypeRef(outer + '$' + '$'.join(parts[i:]))
        return None

    def static_imports(self, finfo):
        """[(owner TypeRef, member name or None for '*')] for `import static` declarations."""
        res = []
        for imp, static, _ in finfo.imports:
            if not static:
                continue
            owner, _, member = imp.rpartition('.')
            ref = self.by_qualified(owner)
            if ref is not None:
                ref.static = True
                res.append((ref, None if member == '*' else member))
        return res

    def static_imported_members(self, finfo):
        out = []
        for ref, member in self.static_imports(finfo):
            for m in self.members(ref):
                if (m.static or m.kind == 'class') and (member is None or m.name == member):
                    out.append(m)
        return out

    def _by_fqcn(self, fq):
        if fq in self.jdk_set or not self.app.project:
            return TypeRef(fq)
        for q, f, t, fi in self.project_types(fq.rsplit('.', 1)[-1]):
            if q == fq:
                return TypeRef(q, proj=(f, t, fi))
        return TypeRef(fq)

    def _path_of(self, finfo):
        for f, st in self.app.project._index_stamp.items() if self.app.project else []:
            if st[-1] is finfo:
                return f
        buf = self.app.buf
        return buf.path if buf else None

    def parse_type(self, text, finfo, owner=None, tvars=None):
        """Parse a source/display type like Map<String, List<Integer>>[] into a TypeRef."""
        text = compact(text).replace('...', '[]')
        if not text or text == '?':
            return None
        text = re.sub(r'^\?\s+(extends|super)\s+', '', text)
        dims = 0
        while text.endswith('[]'):
            dims += 1
            text = text[:-2].strip()
        args = []
        m = re.match(r'^([\w$.]+)\s*<(.*)>$', text)
        base = text
        if m:
            base = m.group(1)
            args = [self.parse_type(a, finfo, owner, tvars) for a in split_top(m.group(2), ',')]
        if tvars and base in tvars:
            t = tvars[base]
            if t is None:
                return TypeRef('java.lang.Object', dims=dims)
            return TypeRef(t.name, t.args, t.dims + dims, t.proj)
        if base in PRIMITIVES:
            return TypeRef(base, dims=dims)
        if len(base) == 1 and base.isupper() and not self.resolve_class(base, finfo, owner):
            return TypeRef('java.lang.Object', dims=dims)
        ref = self.resolve_class(base, finfo, owner)
        if ref is None:
            return None
        ref.args, ref.dims = args, dims
        return ref

    # ---------------- members ----------------
    def jdk_members(self, fqcn):
        if fqcn in self.members_cache:
            return self.members_cache[fqcn]
        info = None
        try:
            cp = self.app.project.run_classpath() if self.app.project else ''
            rows = self.helper.request('MEMBERS', cp, fqcn)
            if not any(r[0] == 'X' for r in rows):
                info = {'kind': 'class', 'super': '', 'tparams': [], 'methods': [], 'fields': [], 'inner': {}}
                for r in rows:
                    if r[0] == 'T':
                        info['kind'], info['super'] = r[1], r[2]
                        info['tparams'] = [x for x in (r[3] if len(r) > 3 else '').split(',') if x]
                    elif r[0] == 'M':
                        info['methods'].append((r[1], r[2], r[3], r[4], r[5] == '1', int(r[6])))
                    elif r[0] == 'F':
                        info['fields'].append((r[1], r[2], r[3], r[4] == '1'))
                    elif r[0] == 'I':
                        info['inner'][r[1]] = r[2]
        except RuntimeError:
            info = None
        self.members_cache[fqcn] = info
        return info

    def members(self, ref, depth=0):
        """All accessible members of a type (for completion)."""
        out = []
        if ref is None or depth > 6:
            return out
        if ref.dims:
            out.append(MemberInfo('field', 'length', ret='int', ret_erasure='int'))
            out.append(MemberInfo('method', 'clone', ret=ref.display(), ret_erasure=ref.name, count=0, owner_ref=ref))
            return out + [m for m in self.members(TypeRef('java.lang.Object'), depth + 1) if m.name != 'clone']
        if ref.name in PRIMITIVES:
            return out
        if ref.proj:
            path, t, finfo = ref.proj
            for m in t.members + lombok.generated_members(t, finfo):
                if m.kind == 'ctor':
                    continue
                kind = 'method' if m.kind == 'method' else 'field'
                out.append(MemberInfo(kind, m.name, compact(m.params), m.type, '', m.static or m.kind == 'const',
                                      m.param_count(), ref, m, finfo))
            for nt in t.types:
                out.append(MemberInfo('class', nt.name, static=True, owner_ref=ref, decl=nt, ctx=finfo))
            sup = None
            if t.extends and t.kind != 'interface':
                sup = self.resolve_class(t.extends[0], finfo)
            elif t.kind == 'enum':
                sup = TypeRef('java.lang.Enum', [ref])
            elif t.kind == 'record':
                sup = TypeRef('java.lang.Record')
            if sup is None:
                sup = TypeRef('java.lang.Object')
            supers = [sup]
            if t.kind == 'interface':
                supers = [self.resolve_class(x, finfo) for x in t.extends] + [TypeRef('java.lang.Object')]
            else:
                supers += [self.resolve_class(x, finfo) for x in t.implements]
            seen = {(m.name, m.params) for m in out}
            for s in supers:
                if s is None or s.name == ref.name:
                    continue
                for m in self.members(s, depth + 1):
                    key = (m.name, m.params)
                    if key not in seen and m.kind != 'class':
                        seen.add(key)
                        out.append(m)
            return out
        info = self.jdk_members(ref.name)
        if not info:
            return out
        for name, params, ret, erasure, static, count in info['methods']:
            out.append(MemberInfo('method', name, params, ret, erasure, static, count, ref))
        for name, typ, erasure, static in info['fields']:
            out.append(MemberInfo('field', name, '', typ, erasure, static, 0, ref))
        for simple, binary in info['inner'].items():
            out.append(MemberInfo('class', simple, ret_erasure=binary, static=True, owner_ref=ref))
        return out

    def member_type(self, m):
        """Type of a field / return type of a method, with generic substitution."""
        owner = m.owner_ref
        if m.kind == 'class':
            if m.decl is not None:
                q = owner.name + '.' + m.name
                return TypeRef(q, proj=(owner.proj[0], m.decl, m.ctx), static=True)
            return TypeRef(m.ret_erasure, static=True)
        if m.decl is not None:  # project source member
            return self.parse_type(m.ret, m.ctx)
        tvars = {}
        if owner is not None and not owner.proj:
            info = self.jdk_members(owner.name)
            if info:
                for i, tp in enumerate(info['tparams']):
                    tvars[tp] = owner.args[i] if i < len(owner.args) else None
        ret = m.ret
        if ret in tvars:
            return self.parse_type(ret, None, owner, tvars)
        if '<' in ret or ret.endswith('[]'):
            t = self.parse_type(ret, None, owner, tvars)
            if t is not None:
                if m.ret_erasure and not m.ret_erasure.endswith('[]') and m.ret_erasure not in PRIMITIVES:
                    t.name = m.ret_erasure
                return t
        er = m.ret_erasure or ret
        if er in PRIMITIVES:
            return TypeRef(er)
        dims = 0
        while er.endswith('[]'):
            dims += 1
            er = er[:-2]
        if len(ret) == 1 and ret.isupper():
            return TypeRef('java.lang.Object', dims=dims)
        return TypeRef(er, dims=dims)

    # ---------------- context helpers ----------------
    def file_context(self, buf):
        info = javaparse.parse_cached(('buf', buf.uid), buf.version, buf.text, class_name(buf.path))
        self._lazy[buf.uid] = (time.time(), info)
        return info

    def file_context_lazy(self, buf):
        """For painting: big files are re-parsed at most twice a second while typing."""
        hit = self._lazy.get(buf.uid)
        if hit and len(buf.lines) > 1500 and time.time() - hit[0] < 0.5:
            return hit[1]
        return self.file_context(buf)

    def var_type(self, name, cleaned, off, finfo, depth=0):
        before = cleaned[:off]
        pat = re.compile(r'((?:[^\W\d]|\$)[\w$.]*\s*(?:<[^;{}()=]*>)?\s*(?:\[\s*\])*(?:\s*\.\.\.)?)\s+' + re.escape(name) + r'(?![\w$])\s*(?=[=;,:)\[])')
        best = None
        for m in pat.finditer(before):
            t = m.group(1).strip()
            first = t.split('<')[0].strip()
            if first in ('return', 'new', 'throw', 'else', 'case', 'instanceof', 'yield', 'import', 'package', 'goto', 'assert') or first in ('class', 'interface', 'enum'):
                continue
            best = (t, m.end())
        if best:
            t, end = best
            if t == 'var':
                m = re.compile(r'\s*=\s*').match(before, end)
                if m:
                    init_end = before.find(';', m.end())
                    if init_end < 0:
                        init_end = len(before)
                    init = before[m.end():init_end].strip()
                    return self.expr_type(init, cleaned, off, finfo, depth + 1) if depth < 4 else None
                m2 = re.compile(r'\s*:\s*').match(before, end)
                if m2:
                    close = before.find(')', m2.end())
                    coll = before[m2.end():close if close > 0 else len(before)].strip()
                    ct = self.expr_type(coll, cleaned, off, finfo, depth + 1) if depth < 4 else None
                    return ct.element() if ct else None
                return None
            t = t.replace('...', '[]')
            return self.parse_type(t, finfo)
        cls = finfo.type_at(off)
        if cls:
            for m in self.members(self._type_ref(cls, finfo)):
                if m.kind == 'field' and m.name == name:
                    return self.member_type(m)
        return None

    def _type_ref(self, t, finfo):
        q = (finfo.package + '.' if finfo.package else '') + t.qualified
        return TypeRef(q, proj=(self._path_of(finfo), t, finfo))

    def expr_type(self, expr, cleaned, off, finfo, depth=0):
        expr = expr.strip()
        if not expr:
            return None
        parts = split_chain(expr)
        cur = None
        pkg = None
        for idx, seg in enumerate(parts):
            seg = seg.strip()
            if idx == 0:
                cur, pkg = self._first_segment(seg, cleaned, off, finfo, depth)
                if cur is None and pkg is None:
                    return None
                continue
            if pkg is not None:
                cand = pkg + '.' + seg
                if cand in self.jdk_set:
                    cur, pkg = TypeRef(cand, static=True), None
                else:
                    ref = None
                    for q, f, t, fi in self.project_types(seg):
                        if q == cand:
                            ref = TypeRef(q, proj=(f, t, fi), static=True)
                    if ref:
                        cur, pkg = ref, None
                    else:
                        pkg = cand
                continue
            if cur is None:
                return None
            m = re.match(r'^([\w$]+)\s*(\(.*\))?\s*((?:\[.*?\])*)$', seg, re.S)
            if not m:
                return None
            name, call, idxs = m.group(1), m.group(2), m.group(3)
            found = None
            for mem in self.members(cur):
                if call is not None and mem.kind == 'method' and mem.name == name:
                    if found is None or (mem.count == len(split_top(call[1:-1], ','))):
                        found = mem
                elif call is None and mem.kind in ('field', 'class') and mem.name == name:
                    found = mem
                    break
            if found is None:
                return None
            cur = self.member_type(found)
            if cur is not None and idxs:
                cur = TypeRef(cur.name, cur.args, max(0, cur.dims - idxs.count('[')), cur.proj)
        return cur

    def _first_segment(self, seg, cleaned, off, finfo, depth):
        if seg.startswith('"'):
            return TypeRef('java.lang.String'), None
        if seg.startswith("'"):
            return TypeRef('char'), None
        if re.match(r'^\d+[lL]$', seg):
            return TypeRef('long'), None
        if re.match(r'^\d+$', seg):
            return TypeRef('int'), None
        if re.match(r'^[\d.]+[dDfF]?$', seg):
            return TypeRef('double'), None
        cls = finfo.type_at(off)
        if seg == 'this' and cls:
            return self._type_ref(cls, finfo), None
        if seg == 'super' and cls and cls.extends:
            return self.resolve_class(cls.extends[0], finfo), None
        m = re.match(r'^new\s+([\w$.]+)\s*(<.*?>)?\s*(\(.*\)|\[.*\].*|\{.*\})\s*$', seg, re.S)
        if m:
            targs = m.group(2) or ''
            if targs == '<>':
                targs = ''
            t = self.parse_type(m.group(1) + targs, finfo)
            if t and m.group(3).startswith('['):
                t.dims = m.group(3).count('[')
            return t, None
        if seg.startswith('(('):
            mm = re.match(r'^\(\(\s*([\w$.<>\[\], ]+)\s*\)', seg)
            if mm:
                return self.parse_type(mm.group(1), finfo), None
        m = re.match(r'^([\w$]+)\s*(\(.*\))?\s*((?:\[.*?\])*)$', seg, re.S)
        if not m:
            return None, None
        name, call, idxs = m.group(1), m.group(2), m.group(3)
        if call is not None:
            if cls:
                for mem in self.members(self._type_ref(cls, finfo)):
                    if mem.kind == 'method' and mem.name == name:
                        return self.member_type(mem), None
            for mem in self.static_imported_members(finfo):
                if mem.kind == 'method' and mem.name == name:
                    return self.member_type(mem), None
            return None, None
        t = self.var_type(name, cleaned, off, finfo, depth)
        if t is not None:
            if idxs:
                t = TypeRef(t.name, t.args, max(0, t.dims - idxs.count('[')), t.proj)
            return t, None
        if name[:1].isupper():
            ref = self.resolve_class(name, finfo)
            if ref:
                ref.static = True
                return ref, None
        if name in self.packages or any(p.startswith(name + '.') for p in ('java', 'javax')):
            return None, name
        return None, None

    # ---------------- completion ----------------
    def complete(self, buf, explicit=False):
        """Returns (start_col, items) or None."""
        if buf.is_java and hasattr(self.app, 'lsp') and self.app.lsp and self.app.lsp.active('java'):
            return self.complete_other(buf, explicit)
        if not buf.is_java:
            return self.complete_other(buf, explicit) if buf.lang else None
        line = buf.lines[buf.row]
        col = buf.col
        kind = buf.hl.kind_at(buf.row, col)
        if kind in ('comment', 'doc', 'string'):
            return None
        m = re.search(r'[\w$]*$', line[:col])
        prefix = m.group()
        start = col - len(prefix)
        finfo = self.file_context(buf)
        cleaned = finfo.cleaned
        off = finfo.offset(buf.row, col)
        items = []
        before_line = line[:start]
        if re.match(r'^\s*import\s+(static\s+)?[\w.]*$', before_line):
            pkg = before_line.split()[-1].rstrip('.') if before_line.strip() != 'import' else ''
            if pkg in ('import', 'static'):
                pkg = ''
            items = self._package_items(pkg)
        elif re.match(r'^\s*package\s+[\w.]*$', before_line):
            return None
        elif start > 0 and line[start - 1] == '.' or (start > 0 and re.search(r'\.\s*$', before_line)):
            dot = before_line.rstrip().rfind('.')
            if dot < 0:
                return None
            dot_off = finfo.offset(buf.row, dot)
            expr_start = backward_expr(cleaned, dot_off)
            expr = cleaned[expr_start:dot_off]
            if not expr.strip() or re.match(r'^\d+$', expr.strip()):
                return None
            items = self._member_items(expr, cleaned, off, finfo)
            if items is None:
                items = []
            first_char_cls = expr.strip()[:1]
            ref_static = getattr(self, '_last_static', False)
            if not ref_static and first_char_cls:
                for name, desc in POSTFIX.items():
                    it = Item(name, 'postfix', desc, 'postfix', prio=8)
                    it.postfix = name
                    it.expr_start = expr_start
                    items.append(it)
        else:
            if not prefix and not explicit:
                return None
            new_ctx = re.search(r'\bnew\s+$', before_line) is not None
            items = self._general_items(cleaned, off, finfo, prefix, new_ctx)
        res = []
        for it in items:
            sc = fuzzy(prefix, it.label)
            if sc is None:
                continue
            # like IntelliJ: prefix / camel-hump matches only; substrings for own symbols
            if prefix and (sc < 4000 or (sc < 6000 and it.kind in ('class', 'keyword', 'template', 'postfix'))):
                continue
            it.score = sc
            res.append(it)
        if not res:
            return None
        res.sort(key=lambda it: (-(it.score >= 10000), it.prio, -it.score, it.label.lower()))
        exact = [it for it in res if it.label == prefix and it.kind not in ('template', 'postfix')]
        if exact and len(res) == 1 and not explicit:
            return None
        return start, res[:300]

    def _package_items(self, pkg):
        items = []
        seen = set()
        if pkg:
            for p in self.packages:
                if p.startswith(pkg + '.'):
                    sub = p[len(pkg) + 1:].split('.')[0]
                    if sub not in seen:
                        seen.add(sub)
                        items.append(Item(sub, 'package', p, prio=1))
            for simple, fqs in self.jdk.items():
                for fq in fqs:
                    if fq.rpartition('.')[0] == pkg:
                        items.append(Item(simple, 'class', fq, prio=2))
            if self.app.project:
                for name, q, f, t, info in self.app.project.classes():
                    if info.package == pkg and t.outer is None:
                        items.append(Item(name, 'class', q, prio=1))
            items.append(Item('*', 'package', 'all classes', prio=3))
        else:
            for p in ('java', 'javax'):
                items.append(Item(p, 'package', p, prio=1))
            if self.app.project:
                for name, q, f, t, info in self.app.project.classes():
                    if info.package:
                        top = info.package.split('.')[0]
                        if top not in seen:
                            seen.add(top)
                            items.append(Item(top, 'package', top, prio=0))
        return items

    def _member_items(self, expr, cleaned, off, finfo):
        self._last_static = False
        t = self.expr_type(expr, cleaned, off, finfo)
        if t is None:
            parts = split_chain(expr)
            # package path like java.util.
            if all(re.match(r'^[^\W\d][\w]*$', p) and not p[0].isupper() for p in parts):
                pkg = '.'.join(parts)
                if pkg in self.packages:
                    self._last_static = True
                    return self._package_items(pkg)
            return []
        static = t.static
        self._last_static = static
        items = []
        seen = set()
        subst = self._tvar_display(t)
        for m in self.members(t):
            if static and not m.static:
                continue
            if not static and (m.kind == 'class' or m.static):
                continue
            if m.kind == 'method':
                key = (m.name, m.params)
                if key in seen:
                    continue
                seen.add(key)
                ret = subst(m.ret)
                it = Item(m.name, 'method', '(%s)' % subst(m.params), compact_type(ret), params=m.count,
                          prio=0 if m.decl is not None else 3 if m.name in OBJECT_METHODS else 1)
                if m.static and not static:
                    it.prio = 4
            elif m.kind == 'field':
                it = Item(m.name, 'field', '', compact_type(subst(m.ret)), prio=0 if m.decl is not None else 1)
            else:
                it = Item(m.name, 'class', '', '', prio=2)
            items.append(it)
        if static:
            items.append(Item('class', 'keyword', '', 'Class<%s>' % t.simple, prio=5))
            if t.proj and t.proj[1].kind != 'interface':
                pass
        if t.dims == 0 and t.name in PRIMITIVES:
            return []
        return items

    def _tvar_display(self, t):
        """Function replacing a JDK type's type variables (E, K, V…) by the actual type arguments."""
        mapping = {}
        if t is not None and not t.proj and t.args:
            info = self.jdk_members(t.name)
            if info:
                for i, tp in enumerate(info['tparams']):
                    if i < len(t.args) and t.args[i] is not None:
                        mapping[tp] = t.args[i].display()
        if not mapping:
            return lambda s: s
        rx = re.compile(r'\b(' + '|'.join(re.escape(k) for k in mapping) + r')\b')
        return lambda s: rx.sub(lambda m: mapping[m.group(1)], s or '')

    def _general_items(self, cleaned, off, finfo, prefix, new_ctx):
        items = []
        names = set()
        cls = finfo.type_at(off)
        meth = finfo.member_at(off)
        if not new_ctx:
            # locals and parameters
            if meth is not None:
                body = cleaned[meth.open:off]
                for m in re.finditer(r'((?:[^\W\d]|\$)[\w$.]*\s*(?:<[^;{}()=]*>)?(?:\s*\[\s*\])*)\s+((?:[^\W\d]|\$)[\w$]*)\s*(?=[=;,:)])', body):
                    typ, name = m.group(1).strip(), m.group(2)
                    if typ.split('<')[0] in KEYWORDS - PRIMITIVES or name in KEYWORDS or name in names or name[0].isupper():
                        continue
                    names.add(name)
                    items.append(Item(name, 'var', '', compact_type(typ), prio=0))
                for p in split_top(meth.params, ','):
                    mm = re.match(r'\s*(?:final\s+)?(.*\S)\s+([\w$]+)\s*$', p)
                    if mm and mm.group(2) not in names:
                        names.add(mm.group(2))
                        items.append(Item(mm.group(2), 'param', '', compact_type(mm.group(1)), prio=0))
                for m in re.finditer(r'\(?\s*((?:[^\W\d]|\$)[\w$]*)\s*\)?\s*->', body):
                    if m.group(1) not in names and not m.group(1)[0].isupper():
                        names.add(m.group(1))
                        items.append(Item(m.group(1), 'var', '', 'lambda param', prio=0))
            if cls is not None:
                in_static = meth is not None and meth.static
                seen = set()
                for m in self.members(self._type_ref(cls, finfo)):
                    if m.kind == 'class':
                        continue
                    key = (m.name, m.params, m.kind)
                    if key in seen or m.name in names:
                        continue
                    seen.add(key)
                    if m.kind == 'method':
                        it = Item(m.name, 'method', '(%s)' % m.params, compact_type(m.ret), params=m.count,
                                  prio=1 if m.decl is not None else 3)
                    else:
                        it = Item(m.name, 'field', '', compact_type(m.ret), prio=1 if m.decl is not None else 3)
                    if in_static and not m.static:
                        it.prio += 2
                    items.append(it)
            for kw in sorted(KEYWORDS):
                items.append(Item(kw, 'keyword', prio=2))
            seen_si = set()
            for m in self.static_imported_members(finfo):
                key = (m.name, m.params, m.kind)
                if key in seen_si or m.name in names:
                    continue
                seen_si.add(key)
                if m.kind == 'method':
                    items.append(Item(m.name, 'method', '(%s)' % m.params, compact_type(m.ret), params=m.count, prio=1))
                elif m.kind == 'field':
                    items.append(Item(m.name, 'field', '', compact_type(m.ret), prio=1))
                else:
                    items.append(Item(m.name, 'class', '', 'static import', prio=1))
            for name, (desc, body) in LIVE_TEMPLATES.items():
                it = Item(name, 'template', desc, 'template', prio=2)
                it.template = body
                items.append(it)
        # classes
        seen_cls = set()
        if self.app.project:
            for name, q, f, t, info in self.app.project.classes():
                if prefix and fuzzy(prefix, name) is None:
                    continue
                if q in seen_cls:
                    continue
                seen_cls.add(q)
                it = Item(name, 'class', '', q.rpartition('.')[0] or '(default package)', fqcn=q if t.outer is None else None, prio=1 if not new_ctx else 0)
                items.append(it)
        if prefix:
            pl = prefix[0].lower()
            for simple, fqs in self.jdk.items():
                if simple[0].lower() != pl and fuzzy(prefix, simple) is None:
                    continue
                if fuzzy(prefix, simple) is None:
                    continue
                for fq in fqs[:3]:
                    if fq in seen_cls:
                        continue
                    seen_cls.add(fq)
                    p = class_prio(fq)
                    items.append(Item(simple, 'class', '', fq.rpartition('.')[0], fqcn=fq,
                                      prio=(1 if p == 0 else 2 if p < 8 else 4) - (1 if new_ctx else 0)))
        if new_ctx:
            for it in items:
                if it.kind == 'class':
                    it.params = 1
        return items

    # ---------------- C / C++ / Python ----------------
    def jedi(self):
        if not hasattr(self, '_jedi'):
            try:
                import jedi  # optional: python3-jedi
                self._jedi = jedi
            except Exception:  # noqa: BLE001
                self._jedi = None
        return self._jedi

    def warm_up(self, buf):
        """The first question to jedi takes up to a second: ask it before the user does."""
        if self.jedi():
            try:
                with self.jedi_lock:
                    self.jedi().Script(code=buf.text(), path=buf.path).complete(1, 0)
            except Exception:  # noqa: BLE001 - nobody waits for the answer
                errlog.note()

    def complete_other(self, buf, explicit):
        from .languages import (LIVE_TEMPLATES as LT, C_KEYWORDS, CPP_KEYWORDS, PY_KEYWORDS, PY_BUILTINS,
                                C_LIB, CPP_LIB)
        lang = buf.lang
        line = buf.lines[buf.row]
        col = buf.col
        if buf.hl.kind_at(buf.row, col) in ('comment', 'doc', 'string'):
            return None
        m = re.search(r'[\w$]*$', line[:col])
        prefix = m.group()
        start = col - len(prefix)
        after_dot = start > 0 and (line[start - 1] == '.' or line[max(0, start - 2):start] in ('->', '::'))
        if not prefix and not explicit and not after_dot:
            return None
        items = []
        client = buf.lsp_client if hasattr(buf, 'lsp_client') else self.app.lsp_for(buf) if hasattr(self.app, 'lsp_for') else None
        if client is not None:
            from .lsp import KIND
            try:
                for c in client.completion(buf.path, buf.row, col)[:500]:
                    label = (c.get('filterText') or c.get('label') or '').strip()
                    insert = c.get('insertText') or label
                    te = c.get('textEdit')
                    if te and isinstance(te, dict) and te.get('newText'):
                        insert = te['newText']
                    label = label.split('(')[0].strip() or label
                    kind = KIND.get(c.get('kind'), 'var')
                    it = Item(label, kind, '', (c.get('detail') or '')[:40], insert=insert.split('(')[0] if kind == 'method' else insert,
                              params=1 if kind == 'method' else -1, prio=0)
                    it.lsp = (client, c)
                    items.append(it)
            except Exception:  # noqa: BLE001
                items = []
        if not items and lang == 'python' and self.jedi():
            try:
                root = self.app.project.root if self.app.project else None
                with self.jedi_lock:                    # jedi is not thread-safe
                    script = self.jedi().Script(code=buf.text(), path=buf.path,
                                                project=self.jedi().Project(root) if root else None)
                    found = [(c.name, c.type, c.description) for c in script.complete(buf.row + 1, col)[:400]]
                kinds = {'function': 'method', 'class': 'class', 'module': 'package', 'instance': 'var',
                         'statement': 'var', 'param': 'param', 'keyword': 'keyword', 'property': 'field'}
                for name, typ, desc in found:
                    it = Item(name, kinds.get(typ, 'var'), '', (desc or '')[:40],
                              params=1 if typ in ('function', 'class') else -1,
                              prio=0 if not name.startswith('_') else 4)
                    items.append(it)
            except Exception:  # noqa: BLE001
                self.app.log_error()
        if not items:
            words = set()
            texts = [buf.text()] + [b.text() for b in self.app.buffers if b is not buf and b.lang == lang][:10]
            for t in texts:
                words.update(re.findall(r'(?:[^\W\d]|\$)[\w$]{2,}', t))
            words.discard(prefix)
            from .languages import (RUST_KEYWORDS, RUST_LIB, GO_KEYWORDS, GO_TYPES, GO_LIB, JS_KEYWORDS, TS_KEYWORDS, JS_LIB,
                                    KOTLIN_KEYWORDS, KOTLIN_TYPES, KOTLIN_LIB)
            kws = {'python': PY_KEYWORDS, 'c': C_KEYWORDS, 'cpp': CPP_KEYWORDS, 'rust': RUST_KEYWORDS, 'go': GO_KEYWORDS | GO_TYPES,
                   'javascript': JS_KEYWORDS, 'typescript': TS_KEYWORDS, 'kotlin': KOTLIN_KEYWORDS | KOTLIN_TYPES, 'asm': asm.WORDS}.get(lang, set())
            libs = {'python': PY_BUILTINS, 'c': C_LIB, 'cpp': CPP_LIB, 'rust': RUST_LIB, 'go': GO_LIB, 'javascript': JS_LIB,
                    'typescript': JS_LIB, 'kotlin': KOTLIN_LIB}.get(lang, [])
            for w in words - set(kws):
                items.append(Item(w, 'var', '', '', prio=1))
            if not after_dot:
                for k in kws:
                    items.append(Item(k, 'keyword', prio=2))
                for l in libs:
                    label = l.split('::')[-1] if '::' in l and line[max(0, start - 2):start] == '::' else l
                    items.append(Item(label, 'method' if l[:1].islower() else 'class', '', 'library', prio=3))
        if not after_dot:
            for name, (desc, body) in LT.get(lang, {}).items():
                it = Item(name, 'template', desc, 'template', prio=2)
                it.template = body
                items.append(it)
        res = []
        for it in items:
            sc = fuzzy(prefix, it.label)
            if sc is None or (prefix and sc < 4000):
                continue
            it.score = sc
            res.append(it)
        if not res:
            return None
        res.sort(key=lambda it: (-(it.score >= 10000), it.prio, -it.score, it.label.lower()))
        if len(res) == 1 and res[0].label == prefix and not explicit:
            return None
        return start, res[:300]

    def find_declaration_other(self, buf, row, col):
        from .util import word_bounds
        line = buf.lines[row]
        s, e = word_bounds(line, col)
        if s == e:
            return None
        word = line[s:e]
        if buf.lang == 'python' and self.jedi():
            try:
                with self.jedi_lock:
                    found = self.jedi().Script(code=buf.text(), path=buf.path).goto(row + 1, s, follow_imports=True)
                for d in found:
                    if d.module_path and d.line:
                        return (str(d.module_path), d.line - 1, d.column)
                    return '%s is built in' % word
            except Exception:  # noqa: BLE001
                self.app.log_error()
        if buf.lang == 'python':
            pats = [r'^\s*(?:async\s+)?def\s+%s\b' % re.escape(word), r'^\s*class\s+%s\b' % re.escape(word),
                    r'^\s*%s\s*(?::[^=]*)?=' % re.escape(word)]
        elif buf.lang == 'asm':
            w = re.escape(word)
            pats = [r'^\s*\.?%s\s*:' % w, r'^\s*%s\s+(?i:equ|d[bwdqt]|res[bwdq])\b' % w, r'^\s*%%(?i:define|i?macro|assign)\s+%s\b' % w,
                    r'^\s*\.(?:equ|set|macro)\s+%s\b' % w]
        elif buf.lang == 'rust':
            w = re.escape(word)
            pats = [r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+|async\s+|unsafe\s+)*fn\s+%s\b' % w,
                    r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|mod|union)\s+%s\b' % w,
                    r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const|static)\s+(?:mut\s+)?%s\b' % w,
                    r'^\s*macro_rules!\s*%s\b' % w, r'\blet\s+(?:mut\s+)?%s\b' % w, r'^\s*%s\s*[,(]' % w]
        elif buf.lang in ('go', 'javascript', 'typescript', 'kotlin'):
            w = re.escape(word)
            pats = [r'^\s*func\s+(?:\([^)]*\)\s*)?%s\b' % w, r'^\s*type\s+%s\b' % w,
                    r'^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*%s\b' % w,
                    r'^\s*(?:export\s+)?(?:abstract\s+)?(?:class|interface|enum|type)\s+%s\b' % w,
                    r'^\s*(?:[\w@]+\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?%s\b' % w,
                    r'^\s*(?:(?:data|sealed|abstract|open|enum|private|internal)\s+)*(?:class|interface|object)\s+%s\b' % w,
                    r'\b(?:const|let|var|val)\s+%s\b' % w, r'\b%s\s*:=' % w, r'^\s*(?:static\s+|async\s+)*%s\s*\([^)]*\)\s*\{' % w]
        else:
            w = re.escape(word)
            pats = [r'^\s*#\s*define\s+%s\b' % w, r'^(?!\s*(?:return|else|if|while|for)\b)[\w\s\*&:<>,~]*\b%s\s*\([^;]*\)\s*(?:const\s*)?(?:\{|$)' % w,
                    r'\b(?:struct|class|union|enum)\s+%s\b' % w, r'\}\s*%s\s*;' % w,
                    r'^\s*(?:typedef\s+)?[\w\s\*&:<>,]+\b%s\s*(?:=|;|\[|,)' % w]
        rxs = [re.compile(p) for p in pats]
        files = [buf.path] + [b.path for b in self.app.buffers if b.lang == buf.lang and b.path != buf.path]
        if self.app.project:
            from .languages import EXTS
            exts = EXTS['cpp'] + EXTS['c'] if buf.lang in ('c', 'cpp') else EXTS.get(buf.lang, ())
            files += [f for f in self.app.project.searched_files(exts, limit=500) if f not in files]
        bufs = {b.path: b for b in self.app.buffers}
        for f in files:
            lines = bufs[f].lines if f in bufs else (open(f, encoding='utf-8', errors='replace').read().split('\n')
                                                     if os.path.isfile(f) else [])
            for i, l in enumerate(lines):
                if (f, i) == (buf.path, row) and buf.lang != 'python':
                    continue
                for rx in rxs:
                    if rx.search(l):
                        return (f, i, max(0, l.find(word)))
        return 'Cannot find declaration of %s' % word

    # ---------------- declarations ----------------
    def find_declaration(self, buf, row, col):
        """Returns (path, row, col) or a message string."""
        from .util import word_bounds
        if not buf.is_java:
            return self.find_declaration_other(buf, row, col) if buf.lang else None
        line = buf.lines[row]
        s, e = word_bounds(line, col)
        if s == e:
            return None
        word = line[s:e]
        finfo = self.file_context(buf)
        cleaned = finfo.cleaned
        off = finfo.offset(row, s)
        after = line[e:].lstrip()
        before = line[:s]
        # qualified member access a.b
        if before.rstrip().endswith('.'):
            dot_off = finfo.offset(row, len(before.rstrip()) - 1)
            es = backward_expr(cleaned, dot_off)
            t = self.expr_type(cleaned[es:dot_off], cleaned, off, finfo)
            if t is not None:
                for m in self.members(t):
                    if m.name == word and (m.kind == 'method') == after.startswith('('):
                        if m.decl is not None and m.owner_ref and m.owner_ref.proj:
                            return (m.owner_ref.proj[0], m.decl.line, m.decl.col)
                        return 'Declaration of %s.%s is in the JDK (%s)' % (t.simple, word, t.name.replace('$', '.'))
                    if m.kind == 'class' and m.name == word and m.decl is not None:
                        return (m.owner_ref.proj[0], m.decl.line, m.decl.col)
                if t.proj and t.static is False and word == t.simple:
                    return (t.proj[0], t.proj[1].line, t.proj[1].col)
        if after.startswith('('):
            cls = finfo.type_at(off)
            if cls:
                for m in self.members(self._type_ref(cls, finfo)):
                    if m.kind == 'method' and m.name == word:
                        if m.decl is not None and m.owner_ref and m.owner_ref.proj:
                            return (m.owner_ref.proj[0], m.decl.line, m.decl.col)
                        return '%s() is declared in %s' % (word, m.owner_ref.name if m.owner_ref else 'JDK')
        # local variable declaration (last before use)
        pat = re.compile(r'[\w$>\]]\s+(' + re.escape(word) + r')\s*(?=[=;,:)])')
        best = None
        for m in pat.finditer(cleaned, 0, off + len(word)):
            best = m.start(1)
        if best is not None and best != off:
            meth = finfo.member_at(off)
            if meth is None or best >= meth.off:
                r, c = finfo.pos(best)
                return (buf.path, r, c)
        cls = finfo.type_at(off)
        if cls:
            for m in self.members(self._type_ref(cls, finfo)):
                if m.name == word and m.decl is not None and m.owner_ref and m.owner_ref.proj:
                    return (m.owner_ref.proj[0], m.decl.line, m.decl.col)
        for m in self.static_imported_members(finfo):
            if m.name == word and (m.kind == 'method') == after.startswith('('):
                if m.decl is not None and m.owner_ref and m.owner_ref.proj:
                    return (m.owner_ref.proj[0], m.decl.line, m.decl.col)
                return '%s is statically imported from %s (JDK)' % (word, m.owner_ref.name if m.owner_ref else '?')
        ref = self.resolve_class(word, finfo)
        if ref is not None:
            if ref.proj:
                return (ref.proj[0], ref.proj[1].line, ref.proj[1].col)
            return '%s is a JDK class (%s) — sources are not attached' % (word, ref.name.replace('$', '.'))
        return 'Cannot find declaration to go to'

    def import_candidates(self, name):
        res = []
        for fq in self.jdk.get(name, []):
            res.append(fq)
        if self.app.project:
            for q, f, t, info in self.app.project.index.get(name, []):
                if t.outer is None and info.package:
                    res.append(q)
        return res


def class_name(path):
    return re.sub(r'\.java$', '', os.path.basename(path)) if path else 'Main'


def class_prio(fq):
    pkg = fq.rpartition('.')[0]
    return PKG_ORDER.index(pkg) if pkg in PKG_ORDER else len(PKG_ORDER) + (5 if pkg.startswith(('javax.', 'java.awt')) else 0)


def compact_type(t):
    t = compact(t)
    return strip_packages(t)
