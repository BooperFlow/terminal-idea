"""What changes in the sources when files are moved, renamed or copied: packages and imports of Java, imports of Python, JavaScript and
TypeScript, includes of C and C++. Everything is worked out before the files move; nothing here writes to the disk."""
import ast
import os
import re
import warnings

from . import codegen, javaparse
from .highlight import KEYWORDS
from .languages import has_main

SCRIPTS = ('.js', '.mjs', '.cjs', '.jsx', '.ts', '.mts', '.cts', '.tsx')
C_FILES = ('.c', '.h', '.cpp', '.hpp', '.cc', '.hh', '.cxx', '.hxx', '.c++')
SPEC = re.compile(r'''(\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)(['"])(\.{1,2}(?:/[^'"\n]*)?)\2''')
INCLUDE = re.compile(r'^([ \t]*#[ \t]*include[ \t]*")([^"\n]+)"', re.M)
NAME = re.compile(r'(?<![\w$.])(?:[^\W\d]|\$)[\w$]*')


def inside(path, folder):
    return path == folder or path.startswith(folder + os.sep)


class Edits:
    """Replacements in one text, given by their offsets in the old one."""

    def __init__(self, text):
        self.text, self.items = text, []

    def add(self, start, end, new):
        if self.text[start:end] != new:
            self.items.append((start, end, new))

    def result(self):
        text = self.text
        for start, end, new in sorted(self.items, reverse=True):
            text = text[:start] + new + text[end:]
        return text


class Move:
    """src goes to dst. copy: src stays too, so only the copied files change."""

    def __init__(self, project, src, dst, read, copy=False):
        self.project, self.src, self.dst, self.read, self.copy = project, src, dst, read, copy
        self.broken = []          # what cannot be written as an import any more: (file, name)

    def new(self, path):
        return self.dst + path[len(self.src):] if inside(path, self.src) else path

    def files(self, exts):
        """(path, text) of the sources that may have to change."""
        if os.path.isfile(self.src):
            own = [self.src] if self.src.lower().endswith(exts) else []
        else:
            own = self.project.walk_files([self.src], exts)
        others = [] if self.copy else [f for f in self.project.walk_files(None, exts) if not inside(f, self.src)]
        for f in own + others:
            try:
                yield f, self.read(f)
            except OSError:
                continue

    def changes(self, server_did=False):
        """{old path: new text}. server_did: the language server has changed the imports already."""
        res = self.java()
        for exts, change in ((('.py', '.pyw'), self.python),) + (() if server_did else ((SCRIPTS, self.script), (C_FILES, self.include))):
            for f, text in self.files(exts):
                new = change(f, text)
                if new != text:
                    res[f] = new
        return res

    # ================================================================ Java
    def new_package(self, path, package):
        new = self.new(path)
        if new == path or self.project.package_of_dir(os.path.dirname(path)) != package or not self.project.source_root_of(path):
            return package                          # the folder did not say the package before: it does not now
        if not self.project.source_root_of(os.path.dirname(new)):
            return package
        res = self.project.package_of_dir(os.path.dirname(new))
        return res if all(is_name(p) for p in res.split('.') if res) else package

    def java(self):
        classes, packages = {}, {}                   # {(package, name): its new package}, {package: the new ones of its classes}
        for name, q, path, t, info in self.project.classes():
            if t.outer is None and not t.implicit:
                new = self.new_package(path, info.package)
                classes[info.package, name] = new
                packages.setdefault(info.package, set()).add(new)
        moved = {k: v for k, v in classes.items() if v != k[0]}
        if not moved:
            return {}
        names = {name for _, name in moved}
        old_packages = {p for p, _ in moved if p}
        any_name = re.compile(r'(?<![\w$])(?:%s)(?![\w$])' % '|'.join(map(re.escape, sorted(names))))
        res = {}
        for f, text in self.files(('.java',)):
            if not inside(f, self.src) and not any_name.search(text) and not any(p + '.*' in text for p in old_packages):
                continue
            new = self.java_file(f, text, classes, packages, moved)
            if new != text:
                res[f] = new
        return res

    def java_file(self, f, text, classes, packages, moved):
        info = javaparse.parse(text, os.path.basename(f)[:-5])
        code, edits = info.cleaned, Edits(text)
        old, here = info.package, self.new_package(f, info.package)
        m = re.search(r'^([ \t]*package\s+)([\w.]+)(\s*;[ \t]*\n?\n?)', code, re.M)
        if old != here:
            if m and here:
                edits.add(m.start(2), m.end(2), here)
            elif m:
                edits.add(m.start(), m.end(), '')
            elif here:
                edits.add(0, 0, 'package %s;\n\n' % here)

        def whole(package):
            """The only new package of all its classes."""
            to = packages.get(package, ())
            return next(iter(to)) if len(to) == 1 else package
        # names written with their package, also in imports
        for p in {p for p, _ in moved if p}:
            for r in re.finditer(r'(?<![\w$.])%s\.(?:([\w$]+)|(\*))' % re.escape(p), code):
                to = whole(p) if r.group(2) else moved.get((p, r.group(1)))
                if to is None or to == p:
                    continue
                line = code.rfind('\n', 0, r.start()) + 1
                end = code.find('\n', r.end())
                end = len(code) if end < 0 else end
                statement = re.fullmatch(r'\s*import\s+[\w.*$]+\s*;\s*', code[line:end])
                if statement and to == here and code[r.end():end].strip() == ';':
                    edits.add(line, min(len(code), end + 1), '')       # now in the same package
                elif to:
                    edits.add(r.start(), r.start() + len(p), to)
                else:
                    self.broken.append((f, r.group()))                 # nothing can be imported from the default package
        # names seen without an import
        single = {imp.rpartition('.')[2] for imp, static, _ in info.imports if not imp.endswith('*')}
        stars = [imp[:-2] for imp, static, _ in info.imports if imp.endswith('.*') and not static]
        declared = {t.name for t in info.all_types()}
        add = []
        for name in sorted(set(NAME.findall(code)) - single - declared):
            seen = next((p for p in [old] + stars if (p, name) in classes), None)
            if seen is None:
                continue
            to = classes[seen, name]
            if to == here or (to == seen and old == here):
                continue
            if seen in stars and seen != old and whole(seen) == to:
                continue                                              # the import with the star goes with it
            if to in stars and to == seen:
                continue
            if to:
                add.append('%s.%s' % (to, name))
            else:
                self.broken.append((f, name))
        text = edits.result()
        if add:
            b = Lines(text)
            for q in add:
                codegen.add_import(b, q)
            text = b.text()
        return text

    # ================================================================ Python
    def python(self, f, text):
        stem = os.path.splitext(os.path.basename(self.src))[0]
        if not inside(f, self.src) and stem not in text:
            return text
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return text
        lines = text.split('\n')
        starts = [0]
        for l in lines:
            starts.append(starts[-1] + len(l) + 1)

        def offset(row, col):
            return starts[row - 1] + len(lines[row - 1].encode('utf-8')[:col].decode('utf-8', 'ignore'))
        self.check_script(f, text)
        edits = Edits(text)
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                start, end = offset(n.lineno, n.col_offset), offset(n.end_lineno, n.end_col_offset)
                if isinstance(n, ast.ImportFrom):
                    self.python_from(f, n, text[start:end], lines[n.lineno - 1][:n.col_offset], lambda new, s=start, e=end: edits.add(s, e, new))
                else:
                    names = [self.python_import(f, a, tree, offset, edits) for a in n.names]
                    if any(new for new, _ in names):
                        edits.add(start, end, 'import ' + ', '.join(new or was for new, was in names))
        return edits.result()

    def roots(self):
        return [self.project.root, os.path.join(self.project.root, 'src')]

    def bases(self, f):
        """Folders the modules of absolute imports are in."""
        here, roots = os.path.dirname(f), self.roots()
        return roots + [here] if os.path.isfile(os.path.join(here, '__init__.py')) else [here] + roots

    @staticmethod
    def module(base, parts):
        """The file or folder of a module."""
        p = os.path.join(base, *parts)
        return p + '.py' if parts and os.path.isfile(p + '.py') else p if os.path.isdir(p) else None

    @staticmethod
    def dotted(base, path):
        """The name of a module seen from a folder; None when it is not below it. Both are new places."""
        r = os.path.relpath(path[:-3] if path.endswith('.py') else path, base)
        parts = [] if r == '.' else r.split(os.sep)
        return None if not all(re.fullmatch(r'[^\W\d]\w*', p) for p in parts) else '.'.join(parts)

    def new_base(self, f, base):
        if base in self.roots():
            return base
        return os.path.dirname(self.new(f)) if base == os.path.dirname(f) else self.new(base)

    def check_script(self, f, text):
        """A program started in its own folder does not see the modules of the folder it was in."""
        new = os.path.dirname(self.new(f))
        here = os.path.dirname(f)
        if new != here and here in self.roots() and self.new(here) == here and has_main(text, 'python') and not os.path.isfile(os.path.join(new, '__init__.py')):
            for m in re.finditer(r'^(?:import|from)\s+(\w+)', text, re.M):
                path = self.module(here, [m.group(1)])
                if path and self.new(path) == path:
                    self.broken.append((f, m.group(1)))

    def python_import(self, f, a, tree, offset, edits):
        """(new text or None, old text) of one name of an import statement."""
        was = a.name + (' as ' + a.asname if a.asname else '')
        for base in self.bases(f):
            target = self.module(base, a.name.split('.'))
            if target:
                break
        else:
            return None, was
        name = self.dotted(self.new_base(f, base), self.new(target))
        if name == a.name:
            return None, was
        if not name:
            self.broken.append((f, a.name))
            return None, was
        if a.asname or '.' not in a.name:
            return '%s as %s' % (name, a.asname or a.name), was
        for n in ast.walk(tree):                      # import a.b: the code says a.b.f()
            if isinstance(n, ast.Attribute) and dotted_name(n) == a.name:
                edits.add(offset(n.lineno, n.col_offset), offset(n.end_lineno, n.end_col_offset), name)
        return name, was

    def python_from(self, f, n, text, indent, replace):
        parts = n.module.split('.') if n.module else []
        if n.level:
            base = os.path.dirname(f)
            for _ in range(n.level - 1):
                base = os.path.dirname(base)
            bases = [base]
        else:
            bases = self.bases(f)
        base = next((b for b in bases if self.module(b, parts)), None)
        if base is None:
            return
        package = self.module(base, parts)
        old = '.' * n.level + (n.module or '')

        def place(path):
            """How the moved file writes the module in path."""
            if not n.level:
                return self.dotted(self.new_base(f, base), path)
            r = os.path.relpath(path[:-3] if path.endswith('.py') else path, os.path.dirname(self.new(f)))
            parts = [] if r == '.' else r.split(os.sep)
            up = parts.count('..')
            top = os.path.normpath(os.path.join(os.path.dirname(self.new(f)), *['..'] * up))
            if top in self.roots():                       # there is no package around both
                return self.dotted(top, path)
            return '.' * (up + 1) + '.'.join(parts[up:])
        groups = []
        for a in n.names:
            sub = self.module(package, [a.name]) if os.path.isdir(package) and a.name != '*' else None
            name = a.name
            if sub:
                new = self.new(sub)
                where, name = place(os.path.dirname(new)), os.path.splitext(os.path.basename(new))[0]
            else:
                where = place(self.new(package))
            if where is None:
                self.broken.append((f, '%s.%s' % (old, a.name)))
                where, name = old, a.name
            item = name + (' as ' + (a.asname or a.name) if a.asname or name != a.name else '')
            if groups and groups[-1][0] == where:
                groups[-1][1].append((name != a.name, item))
            else:
                groups.append((where, [(name != a.name, item)]))
        if [w for w, _ in groups] == [old] and not any(changed for changed, _ in groups[0][1]):
            return
        if len(groups) == 1 and groups[0][0] and not any(changed for changed, _ in groups[0][1]):
            replace(re.sub(r'^from\s*[.\w\s]+?\s*(?=\bimport\b)', lambda m: 'from %s ' % groups[0][0], text, count=1))
            return
        sep = '\n' + indent if not indent.strip() else '; '
        replace(sep.join('from %s import %s' % (w, ', '.join(i for _, i in items)) if w else 'import ' + ', '.join(i for _, i in items)
                         for w, items in groups))

    # ================================================================ paths in quotes
    def relative(self, f, target):
        """The new path of target as the moved file f writes it; None when it stays the same."""
        old = os.path.relpath(target, os.path.dirname(f))
        new = os.path.relpath(self.new(target), os.path.dirname(self.new(f)))
        return None if old == new else new.replace(os.sep, '/')

    def script(self, f, text):
        edits = Edits(text)
        for m in SPEC.finditer(text):
            path = os.path.normpath(os.path.join(os.path.dirname(f), *m.group(3).split('/')))
            stem, ext = os.path.splitext(path)
            # (file, what the import leaves out, what it says instead)
            tries = [(path, '', '')] + [(path + e, e, '') for e in SCRIPTS + ('.d.ts', '.json')]
            if ext in SCRIPTS:                                         # TypeScript: ./a.js means a.ts
                tries += [(stem + e, e, ext) for e in SCRIPTS]
            tries += [(os.path.join(path, 'index' + e), '/index' + e, '') for e in SCRIPTS]
            target, cut, put = next((t for t in tries if os.path.isfile(t[0])), (None, '', ''))
            new = self.relative(f, target) if target else None
            if new:
                new = new if new.startswith('../') else './' + new
                edits.add(m.start(3), m.end(3), new[:-len(cut)] + put if cut and new.endswith(cut) else new)
        return edits.result()

    def include(self, f, text):
        edits = Edits(text)
        for m in INCLUDE.finditer(text):
            target = os.path.normpath(os.path.join(os.path.dirname(f), *m.group(2).split('/')))
            new = self.relative(f, target) if os.path.isfile(target) else None
            if new:
                edits.add(m.start(2), m.end(2), new)
        return edits.result()


class Lines:
    """As much of a buffer as codegen.add_import needs."""
    row, anchor = 0, None

    def __init__(self, text):
        self.lines = text.split('\n')

    def text(self):
        return '\n'.join(self.lines)

    def changed(self, row):
        pass


def is_name(s):
    return re.fullmatch(r'(?:[^\W\d]|\$)[\w$]*', s) and s not in KEYWORDS


def dotted_name(n):
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    return '.'.join([n.id] + parts[::-1]) if isinstance(n, ast.Name) else None
