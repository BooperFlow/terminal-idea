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
    shutil.rmtree(tmp, ignore_errors=True)
    print('\n%s' % ('ALL TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
