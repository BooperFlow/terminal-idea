"""On-the-fly diagnostics for C/C++ (gcc/g++ -fsyntax-only), Python (compile + pyflakes) and Rust (cargo check / rustc)."""
import json
import os
import re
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
            from .languages import diag_flags
            cmd = [cc, '-fsyntax-only', '-std=' + c_standard(lang, config), '-Wall', '-Wextra'] + diag_flags(cc, True) + [
                   '-iquote', os.path.dirname(path), '-I', os.path.dirname(path), '-I', root,
                   '-I', os.path.join(root, 'include')] + config.get('cflags', '').split() + ['-x', xlang, shadow]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=os.path.dirname(path))
            except (OSError, subprocess.TimeoutExpired):
                continue
            lines = text.split('\n')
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


def lint_project(project, open_texts, skip=()):
    diags = []
    for lang, limit in (('c', 30), ('cpp', 30)):
        if lang in skip:
            continue
        texts = project_texts(project, open_texts, lang, limit)
        if texts:
            diags += lint_c_files(texts, lang, project.config, project.root)
    texts = project_texts(project, open_texts, 'python', 300) if 'python' not in skip else {}
    if texts:
        diags += lint_python_files(texts)
    if 'rust' not in skip:
        diags += lint_rust(project, open_texts)
    from .langx import check_files
    for lang in ('go', 'javascript', 'typescript', 'asm'):
        if lang in skip:
            continue
        texts = {p: t for p, t in open_texts.items() if lang_of(p, project.config.get('lang')) == lang}
        if texts:
            for p, row, col, sev, msg in check_files(lang, texts, project.root):
                diags.append(Diagnostic(sev, p, row, col, 1, msg))
    return diags


# ------------------------------------------------------------------ Rust
RUST_COPY = ('src', 'tests', 'examples', 'benches')
RUST_FILES = ('Cargo.toml', 'Cargo.lock', 'build.rs', 'rust-toolchain', 'rust-toolchain.toml')


LAST_RUSTC = ''     # last rustc output of lint_rustc_file (for diagnosing problems)


def _unverbatim(p):
    return p[4:] if p.startswith('\\\\?\\') else p


def _norm(p):
    """Comparable absolute path (Windows: no \\\\?\\ prefix, long names, case-insensitive)."""
    return os.path.normcase(os.path.realpath(_unverbatim(p)))


def _rust_diag(d, path_of):
    """rustc JSON diagnostic -> Diagnostic (or None)."""
    lvl = d.get('level', '')
    if lvl not in ('error', 'warning') or not d.get('spans'):
        return None
    span = next((s for s in d['spans'] if s.get('is_primary')), d['spans'][0])
    path = path_of(span.get('file_name', ''))
    if not path:
        return None
    code = (d.get('code') or {}).get('code') if d.get('code') else None
    msg = d.get('message', '') + (' [%s]' % code if code else '')
    for ch in d.get('children', [])[:2]:
        if ch.get('level') == 'help' and ch.get('message'):
            msg += '\nhelp: ' + ch['message']
    one_line = span.get('line_start') == span.get('line_end')
    length = max(1, span.get('column_end', 0) - span.get('column_start', 0)) if one_line else 1
    unused = 'never used' in msg or msg.startswith('unused')
    return Diagnostic('ERROR' if lvl == 'error' else 'WARNING', path, span.get('line_start', 1) - 1,
                      span.get('column_start', 1) - 1, length, msg, 'unnecessary' if unused else '')


def _rust_texts(open_texts):
    return {os.path.realpath(p): t for p, t in open_texts.items() if p.endswith('.rs')}


def lint_cargo(root, open_texts):
    """cargo check on a shadow copy of the package that contains the editor's unsaved text."""
    import hashlib
    import shutil as _sh
    from .languages import cargo
    from .project import CACHE_HOME
    cg = cargo()
    if not cg:
        return []
    root = os.path.realpath(root)
    key = hashlib.sha1(root.encode('utf-8')).hexdigest()[:16]
    base = os.path.join(CACHE_HOME, 'rust-check', key)
    shadow = os.path.join(base, 'pkg')
    texts = _rust_texts(open_texts)
    # mirror the package (only sources and manifests), overlay open buffers
    want = set()
    for name in RUST_FILES:
        if os.path.exists(os.path.join(root, name)):
            want.add(name)
    for d in RUST_COPY:
        top = os.path.join(root, d)
        for dp, dns, fns in os.walk(top):
            dns[:] = [x for x in dns if not x.startswith('.')]
            for fn in fns:
                want.add(os.path.relpath(os.path.join(dp, fn), root))
    for dp, dns, fns in os.walk(shadow) if os.path.isdir(shadow) else ():
        for fn in fns:
            relp = os.path.relpath(os.path.join(dp, fn), shadow)
            if relp not in want:
                try:
                    os.remove(os.path.join(dp, fn))
                except OSError:
                    pass
    for relp in want:
        src = os.path.join(root, relp)
        dst = os.path.join(shadow, relp)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        real = os.path.realpath(src)
        try:
            if real in texts:
                data = texts[real].encode('utf-8')
                try:
                    with open(dst, 'rb') as f:
                        if f.read() == data:
                            continue
                except OSError:
                    pass
                with open(dst, 'wb') as f:
                    f.write(data)
            elif not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src) or os.path.getsize(dst) != os.path.getsize(src):
                _sh.copy2(src, dst)
        except OSError:
            continue
    env = dict(os.environ, CARGO_TARGET_DIR=os.path.join(base, 'target'), CARGO_TERM_COLOR='never')
    # path dependencies (path = "../x") resolve relative to the manifest: point them back at the real package
    try:
        r = subprocess.run([cg, 'check', '--all-targets', '--message-format=json', '--quiet'], cwd=shadow, env=env,
                           capture_output=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = r.stdout.decode('utf-8', 'replace')

    rshadow = _norm(shadow)

    def path_of(fn):
        p = _norm(fn if os.path.isabs(_unverbatim(fn)) else os.path.join(shadow, fn))
        if p.startswith(rshadow + os.sep):
            return os.path.join(root, os.path.relpath(p, rshadow))
        return None          # dependency sources (~/.cargo/registry)
    diags, seen = [], set()
    for line in out.splitlines():
        if not line.startswith('{'):
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get('reason') != 'compiler-message':
            continue
        d = _rust_diag(msg.get('message', {}), path_of)
        if d:
            k = (d.path, d.row, d.col, d.message)
            if k not in seen:
                seen.add(k)
                diags.append(d)
    return diags


def lint_rustc_file(path, text, open_texts, config):
    """Standalone file: rustc --emit=metadata on a temporary copy of its folder's .rs files."""
    from .languages import rustc, rust_edition, has_main
    rc = rustc()
    if not rc:
        return []
    texts = _rust_texts(open_texts)
    folder = os.path.dirname(path)
    with tempfile.TemporaryDirectory(prefix='tidea-rs-') as tmp:
        for dp, dns, fns in os.walk(folder):
            dns[:] = [x for x in dns if not x.startswith('.') and x not in ('target', 'out')]
            if dp.count(os.sep) - folder.count(os.sep) > 3:
                continue
            for fn in fns:
                if not fn.endswith('.rs'):
                    continue
                src_path = os.path.join(dp, fn)
                src = os.path.realpath(src_path)
                dst = os.path.join(tmp, os.path.relpath(src_path, folder))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    if src in texts:
                        with open(dst, 'w', encoding='utf-8') as f:
                            f.write(texts[src])
                    else:
                        import shutil as _sh
                        _sh.copyfile(src_path, dst)
                except OSError:
                    continue
        shadow = os.path.join(tmp, os.path.basename(path))
        kind = 'bin' if has_main(text, 'rust') else 'lib'
        cmd = [rc, '--edition', rust_edition(config), '--error-format=json', '--emit=metadata', '--crate-type', kind,
               '-o', os.path.join(tmp, 'meta.rmeta'), os.path.basename(shadow)]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=120, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as e:
            global LAST_RUSTC
            LAST_RUSTC = str(e)
            return []
        LAST_RUSTC = r.stderr.decode('utf-8', 'replace')[-1500:]
        rtmp = _norm(tmp)

        def path_of(fn):
            p = _norm(fn if os.path.isabs(_unverbatim(fn)) else os.path.join(tmp, fn))
            if p.startswith(rtmp + os.sep):
                return os.path.join(folder, os.path.relpath(p, rtmp))
            return None
        diags = []
        for line in r.stderr.decode('utf-8', 'replace').splitlines():
            if not line.startswith('{'):
                continue
            try:
                d = _rust_diag(json.loads(line), path_of)
            except ValueError:
                continue
            if d:
                diags.append(d)
        return diags


def lint_rust(project, open_texts):
    from .languages import cargo_root, has_main
    texts = project_texts(project, open_texts, 'rust', 60)
    if not texts:
        return []
    diags, cargo_roots, done = [], [], set()
    for p in texts:
        cr = cargo_root(p, project.root)
        if cr:
            if cr not in cargo_roots:
                cargo_roots.append(cr)
            continue
    for cr in cargo_roots[:4] if project.trusted else ():
        diags += lint_cargo(cr, open_texts)
    # standalone files: crate roots (fn main) and open files that are not a `mod` of a sibling
    standalone = [p for p in texts if not cargo_root(p, project.root)]
    mods = set()
    for p in standalone:
        for m in re.finditer(r'^\s*(?:pub\s+)?mod\s+(\w+)\s*;', texts[p], re.M):
            mods.add(os.path.join(os.path.dirname(p), m.group(1) + '.rs'))
            mods.add(os.path.join(os.path.dirname(p), m.group(1), 'mod.rs'))
    for p in standalone:
        if p in mods or p in done:
            continue
        if has_main(texts[p], 'rust') or p in open_texts:
            done.add(p)
            diags += lint_rustc_file(p, texts[p], open_texts, project.config)
        if len(done) >= 12:
            break
    return diags
