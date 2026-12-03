#!/usr/bin/env python3
"""Headless tests: languages, diagnostics and the debugger backends (Java, Python, C/C++ via gdb).
Run: python3 tests/run_tests.py   (C/C++ debugger tests are skipped when gcc/gdb are missing)."""
import os
import queue
import shutil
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


def lsp_tests(tmp):
    from tidea.lsp import LspManager, find_server
    for lang, fn, text, word in (('cpp', 'm.cpp', 'int twice(int v) { return v * 2; }\nint main() {\n    int a = twice(3);\n    return a + missing;\n}\n', 'twice'),
                                 ('python', 'm.py', 'def twice(v):\n    return v * 2\n\nprint(twice(3))\n', 'twice')):
        if not find_server(lang):
            print('  skip  %s language server not installed' % lang)
            continue
        root = os.path.join(tmp, 'lsp-' + lang)
        os.makedirs(root)
        path = os.path.join(root, fn)
        open(path, 'w', encoding='utf-8').write(text)
        app = LspApp(root)
        m = LspManager(app)
        c = m.client(lang, wait=60)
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
        if lang == 'cpp':
            for _ in range(20):
                if app.diags.get(os.path.realpath(path)):
                    break
                time.sleep(0.5)
            check('cpp: diagnostics pushed', any('missing' in d.get('message', '') for d in app.diags.get(os.path.realpath(path), [])),
                  app.diags)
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
    marks, dels = g.line_changes(p, ['1', 'two', '3', '4'])
    check('git gutter marks', marks.get(1) == 'mod' and marks.get(3) == 'add', marks)
    open(p, 'w', encoding='utf-8').write('1\n2\nthree\n')
    header, items = g.status()
    check('git status', any(os.path.realpath(x[1]) == os.path.realpath(p) for x in items), items)
    rc, _, err = g.rollback(p)
    check('git rollback', rc == 0 and open(p, encoding='utf-8').read() == '1\n2\n3\n', err)
    check('git log', len(g.log(p)) == 1)
    b = g.blame(p)
    check('git blame', b and len(b) == 3 and b[0], b)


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
    from tidea.languages import rustc, cargo, rustc_build_command, parse_cargo_test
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

    print('Language servers')
    lsp_tests(tmp)

    print('Git & local history')
    git_tests(tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    print('\n%s' % ('ALL TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
