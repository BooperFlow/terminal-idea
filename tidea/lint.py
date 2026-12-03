"""On-the-fly diagnostics for C/C++ (gcc/g++ -fsyntax-only) and Python (compile + pyflakes when installed)."""
import json
import os
import subprocess
import tempfile

from .languages import compiler, c_standard, python_exe, lang_of, SOURCE_EXTS, EXTS
from .javatools import Diagnostic

PY_CHECKER = r'''
import json, sys
try:
    from pyflakes import api as _api, messages as _msgs
except Exception:
    _api = None
ERRORS = ('UndefinedName', 'UndefinedLocal', 'UndefinedExport', 'DuplicateArgument', 'ReturnOutsideFunction',
          'YieldOutsideFunction', 'ContinueOutsideLoop', 'BreakOutsideLoop')
out = []
for path, text in json.load(sys.stdin):
    try:
        compile(text, path, 'exec', dont_inherit=True)
    except SyntaxError as e:
        out.append([path, (e.lineno or 1) - 1, max(0, (e.offset or 1) - 1), 'ERROR', e.msg or 'invalid syntax'])
        continue
    except Exception as e:
        out.append([path, 0, 0, 'ERROR', str(e)])
        continue
    if _api is None:
        continue
    class R:
        def unexpectedError(self, *a): pass
        def syntaxError(self, *a): pass
        def flake(self, m):
            out.append([path, m.lineno - 1, getattr(m, 'col', 0) or 0,
                        'ERROR' if type(m).__name__ in ERRORS else 'WARNING', m.message % m.message_args])
    _api.check(text, path, R())
print(json.dumps(out))
'''


def byte_col_to_index(line, col):
    raw = line.encode('utf-8')[:col]
    return len(raw.decode('utf-8', 'ignore'))


def lint_c_files(texts, lang, config, root):
    """texts: {path: text}. Returns [Diagnostic]."""
    cc = compiler(lang)
    if not cc or not texts:
        return []
    diags = []
    with tempfile.TemporaryDirectory(prefix='tidea-lint-') as tmp:
        for i, (path, text) in enumerate(texts.items()):
            d = os.path.join(tmp, str(i))
            os.makedirs(d)
            shadow = os.path.join(d, os.path.basename(path))
            with open(shadow, 'w', encoding='utf-8') as f:
                f.write(text)
            header = path.lower().endswith(('.h', '.hpp', '.hh', '.hxx'))
            xlang = ('c' if lang == 'c' else 'c++') + ('-header' if header else '')
            cmd = [cc, '-fsyntax-only', '-std=' + c_standard(lang, config), '-Wall', '-Wextra',
                   '-fdiagnostics-plain-output', '-fno-diagnostics-color', '-fdiagnostics-column-unit=byte',
                   '-iquote', os.path.dirname(path), '-I', os.path.dirname(path), '-I', root,
                   '-I', os.path.join(root, 'include')] + config.get('cflags', '').split() + ['-x', xlang, shadow]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=os.path.dirname(path))
            except (OSError, subprocess.TimeoutExpired):
                continue
            lines = text.split('\n')
            import re
            for line in r.stderr.splitlines():
                m = re.match(r'^(.+?):(\d+):(\d+): (fatal error|error|warning): (.*)$', line)
                if not m or os.path.realpath(m.group(1)) != os.path.realpath(shadow):
                    continue
                row, col = int(m.group(2)) - 1, int(m.group(3)) - 1
                src = lines[row] if 0 <= row < len(lines) else ''
                cidx = byte_col_to_index(src, col)
                length = 1
                wm = re.match(r'[\w$]+', src[cidx:])
                if wm:
                    length = len(wm.group())
                diags.append(Diagnostic('ERROR' if 'error' in m.group(4) else 'WARNING', path, row, cidx, length, m.group(5)))
    return diags


def lint_python_files(texts):
    py = python_exe()
    if not py or not texts:
        return []
    try:
        r = subprocess.run([py, '-I', '-c', PY_CHECKER], input=json.dumps(list(texts.items())), capture_output=True,
                           text=True, timeout=60)
        rows = json.loads(r.stdout or '[]')
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    diags = []
    for path, row, col, sev, msg in rows:
        lines = texts.get(path, '').split('\n')
        src = lines[row] if 0 <= row < len(lines) else ''
        import re
        wm = re.match(r'[\w$]+', src[col:]) if col < len(src) else None
        diags.append(Diagnostic(sev, path, row, min(col, len(src)), len(wm.group()) if wm else 1, msg))
    return diags


def project_texts(project, open_texts, lang, limit):
    """Sources of a language: open buffers first, then project files (up to limit)."""
    texts = {p: t for p, t in open_texts.items() if lang_of(p, project.config.get('lang')) == lang}
    exts = EXTS[lang] if lang == 'python' else SOURCE_EXTS[lang]
    for f in project.walk_files(None, exts, limit=limit * 4):
        if len(texts) >= limit:
            break
        if f not in texts and lang_of(f, project.config.get('lang')) == lang:
            try:
                with open(f, encoding='utf-8', errors='replace') as fh:
                    texts[f] = fh.read()
            except OSError:
                continue
    return texts


def lint_project(project, open_texts):
    diags = []
    for lang, limit in (('c', 30), ('cpp', 30)):
        texts = project_texts(project, open_texts, lang, limit)
        if texts:
            diags += lint_c_files(texts, lang, project.config, project.root)
    texts = project_texts(project, open_texts, 'python', 300)
    if texts:
        diags += lint_python_files(texts)
    return diags
