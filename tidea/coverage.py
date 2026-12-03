"""Code coverage: collectors and parsers for Python (own tracer), C/C++ (gcc --coverage + gcov), Rust
(-C instrument-coverage + llvm-cov) and Java (JDI line breakpoints in the IDE's debugger helper).

Coverage data: {path: (executable_lines: set[row], hit_lines: set[row])} with 0-based rows.
"""
import glob
import json
import os
import re
import shutil
import subprocess

PY_HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pycov_helper.py')


def python_executable_lines(path):
    """0-based rows that hold Python bytecode (what a line tracer can report)."""
    import dis
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            src = f.read()
        code = compile(src, path, 'exec', dont_inherit=True)
    except (OSError, SyntaxError, ValueError):
        return set()
    rows = set()
    stack = [code]
    while stack:
        co = stack.pop()
        for _, line in dis.findlinestarts(co):
            if line is not None and line > 0:
                rows.add(line - 1)
        for c in co.co_consts:
            if hasattr(c, 'co_code'):
                stack.append(c)
    lines = src.split('\n')
    # docstring-only and decorator continuation lines are not interesting
    return {r for r in rows if r < len(lines) and lines[r].strip() and not lines[r].strip().startswith(('#', '"""', "'''"))}


def python_results(out_json, project_files):
    """Parse the helper's output; include never-imported project files as 0 % covered."""
    try:
        with open(out_json, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    res = {}
    hits = {os.path.realpath(k): {l - 1 for l in v} for k, v in data.get('hits', {}).items()}
    for p in set(hits) | {os.path.realpath(f) for f in project_files}:
        lines = python_executable_lines(p)
        if not lines:
            continue
        res[p] = (lines, hits.get(p, set()) & lines)
    return res


# ------------------------------------------------------------------ gcc / gcov
def gcov_results(cov_dir, cwd):
    gcov = shutil.which('gcov')
    if not gcov:
        return None, 'gcov not found (it comes with gcc)'
    gcdas = glob.glob(os.path.join(cov_dir, '*.gcda'))
    if not gcdas:
        return None, 'the program wrote no coverage data (did it crash or call _exit?)'
    try:
        r = subprocess.run([gcov, '--json-format', '--stdout'] + gcdas, capture_output=True, cwd=cwd, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    text = r.stdout.decode('utf-8', 'replace')
    if r.returncode != 0 or not text.lstrip().startswith('{'):
        return _gcov_text(gcov, gcdas, cwd)       # llvm-cov gcov (macOS) has no JSON output
    res = {}
    dec = json.JSONDecoder()
    i = 0
    while i < len(text):
        while i < len(text) and text[i] in ' \r\n\t':
            i += 1
        if i >= len(text):
            break
        try:
            doc, i = dec.raw_decode(text, i)
        except ValueError:
            break
        base = doc.get('current_working_directory') or cwd
        for f in doc.get('files', []):
            p = f.get('file', '')
            p = os.path.realpath(p if os.path.isabs(p) else os.path.join(base, p))
            lines, hits = res.get(p, (set(), set()))
            for ln in f.get('lines', []):
                row = ln.get('line_number', 0) - 1
                lines.add(row)
                if ln.get('count', 0) > 0:
                    hits.add(row)
            res[p] = (lines, hits)
    if not res:
        return None, (r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['gcov produced no data'])[-1]
    return res, ''


def _gcov_text(gcov, gcdas, cwd):
    """Fallback: gcov -t (text to stdout), understood by GNU gcov and llvm-cov gcov."""
    res = {}
    for g in gcdas:
        try:
            r = subprocess.run([gcov, '-t', '-o', os.path.dirname(g), g], capture_output=True, cwd=cwd, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, str(e)
        cur = None
        for line in r.stdout.decode('utf-8', 'replace').splitlines():
            parts = line.split(':', 2)
            if len(parts) < 3:
                continue
            count, num = parts[0].strip(), parts[1].strip()
            if num == '0':
                if parts[2].startswith('Source:'):
                    p = parts[2][7:].strip()
                    cur = os.path.realpath(p if os.path.isabs(p) else os.path.join(cwd, p))
                    res.setdefault(cur, (set(), set()))
                continue
            if cur is None or not num.isdigit() or count == '-':
                continue
            row = int(num) - 1
            res[cur][0].add(row)
            if count.rstrip('*').isdigit() and int(count.rstrip('*')) > 0:
                res[cur][1].add(row)
    if not res:
        return None, 'gcov produced no data'
    return res, ''


# ------------------------------------------------------------------ Rust / LLVM
def llvm_tool(name, rustup_only=False):
    """llvm-profdata / llvm-cov: rustup's llvm-tools component first (matches rustc), then the system's."""
    from .languages import rustc
    rc = rustc()
    if rc:
        try:
            r = subprocess.run([rc, '--print', 'sysroot'], capture_output=True, text=True, timeout=20)
            host = subprocess.run([rc, '-vV'], capture_output=True, text=True, timeout=20).stdout
            m = re.search(r'host:\s*(\S+)', host)
            if r.returncode == 0 and m:
                exe = os.path.join(r.stdout.strip(), 'lib', 'rustlib', m.group(1), 'bin', name + ('.exe' if os.name == 'nt' else ''))
                if os.path.isfile(exe):
                    return exe
        except (OSError, subprocess.TimeoutExpired):
            pass
    if rustup_only:
        return None
    p = shutil.which(name)
    if p:
        return p
    for v in range(30, 13, -1):
        p = shutil.which('%s-%d' % (name, v))
        if p:
            return p
    return None


def parse_lcov(text, base):
    res = {}
    cur = None
    for line in text.splitlines():
        if line.startswith('SF:'):
            p = line[3:].strip()
            cur = os.path.realpath(p if os.path.isabs(p) else os.path.join(base, p))
            res.setdefault(cur, (set(), set()))
        elif line.startswith('DA:') and cur:
            parts = line[3:].split(',')
            try:
                row, cnt = int(parts[0]) - 1, int(float(parts[1]))
            except (ValueError, IndexError):
                continue
            res[cur][0].add(row)
            if cnt > 0:
                res[cur][1].add(row)
        elif line.startswith('end_of_record'):
            cur = None
    return res


def rust_results(profraw_dir, binaries, base):
    prof, cov = llvm_tool('llvm-profdata'), llvm_tool('llvm-cov')
    if not prof or not cov:
        return None, 'llvm-cov not found: rustup component add llvm-tools  (or: sudo apt install llvm)'
    raws = glob.glob(os.path.join(profraw_dir, '*.profraw'))
    if not raws:
        return None, 'the program wrote no coverage data'
    merged = os.path.join(profraw_dir, 'merged.profdata')
    try:
        r = subprocess.run([prof, 'merge', '-sparse', '-o', merged] + raws, capture_output=True, timeout=120)
        if r.returncode != 0:
            err = r.stderr.decode('utf-8', 'replace')
            if 'version' in err and 'mismatch' in err:
                return None, 'the system llvm-profdata is older than the LLVM inside rustc: rustup component add llvm-tools'
            return None, err.strip()[-300:]
        objs = []
        for b in binaries:
            objs += ['-object', b] if objs else [b]
        r = subprocess.run([cov, 'export', '--format=lcov', '--instr-profile', merged,
                            '--ignore-filename-regex', r'(\.cargo|rustc|/rustlib/|\\rustlib\\)'] + objs,
                           capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if r.returncode != 0:
        return None, r.stderr.decode('utf-8', 'replace').strip()[-300:]
    res = parse_lcov(r.stdout.decode('utf-8', 'replace'), base)
    return res, '' if res else 'no coverage records'


def merge(a, b):
    out = dict(a or {})
    for p, (lines, hits) in (b or {}).items():
        if p in out:
            out[p] = (out[p][0] | lines, out[p][1] | hits)
        else:
            out[p] = (set(lines), set(hits))
    return out


def summary(data):
    total = sum(len(l) for l, _ in data.values())
    hit = sum(len(h) for _, h in data.values())
    return hit, total
