#!/usr/bin/env python3
"""Headless tests: languages, diagnostics and the debugger backends (Java, Python, C/C++ via gdb).
Run: python3 tests/run_tests.py   (C/C++ debugger tests are skipped when gcc/gdb are missing)."""
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tidea.debugger import DebugSession, JavaBackend, PythonBackend, GdbBackend  # noqa: E402
from tidea.highlight import tokenize  # noqa: E402
from tidea.javatools import Console, java_bin, javac_cmd  # noqa: E402
from tidea.languages import detect_project_language, c_build_command, has_main  # noqa: E402
from tidea.lint import lint_c_files, lint_python_files  # noqa: E402

FAILS = []


def check(name, cond, info=''):
    print(('  ok    ' if cond else '  FAIL  ') + name + ('   ' + str(info) if info and not cond else ''))
    if not cond:
        FAILS.append(name)


class FakeApp:
    def debug_elsewhere(self):
        return False

    def there(self, path):
        return path

    def here(self, path):
        return os.path.realpath(path) if path else path

    def __init__(self, bps, src_root=''):
        self.q = queue.Queue()
        self.bps = bps
        self.src_root = src_root
        self.break_on_exceptions = True
        self.project = None

    def post(self, fn):
        self.q.put(fn)

    def wake(self):
        pass

    def status(self, msg, error=False):
        pass

    def all_breakpoints(self, langs):
        return list(self.bps)

    def resolve_source(self, src):
        return src if os.path.isabs(src) else os.path.join(self.src_root, src)

    def debug_suspended(self, s):
        pass

    def debug_terminated(self, s, code):
        pass

    def pump(self, until, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            try:
                self.q.get(timeout=0.1)()
            except queue.Empty:
                pass
            if until():
                return True
        return False


def debug_scenario(label, backend_cls, cmd, cwd, bp_file, bp_line, src_root='', expect_var=('x', '1'), stdin=None):
    app = FakeApp([((bp_file, bp_line - 1), 'x == 1')], src_root)
    be = backend_cls(app, {})
    s = DebugSession(app, be)
    console = Console()
    prog = be.launch(cmd, cwd, console, None, lambda p: s.on_terminated(p.exit_code))
    check('%s: stops at conditional breakpoint' % label, app.pump(lambda: s.suspended) and s.location and s.location[1] == bp_line - 1,
          (s.state, s.location))
    names = {v.name: v.value for v in s.vars}
    check('%s: local variables' % label, names.get(expect_var[0], '').strip() == expect_var[1], names)
    check('%s: call stack' % label, len(s.frames) >= 1 and s.frames[0].line == bp_line, [f.name for f in s.frames])
    expandable = [v for v in s.vars if v.has_children]
    if expandable:
        s.toggle(expandable[0])
        check('%s: expand %s' % (label, expandable[0].name), bool(expandable[0].children), expandable[0].children)
    check('%s: evaluate expression' % label, s.evaluate('total + 1').value.strip() == '10', s.evaluate('total + 1').value)
    s.step('into')
    check('%s: step into a function' % label, app.pump(lambda: s.suspended) and s.frames and s.frames[0].line != bp_line,
          [f.name for f in s.frames])
    s.step('out')
    check('%s: step out' % label, app.pump(lambda: s.suspended), s.state)
    s.remove_breakpoint(bp_file, bp_line - 1)
    s.resume()
    if stdin:
        time.sleep(0.5)
        prog.send(stdin)
    app.pump(lambda: s.state == 'terminated', timeout=30)
    out = ''.join(t for line in console.snapshot() for k, t in line if k != 'sys')
    if os.name == 'nt' and backend_cls is GdbBackend:     # the program has its own console window on Windows
        check('%s: program finishes' % label, s.state == 'terminated', s.state)
    else:
        check('%s: program finishes with its output' % label, s.state == 'terminated' and 'total=14' in out.replace(' ', ''), out[-200:])
    be.close()


JAVA = '''import java.util.*;

public class App {
    static int square(int n) {
        int r = n * n;
        return r;
    }
    public static void main(String[] args) {
        List<String> names = new ArrayList<>(List.of("Аня", "Bob"));
        int[] nums = {3, 1, 2};
        int total = 0;
        for (int x : nums) {
            total += square(x);
        }
        System.out.println("total=" + total + " " + names);
    }
}
'''
PY = '''def square(n):
    r = n * n
    return r


def main():
    data = {"имя": "Аня", "nums": [3, 1, 2]}
    total = 0
    for x in data["nums"]:
        total += square(x)
    print("total=" + str(total))


if __name__ == "__main__":
    main()
'''
C = '''#include <stdio.h>

struct point { int x; int y; };

int square(int n) {
    int r = n * n;
    return r;
}

int main(void) {
    struct point p = {3, 4};
    int nums[3] = {3, 1, 2};
    int total = 0;
    for (int i = 0; i < 3; i++) {
        int x = nums[i];
        total += square(x);
    }
    printf("total=%d %d\\n", total, p.x);
    return 0;
}
'''


RUST = '''fn square(n: i32) -> i32 {
    let r = n * n;
    r
}

fn main() {
    let nums = [3, 1, 2];
    let mut total = 0;
    for x in nums {
        total += square(x);
    }
    println!("total={} {}", total, nums[0]);
}
'''


class LspApp:
    def __init__(self, root):
        from tidea.project import Project
        self.project = Project(root)
        self.buffers = []
        self.diags = {}

    def post(self, fn):
        fn()

    def lsp_diagnostics(self, lang, path, d):
        self.diags[os.path.realpath(path)] = d

    def lsp_failed(self, client):
        self.failed = client.name


def lsp_tests(tmp):
    from tidea.lsp import LspManager, find_server
    for lang, fn, text, word in (('cpp', 'm.cpp', 'int twice(int v) { return v * 2; }\nint main() {\n    int a = twice(3);\n    int c = a * 2 + 1;\n    return c + missing;\n}\n', 'twice'),
                                 ('python', 'm.py', 'def twice(v):\n    return v * 2\n\nprint(twice(3))\n', 'twice'),
                                 ('rust', 'src/main.rs', 'fn twice(v: i32) -> i32 { v * 2 }\nfn main() {\n    println!("{} {}", "😀😀😀😀", twice(3));\n}\n', 'twice')):
        if not find_server(lang):
            print('  skip  %s language server not installed' % lang)
            continue
        root = os.path.join(tmp, 'lsp-' + lang)
        path = os.path.join(root, *fn.split('/'))
        os.makedirs(os.path.dirname(path))
        if lang == 'rust':
            with open(os.path.join(root, 'Cargo.toml'), 'w') as f:
                f.write('[package]\nname = "m"\nversion = "0.1.0"\nedition = "2021"\n')
        open(path, 'w', encoding='utf-8').write(text)
        app = LspApp(root)
        m = LspManager(app)
        c = m.client(lang, wait=60)
        if c is None and lang == 'rust' and getattr(app, 'failed', None):
            print('  skip  rust-analyzer is not installed in this toolchain')
            continue
        check('%s: %s starts' % (lang, find_server(lang)[0].split(os.sep)[-1]), c is not None)
        if c is None:
            continue
        c.sync(path, text)
        lines = text.split('\n')
        r = next(i for i, l in enumerate(lines) if i > 0 and word in l)
        col = lines[r].index(word) + 1
        ok = False
        for _ in range(30):
            try:
                locs = c.definition(path, r, col)
            except Exception:  # noqa: BLE001
                locs = []
            if locs:
                ok = locs[0][1] == 0
                break
            time.sleep(1)
        check('%s: go to definition' % lang, ok, locs)
        try:
            refs = c.references(path, r, col)
        except Exception as e:  # noqa: BLE001
            refs = [e]
        check('%s: find usages' % lang, len(refs) >= 2, refs)
        try:
            hov = c.hover(path, r, col)
        except Exception as e:  # noqa: BLE001
            hov = str(e)
        check('%s: quick documentation' % lang, 'twice' in (hov or ''), hov)
        try:
            ed = c.rename(path, r, col, 'double_it')
            from tidea.lsp import workspace_edit_changes, apply_text_edits
            ch = workspace_edit_changes(ed)
            new = apply_text_edits(list(lines), ch.get(os.path.realpath(path)) or ch.get(path) or [])
            ok = sum(l.count('double_it') for l in new) >= 2 and 'twice' not in '\n'.join(new)
        except Exception as e:  # noqa: BLE001
            ok, new = False, e
        check('%s: rename' % lang, ok, new)
        if lang == 'rust':
            check('rust: rename after emoji', ok and new[2] == lines[2].replace('twice', 'double_it'), new)
            check('rust: usages after emoji', any((x[1], x[2]) == (2, lines[2].index('twice')) for x in refs), refs)
        if lang != 'python':
            got = [x[:2] for x in c.outline(path)]
            check('%s: file structure' % lang, got == [(0, 'twice'), (0, 'main')], got)
            for _ in range(30):
                got = c.workspace_symbols('twice')
                if got:
                    break
                time.sleep(0.5)
            check('%s: symbols of the project' % lang, any(x[0] == 'twice' and x[4] == 0 for x in got), got)
        if lang == 'cpp':
            for _ in range(20):
                if app.diags.get(os.path.realpath(path)):
                    break
                time.sleep(0.5)
            check('cpp: diagnostics pushed', any('missing' in d.get('message', '') for d in app.diags.get(os.path.realpath(path), [])),
                  app.diags)
            from tidea.lsp import path_to_uri
            try:
                hints = c.request('textDocument/inlayHint', {'textDocument': {'uri': path_to_uri(path)},
                                                            'range': {'start': {'line': 0, 'character': 0}, 'end': {'line': 5, 'character': 0}}})
            except Exception as e:  # noqa: BLE001
                hints = [str(e)]
            check('cpp: inlay hints (parameter names)', any('v' in str(h.get('label', '')) for h in hints if isinstance(h, dict)), hints)
            acts = []
            for rng in (((3, 12), (3, 17)), ((3, 4), (3, 22)), ((2, 12), (2, 20))):
                try:
                    acts = c.request('textDocument/codeAction', {'textDocument': {'uri': path_to_uri(path)},
                                                                 'range': {'start': {'line': rng[0][0], 'character': rng[0][1]},
                                                                           'end': {'line': rng[1][0], 'character': rng[1][1]}},
                                                                 'context': {'diagnostics': []}}) or []
                except Exception as e:  # noqa: BLE001
                    acts = [str(e)]
                if any(isinstance(a, dict) and a.get('title') for a in acts):
                    break
            check('cpp: code actions (refactorings)', any(isinstance(a, dict) and a.get('title') for a in acts or []), acts)
        m.stop()


def git_tests(tmp):
    from tidea.git import Git
    from tidea.diffview import LocalHistory, diff_rows, diff_stats
    lh = LocalHistory(os.path.join(tmp, 'cache'))
    f = os.path.join(tmp, 'h.txt')
    lh.record(f, 'one\ntwo', 'saved')
    lh.record(f, 'one\nTWO\nthree', 'saved')
    snaps = lh.list(f)
    check('local history keeps snapshots', len(snaps) == 2 and lh.read(snaps[-1]) in ('one\ntwo', 'one\nTWO\nthree'), snaps)
    check('diff stats', diff_stats(['a', 'b'], ['a', 'c', 'd']) == (2, 1), diff_stats(['a', 'b'], ['a', 'c', 'd']))
    check('diff rows', any(r for r in diff_rows(['a', 'b'], ['a', 'c'])), diff_rows(['a', 'b'], ['a', 'c']))
    if not shutil.which('git'):
        print('  skip  git not installed')
        return
    g_root = os.path.join(tmp, 'gitrepo')
    os.makedirs(g_root)
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.com')
    os.environ.update({k: v for k, v in env.items() if k.startswith('GIT_')})
    subprocess.run(['git', 'init', '-q'], cwd=g_root)
    p = os.path.join(g_root, 'a.txt')
    open(p, 'w', encoding='utf-8').write('1\n2\n3\n')
    g = Git(g_root)
    check('git repository detected', g.available)
    rc, out, err = g.commit([p], 'first')
    check('git commit', rc == 0, err)
    marks, dels = g.line_changes(p, ['1', 'two', '3', '4', ''])
    check('git gutter marks', marks == {1: 'mod', 3: 'add'}, marks)
    open(p, 'w', encoding='utf-8').write('1\n2\nthree\n')
    header, items = g.status()
    check('git status', any(os.path.realpath(x[1]) == os.path.realpath(p) for x in items), items)
    rc, _, err = g.rollback(p)
    check('git rollback', rc == 0 and open(p, encoding='utf-8').read() == '1\n2\n3\n', err)
    check('git log', len(g.log(p)) == 1)
    b = g.blame(p)
    check('git blame', b and len(b) == 3 and b[0], b)


def refactor_tests():
    from tidea import refactor as R
    java = ['public class Main {', '    static int add(int a, int b) { return a + b; }',
            '    public static void main(String[] args) {', '        int a = 3;', '        int b = 4;',
            '        int sum = a + b;', '        System.out.println("sum " + (a + b));', '        System.out.println(sum * 2);', '    }', '}']
    r = R.extract_variable(java, 'java', 6, java[6].index('a + b'), java[6].index('a + b') + 5, 'ab')
    check('extract variable', not isinstance(r, str) and r[0][5] == '        var ab = a + b;' and r[2] == 2, r)
    check('extract variable rejects statements', isinstance(R.extract_variable(java, 'java', 5, 8, 26, 'x'), str))
    r = R.extract_method(java, 'java', 5, 6, 'compute')
    check('extract method (java)', not isinstance(r, str) and '        int sum = compute(a, b);' in r[0]
          and '    private static int compute(int a, int b) {' in r[0], r)
    r = R.inline_variable(java, 'java', 5, 13)
    check('inline variable', not isinstance(r, str) and '        System.out.println((a + b) * 2);' in r[0], r)
    py = ['def main():', '    x = 2', '    y = x * 3', '    total = x + y', '    print(total)', '    print(y)']
    r = R.extract_method(py, 'python', 2, 3, 'calc')
    check('extract method (python, two results)', not isinstance(r, str) and '    y, total = calc(x)' in r[0] and '    return y, total' in r[0], r)
    c = ['int f(int a, int b) {', '    return a - b;', '}', 'int main(void) {', '    return f(1, 2) + f(3, 4);', '}']
    text, n = R.change_signature_text('\n'.join(c), 'c', 'f', 'g', ['int a', 'int b'], ['int b', 'int a', 'int k'], {'k': '0'},
                                      decl_pos=4)
    check('change signature', n == 2 and 'int g(int b, int a, int k) {' in text and 'g(2, 1, 0) + g(4, 3, 0)' in text, text)
    idx = R.function_params_index(['def area(width, height):', '    return width * height'], 'python')
    check('parameter index for hints', idx.get('area') == ['width', 'height'], idx)


def coverage_tests(tmp):
    from tidea import coverage as cov
    d = os.path.join(tmp, 'pycov')
    os.makedirs(d)
    src = os.path.join(d, 'prog.py')
    open(src, 'w', encoding='utf-8').write('def f(x):\n    if x > 5:\n        return 1\n    return 0\n\n\nprint(f(3))\n')
    out = os.path.join(d, 'cov.json')
    r = subprocess.run([sys.executable, cov.PY_HELPER, out, d, src], capture_output=True, text=True)
    data = cov.python_results(out, [src])
    lines, hits = data.get(os.path.realpath(src), (set(), set())) if data else (set(), set())
    check('python coverage', r.returncode == 0 and 2 not in hits and 3 in hits and 6 in hits and 2 in lines, (r.stderr, lines, hits))
    if shutil.which('gcc') and shutil.which('gcov'):
        cd = os.path.join(tmp, 'ccov')
        os.makedirs(os.path.join(cd, 'out'))
        csrc = os.path.join(cd, 'main.c')
        open(csrc, 'w', encoding='utf-8').write('#include <stdio.h>\nint f(int x) {\n    if (x > 5)\n        return 1;\n    return 0;\n}\n'
                                                'int main(void) {\n    printf("%d\\n", f(3));\n    return 0;\n}\n')
        exe = os.path.join(cd, 'out', 'main' + ('.exe' if os.name == 'nt' else ''))
        cmd = c_build_command(csrc, 'c', exe, {})
        r = subprocess.run(cmd[:1] + ['--coverage'] + cmd[1:], capture_output=True, text=True, cwd=cd)
        subprocess.run([exe], capture_output=True)
        data, err = cov.gcov_results(os.path.join(cd, 'out'), cd)
        lines, hits = (data or {}).get(os.path.realpath(csrc), (set(), set()))
        check('gcc coverage', 3 in lines and 3 not in hits and 4 in hits, (err, lines, hits, r.stderr))
    else:
        print('  skip  gcc coverage (gcc/gcov not installed)')
    from tidea.languages import rustc, rustc_build_command
    if rustc() and cov.llvm_tool('llvm-profdata', rustup_only=True) and cov.llvm_tool('llvm-cov', rustup_only=True):
        rd = os.path.join(tmp, 'rcov')
        os.makedirs(rd)
        rsrc = os.path.join(rd, 'main.rs')
        open(rsrc, 'w', encoding='utf-8').write('fn f(x: i32) -> i32 {\n    if x > 5 {\n        return 1;\n    }\n    0\n}\n\nfn main() {\n    println!("{}", f(3));\n}\n')
        exe = os.path.join(rd, 'main' + ('.exe' if os.name == 'nt' else ''))
        r = subprocess.run(rustc_build_command(rsrc, exe, {}) + ['-C', 'instrument-coverage'], capture_output=True, text=True, cwd=rd)
        subprocess.run([exe], capture_output=True, env=dict(os.environ, LLVM_PROFILE_FILE=os.path.join(rd, 'p-%p.profraw')))
        data, err = cov.rust_results(rd, [exe], rd)
        lines, hits = (data or {}).get(os.path.realpath(rsrc), (set(), set()))
        check('rust coverage', 2 in lines and 2 not in hits and 4 in hits, (err, lines, hits, r.stderr[-300:]))
    else:
        print('  skip  rust coverage (llvm-tools not installed)')
    from tidea.gitx import parse_conflicts, resolve_text
    text = 'a\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> feature\nb'
    segs = parse_conflicts(text)
    check('merge: conflict parsing', resolve_text(segs, {0: 'theirs'}) == 'a\ntheirs\nb' and resolve_text(segs, {0: 'both'}) == 'a\nmine\ntheirs\nb')
    from tidea.runx import parse_env
    check('run configuration environment', parse_env('A=1; B="two words"') == {'A': '1', 'B': 'two words'})


def new_language_tests(tmp):
    from tidea import langx, languages as L
    for lang, line, want in (('go', 'func main() { s := `raw`', ('main', 'method_decl')),
                             ('javascript', 'function greet(n) { return `hi ${n}`; }', ('greet', 'method_decl')),
                             ('typescript', 'interface Point { x: number }', ('interface', 'keyword')),
                             ('kotlin', 'fun main() { val x: Int = 5 }', ('Int', 'builtin'))):
        toks, _ = tokenize(line, 0, lang)
        check('%s lexer' % lang, want in [(line[a:b], k) for a, b, k in toks], toks)
    check('go main detection', L.has_main('package main\n\nfunc main() {\n}\n', 'go') and not L.has_main('package x\n', 'go'))
    check('kotlin main class', L.kotlin_main_class('/p/hello.kt', 'package demo\nfun main() {}') == 'demo.HelloKt')
    gojson = '\n'.join(['{"Action":"run","Package":"m","Test":"TestA"}', '{"Action":"pass","Package":"m","Test":"TestA","Elapsed":0.01}',
                        '{"Action":"output","Package":"m","Test":"TestB","Output":"    m_test.go:9: want 2\\n"}',
                        '{"Action":"fail","Package":"m","Test":"TestB","Elapsed":0}'])
    res = L.parse_go_test_json(gojson)
    check('go test results', sorted((r[1], r[2]) for r in res) == [('TestA', 'passed'), ('TestB', 'failed')] and 'want 2' in res[-1][4], res)
    tap = 'TAP version 13\n# Subtest: adds\nok 1 - adds\n  ---\n  duration_ms: 1.5\n  ...\n# Subtest: fails\nnot ok 2 - fails\n  ---\n  duration_ms: 0.4\n  error: \'boom\'\n  ...\n'
    res = L.parse_node_tap(tap)
    check('node test results', [(r[1], r[2]) for r in res] == [('adds', 'passed'), ('fails', 'failed')] and res[1][4] == 'boom', res)
    d = os.path.join(tmp, 'newlangs')
    os.makedirs(d)
    for lang in ('go', 'javascript', 'typescript', 'kotlin'):
        fn, text = L.HELLO[lang]
        src = os.path.join(d, lang, fn)
        os.makedirs(os.path.dirname(src))
        open(src, 'w', encoding='utf-8').write(text)
        try:
            bcmd, bcwd, art = langx.build_command(lang, src, d)
        except RuntimeError as e:
            print('  skip  %s: %s' % (lang, e))
            continue
        if bcmd:
            os.makedirs(os.path.dirname(art), exist_ok=True)
            r = subprocess.run(bcmd, capture_output=True, text=True, cwd=bcwd, timeout=600)
            if r.returncode != 0:
                check('%s build' % lang, False, r.stdout + r.stderr)
                continue
        try:
            cmd, cwd = langx.run_command(lang, src, d, [], [])
        except RuntimeError as e:
            print('  skip  %s: %s' % (lang, e))
            continue
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=120)
        check('%s hello world runs' % lang, r.returncode == 0 and ('Hello' in r.stdout), r.stdout + r.stderr)
    if L.go_exe():
        bad = {os.path.join(d, 'bad.go'): 'package main\n\nfunc main() {\n\tx := \n}\n'}
        diags = langx.check_files('go', bad, d)
        check('go syntax error', any(row == 4 or row == 3 for _, row, _, _, _ in diags), diags)
    if L.node_exe():
        bad = {os.path.join(d, 'bad.js'): 'function f( {\n  return 1;\n}\n'}
        diags = langx.check_files('javascript', bad, d)
        check('javascript syntax error', any(sev == 'ERROR' for _, _, _, sev, _ in diags), diags)


JS_PROG = """function square(n) {
    const r = n * n;
    return r;
}

function main() {
    const data = { name: "Аня", nums: [3, 1, 2] };
    let total = 0;
    for (const x of data.nums) {
        total += square(x);
    }
    console.log("total=" + total);
}

main();
"""
GO_PROG = """package main

import "fmt"

func square(n int) int {
	r := n * n
	return r
}

func main() {
	nums := []int{3, 1, 2}
	total := 0
	for _, x := range nums {
		total += square(x)
	}
	fmt.Println("total=" + fmt.Sprint(total))
}
"""
KT_PROG = """fun square(n: Int): Int {
    val r = n * n
    return r
}

fun main() {
    val nums = intArrayOf(3, 1, 2)
    var total = 0
    for (x in nums) {
        total += square(x)
    }
    println("total=" + total)
}
"""


def new_language_debug_tests(tmp):
    from tidea import langx, languages as L, debugx
    d = os.path.join(tmp, 'dbg-new')
    os.makedirs(d)
    if L.node_exe():
        js = os.path.join(d, 'app.js')
        open(js, 'w', encoding='utf-8').write(JS_PROG)
        debug_scenario('javascript', debugx.NodeBackend, [L.node_exe(), js], d, js, 10)
    else:
        print('  skip  javascript debugger (node not installed)')
    if L.go_exe() and debugx.delve():
        gd = os.path.join(d, 'go')
        os.makedirs(gd)
        src = os.path.join(gd, 'main.go')
        open(src, 'w', encoding='utf-8').write(GO_PROG)
        bcmd, bcwd, exe = langx.build_command('go', src, gd)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        r = subprocess.run(bcmd, capture_output=True, text=True, cwd=bcwd)
        check('go debug build', r.returncode == 0, r.stderr)
        debug_scenario('go (delve)', lambda app, rc: debugx.DapBackend(app, rc, 'dlv', debugx.delve(), ('go',)), [exe], gd, src, 14)
    else:
        print('  skip  go debugger (go or dlv not installed)')
    if L.kotlinc_exe() and java_bin():
        kd = os.path.join(d, 'kt')
        os.makedirs(kd)
        src = os.path.join(kd, 'Main.kt')
        open(src, 'w', encoding='utf-8').write(KT_PROG)
        bcmd, bcwd, jar = langx.build_command('kotlin', src, kd)
        os.makedirs(os.path.dirname(jar), exist_ok=True)
        r = subprocess.run(bcmd, capture_output=True, text=True, cwd=bcwd, timeout=600)
        check('kotlin debug build', r.returncode == 0, r.stderr[-400:])
        debug_scenario('kotlin', debugx.KotlinBackend, [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0',
                                                         '-cp', jar, 'MainKt'], kd, src, 10, src_root=kd)
    else:
        print('  skip  kotlin debugger (kotlinc not installed)')


def tools_tests(tmp):
    from tidea import tools, extras
    reqs = tools.parse_http_file(['### get', 'GET https://example.com/api?x=1', 'Accept: application/json', '',
                                  '###', 'POST {{host}}/items', 'Content-Type: application/json', '', '{"a": 1}', ''])
    check('http file parsing', [(r[1], r[2]) for r in reqs] == [('GET', 'https://example.com/api?x=1'), ('POST', '{{host}}/items')]
          and reqs[1][4] == '{"a": 1}' and reqs[0][3] == [('Accept', 'application/json')], reqs)
    check('http variables', tools.substitute('{{host}}/x', {'host': 'http://h'}) == 'http://h/x')
    import http.server
    import threading as _th

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.send_response(201)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"got": ' + body + b'}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(('127.0.0.1', 0), H)
    _th.Thread(target=srv.serve_forever, daemon=True).start()
    st, reason, hdrs, text, ms = tools.do_request('POST', 'http://127.0.0.1:%d/x' % srv.server_address[1], [], '{"a": 1}')
    srv.shutdown()
    check('http request', st == 201 and '"got"' in text and '"a": 1' in text, (st, text))
    db = os.path.join(tmp, 't.db')
    tools.sqlite_query(db, 'CREATE TABLE people (name TEXT, age INT)')
    tools.sqlite_query(db, "INSERT INTO people VALUES ('Аня', 30), ('Bob', NULL)")
    cols, rows, _ = tools.sqlite_query(db, 'SELECT * FROM people ORDER BY name')
    check('sqlite query', cols == ['name', 'age'] and rows == [['Bob', 'NULL'], ['Аня', '30']], (cols, rows))
    tl = tools.table_lines(cols, rows)
    check('result table', len(tl) == 4 and '│' in tl[0], tl)
    check('sql statement at caret', tools.sql_statement_at(['SELECT 1;', 'SELECT *', 'FROM t', 'WHERE x = 1;', 'SELECT 3;'], 2) == 'SELECT *\nFROM t\nWHERE x = 1;')
    png = os.path.join(tmp, 'i.png')
    open(png, 'wb').write(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + struct.pack('>II', 640, 480) + b'\x08\x02\x00\x00\x00')
    check('image size', extras.image_size(png) == (640, 480), extras.image_size(png))


def terminal_emulator_tests():
    from tidea.terminal import TermEmu, key_to_bytes

    def text(e):
        return [''.join(c[0] for c in l).rstrip() for l in e.lines]
    answers = []
    e = TermEmu(20, 5)
    e.respond = answers.append
    e.feed('hello\r\nworld\r\n')
    e.feed('\x1b[?1049h\x1b[H\x1b[2Jfull screen\x1b[5;1H~ last')
    check('terminal: alternate screen', e.alt is not None and text(e) == ['full screen', '', '', '', '~ last'], text(e))
    e.feed('\x1b[?1049l')
    check('terminal: main screen restored', text(e)[:2] == ['hello', 'world'] and (e.row, e.col) == (2, 0), (text(e), e.row, e.col))
    e.feed('\x1b[6n')
    check('terminal: answers cursor position', answers == ['\x1b[3;1R'], answers)
    e.feed('\x1b[38;2;255;0;0;48;5;21mX\x1b[0m')
    check('terminal: truecolor and 256 colors', e.lines[e.cy][e.cx - 1] == ('X', ('#FF0000', '#0000FF', '')), e.lines[e.cy][:3])
    r = TermEmu(10, 4)
    r.feed('1\r\n2\r\n3\r\n4\x1b[2;3r\x1b[2;1H\x1b[L')
    check('terminal: scroll region and insert line', text(r) == ['1', '', '2', '4'], text(r))
    w = TermEmu(10, 3)
    w.feed('漢字a')
    check('terminal: wide characters', w.col == 5 and w.lines[0][1][0] == '', w.lines[0][:5])
    g = TermEmu(10, 3)
    g.feed('\x1b(0lqqk\x1b(B')
    check('terminal: line drawing characters', text(g)[0] == '┌──┐', text(g))
    e.feed('\x1b[?1h\x1b[?2004h')
    check('terminal: application cursor keys and bracketed paste', key_to_bytes('Up', e) == '\x1bOA' and
          key_to_bytes(('Paste', 'x'), e) == '\x1b[200~x\x1b[201~')


def dialog_scroll_tests():
    from types import SimpleNamespace
    from tidea import term
    from tidea.widgets import Field, InputDialog

    class Screen:
        W, H = 80, 24
        theme = SimpleNamespace(attr=lambda *a: 0)

        def put(self, y, x, text, attr=0):
            self.rows.append((y, text))

        def render(self, d):
            self.rows = []
            d.draw(self)
            return '\n'.join(text for y, text in self.rows)

    app = Screen()
    d = InputDialog('Settings', [Field('Label%d:' % i, choices=['a%d' % i, 'b%d' % i, 'c%d' % i]) for i in range(10)] + [Field('Last:', 'end')],
                    lambda v: None, hint='hint', buttons=[('Button', 'C-j', lambda d: None)])
    text = app.render(d)
    check('tall dialog: fits the screen, footer visible', 'Label0:' in text and 'Last:' not in text and 'hint' in text and 'Button' in text
          and max(y for y, _ in app.rows) < app.H)
    seen = []
    for i in range(11):
        seen.append(d.fields[d.focus].label in app.render(d))
        d.key(app, 'Tab')
    check('tall dialog: Tab keeps the focused field visible', all(seen), seen)
    app.render(d)
    for _ in range(30):
        d.mouse(app, 5, 20, term.BUTTON5_PRESSED)
        text = app.render(d)
    check('tall dialog: the wheel scrolls to the end', 'Last:' in text and 'Label0:' not in text)
    for _ in range(5):
        d.key(app, 'PgUp')
        text = app.render(d)
    check('tall dialog: PgUp scrolls back', 'Label0:' in text)


def more_tests(tmp):
    dialog_scroll_tests()
    from tidea.more import convert_theme
    th = os.path.join(tmp, 'mytheme.json')
    open(th, 'w', encoding='utf-8').write('{"name": "My Dark", "colors": {"editor.background": "#101820", "editor.foreground": "#E0E0E0"},\n'
                                          ' // comment\n "tokenColors": [{"scope": ["keyword"], "settings": {"foreground": "#FF8800"}},]}')
    name, pal = convert_theme(th)
    check('import VS Code theme', name == 'My Dark' and pal['bg'] == '#101820' and pal['keyword'] == '#FF8800', (name, pal.get('bg')))
    icls = os.path.join(tmp, 't.icls')
    open(icls, 'w', encoding='utf-8').write('<scheme name="Mine"><attributes><option name="TEXT"><value><option name="FOREGROUND" value="a9b7c6"/>'
                                            '<option name="BACKGROUND" value="2b2b2b"/></value></option><option name="DEFAULT_KEYWORD"><value>'
                                            '<option name="FOREGROUND" value="cc7832"/></value></option></attributes></scheme>')
    name, pal = convert_theme(icls)
    check('import IntelliJ theme', name == 'Mine' and pal['bg'] == '#2b2b2b' and pal['keyword'] == '#cc7832', pal.get('keyword'))
    from tidea.util import edit_line
    check('line editing with a caret', edit_line('Bob', 0, 'X') == ('XBob', 1) and edit_line('XBob', 4, 'Left') == ('XBob', 3)
          and edit_line('a b', 3, 'C-w') == ('a ', 2))


LOMBOK_STUB = '''package lombok.launch;
import java.util.Set;
import javax.annotation.processing.*;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.TypeElement;
class AnnotationProcessorHider {
    @SupportedAnnotationTypes("*")
    public static class AnnotationProcessor extends AbstractProcessor {
        boolean done;
        @Override public SourceVersion getSupportedSourceVersion() { return SourceVersion.latest(); }
        @Override public boolean process(Set<? extends TypeElement> a, RoundEnvironment env) {
            if (done) return false;
            done = true;
            try (java.io.Writer w = processingEnv.getFiler().createSourceFile("Generated").openWriter()) {
                w.write("public class Generated { public static String name() { return null; } }");
            } catch (java.io.IOException e) { throw new RuntimeException(e); }
            return false;
        }
    }
}
'''
LOMBOK_USER = '''import lombok.*;
import lombok.extern.java.Log;
@Data @Builder(toBuilder = true) @Log
public class User {
    private final String name;
    private int age;
    private boolean active;
    @Getter(AccessLevel.NONE) private int secret;
    public int getAge() { return age; }
}
'''


def lombok_tests(tmp):
    """The jar is a stub with Lombok's processor class name: checks the wiring, not Lombok itself."""
    import zipfile
    from tidea import javaparse, lombok
    from tidea.codeinsight import Intel
    from tidea.javatools import Helper, parse_diag_rows
    from tidea.project import Project
    root = os.path.join(tmp, 'lombok app')
    for d in ('src', 'lib', 'stub'):
        os.makedirs(os.path.join(root, d))
    stub = os.path.join(tmp, 'AnnotationProcessorHider.java')
    open(stub, 'w', encoding='utf-8').write(LOMBOK_STUB)
    r = subprocess.run(javac_cmd() + ['-proc:none', '-d', os.path.join(root, 'stub'), stub], capture_output=True, text=True)
    check('lombok stub compiles', r.returncode == 0, r.stderr)
    main_java = os.path.join(root, 'src', 'Main.java')
    open(main_java, 'w', encoding='utf-8').write('class Main {\n    String s = Generated.name();\n    int bad = Generated.name();\n}\n')
    p = Project(root)
    check('no processor without lombok', '-processor' not in p.compile_flags())
    with zipfile.ZipFile(os.path.join(root, 'lib', 'lombok-1.jar'), 'w') as z:
        for dp, _, fns in os.walk(os.path.join(root, 'stub')):
            for fn in fns:
                z.write(os.path.join(dp, fn), os.path.relpath(os.path.join(dp, fn), os.path.join(root, 'stub')).replace(os.sep, '/'))
    shutil.rmtree(os.path.join(root, 'stub'))
    h = Helper()
    cwd_before = set(os.listdir('.'))
    try:
        for cmd in ('CHECK', 'BUILD'):
            rows = h.request(cmd, p.compile_classpath(), p.out_dir if cmd == 'BUILD' else '', p.compile_flags(), main_java, '')
            diags, ok, _, err = parse_diag_rows(rows, lambda f: open(f, encoding='utf-8').read())
            check('lombok processor runs in %s' % cmd, not err and [d.row for d in diags if d.is_error] == [2],
                  (err, [(d.row, d.message) for d in diags]))
    finally:
        h.close()
    check('analysis leaves no files behind', set(os.listdir('.')) == cwd_before and os.listdir(os.path.join(root, 'src')) == ['Main.java'],
          (set(os.listdir('.')) - cwd_before, os.listdir(os.path.join(root, 'src'))))

    info = javaparse.parse(LOMBOK_USER, 'User')
    t = info.types[0]
    names = [m.name for m in lombok.generated_members(t, info)]
    check('lombok members', sorted(names) == sorted(['log', 'getName', 'setAge', 'isActive', 'setActive', 'setSecret', 'builder', 'toBuilder']), names)
    check('lombok fields are used', all(lombok.uses_field(t, f, info) for f in t.fields()))
    spring = javaparse.parse('import org.springframework.beans.factory.annotation.Value;\n@Value("x") class A { private int b; }', 'A')
    check('other @Value is not lombok', not lombok.generated_members(spring.types[0], spring))

    open(os.path.join(root, 'src', 'User.java'), 'w', encoding='utf-8').write(LOMBOK_USER)
    app = FakeApp([])
    app.project = Project(root)
    app.project.refresh_index({})
    app.buf = None
    intel = Intel(app)
    intel.jdk_set = {'java.lang.String', 'java.lang.Object'}
    try:
        code = 'class Z { void f() { User u = null; x } }'
        zi = javaparse.parse(code, 'Z')
        off = code.index('x }')
        ty = intel.expr_type('User.builder().name("a").build()', code, off, zi)
        check('lombok builder chain', ty is not None and ty.name == 'User', ty and ty.name)
        ty = intel.expr_type('u.getName()', code, off, zi)
        check('lombok getter type', ty is not None and ty.name == 'java.lang.String', ty and ty.name)
    finally:
        intel.close()


GAS = '''.intel_syntax noprefix
.global main
.data
fmt: .asciz "total=%d\\n"
.text
main:
    push rbx
    sub rsp, 32
    mov ebx, 4
    call triple
    mov esi, ebx
    mov edx, ebx
    lea rdi, fmt[rip]
    lea rcx, fmt[rip]
    xor eax, eax
    call printf
    xor eax, eax
    add rsp, 32
    pop rbx
    ret
triple:
    add ebx, ebx
    add ebx, 2
    ret
'''
NASM_START = '''global _start
section .data
msg: db "old style", 10
len: equ $ - msg
section .text
_start:
    mov eax, 4
    mov ebx, 1
    mov ecx, msg
    mov edx, len
    int 0x80
    mov eax, 1
    mov ebx, 3
    int 0x80
'''


def asm_tests(tmp):
    from tidea import asm, langx, languages as L
    if sys.platform == 'darwin' or not L.compiler('c'):
        print('  skip  assembly (no gcc)')
        return

    def build(name, files):
        d = os.path.join(tmp, 'asm', name)
        os.makedirs(d)
        for fn, text in files.items():
            with open(os.path.join(d, fn), 'w', encoding='utf-8') as f:
                f.write(text)
        src = os.path.join(d, next(iter(files)))
        steps, cwd, exe = langx.build_command('asm', src, d)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        ok, out = langx.run_steps(steps, cwd)
        return src, exe if ok else None, out

    def run(name, files, want, code=0):
        src, exe, out = build(name, files)
        r = subprocess.run([exe], capture_output=True, text=True, timeout=20) if exe else None
        check('assembly: %s' % name, r is not None and want in r.stdout and r.returncode == code, (out, r and (r.returncode, r.stdout)))
        check('assembly: %s has no build warnings' % name, not out.strip(), out)
        return src, exe
    nasm, linux = asm.nasm_exe(), sys.platform.startswith('linux')
    if not nasm:
        print('  skip  NASM (not installed)')
    if nasm or asm.ARM:
        fn, text = asm.hello()
        run('hello', {fn: text}, 'i = 5')
    if asm.ARM:
        return
    src, exe = run('gnu', {'m.s': GAS}, 'total=10')
    src2, none, out = build('undefined', {'m.s': '.global main\nmain:\n  call nothing_here\n  ret\n'})
    check('assembly: undefined name', none is None and (linux is False or [x[1] for x in asm.parse_output(out, '')] == [2]), out)
    check('assembly: errors while typing', [(x[1], x[3]) for x in asm.check(src, 'main:\n  movv $1, %eax\n')] == [(1, 'ERROR')] and not asm.check(src, GAS))
    inc = os.path.join(os.path.dirname(src), 'part.inc')
    with open(inc, 'w') as f:
        f.write('    nop\n')
    check('assembly: included files while typing', not asm.check(src, '.include "part.inc"\n'), asm.check(src, '.include "part.inc"\n'))
    if linux:
        run('several files', {'m.s': '.global main\nmain: sub $8, %rsp\n call other\n add $8, %rsp\n ret\n', 'o.s': '.global other\nother: mov $5, %eax\n ret\n',
                              'unrelated.s': '.global main\nmain: ret\n'}, '', 5)
    if nasm:
        bad = asm.check(os.path.join(tmp, 'x.asm'), 'section .text\nmain:\n    movv eax, 1\n    ret\n')
        check('assembly: NASM errors while typing', [(x[1], x[3]) for x in bad] == [(2, 'ERROR')], bad)
    if nasm and linux:
        run('start', {'s.asm': NASM_START}, 'old style', 3)
        run('32 bits', {'s.asm': 'bits 32\n' + NASM_START.replace('mov eax, 4\n', 'push dword 4\n    pop eax\n')}, 'old style', 3)
        run('include', {'i.asm': '%include "c.inc"\nglobal main\nsection .text\nmain:\n    mov eax, CODE\n    ret\n', 'c.inc': 'CODE equ 9\n'}, '', 9)
    from tidea import asmedit
    rnd = __import__('random').Random(1)

    def code_of(text, gas):
        d = tempfile.mkdtemp(dir=tmp)
        f = os.path.join(d, 'a.s' if gas else 'a.asm')
        with open(f, 'w', encoding='utf-8') as fh:
            fh.write(text)
        cmd = [L.compiler('c'), '-c', '-o', 'a.o', f] if gas else [nasm, '-f', asm._format(False), '-o', 'a.o', f]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=d)
        return open(os.path.join(d, 'a.o'), 'rb').read().replace(os.fsencode(d), b'') if r.returncode == 0 else r.stderr

    for gas in [True] + [False] * bool(nasm):
        text = GAS if gas else asm._hello()[1] + "extra db ';', \"a  ,b\", `\\n` ,1\n%define A   5\n  mov  eax ,A\n"
        same = []
        for _ in range(12):
            rough = '\n'.join(x if '"' in x or '%' in x else rnd.choice(['', ' ', '\t']) + x.strip().replace(' ', rnd.choice([' ', '   ', '\t'])) if x[:1].isspace() else x
                              for x in text.split('\n'))
            same.append(isinstance(code_of(rough, gas), bytes) and code_of(rough, gas)[200:] == code_of('\n'.join(asmedit.reformat(rough.split('\n'), gas)), gas)[200:])
        check('assembly: formatting keeps the machine code (%s)' % ('GNU' if gas else 'NASM'), all(same), same)
        # extract the lines that call printf with a floating point number: it crashes when the stack is not aligned
        if gas or linux:
            pre, post = ('.intel_syntax noprefix\n.global main\n.data\nf: .asciz "%.1f %d\\n"\nv: .double 2.5\n.text\n', '') if gas else \
                ('default rel\nglobal main\nextern printf\nsection .data\nf: db "%.1f %d",10,0\nv: dq 2.5\nsection .text\n', '')
            ref = (lambda n: n + '[rip]') if gas else (lambda n: '[%s]' % n)
            args = ['lea rcx, ' + ref('f'), 'movsd xmm1, qword ptr ' + ref('v'), 'movq rdx, xmm1', 'mov r8d, ebx'] if os.name == 'nt' else \
                ['lea rdi, ' + ref('f'), 'movsd xmm0, %s' % (('qword ptr ' if gas else 'qword ') + ref('v')), 'mov esi, ebx', 'mov eax, 1']
            body = ['main:', '    push rbx', '    sub rsp, 32', '    mov ebx, 7'] + ['    ' + x for x in args] + ['    call printf', '    cmp ebx, 7', '    jne wrong',
                    '    xor eax, eax', '    add rsp, 32', '    pop rbx', '    ret', 'wrong:', '    mov eax, 1', '    add rsp, 32', '    pop rbx', '    ret', '']
            lines = (pre + '\n'.join(body)).split('\n')
            first = lines.index('    ' + args[0])
            res = asmedit.extract(lines, first, lines.index('    cmp ebx, 7'), 'show', gas)
            check('assembly: extract a procedure (%s)' % ('GNU' if gas else 'NASM'), not isinstance(res, str), res)
            if not isinstance(res, str):
                run('extracted %s' % ('gnu' if gas else 'nasm'), {'p.s' if gas else 'p.asm': '\n'.join(res[0])}, '2.5 7')
    if nasm and linux and shutil.which('gdb'):           # the line numbers written for Windows, with a real listing
        fn, text = asm.hello()
        text = text.replace('    inc ebx', '    twice ebx\n    dec ebx').replace('section .data', '%macro twice 1\n    inc %1\n    inc %1\n%endmacro\nsection .data')
        d = os.path.join(tmp, 'asm', 'lines')
        os.makedirs(d)
        m = os.path.join(d, 'lines.asm')                  # the labels must not clash with those of the table
        with open(m, 'w', encoding='utf-8') as f:
            f.write(text.replace('line:', 'lines:').replace('[line]', '[lines]'))
        subprocess.run([nasm, '-f', 'elf64', '-l', d + '/m.lst', '-o', d + '/m.o', m], check=True)
        with open(d + '/m.lst', encoding='utf-8') as f, open(d + '/t.s', 'w', encoding='utf-8') as t:
            t.write(asm.line_table(m, f.read(), elf=True))
        r = subprocess.run([L.compiler('c'), '-no-pie', '-Wl,-z,noexecstack', '-o', d + '/m', d + '/m.o', d + '/t.s'], capture_output=True, text=True)
        with open(m, encoding='utf-8') as f:
            at = next(i for i, line in enumerate(f, 1) if 'twice ebx' in line)
        g = subprocess.run(['gdb', '-q', '-nx', '-batch', '-ex', 'break %s:%d' % (m, at), '-ex', 'run', '-ex', 'next', d + '/m'], capture_output=True, text=True)
        check('assembly: line numbers from the listing', '%d\t    twice ebx\n%d\t    dec ebx' % (at, at + 1) in g.stdout, (r.stderr, g.stdout, g.stderr))
    if shutil.which('gdb'):
        programs = [('GNU', src, exe, 'call triple')]
        if nasm:
            fn, text = asm.hello()
            s, e, out = build('debug', {fn: text})
            programs.append(('NASM', s, e, 'inc ebx'))
        for label, src, exe, at in programs:
            if not exe:
                check('%s: builds for debugging' % label, False, (src, out))
                continue
            with open(src, encoding='utf-8') as f:
                row = next(i for i, line in enumerate(f) if at in line)
            app = FakeApp([((src, row), '')])
            be = GdbBackend(app, {'lang': 'asm'})
            s = DebugSession(app, be)
            console = Console()
            be.launch([exe], os.path.dirname(src), console, None, lambda p, s=s: s.on_terminated(p.exit_code))
            check('%s: stops at a breakpoint' % label, app.pump(lambda: s.suspended) and s.location and s.location[1] == row, (s.state, s.location))
            regs = {v.name: v.value for v in s.vars}
            check('%s: registers' % label, regs.get('rbx', '').startswith('0x') and 'rip' in regs and 'eflags' in regs, regs)
            first = s.evaluate('ebx + 1').value
            check('%s: registers in expressions' % label, first.strip() == str(int(regs['rbx'].split()[0], 16) + 1), first)
            s.step('over')
            check('%s: step' % label, app.pump(lambda: s.suspended) and s.location[1] == row + 1, s.location)
            s.remove_breakpoint(src, row)
            s.resume()
            check('%s: program finishes' % label, app.pump(lambda: s.state == 'terminated'), s.state)
            be.close()


def main():
    tmp = tempfile.mkdtemp(prefix='tidea-tests-')
    print('Languages')
    toks, _ = tokenize('def f(self): return len(x)  # c', 0, 'python')
    check('python lexer', ('def', 'keyword') in [(('def f(self): return len(x)  # c')[a:b], k) for a, b, k in toks])
    toks, _ = tokenize('#include <stdio.h>', 0, 'c')
    check('C lexer: preprocessor', toks[0][2] == 'annotation' and toks[1][2] == 'string')
    os.makedirs(os.path.join(tmp, 'py', 'src'))
    open(os.path.join(tmp, 'py', 'src', 'a.py'), 'w', encoding='utf-8').write(PY)
    check('detect python project', detect_project_language(os.path.join(tmp, 'py'))[0] == 'python')
    check('python __main__ detected', has_main(PY, 'python') and has_main(C, 'c'))

    print('Diagnostics')
    d = lint_python_files({os.path.join(tmp, 'bad.py'): 'def f(:\n    pass\n'})
    check('python syntax error', d and d[0].is_error and d[0].row == 0, d)
    if shutil.which('gcc'):
        d = lint_c_files({os.path.join(tmp, 'bad.c'): 'int main(void) { return y; }\n'}, 'c', {}, tmp)
        check('C undeclared identifier', any(x.is_error and 'y' in x.message for x in d), [x.message for x in d])
    if shutil.which('g++'):
        d = lint_c_files({os.path.join(tmp, 'bad.cpp'): '#include <iostream>\nint main() { std::cout << z; }\n'}, 'cpp', {}, tmp)
        check('C++ undeclared identifier', any(x.is_error for x in d), [x.message for x in d])

    print('Debugger: Python')
    pyd = os.path.join(tmp, 'pydbg')
    os.makedirs(pyd)
    open(os.path.join(pyd, 'app.py'), 'w', encoding='utf-8').write(PY)
    debug_scenario('python', PythonBackend, [sys.executable, '-u', os.path.join(pyd, 'app.py')], pyd,
                   os.path.join(pyd, 'app.py'), 10)

    print('Debugger: Java')
    jd = os.path.join(tmp, 'java')
    os.makedirs(os.path.join(jd, 'src'))
    open(os.path.join(jd, 'src', 'App.java'), 'w', encoding='utf-8').write(JAVA)
    r = subprocess.run(javac_cmd() + ['-g', '-encoding', 'UTF-8', '-d', os.path.join(jd, 'out'), os.path.join(jd, 'src', 'App.java')],
                       capture_output=True, text=True)
    check('javac', r.returncode == 0, r.stderr)
    debug_scenario('java', JavaBackend, [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0',
                                         '-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-cp', os.path.join(jd, 'out'), 'App'],
                   jd, os.path.join(jd, 'src', 'App.java'), 13, src_root=os.path.join(jd, 'src'))

    print('Lombok')
    lombok_tests(tmp)

    if shutil.which('gcc') and shutil.which('gdb'):
        print('Debugger: C (gdb)')
        cd = os.path.join(tmp, 'c')
        os.makedirs(cd)
        open(os.path.join(cd, 'app.c'), 'w', encoding='utf-8').write(C)
        exe = os.path.join(cd, 'app' + ('.exe' if os.name == 'nt' else ''))
        r = subprocess.run(c_build_command(os.path.join(cd, 'app.c'), 'c', exe, {}), capture_output=True, text=True)
        check('gcc build', r.returncode == 0, r.stderr)
        debug_scenario('c', GdbBackend, [exe], cd, os.path.join(cd, 'app.c'), 16)
    else:
        print('  skip  C debugger (gcc/gdb not installed)')

    print('Rust')
    from tidea.languages import rustc, rustc_build_command, parse_cargo_test
    from tidea.debugger import parse_mi
    toks, st = tokenize('let s = r#"a "q" b"#; println!("{}", s); \'a: loop {}', 0, 'rust')
    kinds = {('let s = r#"a "q" b"#; println!("{}", s); \'a: loop {}')[a:b]: k for a, b, k in toks}
    check('rust lexer', kinds.get('r#"a "q" b"#') == 'string' and kinds.get('println!') == 'builtin' and kinds.get("\'a") == 'constant', kinds)
    check('rust main detected', has_main('fn main() {}\n', 'rust') and has_main('pub fn main() {', 'rust'))
    check('gdb MI: UTF-8 octal escapes', parse_mi('^done,v="\\320\\270\\320\\274\\321\\217"')[3]['v'] == 'имя')
    check('cargo test output', [r[2] for r in parse_cargo_test('test a::x ... ok\ntest a::y ... FAILED\n')] == ['passed', 'failed'])
    if rustc():
        from tidea.lint import lint_rustc_file
        rd = os.path.join(tmp, 'rs')
        os.makedirs(rd)
        bad = os.path.join(rd, 'bad.rs')
        open(bad, 'w', encoding='utf-8').write('fn main() {\n    let x: i32 = "t";\n}\n')
        d = lint_rustc_file(bad, open(bad, encoding='utf-8').read(), {}, {})
        import tidea.lint as _lint
        check('rust type error', any(x.is_error and x.row == 1 for x in d), ([(x.row, x.message) for x in d], _lint.LAST_RUSTC))
        app_rs = os.path.join(rd, 'app.rs')
        open(app_rs, 'w', encoding='utf-8').write(RUST)
        exe = os.path.join(rd, 'app' + ('.exe' if os.name == 'nt' else ''))
        r = subprocess.run(rustc_build_command(app_rs, exe, {}), capture_output=True, text=True, encoding='utf-8')
        check('rustc build', r.returncode == 0, r.stderr)
        if shutil.which('gdb') and os.name != 'nt':
            debug_scenario('rust', GdbBackend, [exe], rd, app_rs, 10)
    else:
        print('  skip  rustc not installed')

    print('Go, JavaScript, TypeScript, Kotlin')
    new_language_tests(tmp)
    new_language_debug_tests(tmp)

    print('Assembly')
    asm_tests(tmp)

    print('Built-in terminal (xterm emulation)')
    terminal_emulator_tests()

    print('Themes, line editing')
    more_tests(tmp)

    print('HTTP client, database, images')
    tools_tests(tmp)

    print('Refactorings, coverage, merge')
    refactor_tests()
    coverage_tests(tmp)

    print('Language servers')
    lsp_tests(tmp)

    print('Git & local history')
    git_tests(tmp)
    shutil.rmtree(tmp, ignore_errors=True)

    print('Editor (tests/editor_tests.py)', flush=True)
    jobs = os.environ.get('TIDEA_TEST_JOBS') or str(max(1, min(3, os.cpu_count() or 1)))     # groups at once, each its own settings folder
    r = subprocess.run([sys.executable, '-u', '-X', 'faulthandler', os.path.join(ROOT, 'tests', 'editor_tests.py'), '--jobs', jobs])
    check('editor tests', r.returncode == 0, 'exit code %s' % r.returncode)
    print('Every menu command (tests/menu_tests.py)', flush=True)
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'menu_tests.py')])
    check('menu tests', r.returncode == 0)
    print('Static checks (tests/lint.py)', flush=True)
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'lint.py')])
    check('static checks', r.returncode == 0)
    print('\n%s' % ('ALL TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
