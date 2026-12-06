"""Static checks: pyflakes (a line with "# noqa" is left alone), code that Python 3.8 cannot run, and functions that grow too long.

python3 tests/lint.py; exit code 1 when something is found. Without pyflakes only the Python 3.8 checks run.
"""
import ast
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIRS = ('tidea', 'tests', 'packaging', 'bin')

# what Python 3.9 and newer added: names used as module.attr or as a method
NEWER = {
    ('ast', 'unparse'): '3.9', ('functools', 'cache'): '3.9', ('os', 'waitstatus_to_exitcode'): '3.9',
    ('math', 'lcm'): '3.9', ('random', 'randbytes'): '3.9', ('asyncio', 'to_thread'): '3.9',
    ('datetime', 'UTC'): '3.11', ('itertools', 'pairwise'): '3.10', ('itertools', 'batched'): '3.12',
    ('contextlib', 'chdir'): '3.11',
}
METHODS = {'removeprefix': '3.9', 'removesuffix': '3.9', 'is_relative_to': '3.9', 'with_stem': '3.9', 'bit_count': '3.10',
           'clearBreakpoints': '3.10', 'orig_argv': '3.10', 'co_qualname': '3.11'}     # getattr(…, name, default) is fine
MODULES = {'zoneinfo': '3.9', 'graphlib': '3.9', 'tomllib': '3.11'}
KEYWORDS = {('subprocess', 'process_group'): '3.11'}
GENERIC = {'list', 'dict', 'tuple', 'set', 'frozenset', 'type'}

# A function of the IDE has at most LONG lines. Those that were longer when the rule came may not grow: split them, then
# lower or remove their number here.
LONG = 120
LONGER = {'tidea/app.py:App.draw_text_line': 156, 'tidea/highlight.py:tokenize_rust': 150, 'tidea/javaparse.py:parse': 199,
          'tidea/refactor.py:extract_method': 173, 'tidea/terminal.py:TermEmu._csi': 131}


def files():
    for d in DIRS:
        for path in sorted(glob.glob(os.path.join(ROOT, d, '**', '*'), recursive=True)):
            if '__pycache__' not in path and (path.endswith('.py') or d == 'bin' and os.path.isfile(path) and python_script(path)):
                yield path


def python_script(path):
    with open(path, 'rb') as f:
        return b'python' in f.readline()


def noqa(lines, lineno):
    return 0 < lineno <= len(lines) and '# noqa' in lines[lineno - 1]


def py38(path, src):
    """[(line, message)] of what Python 3.8 cannot run."""
    found = []
    try:
        tree = ast.parse(src, path, feature_version=(3, 8))
    except SyntaxError as e:
        return [(e.lineno or 0, 'syntax of a newer Python: %s' % e.msg)]
    annotations = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
                if a is not None and a.annotation is not None:
                    annotations.add(a.annotation)
            if node.returns is not None:
                annotations.add(node.returns)
        elif isinstance(node, ast.AnnAssign):
            annotations.add(node.annotation)
    future = any(isinstance(n, ast.ImportFrom) and n.module == '__future__' and any(a.name == 'annotations' for a in n.names)
                 for n in tree.body)
    if not future:
        for ann in annotations:
            for n in ast.walk(ann):
                if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id in GENERIC:
                    found.append((n.lineno, '%s[...] in an annotation needs Python 3.9' % n.value.id))
                elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                    found.append((n.lineno, 'X | Y in an annotation needs Python 3.10'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and (node.value.id, node.attr) in NEWER:
                found.append((node.lineno, '%s.%s needs Python %s' % (node.value.id, node.attr, NEWER[(node.value.id, node.attr)])))
            elif node.attr in METHODS:
                found.append((node.lineno, '.%s() needs Python %s' % (node.attr, METHODS[node.attr])))
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split('.')[0] in MODULES:
                    found.append((node.lineno, 'module %s needs Python %s' % (a.name, MODULES[a.name.split('.')[0]])))
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split('.')[0] in MODULES:
                found.append((node.lineno, 'module %s needs Python %s' % (node.module, MODULES[node.module.split('.')[0]])))
            for a in node.names:
                if (node.module, a.name) in NEWER:
                    found.append((node.lineno, '%s.%s needs Python %s' % (node.module, a.name, NEWER[(node.module, a.name)])))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            for kw in node.keywords:
                if (node.func.value.id, kw.arg) in KEYWORDS:
                    found.append((node.lineno, '%s(%s=…) needs Python %s' % (node.func.attr, kw.arg, KEYWORDS[(node.func.value.id, kw.arg)])))
    return found


def long_functions(rel, tree):
    """[(line, message)] of the functions that are longer than they may be."""
    found = []

    def walk(node, prefix):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = '%s:%s%s' % (rel.replace(os.sep, '/'), prefix, n.name)
                size, allowed = n.end_lineno - n.lineno + 1, LONGER.get(name, LONG)
                if size > allowed:
                    found.append((n.lineno, '%s has %d lines, more than %d: split it' % (n.name, size, allowed)))
                walk(n, prefix + n.name + '.')
            elif isinstance(n, ast.ClassDef):
                walk(n, prefix + n.name + '.')
    walk(tree, '')
    return found


def local_imports(rel, tree, folder):
    """[(line, message)] of names imported from a module of the same folder that it does not have (pyflakes checks one
    file at a time: a helper that moved away is found only when that test runs)."""
    found = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.ImportFrom) or n.level or not n.module or '.' in n.module:
            continue
        path = os.path.join(folder, n.module + '.py')
        if not os.path.isfile(path):
            continue
        with open(path, encoding='utf-8') as f:
            mod = ast.parse(f.read())
        names = set()
        for m in ast.walk(mod):
            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and m in mod.body:
                names.add(m.name)
            elif isinstance(m, ast.Assign) and m in mod.body:
                names.update(t.id for t in m.targets if isinstance(t, ast.Name))
            elif isinstance(m, (ast.Import, ast.ImportFrom)) and m in mod.body:
                names.update((a.asname or a.name).split('.')[0] for a in m.names)
        for a in n.names:
            if a.name != '*' and a.name not in names:
                found.append((n.lineno, '%s has no %s' % (n.module, a.name)))
    return found


def pyflakes_messages(path, src):
    try:
        from pyflakes import api, reporter
    except ImportError:
        return None
    out = []

    class Collect(reporter.Reporter):
        def __init__(self):
            pass

        def flake(self, message):
            out.append((message.lineno, message.message % message.message_args))

        def syntaxError(self, filename, msg, lineno, offset, text):
            out.append((lineno or 0, 'syntax error: %s' % msg))

        def unexpectedError(self, filename, msg):
            out.append((0, msg))
    api.check(src, path, Collect())
    return out


def main():
    problems, flakes = [], True
    for path in files():
        with open(path, encoding='utf-8') as f:
            src = f.read()
        lines = src.split('\n')
        rel = os.path.relpath(path, ROOT)
        if rel.startswith('tidea' + os.sep) or rel.startswith('bin' + os.sep):     # what the IDE runs (tests may use newer Python)
            problems += ['%s:%d: %s' % (rel, n, m) for n, m in py38(path, src) if not noqa(lines, n)]
            if rel.startswith('tidea' + os.sep):
                problems += ['%s:%d: %s' % (rel, n, m) for n, m in long_functions(rel, ast.parse(src))]
        if rel.startswith('tests' + os.sep):
            problems += ['%s:%d: %s' % (rel, n, m) for n, m in local_imports(rel, ast.parse(src), os.path.dirname(path))]
        got = pyflakes_messages(path, src)
        if got is None:
            flakes = False
        else:
            problems += ['%s:%d: %s' % (rel, n, m) for n, m in got if not noqa(lines, n)]
    if not flakes:
        print('  skip  pyflakes: not installed (pip install pyflakes)')
    for p in problems:
        print('  ' + p)
    print('LINT %s' % ('FAILED: %d problems' % len(problems) if problems else 'PASSED'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
