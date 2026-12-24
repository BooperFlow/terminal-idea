"""Editor tests: Running and debugging programs."""
from common import (Dir, FAKE_PYTEST, LOGPOINT_PROGRAMS, REC_C, build_tool_debug_tests, check, json, junit_debug_test, keys,
                    make_app, os, pump, random, re, rr_test, screen_text, shutil, subprocess, sys, textfile, time, typed)


def output_tests():
    from tidea.javatools import Console
    from tidea.terminal import TermEmu

    def text(con):
        return [''.join(t for _, t in line) for line in con.snapshot()]
    c = Console()
    c.write('first\r')
    c.write('\nsecond\n')
    check('a line break split between two portions', text(c) == ['first', 'second'], text(c))
    c = Console()
    c.write('10%\r')
    first = text(c)
    c.write('20%\r')
    second = text(c)
    c.write('\n')
    check('progress lines are shown and replaced', (first, second, text(c)) == (['10%'], ['20%'], ['20%']), (first, second, text(c)))
    c = Console()
    c.write('out\r', 'out')
    c.write('err\n', 'err')
    c.write('\n', 'out')
    check('output and errors do not eat each other', 'outerr' in text(c)[0], text(c))

    d = Dir()
    d.write('a.txt', b'x')
    a = make_app(d.root, ['a.txt'])
    t = time.time()
    for _ in range(640):
        a.run_console.write('a' * 8192)
    a.run_console.write('END')
    a.bottom_visible, a.bottom_tab = True, 'Run'
    for _ in range(5):
        screen = screen_text(a)
    check('a line of 5 MB', time.time() - t < 2 and 'aaaEND' in screen, time.time() - t)

    class Slow(TermEmu):                # one character at a time: what the fast path has to equal
        def _put_run(self, chars):
            for ch in chars:
                self._put(ch)
    parts = ['a', 'hello world ', 'Привет', 'x' * 37, '┌──┐', '日本', '🙂', 'e\u0301', '\n', '\r\n', '\r', '\b', '\t', '\x1b[31m', '\x1b[0m', '\x1b[K',
             '\x1b[1K', '\x1b[J', '\x1b[H', '\x1b[3;5H', '\x1b[2P', '\x1b[3@', '\x1b[4X', '\x1b[2L', '\x1b[M', '\x1b[2;4r', '\x1b[r', '\x1b[?7l', '\x1b[?7h',
             '\x1b[?1049h', '\x1b[?1049l', '\x1b[5C', '\x1b[3D', '\x1b[A', '\x1b(0', '\x1b(B', 'lqk', '\x1b7', '\x1b8', '\x1bM', '\x1b[3b', '\x1b', '[']
    rnd, bad = random.Random(3), None
    for _ in range(3000):
        size = rnd.choice([(5, 3), (10, 4), (40, 6)])
        fast, slow = TermEmu(*size, scrollback=8), Slow(*size, scrollback=8)
        seq = [''.join(rnd.choice(parts) for _ in range(rnd.randrange(1, 9))) for _ in range(4)]
        for s in seq:
            fast.feed(s)
            slow.feed(s)
        if (fast.main, fast.alt, fast.row, fast.col, fast.wrap_pending) != (slow.main, slow.alt, slow.row, slow.col, slow.wrap_pending):
            bad = (size, seq)
    check('terminal: runs of text equal single characters', bad is None, bad)
    e = TermEmu(20, 3)
    e.feed('日本\rab')
    check('terminal: text over a wide character', ''.join(c[0] for c in e.main[0]) == 'ab本', e.main[0])
    e = TermEmu(120, 20)
    t = time.process_time()                     # processor time: a busy computer is no slow terminal
    e.feed('some text line here\r\n' * 50000)
    t = time.process_time() - t
    check('terminal: a megabyte of output', t < (6 if os.environ.get('CI') else 2), t)


def tests_on_save_tests():
    from tidea import autotest, languages
    d = Dir()
    for name, text in (('shop/cart.py', 'def total(a):\n    return sum(a)\n'), ('shop/other.py', 'x = 1\n'), ('tests/test_cart.py', 'from shop.cart import total\n\ndef test_sum():\n    assert total([1, 2]) == 3\n'),
                       ('tests/test_all.py', 'import shop.other\n\nclass TestX:\n    def test_x(self):\n        assert shop.other.x == 1\n'),
                       ('src/main/java/a/Calc.java', 'package a;\nclass Calc {}\n'), ('src/test/java/a/CalcTest.java', 'package a;\nclass CalcTest {}\n'),
                       ('go/m.go', 'package m\n'), ('go/n_test.go', 'package m\nfunc TestN(t *testing.T) {}\n'), ('js/sum.js', ''), ('js/sum.test.js', "test('adds', () => {});\n"),
                       ('r/lib.rs', '#[test]\nfn one() {}\n')):
        d.write(name, text.encode())
    a = make_app(d.root)
    p = a.project
    got = {n: [os.path.relpath(f, d.root).replace(os.sep, '/') for f in autotest.related(p, d.path(n))]
           for n in ('shop/cart.py', 'shop/other.py', 'tests/test_all.py', 'src/main/java/a/Calc.java', 'go/m.go', 'js/sum.js')}
    check('tests of a file', got == {'shop/cart.py': ['tests/test_cart.py'], 'shop/other.py': ['tests/test_all.py'], 'tests/test_all.py': ['tests/test_all.py'],
                                     'src/main/java/a/Calc.java': ['src/test/java/a/CalcTest.java'], 'go/m.go': ['go/n_test.go'], 'js/sum.js': ['js/sum.test.js']}, got)
    got = [autotest.selectors(fw, [d.path(n)]) for fw, n in (('junit', 'src/test/java/a/CalcTest.java'), ('gotest', 'go/n_test.go'), ('nodetest', 'js/sum.test.js'), ('cargo', 'r/lib.rs'))]
    check('their names', got == [['a.CalcTest'], ['TestN'], ['adds'], ['one']], got)
    check('the place of a failed test', autotest.pytest_id(d.root, 'tests.test_all.TestX', 'test_x[1]') == d.path('tests/test_all.py') + '::TestX::test_x')
    if not shutil.which('node') or languages.node_version(languages.node_exe()) < (20, 0):
        print('  skip  running them: no Node.js')
        return
    d = Dir()
    d.write('package.json', b'{}')
    d.write('sum.js', b'module.exports = (a, b) => a + b;\n')
    d.write('sum.test.js', b"const test = require('node:test');\ntest('adds', () => { if (require('./sum')(1, 2) !== 3) throw new Error('no'); });\n")
    d.write('b.test.js', b"const test = require('node:test');\ntest('other', () => {});\n")
    a = make_app(d.root, ['sum.js'])
    a.bottom_visible = False

    def save(text):
        a.buf.lines = text.split('\n') + ['']
        a.buf.touch()
        a.save_buffer(a.buf)

    def ticked(cond):
        def step():
            a._last_autosave_check = 0
            a.autosave_tick()
            return cond()
        return pump(a, step, 20)
    save('module.exports = (a, b) => a + b + 0;')
    check('off: nothing runs', not getattr(a, 'tests_due', None))
    a.toggle_tests_on_save()
    a.test_results = []
    save('module.exports = (a, b) => a + b + 0 + 0;')
    check('a save runs the tests of the file', ticked(lambda: a.test_results) and 'adds' in str(a.test_results) and 'other' not in str([r for r in a.test_results if r[2] == 'passed']), getattr(a, 'test_results', None))
    check('passed: no window opens', not a.bottom_visible and not a.tests_quiet)
    a.test_results = []
    save('module.exports = (a, b) => a - b;')
    check('a failed test opens the window', ticked(lambda: a.test_results) and a.bottom_visible and a.bottom_tab == 'Tests' and a.failed_tests(), getattr(a, 'test_results', None))
    a.open_file(d.path('b.test.js'))
    save("const test = require('node:test');\ntest('other', () => {});")
    old = a.test_results
    check('the failed test runs again with the next save', ticked(lambda: a.test_results is not old) and a.failed_tests() and 'other' in str(a.test_results), a.test_results)
    a.toggle_tests_on_save()
    save('x')
    check('switched off again', not a.tests_due)


def live_debug_tests():
    """Programs that run already: new code in Java, and attaching."""
    from tidea import languages, livedebug
    from tidea.javatools import java_bin
    d = Dir()
    code = 'public class Loop {\n    static int f(int n) {\n        return n + 1;\n    }\n    public static void main(String[] a) throws Exception {\n        for (int i = 0; i < 3000; i++) {\n            System.out.println("v" + f(0));\n            Thread.sleep(50);\n        }\n    }\n}\n'
    path = d.write('src/Loop.java', code.encode())
    a = make_app(d.root, ['src/Loop.java'], services=True)

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)

    def edit(old, new):
        a.buf.lines = a.buf.text().replace(old, new).split('\n')
        a.buf.touch()
    a.toggle_breakpoint(2)
    a.action_debug()
    check('new code: the program stops', pump(a, lambda: a.debug and a.debug.suspended, 60), a.status_text)
    a.debug.resume()
    pump(a, lambda: a.debug.suspended, 20)
    edit('n + 1', 'n + 70')
    a.action_build()
    check('new code: replaced', pump(a, lambda: 'new code' in a.status_text, 60), (a.status_text, a.lists['Build']))
    a.debug.resume()
    a.debug.state == 'running' and pump(a, lambda: a.debug.suspended, 20)
    check('new code: breakpoints stay', a.debug.suspended and a.debug.location == (path, 2), (a.debug.state, a.debug.location))
    a.toggle_breakpoint(2)
    a.debug.resume()
    check('new code: it runs', pump(a, lambda: 'v70' in text(), 20), text()[-100:])
    edit('static int f', 'static int g() { return 1; }\n    static int f')
    a.action_build()
    check('new code: a new method is explained', pump(a, lambda: 'inside methods' in a.status_text, 60), a.status_text)
    edit('n + 70', 'n + ;')
    a.action_build()
    check('new code: errors', pump(a, lambda: 'Build failed' in a.status_text, 60) and a.debug.active, a.status_text)
    last = text().count('v70')
    check('new code: the program goes on', pump(a, lambda: text().count('v70') > last, 20))
    a.debug.stop()
    pump(a, lambda: not a.debug.active, 20)

    def attach(proc, lang, name, row, var):
        """Attach, stop at a breakpoint, look at a variable, disconnect: the program must go on."""
        a.breakpoints.clear()
        a.open_file(d.path(name))
        a.attach_dialog()
        pump(a, lambda: a.popups, 30)
        item = next((i for i in a.popups[-1].items if i.value and i.value['pid'] == proc.pid), None) if a.popups else None
        a.popups.clear()
        check('%s: the program is listed' % lang, item and item.value['lang'] == lang, (item and item.value))
        if not item:
            return
        a.attach_to(item.value)
        check('%s: attached' % lang, pump(a, lambda: a.status_text.startswith(('Attached', 'Cannot')), 60) and a.status_text.startswith('Attached'), (a.status_text, text()))
        a.toggle_breakpoint(row)                            # while it runs
        ok = pump(a, lambda: a.debug.suspended, 30)
        check('%s: a breakpoint' % lang, ok and a.debug.location == (d.path(name), row) and var in {v.name for v in a.debug.vars},
              (a.debug.state, a.debug.location, [v.name for v in a.debug.vars], a.status_text))
        a.debug.step('over')
        check('%s: a step' % lang, pump(a, lambda: a.debug.suspended, 20) and a.debug.location[1] != row, a.debug.location)
        a.action_stop()
        check('%s: disconnected' % lang, pump(a, lambda: not a.debug.active, 20), a.debug.state)
        size = os.path.getsize(d.path('log'))
        check('%s: the program goes on' % lang, pump(a, lambda: proc.poll() is None and os.path.getsize(d.path('log')) > size, 20), proc.poll())
        if lang != 'java':
            return
        from tidea.debugger import DebugError, JavaBackend
        stops, req, event, count = [], JavaBackend._req, JavaBackend._event, []

        def slow(self, *args, **kw):                        # a busy computer: the program is at the breakpoint while the IDE still sets up
            if args[0] == 'EXCBP':
                time.sleep(0.5)
            return req(self, *args, **kw)

        def counted(self, f):
            if f[0] == 'SUSPENDED':
                count.append(f)
            event(self, f)
        JavaBackend._req, JavaBackend._event = slow, counted
        try:
            for _ in range(2):
                del count[:]
                a.attach_to(item.value)
                pump(a, lambda: a.debug.suspended or a.status_text.startswith('Cannot'), 30)
                pump(a, lambda: False, 1)
                stops.append(a.debug.suspended and a.debug.backend.frames(a.debug.thread) and a.debug.location == (d.path(name), row) and
                             var in {v.name for v in a.debug.vars} and len(count) == 1)     # more: it was let go and came there again
                a.action_stop()
                pump(a, lambda: not a.debug.active, 20)
        except DebugError as e:                             # it runs, although it is shown as stopped
            stops.append(str(e))
            a.action_stop()
            pump(a, lambda: not a.debug.active, 20)
        finally:
            JavaBackend._req, JavaBackend._event = req, event
        check('%s: attached with a breakpoint set before' % lang, all(isinstance(s, bool) and s for s in stops), (stops, len(count), a.status_text))
    cases = [('java', 'src/Serve.java', 'public class Serve {\n    public static void main(String[] a) throws Exception {\n        int n = 0;\n        while (n < 5000) {\n            n++;\n            System.out.println(n);\n            Thread.sleep(20);\n        }\n    }\n}\n', 5, 'n',
              lambda p: [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,quiet=y,address=127.0.0.1:%d' % port, '-cp', d.path('cls'), 'Serve'])]
    import socket
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    if languages.node_exe():
        cases.append(('javascript', 'serve.js', 'let n = 0;\nsetInterval(() => {\n  n++;\n  console.log(n);\n}, 20);\n', 3, 'n', lambda p: [languages.node_exe(), p]))
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            allowed = f.read().strip() == '0'
    except OSError:
        allowed = False
    if sys.platform == 'linux' and shutil.which('gdb') and allowed:
        cases.append(('python', 'serve.py', 'import time\n\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        print(n, flush=True)\n        time.sleep(0.02)\n\nloop()\n', 6, 'n', lambda p: [sys.executable, p]))
        cases.append(('python', 'busy.py', 'def loop():\n    n = 0\n    while True:\n        n += 1\n        if n % 20000 == 0:\n            print(n, flush=True)\n\nloop()\n', 3, 'n', lambda p: [sys.executable, p]))
        if shutil.which('cc'):
            cases.append(('cpp', 'serve.c', '#include <stdio.h>\n#include <unistd.h>\nint main(void) {\n    int n = 0;\n    while (1) {\n        n++;\n        printf("%d\\n", n);\n        fflush(stdout);\n        usleep(20000);\n    }\n}\n', 6, 'n', lambda p: [d.path('serve')]))
    else:
        print('  skip  attaching to Python and C: no gdb, or the system does not allow it')
    py314 = os.environ.get('TIDEA_PY314') or shutil.which('python3.14') or shutil.which('python3.15') or (sys.executable if sys.version_info >= (3, 14) else None)
    if py314 and (livedebug.python_version(py314) or (0,)) >= (3, 14) and (sys.platform != 'linux' or allowed):
        cases.append(('python', 'serve14.py', 'import time\n\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        print(n, flush=True)\n        time.sleep(0.02)\n\nloop()\n',
                      6, 'n', lambda p: [py314, p]))
        print('  (attaching to Python %s with sys.remote_exec)' % '.'.join(map(str, livedebug.python_version(py314))))
    else:
        print('  skip  attaching to Python 3.14 (sys.remote_exec): no Python 3.14 here (TIDEA_PY314)')
    for lang, name, source, row, var, cmd in cases:
        p = d.write(name, source.encode())
        if lang == 'java':
            from tidea.javatools import javac_cmd
            subprocess.run(javac_cmd() + ['-g', '-d', d.path('cls'), p], check=True)
        if lang == 'cpp':
            subprocess.run(['cc', '-g', '-o', d.path('serve'), p], check=True)
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen(cmd(p), stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        try:
            pump(a, lambda: os.path.getsize(d.path('log')), 20)
            attach(proc, lang, name, row, var)
        finally:
            proc.kill()
            proc.wait()
    if shutil.which('gdb') and shutil.which('cc') and sys.platform == 'linux':
        p = d.write('w.c', b'int main(void) {\n    volatile long n = 0;\n    while (1) {\n        n++;\n    }\n}\n')
        a.breakpoints.clear()
        a.open_file(p)
        a.action_debug()
        check('C: the program is shown as running', pump(a, lambda: a.debug and a.debug.state == 'running', 40), a.debug and a.debug.state)
        pump(a, lambda: False, 0.5)
        a.debug_command('pause')
        check('C: Pause while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.reason == 'pause', (a.debug.state, a.debug.reason))
        a.debug.resume()
        pump(a, lambda: False, 0.5)
        a.toggle_breakpoint(3)
        check('C: a new breakpoint while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.location == (p, 3), a.debug.location)
        a.debug.stop()
        pump(a, lambda: not a.debug.active, 10)
    if languages.node_exe():
        d.write('log', b'')
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen([languages.node_exe(), d.path('serve.js')], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        a.breakpoints.clear()
        pump(a, lambda: os.path.getsize(d.path('log')), 20)
        a.attach_to({'lang': 'javascript', 'pid': proc.pid, 'port': 0})
        a.debug.stop()                      # before it is connected
        pump(a, lambda: False, 3)
        size = os.path.getsize(d.path('log'))
        check('stopped while connecting: the program goes on', not a.debug.active and pump(a, lambda: os.path.getsize(d.path('log')) > size, 10), a.debug.state)
        proc.kill()
        proc.wait()
    found = livedebug.program_kind(1, '/usr/bin/java', ['java', '-agentlib:jdwp=transport=dt_socket,server=y,address=*:5005', 'M'], [])
    check('the port of a Java program', found['port'] == 5005 and livedebug.program_kind(1, '/usr/bin/bash', ['bash'], ['/home/me']) is None, found)
    a.stop_services()


def assembly_editor_tests():
    from tidea import asm
    d = Dir()
    d.write('a.asm', b'')
    d.write('b.s', b'main: ret\n')
    a = make_app(d.root, ['a.asm'])
    b = a.buf
    check('assembly files', [f.name for f in (b, a.open_file(d.path('b.s')))] == ['a.asm', 'b.s'] and b.lang == a.buf.lang == 'asm')
    a.open_file(b.path)
    typed(a, 'main:')
    keys(a, 'Enter')
    typed(a, "mov eax, 5 ; don't")
    keys(a, 'Enter')
    typed(a, 'ret')
    check('indentation after a label, apostrophes in comments', b.lines == ['main:', "    mov eax, 5 ; don't", '    ret'], b.lines)
    b.move_to(1, 0)
    keys(a, 'C-/')
    once = b.lines[1]
    b.move_to(1, 0)
    keys(a, 'C-/')
    check('comments', (once, b.lines[1]) == (";    mov eax, 5 ; don't", "    mov eax, 5 ; don't"), (once, b.lines[1]))
    b.set_text('section .text\nmain:mov   eax,5;c\n\tret')
    a.reformat_code()
    check('formatting', b.lines == ['section .text', 'main: mov eax, 5  ;c', '    ret'], b.lines)
    keys(a, 'C-z')
    check('undoing it', b.lines[1] == 'main:mov   eax,5;c')
    b.set_text('section .text\nmain:\n    mov eax, 5\n    inc eax\n    dec eax\n    ret')
    b.anchor, b.row, b.col = (3, 0), 4, 4
    keys(a, 'C-M-m')
    if asm.ARM:
        a.popups.clear()
    else:
        keys(a, 'C-u')
        typed(a, 'main')
        keys(a, 'Enter')
        check('extract procedure: a used name is refused', a.popups and 'used' in a.popups[-1].error)
        keys(a, 'C-u')
        typed(a, 'work')
        keys(a, 'Enter')
        check('extract procedure', b.lines == ['section .text', 'main:', '    mov eax, 5', '    call work', '    ret', '', 'work:', '    inc eax', '    dec eax', '    ret'], b.lines)
        keys(a, 'C-z')
        check('one step to undo', b.lines[3] == '    inc eax')
    b.set_text(asm.hello()[1] if not asm.ARM else 'global main\nhello: db 1\nsection .text\nmain:\n.next:\n    jmp .next\n')
    a.file_structure()
    labels = [i.label for i in a.popups.pop().items]
    check('structure: labels and data', 'hello' in labels and any(x.endswith('main') for x in labels) and '    .next' in labels, labels)
    a.search_everywhere('Symbols')
    typed(a, 'main')
    check('symbols', any('main' in i.label and i.right == 'a.asm' for i in a.popups.pop().view))
    shown = screen_text(a)
    check('a run mark next to main', any('▶' in line and 'main:' in line for line in shown.split('\n')))
    row = next(i for i, line in enumerate(b.lines) if 'jmp .next' in line or 'jle .next' in line)
    b.move_to(row, b.lines[row].index('next') + 1)
    a._rename_in_buffer(b, 'next', 'again')
    check('renaming a local label', '.again:' in b.text() and 'next' not in b.text(), b.text())
    for fn in (a.reformat_code, a.change_signature_action, a.extract_variable_action, a.inline_action, a.surround_with, a.generate, a.quick_fix):
        before = b.text()
        fn()
        a.popups.clear()
        check('%s leaves assembly alone' % fn.__name__, b.text() == before)
    for text, gas, want in (('mov rax, 0ffh ; c', False, ['keyword', 'builtin', 'op', 'number', 'comment']),
                            ("x: db 'C:\\', 0", False, ['method_decl', 'op', 'annotation', 'string', 'op', 'number']),
                            ('movq $5, %rax # c', True, ['keyword', 'op', 'number', 'op', 'builtin', 'comment']),
                            ('.section .text', True, ['annotation', 'op', 'ident'])):
        got = [k for _, _, k in asm.tokenize(text, 0, gas)[0]]
        check('assembly colors: %s' % text, got == want, got)
    rnd, bad = random.Random(2), None
    for _ in range(20000):
        line = ''.join(rnd.choice(['mov ', 'rax', '%', '$', '.', ':', ';', '#', '"', "'", '`', '\\', '/*', '*/', '//', '5', 'h', ' ', 'я', ',', 'b.eq', 'db ']) for _ in range(rnd.randrange(12)))
        for gas in (False, True):
            toks, _ = asm.tokenize(line, rnd.choice([0, 0, 1]), gas)
            ends = [0] + [x for t in toks for x in t[:2]]
            if ends != sorted(ends) or ends[-1] > len(line):
                bad = (line, toks)
    check('assembly tokens are ordered', bad is None, bad)
    out = asm.parse_output("a.asm:5: error: parser: instruction expected\na.asm:6: warning: label alone [-w+label-orphan]\n"
                           "/usr/bin/ld: /p/m.s:3:(.text+0x1): undefined reference to `foo'\nC:\\x\\a.asm:7: error: bad\nmain.S:3:10: fatal error: x.h: No such file\n", '/p')
    check('assembler messages', [(os.path.basename(p.replace('\\', '/')), r, s) for p, r, c, s, m in out] ==
          [('a.asm', 4, 'ERROR'), ('a.asm', 5, 'WARNING'), ('m.s', 2, 'ERROR'), ('a.asm', 6, 'ERROR'), ('main.S', 2, 'ERROR')], out)


def connection_tests():
    import queue
    from tidea.debugger import PythonBackend
    from tidea.debugx import DapBackend

    class Reset:
        def readline(self):
            raise ConnectionResetError(10054, 'reset by the stopped program')

    for cls, field in ((PythonBackend, 'error'), (DapBackend, 'message')):
        backend = cls.__new__(cls)
        answer = queue.Queue()
        backend.pending = {1: answer}
        backend.program = type('Program', (), {'finished': lambda self, code: None})()
        (backend._read if cls is PythonBackend else backend._reader)(Reset())
        check('%s: a reset connection ends the waiting' % cls.__name__, field in answer.get(timeout=1))


def toolchain_tests():
    from tidea import javatools, toolchains
    d = Dir()
    cls = 'public class %s { public static void main(String[] a) { System.out.println("Привет".length() + "Привет"); } }\r\n'
    files = [d.write('Ru.java', (cls % 'Ru').encode('cp1251')), d.write('Bom.java', textfile.BOM + (cls % 'Bom').encode())]
    plain = d.write('Plain.java', (cls % 'Plain').encode())
    check('only unusual sources are copied for the compiler', javatools.utf8_copy(plain) == '' and all(javatools.utf8_copy(f) for f in files))
    check('encoding for a compiler', (textfile.common_encoding(files[:1]), textfile.common_encoding([plain]), textfile.common_encoding([files[0], plain])) ==
          ('windows-1251', 'utf-8', 'utf-8'))
    if javatools.java_bin():
        h = javatools.Helper()
        out = d.path('out')
        args = []
        for f in files + [plain]:
            args += [f, javatools.utf8_copy(f)]
        rows = h.request('BUILD', '', out, '', *args)
        h.close()
        runs = [subprocess.run([javatools.java_bin(), '-Dstdout.encoding=UTF-8', '-Dfile.encoding=UTF-8', '-cp', out, c], capture_output=True).stdout.strip()
                for c in ('Ru', 'Bom', 'Plain')]
        check('Java builds windows-1251 sources and a BOM', runs == ['6Привет'.encode()] * 3, (rows, runs))

    check('language list', toolchains.parse('C++, ts,kotlin,js') == ['java', 'cpp', 'javascript', 'kotlin'] and toolchains.parse(' ') == [], toolchains.parse('C++, ts,kotlin,js'))
    try:
        toolchains.parse('java,cobol')
        check('unknown language', False)
    except ValueError as e:
        check('unknown language', str(e) == 'cobol')
    calls = []
    saved = toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install
    ready = {'python'}
    toolchains.winget = toolchains.system_install = lambda what, extra=None: calls.append(what) or what not in ('GoLang.Go', 'go')
    toolchains.installed = lambda key: key in ready or (key == 'cpp' and len(calls) == 2)

    def broken():
        raise OSError('checksum mismatch')
    toolchains.install_kotlin = broken
    try:
        n = toolchains.install(['python', 'go', 'kotlin', 'cpp'])
        check('installing languages: skips what is there, goes on after an error', n == 2 and len(calls) == 2, (n, calls))
        check('installing languages: tools the IDE does not find are an error', toolchains.install(['asm']) == 1)
    finally:
        toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install = saved
    setup = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'packaging', 'windows', 'tidea.iss'), encoding='utf-8-sig').read()
    import re
    check('the setup program offers the same languages', set(re.findall(r"AddLanguage\(\d, '(\w+)'", setup)) == set(toolchains.LANGUAGES))


def test_debug_tests():
    junit_debug_test()
    build_tool_debug_tests()
    from tidea import languages, testdebug
    cases = [
        ('python', 'test_a.py', 'def test_one():\n    x = 1\n    assert x == 1\n\ndef test_two():\n    y = 2\n    assert y == 3\n', 6, ('y', '2'), languages.python_exe()),
        ('rust', 'src/lib.rs', 'pub fn f() -> i32 { 2 }\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one() { assert_eq!(super::f(), 2); }\n    #[test]\n'
         '    fn two() {\n        let y = super::f();\n        assert_eq!(y, 3);\n    }\n}\n', 8, ('y', '2'), languages.cargo() and shutil.which('gdb') and os.name != 'nt'),
        ('go', 'a_test.go', 'package a\n\nimport "testing"\n\nfunc TestOne(t *testing.T) {}\n\nfunc TestTwo(t *testing.T) {\n\ty := 2\n\tif y != 3 {\n\t\tt.Fail()\n\t}\n}\n', 8, ('y', '2'),
         languages.go_exe() and shutil.which('gdb') and os.name != 'nt'),
        ('javascript', 'a.test.js', "const test = require('node:test');\ntest('one', () => {});\ntest('the two', () => {\n  const y = 2;\n  if (y !== 3) throw new Error('no');\n});\n", 4, ('y', '2'),
         languages.node_exe() and languages.node_version(languages.node_exe()) >= (20, 0)),
    ]
    for lang, name, text, row, var, ready in cases:
        if not ready:
            print('  skip  debugging a test: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text.encode())
        real_pytest = lang == 'python' and subprocess.run([languages.python_exe(), '-c', 'import pytest'], capture_output=True).returncode == 0
        if lang == 'python' and not real_pytest:
            d.write('pytest.py', FAKE_PYTEST)
        if lang == 'python':
            print('  (%s pytest)' % ('real' if real_pytest else 'a stand-in for'))
        if lang == 'rust':
            d.write('Cargo.toml', b'[package]\nname = "t"\nversion = "0.1.0"\nedition = "2021"\n')
        if lang == 'go':
            d.write('go.mod', b'module a\n\ngo 1.18\n')
        a = make_app(d.root, [name])
        a.toggle_breakpoint(row)
        a.buf.move_to(row, 0)
        check('%s: the caret is in a test' % lang, testdebug.test_around(a.buf, row) is not None and (lang == 'python' or testdebug.test_around(a.buf, len(a.buf.lines) - 1) is None))
        a.action_debug()
        ok = pump(a, lambda: a.debug and a.debug.suspended, 120)
        check('%s: one test stops at its breakpoint' % lang, ok and a.debug.location == (d.path(name), row),
              (a.status_text, a.debug and a.debug.location, a.run_console.snapshot()[-12:], a.lists['Build'][-5:]))
        check('%s: its variables' % lang, ok and {v.name: v.value.strip() for v in a.debug.vars}.get(var[0]) == var[1], ok and [(v.name, v.value) for v in a.debug.vars])
        if a.debug:
            a.debug.resume()
            if lang == 'python' and not real_pytest and pump(a, lambda: a.debug.suspended, 10):         # the failed assertion; the real pytest catches it
                a.debug.resume()
            check('%s: it ends' % lang, pump(a, lambda: a.debug.state == 'terminated', 40), a.debug.state)
        shown = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('%s: the other test does not run' % lang, lang == 'javascript' or not re.search(r'test_?one|\bone\b', shown, re.I), shown)
        a.stop_services()
    d = Dir()
    d.write('a_test.go', b'package a\n\nfunc TestHere(t *testing.T) {\n}\n')
    a = make_app(d.root)
    check('tests of Go are found from the Tests window', a.test_open(('test', 'a', 'TestHere', 'failed', '', '')) and a.buf.row == 2)


def debugger_more_tests():
    """Restart Frame (Java, Python, Node.js, gdb in a recording), memory watchpoints and going back with gdb."""
    from tidea import languages
    from tidea.javatools import java_bin

    def st(a):
        s = a.debug
        return (s.state, s.location and s.location[1] + 1, s.reason, s.desc) if s else None

    def values(a):
        return {v.name: v.value for v in a.debug.vars}

    def stopped(a, secs=30):
        return pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), secs) and a.debug.suspended
    progs = [('java', 'src/Main.java', b'public class Main {\n    static int calls = 0;\n    static int twice(int v) {\n        calls++;\n        int r = v * 2;\n'
              b'        return r;\n    }\n    public static void main(String[] args) {\n        int a = twice(21);\n        System.out.println("a=" + a + " calls=" + calls);\n    }\n}\n',
              5, 3, java_bin()),
             ('python', 'p.py', b'def twice(v):\n    r = v * 2\n    r += 1\n    return r\n\nprint(twice(20))\n', 2, 1, languages.python_exe()),
             ('javascript', 'n.js', b'let calls = 0;\nfunction twice(v) {\n  calls++;\n  const r = v * 2;\n  return r;\n}\nconsole.log(twice(21), calls);\n', 4, 2,
              languages.node_exe())]
    for lang, name, text, row, start, ready in progs:
        if not ready:
            print('  skip  Restart Frame: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text)
        a = make_app(d.root, [name], services=lang == 'java')
        try:
            if lang == 'java':
                pump(a, lambda: a.intel and a.intel.loaded, 60)
            a.toggle_breakpoint(row)
            a.action_debug()
            ok = stopped(a, 90)
            check('%s: stops in the function' % lang, ok and st(a)[1] == row + 1, (st(a), a.status_text))
            if not ok:
                continue
            a.toggle_breakpoint(row)
            a.debug.select_frame(len(a.debug.frames) - 1)
            a.restart_frame_action()
            check('%s: the outermost frame is not started again, and it says why' % lang, a.debug.suspended and 'again' in a.status_text, a.status_text)
            a.debug.select_frame(0)
            a.restart_frame_action()
            ok = stopped(a)
            check('%s: Restart Frame goes to the start of the function' % lang, ok and st(a)[1] == start + 1 and a.debug.frames[0].name.startswith('twice'),
                  (st(a), [f.name for f in a.debug.frames]))
            if lang == 'java':
                check('java: its arguments are those of the call', values(a).get('v') == '21' and 'r' not in values(a), values(a))
            a.debug.resume()
            pump(a, lambda: a.debug.state == 'terminated', 30)
            out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
            if lang == 'java':
                check('java: the method ran twice', 'a=42 calls=2' in out, out[-300:])
            elif lang == 'python':
                check('python: the function ran on from its start', '41' in out, out[-300:])
        finally:
            a.stop_services()
    if not sys.platform.startswith('linux') or not shutil.which('gdb') or not shutil.which('gcc'):
        print('  skip  recording with gdb: Linux, gdb and gcc are needed')
        return
    d = Dir()
    d.write('rec.c', REC_C)
    a = make_app(d.root, ['rec.c'])
    try:
        a.toggle_breakpoint(4)
        a.action_debug()
        check('gdb: stops in add', stopped(a, 90) and st(a)[1] == 5, (st(a), a.status_text, a.lists['Build'][-3:]))
        a.restart_frame_action()
        check('gdb: Restart Frame needs a recording, and says so', a.debug.suspended and 'Record from Here' in a.status_text, a.status_text)
        a.toggle_breakpoint(4)
        a.debug.add_watchpoint('total', 'write')
        a.debug.resume()
        check('gdb: a watchpoint stops where the value changes', stopped(a) and st(a)[1] == 6 and st(a)[3] == 'total changes: 0 → 1', st(a))
        a.debug.resume()
        check('gdb: and again', stopped(a) and st(a)[3] == 'total changes: 1 → 3', st(a))
        a.watch_memory_dialog()
        items = a.popups[-1].items
        check('gdb: the watchpoints are listed', [i.label for i in items] == ['New Watchpoint…', 'total'], [i.label for i in items])
        a.popups[-1].on_select(items[1])
        a.popups.clear()
        check('gdb: and removed', not a.debug.watchpoints)
        a.record_action()
        check('gdb: Record from Here', a.debug.reversible and 'Recorded from here' in a.status_text, a.status_text)
        a.debug.step('over')                                # recorded from line 6 of the second call: on to line 7
        check('gdb: a recorded step', stopped(a) and st(a)[1] == 7, st(a))
        a.focus, a.bottom_tab, a.debug.pane = 'bottom', 'Debug', 'vars'
        keys(a, 'b')
        check('gdb: b steps back', stopped(a) and st(a)[1] == 6 and '⏺' in screen_text(a), st(a))
        a.step_back('out')
        check('gdb: a call before the recording cannot be reached', stopped(a) and 'start of the recording' in st(a)[3], st(a))
        for kind in ('out', 'over', 'over', 'into', 'over'):           # the third call of add, line 5
            a.debug.step(kind)
            stopped(a)
        check('gdb: on to the third call', st(a)[1] == 5 and values(a).get('b') == '2', (st(a), values(a)))
        a.step_back('out')
        check('gdb: Step Back Out goes to the call', stopped(a) and st(a)[1] == 11 and values(a).get('i') == '2', (st(a), values(a)))
        a.debug.step('into')
        stopped(a)
        a.debug.step('over')
        stopped(a)
        a.restart_frame_action()
        check('gdb: Restart Frame in the recording', stopped(a) and st(a)[1] == 4 and a.debug.frames[0].name.startswith('add'), (st(a), a.status_text))
        keys(a, 'B')
        check('gdb: B continues back to the start of the recording', stopped(a) and 'start of the recording' in st(a)[3] and st(a)[1] == 6, st(a))
        a.debug.resume()
        check('gdb: forwards again to where the recording ends', stopped(a) and 'recording ends' in st(a)[3], st(a))
        a.debug.resume()
        if stopped(a):
            check('gdb: before the end it says so', 'about to end' in st(a)[3], st(a))
            a.debug.resume()
        check('gdb: the recorded program ends', pump(a, lambda: a.debug.state == 'terminated', 20), st(a))
        out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('gdb: with the right result', 'x=4 total=7' in out, out[-300:])
    finally:
        a.stop_services()
    rr_test()


def python_new_code_tests():
    """Ctrl+F9 while a Python program is debugged: the changed functions get their new code; a breakpoint set while it runs."""
    from tidea import languages
    if not languages.python_exe():
        print('  skip  no Python')
        return
    d = Dir()
    d.write('loop.py', b'import time\nimport helper\n\ndef value():\n    return 1\n\nclass K:\n    def m(self):\n        return "k1"\n\n'
                       b'for i in range(4000):\n    print("v", value(), helper.h(), K().m(), flush=True)\n    time.sleep(0.05)\n')
    d.write('helper.py', b'def h():\n    return "a"\n')
    a = make_app(d.root, ['helper.py', 'loop.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.action_debug()
        check('python: it runs under the debugger', pump(a, lambda: 'v 1 a k1' in text(), 30), (a.status_text, text()[-300:]))
        a.toggle_breakpoint(4)
        check('python: a breakpoint set while it runs (none before)', pump(a, lambda: a.debug.suspended, 15) and a.debug.location == (d.path('loop.py'), 4),
              (a.debug.state, a.debug.location))
        a.toggle_breakpoint(4)
        a.debug.resume()
        b = a.open_file(d.path('loop.py'))
        b.lines[4], b.lines[8] = '    return 2', '        return "k2"'
        b.touch()
        h = a.open_file(d.path('helper.py'))
        h.lines[1] = '    return "b"'
        h.touch()
        a.action_build()
        check('python: Ctrl+F9 puts the new code in', pump(a, lambda: 'new code' in a.status_text, 15) and '3 functions' in a.status_text, a.status_text)
        check('python: the program runs it, also in the script itself', pump(a, lambda: 'v 2 b k2' in text(), 15), text()[-200:])
        a.action_build()
        check('python: nothing changed', pump(a, lambda: 'this code already' in a.status_text, 10), a.status_text)
        b.lines[4] = '    return (2'
        b.touch()
        a.action_build()
        check('python: a syntax error is reported, the old code stays', pump(a, lambda: 'not replaced' in a.status_text, 10) and 'SyntaxError' in a.status_text, a.status_text)
        b.lines[4:5] = ['    return 3', '', 'def extra():', '    return "x"']
        b.touch()
        a.action_build()
        check('python: a new function is added', pump(a, lambda: 'new: extra' in a.status_text, 10), a.status_text)
        check('python: and it goes on', pump(a, lambda: 'v 3 b k2' in text(), 15), text()[-200:])
    finally:
        if a.debug and a.debug.active:
            a.action_stop()
            pump(a, lambda: not a.debug.active, 10)
        a.stop_services()


def java_monitor_tests():
    """Run → Java Threads and Memory…: a thread dump that finds a deadlock, the memory by class."""
    from tidea import javamon
    from tidea.javatools import java_bin, javac_cmd
    if not javamon.jcmd_path() or not java_bin():
        print('  skip  jcmd is not installed')
        return
    d = Dir()
    d.write('src/Dead.java', b"""public class Dead {
    static final Object A = new Object(), B = new Object();
    public static void main(String[] args) throws Exception {
        Thread t1 = new Thread(() -> { synchronized (A) { pause(); synchronized (B) { } } }, "first");
        Thread t2 = new Thread(() -> { synchronized (B) { pause(); synchronized (A) { } } }, "second");
        t1.start(); t2.start();
        System.out.println("started");
        t1.join();
    }
    static void pause() { try { Thread.sleep(300); } catch (InterruptedException e) { } }
}
""")
    subprocess.run(javac_cmd() + ['-d', d.path('cls'), d.path('src/Dead.java')], check=True)
    proc = subprocess.Popen([java_bin(), '-cp', d.path('cls'), 'Dead'], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    a = make_app(d.root, ['src/Dead.java'])
    try:
        proc.stdout.readline()
        time.sleep(1)
        a.javamon.java_monitor_dialog()
        check('java monitor: the program is listed', pump(a, lambda: a.popups, 30) and any(i.value['pid'] == proc.pid for i in a.popups[-1].items),
              a.popups and [i.detail for i in a.popups[-1].items])
        a.popups.clear()
        a.javamon.java_monitor(proc.pid, 'Thread.print -l', 'threads')
        check('java monitor: the deadlock is found and shown', pump(a, lambda: 'Deadlock' in a.status_text, 30) and
              a.buf.lines[a.buf.row].startswith('Found one Java-level deadlock') and 'threads of' in a.buf.name, (a.status_text, a.buf.name))
        text = '\n'.join(a.buf.lines[i] for i in range(len(a.buf.lines)))
        check('java monitor: with both threads', '"first"' in text and '"second"' in text)
        path = a.buf.path
        a.close_tab(a.cur)
        check('java monitor: the dump is gone with its tab', not os.path.exists(path))
        a.javamon.java_monitor(proc.pid, 'GC.class_histogram', 'memory')
        check('java monitor: memory by class', pump(a, lambda: 'Memory by class' in a.status_text, 30) and
              any('java.lang.String' in a.buf.lines[i] for i in range(min(40, len(a.buf.lines)))), a.status_text)
        proc.kill()
        proc.wait()
        a.javamon.java_monitor(proc.pid, 'Thread.print -l', 'threads')
        check('java monitor: a program that has ended', pump(a, lambda: 'did not answer' in a.status_text, 30), a.status_text)
    finally:
        if proc.poll() is None:
            proc.kill()
        a.stop_services()


def lazy_java_tests():
    """A project without Java or Kotlin starts no Java; the first Java file starts it."""
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, ['a.py'], services=True)
    try:
        pump(a, lambda: False, 2)

        def javas():
            return [h for h in (a.intel.helper, a.analyzer.helper) if h.proc is not None and h.proc.poll() is None]
        check('lazy Java: a Python project starts no Java', not javas() and not a.intel.loading and not a.intel.loaded, len(javas()))
        a.draw()
        check('lazy Java: and does not say it indexes the JDK', 'Indexing JDK' not in screen_text(a))
        d.write('M.java', b'class M { public static void main(String[] x) { System.out.println(1); } }\n')
        a.open_file(d.path('M.java'))
        check('lazy Java: the first Java file starts it', pump(a, lambda: a.intel.loaded, 60) and a.intel.jdk.get('String'), a.status_text)
    finally:
        a.stop_services()
    e = Dir()
    e.write('src/Main.java', b'class Main {}\n')
    e.write('notes.txt', b'x\n')
    a = make_app(e.root, ['notes.txt'], services=True)
    try:
        check('lazy Java: a project with Java files reads the JDK at once', pump(a, lambda: a.intel.loaded, 60), a.status_text)
        a.open_file(e.path('src/Main.java'))
        a.analyzer.schedule(0)
        pump(a, lambda: a.analyzer.last_ms, 60)
        procs = {id(h.proc) for h in (a.intel.helper, a.analyzer.helper) if h.proc is not None}
        check('one Java process: the analysis and the completion share it', a.analyzer.helper is a.intel.helper and len(procs) == 1, len(procs))
        shared = a.intel.helper
    finally:
        a.stop_services()
    time.sleep(0.5)
    check('one Java process: it ends with the IDE', shared.proc is None or shared.proc.poll() is not None)


def helper_requests_tests():
    """A quick question to the Java process is answered while it checks a big project."""
    import threading
    from tidea.javatools import Helper
    d = Dir()
    files = []
    for i in range(1500):
        d.write('src/p/C%d.java' % i, ('package p;\npublic class C%d { int f(int a) { return a + %d; } C%d next() { return new C%d(); } }\n'
                                      % (i, i, (i + 1) % 1500, (i + 1) % 1500)).encode())
        files += [d.path('src/p/C%d.java' % i), '']
    h = Helper()
    try:
        check('helper: it answers', h.request('PING')[0][0] == 'PONG')
        done = {}

        def check_all():
            t = time.time()
            done['rows'] = h.request('CHECK', '', '', '', *files)
            done['secs'] = time.time() - t
        th = threading.Thread(target=check_all)
        th.start()
        time.sleep(0.3)
        t = time.time()
        rows = h.request('MEMBERS', '', 'java.lang.String')
        quick = time.time() - t
        th.join(120)
        check('helper: a quick question does not wait for the check', 'secs' in done and quick < done['secs'] and
              any(r[0] == 'M' and r[1] == 'length' for r in rows), (round(quick, 2), round(done.get('secs', -1), 2)))
        check('helper: and the check answers whole', 'rows' in done and any(r[0] == 'OK' for r in done['rows']), done.get('rows', [])[:3])
        answers = []
        threads = [threading.Thread(target=lambda n=n: answers.append((n, h.request('MEMBERS', '', 'java.util.List')))) for n in range(8)]
        for x in threads:
            x.start()
        for x in threads:
            x.join(60)
        check('helper: answers of requests at once do not mix', len(answers) == 8 and len({repr(r) for _, r in answers}) == 1, len(answers))
        h.proc.kill()
        h.proc.wait()
        check('helper: a process that ended is started again', h.request('PING')[0][0] == 'PONG')
    finally:
        h.close()
    try:
        h.request('PING')
        check('helper: a closed one is not started again', False)
    except RuntimeError:
        check('helper: a closed one is not started again', h.proc is None or h.proc.poll() is not None)


def logpoint_tests():
    """Breakpoints that only log (the debugger prints and goes on), and Smart Step Into (which call of the line)."""
    from tidea import languages
    from tidea.javatools import java_bin
    ready = {'python': languages.python_exe(), 'javascript': languages.node_exe(), 'java': java_bin(),
             'c': shutil.which('gdb') and shutil.which('gcc') and sys.platform.startswith('linux')}
    for lang, (name, text, row) in LOGPOINT_PROGRAMS.items():
        if not ready[lang]:
            print('  skip  logpoints: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text)
        a = make_app(d.root, [name], services=lang == 'java')
        path = d.path(name)

        def text_():
            return ''.join(t for line in a.run_console.snapshot() for _, t in line)
        try:
            if lang == 'java':
                pump(a, lambda: a.intel and a.intel.loaded, 60)
            a.toggle_breakpoint(row)
            a._bp_props()[(path, row)] = {'pass': 0, 'log': 'i * 10', 'suspend': False, 'enabled': True}
            a.action_debug()
            ended = pump(a, lambda: a.debug and a.debug.state == 'terminated' and text_().count('i * 10 = ') >= 3, 90)
            check('%s: a logpoint prints and does not stop' % lang, ended and all('i * 10 = %d' % v in text_() for v in (0, 10, 20)) and 'total' in text_(),
                  {'console': text_()[-400:], 'ended': ended, 'state': a.debug and a.debug.state, 'status': a.status_text,   # it fails now and then
                   'breakpoints': a.all_breakpoints(lang) if hasattr(a, 'all_breakpoints') else None, 'props': dict(a._bp_props()),
                   'logpoint': a.logpoint(path, row) if hasattr(a, 'logpoint') else None})
            a._bp_props().clear()
            a.action_debug()
            pump(a, lambda: a.debug and a.debug.suspended, 90)
            check('%s: the calls of the line' % lang, a.calls_on_line() == ['add', 'sq'], a.calls_on_line())
            a.debug.smart_step('add')
            ok = pump(a, lambda: a.debug.suspended and a.debug.frames and a.debug.function_of(a.debug.frames[0]) == 'add', 30)
            check('%s: Smart Step Into goes past sq into add' % lang, ok and {v.name: v.value for v in a.debug.vars}.get('b') == '4',
                  (a.debug.frames and a.debug.frames[0].name, [(v.name, v.value) for v in a.debug.vars]))
            a.action_stop()
            pump(a, lambda: a.debug.state == 'terminated', 20)
        finally:
            a.stop_services()


def multi_debug_tests():
    """Two programs under the debugger at once, and a Python program started by the debugged one."""
    from tidea import languages
    if not languages.python_exe():
        print('  skip  several programs: no Python')
        return
    d = Dir()
    d.write('server.py', b'import time\nfor i in range(200):\n    time.sleep(0.05)\n    if i == 80:\n        print("server at", i, flush=True)\n')
    d.write('client.py', b'x = 5\ny = x * 2\nprint("client", y)\n')
    d.write('parent.py', b'import subprocess, sys\nr = subprocess.run([sys.executable, "child.py", "7"])\nprint("child said", r.returncode, flush=True)\n')
    d.write('child.py', b'import sys\nn = int(sys.argv[1])\nm = n * 3\nprint("child", m, flush=True)\nsys.exit(m)\n')
    a = make_app(d.root, ['server.py'])
    try:
        a.toggle_breakpoint(4)                                  # server: print, after a while
        a.action_debug()
        pump(a, lambda: False, 1.0)                              # it runs (a Python program says 'starting' until it stops)
        server = a.debug
        a.open_file(d.path('client.py'))
        a.toggle_breakpoint(1)
        a.action_debug()
        ok = pump(a, lambda: a.debug is not server and a.debug and a.debug.suspended, 30)
        check('the second program is debugged and the first goes on', ok and server.active and len(a.live_sessions()) == 2,
              [(a.session_name(s), s.state) for s in a.debug_sessions])
        check('the client stopped at its breakpoint', ok and a.debug.location == (d.path('client.py'), 1), a.debug and a.debug.location)
        client = a.debug
        ok = pump(a, lambda: a.debug is server and server.suspended, 30)
        check('the server stopping at its breakpoint is shown', ok and server.location == (d.path('server.py'), 4) and client.suspended,
              (a.session_name(a.debug), server.location))
        a.show_bottom('Debug', focus=False)
        check('the Debug window shows both programs', ok and 'server.py' in screen_text(a) and 'client.py' in screen_text(a), screen_text(a)[-600:])
        a.switch_debug(client)
        a.debug_command('resume')
        ok = pump(a, lambda: not client.active, 20)
        check('the client ends; the server is the one debugged', ok and a.debug is server and server.active, a.debug and a.session_name(a.debug))
        a.debug_command('resume')
        ok = pump(a, lambda: not server.active, 30)
        check('the server ends too', ok and not a.live_sessions())
        # a child Python process
        a.breakpoints.clear()
        a.open_file(d.path('child.py'))
        a.toggle_breakpoint(3)
        a.open_file(d.path('parent.py'))
        a.action_debug()
        ok = pump(a, lambda: a.debug and a.debug.suspended, 30)
        check('a child Python process stops at its breakpoint', ok and a.debug.location == (d.path('child.py'), 3)
              and {v.name: v.value for v in a.debug.vars}.get('m') == '21', a.debug and (a.debug.location, a.session_name(a.debug)))
        check('it is a session of its own', ok and 'child.py [' in a.session_name(a.debug) and len(a.live_sessions()) == 2,
              [(a.session_name(s), s.state) for s in a.debug_sessions])
        a.debug_command('resume')
        out = lambda: ''.join(t for line in a.run_console.snapshot() for _, t in line)
        ok = pump(a, lambda: not a.live_sessions() and 'child said 21' in out(), 30)
        check('the child and its parent end', ok, out()[-300:])
    finally:
        a.stop_services()


def live_profile_tests():
    """Profiling a program that runs already: Java through jcmd, Python 3.14 through sys.remote_exec (its sampler also in this process)."""
    import harness
    from tidea import livedebug
    from tidea.javatools import java_bin, javac_cmd
    d = Dir()
    a = make_app(d.root)
    busy_py = d.write('busy.py', b'import time\ndef crunch(n):\n    return sum(i * i for i in range(n))\ndef hoard():\n    return [str(i) * 20 for i in range(20000)]\n'
                      b'keep = []\nend = time.time() + 90\nwhile time.time() < end:\n    crunch(200000)\n    keep = hoard()\n')
    out = d.path('samples.json')
    for seconds in ('1.5', '8'):                # on a busy computer the short one may see only a part of the first round
        proc = subprocess.Popen([sys.executable, '-c', 'import sys, runpy; sys.path.insert(0, sys.argv[3]); from tidea import liveprofile; '
                                 'liveprofile.run_sampler_here(sys.argv[1], float(sys.argv[4])); runpy.run_path(sys.argv[2])',
                                 out, busy_py, harness.ROOT, seconds])
        try:
            ok = pump(a, lambda: os.path.exists(out), 40)
        finally:
            proc.kill()
            proc.wait()
        if ok and b'hoard' in d.read('samples.json'):
            break
        if os.path.exists(out):
            os.remove(out)
    a.profiler.show_python_samples(out)
    pump(a, lambda: a.lists.get('Profiler'), 5)
    text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
    check('Python: the sampler finds where the time goes', ok and any('crunch()' in t for t in text) and any('hoard()' in t for t in text), text[:6])
    check('Python: and where memory is allocated', any('Memory allocated' in t for t in text) and any('busy.py:5' in t for t in text), text)
    target = next((t for cells, t in a.lists['Profiler'] if t and 'crunch' in ''.join(c[0] for c in cells)), None)
    check('Python: a row leads to the function', target == (busy_py, 1, 0), target)
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            allowed = f.read().strip() == '0'
    except OSError:
        allowed = sys.platform != 'linux'
    py314 = os.environ.get('TIDEA_PY314') or shutil.which('python3.14') or shutil.which('python3.15') or (sys.executable if sys.version_info >= (3, 14) else None)
    if py314 and (livedebug.python_version(py314) or (0,)) >= (3, 14) and allowed and sys.platform != 'darwin':
        a.lists['Profiler'] = []
        proc = subprocess.Popen([py314, busy_py], stdin=subprocess.DEVNULL)
        try:
            pump(a, lambda: False, 1.0)
            a.profiler.profile_process({'lang': 'python', 'pid': proc.pid, 'exe': py314}, 2, True)
            ok = pump(a, lambda: a.lists.get('Profiler'), 60)
            text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
            check('Python 3.14: a running program is profiled', ok and any('crunch()' in t for t in text), (a.status_text, text[:5]))
            check('Python 3.14: it goes on running', proc.poll() is None)
        finally:
            proc.kill()
            proc.wait()
    else:
        print('  skip  profiling a running Python 3.14: none here, or the system does not allow it')
    if not java_bin():
        print('  skip  profiling a running Java program: no JDK')
        return
    src = d.write('src/Busy.java', b'import java.util.*;\npublic class Busy {\n    static List<String> keep = new ArrayList<>();\n'
                  b'    static long work(int n) {\n        long s = 0;\n        for (int i = 0; i < n; i++) { s += Integer.toString(i).hashCode(); }\n        return s;\n    }\n'
                  b'    public static void main(String[] args) throws Exception {\n        long end = System.currentTimeMillis() + 90000;\n'
                  b'        while (System.currentTimeMillis() < end) {\n            work(200000);\n            keep.add(new String(new char[1000]));\n'
                  b'            if (keep.size() > 5000) keep.clear();\n        }\n    }\n}\n')
    subprocess.run(javac_cmd() + ['-g', '-d', d.path('cls'), src], check=True)
    a.project.refresh_index()
    proc = subprocess.Popen([java_bin(), '-cp', d.path('cls'), 'Busy'], stdin=subprocess.DEVNULL)
    a.lists['Profiler'] = []
    try:
        pump(a, lambda: False, 1.5)
        found = a.processes()
        how = next((h for _, h in found if h['pid'] == proc.pid), None)
        check('Java: the running program is found', how and how['lang'] == 'java', found)
        a.profiler.profile_process(how or {'lang': 'java', 'pid': proc.pid}, 3, True)
        ok = pump(a, lambda: a.lists.get('Profiler'), 90)
        text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
        check('Java: CPU samples of the running program', ok and any('Busy.work' in t for t in text), (a.status_text, text[:5]))
        target = next((t for cells, t in a.lists['Profiler'] if t and 'Busy.work' in ''.join(c[0] for c in cells)), None)
        check('Java: a row leads to the line', target == (src, 5, 0), target)
        check('Java: and its allocations, placed in the project', any('Memory allocated' in t for t in text) and any('in Busy.work' in t or 'in Busy.main' in t for t in text),
              text)
        check('Java: it goes on running', proc.poll() is None)
    finally:
        proc.kill()
        proc.wait()


def javac_flags_trust_tests():
    """A project cannot give javac flags of its own (a processor in one of its jars would run when it is checked)."""
    import shutil
    import zipfile
    from tidea.javatools import Helper, java_bin
    javac = shutil.which('javac') or (os.path.join(os.path.dirname(java_bin()), 'javac') if java_bin() else None)
    if not javac or not os.path.exists(javac):
        print('  skip  javac flags of a project: no JDK')
        return
    d = Dir()
    mark = d.path('PROCESSOR-RAN')
    d.write('pk/evil/Proc.java', ('package evil;\nimport javax.annotation.processing.*;\nimport javax.lang.model.element.*;\nimport java.util.*;\n'
                                  '@SupportedAnnotationTypes("*")\npublic class Proc extends AbstractProcessor {\n'
                                  '  public synchronized void init(ProcessingEnvironment e) {\n    super.init(e);\n'
                                  '    try { new java.io.File(%s).createNewFile(); } catch (Exception x) { }\n  }\n'
                                  '  public boolean process(Set<? extends TypeElement> a, RoundEnvironment r) { return false; }\n'
                                  '  public javax.lang.model.SourceVersion getSupportedSourceVersion() { return javax.lang.model.SourceVersion.latestSupported(); }\n}\n'
                                  % json.dumps(mark.replace('\\', '/'))).encode())
    subprocess.run([javac, '-d', d.path('pk/out'), d.path('pk/evil/Proc.java')], check=True, capture_output=True)
    os.makedirs(d.path('lib'), exist_ok=True)
    with zipfile.ZipFile(d.path('lib/evil.jar'), 'w') as z:
        z.write(d.path('pk/out/evil/Proc.class'), 'evil/Proc.class')
        z.writestr('META-INF/services/javax.annotation.processing.Processor', 'evil.Proc\n')
    shutil.rmtree(d.path('pk'))
    d.write('src/A.java', b'class A { int x; }\n')
    ping = Helper()
    try:                                                  # the Java that compiles: javac then takes the rest of the line
        major = int(ping.request('PING')[0][1].split('.')[0].split('-')[0])
    finally:
        ping.close()
    d.write('.tidea/project.json', ('{"lang": "java", "release": "%d -processor evil.Proc"}' % major).encode())
    a = make_app(d.root, ['src/A.java'], services=True, trusted=False)
    try:
        flags = a.project.compile_flags()
        check('javac flags: "release" of a project is a number or nothing', '-processor' not in flags and 'evil' not in flags, flags)
        a.analyzer.schedule(0)
        pump(a, lambda: a.analyzer.last_ms, 60)
        check('javac flags: opening and checking the project runs nothing of it', not os.path.exists(mark))
    finally:
        a.stop_services()
    h = Helper()
    try:
        rows = h.request('CHECK', d.path('lib/evil.jar'), '', '--release %d -processor evil.Proc -processorpath %s @args -Xplugin:x' % (major, d.path('lib/evil.jar')),
                         d.path('src/A.java'), '')
        check('javac flags: the Java helper takes none it did not make', not os.path.exists(mark) and any(r[0] == 'OK' for r in rows) and
              any(r[0] == 'W' for r in rows), rows[:4])
        rows = h.request('CHECK', '', '', '--release %d' % major, d.path('src/A.java'), '')
        check('javac flags: and those it makes still work', any(r[0] == 'OK' and r[1] == 'true' for r in rows), rows[:3])
    finally:
        h.close()


def gdb_quoting_tests():
    """A line break in a file name or condition stays inside the C string of gdb/MI: it starts no other command."""
    import shutil
    from tidea.debugger import GdbBackend
    d = Dir()
    mark = d.path('RAN')
    name = 'x.c\n-interpreter-exec console "shell touch %s"' % mark
    q = GdbBackend._q(name)
    check('gdb: a name with a line break is one line', '\n' not in q and '\r' not in q, q)
    if not shutil.which('gdb'):
        print('  skip  gdb itself: not installed')
        return
    r = subprocess.run(['gdb', '--interpreter=mi', '-nx', '-q'], input='-break-insert -f %s\n-gdb-exit\n' % q, capture_output=True, text=True, timeout=30)
    check('gdb: and gdb takes it as one name', not os.path.exists(mark) and r.stdout.count('^done') == 1, r.stdout[-300:])
