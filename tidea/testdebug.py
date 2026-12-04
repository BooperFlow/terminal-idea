"""Debugging a single test: the command that runs it is built by run_tests, the debugger starts it."""
import json
import os
import re
import socket
import subprocess
import threading
import time

from . import textfile
from .languages import has_main, parse_tool_output

AGENT = '-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:%d'
TEST_LINE = {
    'java': re.compile(r'\s*@(?:Test|ParameterizedTest)\b'), 'python': re.compile(r'\s*(?:async\s+)?def test'),
    'rust': re.compile(r'\s*#\[(?:tokio::)?test\]'), 'go': re.compile(r'func Test'),
    'javascript': re.compile(r'''\s*(?:test|it)\s*\(\s*['"`]'''),
}
TEST_LINE['typescript'] = TEST_LINE['javascript']
PYTEST = 'import sys\nimport pytest\nsys.exit(pytest.main(sys.argv[1:]))\n'


def has_tests(b):
    path = b.path or ''
    return b.lang == 'rust' or b.lang == 'go' and path.endswith('_test.go') or b.lang in TEST_LINE and b.lang != 'go' and 'test' in path.lower()


def test_rows(b):
    """Rows where a test begins (its annotation, or the function)."""
    rx = TEST_LINE.get(b.lang)
    return [i for i, line in enumerate(b.lines) if rx.match(line)] if rx and has_tests(b) else []


def test_around(b, row):
    """The row of the test the given row belongs to, or None."""
    start = max((r for r in test_rows(b) if r <= row), default=None)
    if start is None:
        return None
    indent = len(b.lines[start]) - len(b.lines[start].lstrip())
    for r in range(start + 1, row):
        line = b.lines[r]
        if line.strip() and len(line) - len(line.lstrip()) <= indent and (b.lang == 'python' or line.lstrip().startswith('}')):
            return None
    line = b.lines[row]
    if b.lang == 'python' and row > start and line.strip() and len(line) - len(line.lstrip()) <= indent:
        return None
    return start


def cargo_tests(text):
    """Test programs in the output of cargo test --no-run --message-format=json."""
    res = []
    for line in text.splitlines():
        if line.startswith('{'):
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get('reason') == 'compiler-artifact' and m.get('executable') and m.get('profile', {}).get('test'):
                res.append((m.get('target', {}).get('src_path', ''), m['executable']))
    return res


class TestDebugMixin:
    def debug_test_at_caret(self):
        b = self.buf
        row = test_around(b, b.row) if b and b.lang else None
        if row is None:
            self.status('Put the caret into a test')
            return
        self.run_test_at(b, row, debug=True)

    def action_debug(self):
        b = self.buf
        if b and b.path and b.lang and test_around(b, b.row) is not None and not has_main(b.text(), b.lang):
            self.debug_test_at_caret()
            return
        super().action_debug()

    def debug_tests(self, fw, cmds, root, sels):
        """Called by run_tests with the commands it would run."""
        b = self.buf
        if not b or not b.path:
            return
        if self.run_session and self.run_session.alive:
            self.run_session.stop()
        if self.debug and self.debug.active:
            self.debug.stop()
        self.build_here = True
        last = cmds[-1]
        name = re.split(r'::|#', sels[0])[-1] if sels else b.name

        def go(cmd, cwd=root, env=None, lang=b.lang, port=None):
            self.start_debug({'name': name, 'lang': lang, 'file': os.path.relpath(b.path, self.project.root), 'command': (cmd, cwd, env), 'port': port})
        if fw == 'maven':
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
            go(last + ['-Dmaven.surefire.debug=' + AGENT % port], port=port)
        elif fw == 'gradle':
            go(last + ['--debug-jvm'])
        elif fw == 'junit':
            self.stream_commands('Tests: compiling', cmds[:-1], root, lambda rc, out, ms: go([last[0], AGENT % 0] + last[1:]) if rc == 0 else self._tests_not_compiled())
        elif fw == 'pytest':
            runner = os.path.join(root, 'out', 'debug_pytest.py')
            os.makedirs(os.path.dirname(runner), exist_ok=True)
            textfile.write_bytes(runner, PYTEST.encode())
            path = os.pathsep.join([root] + ([os.environ['PYTHONPATH']] if os.environ.get('PYTHONPATH') else []))
            go([last[0], '-u', runner, '-s', '-q'] + sels, env=dict(os.environ, PYTHONPATH=path, PYTHONIOENCODING='utf-8'))
        elif fw == 'nodetest':
            args = [x for x in last[1:] if x != '--test' and not x.startswith('--test-reporter')]
            go([last[0]] + args + [b.path], env=dict(os.environ, FORCE_COLOR='0', NODE_DISABLE_COLORS='1'))
        elif fw == 'gotest':
            from .osdep import EXE
            folder = os.path.dirname(b.path)
            exe = os.path.join(self.project.root, 'out', 'go', os.path.basename(folder) + '.test' + EXE)
            os.makedirs(os.path.dirname(exe), exist_ok=True)
            self._build_test([last[0], 'test', '-c', '-gcflags=all=-N -l', '-o', exe, '.'], folder,
                             lambda out: go([exe, '-test.v'] + (['-test.run', '^(%s)$' % '|'.join(sels)] if sels else []), folder))
        elif fw == 'cargo':
            def built(out):
                found = self._cargo_test(cargo_tests(out), name, root, b.path)
                self.post(lambda: go([found[0], '--exact', found[1], '--nocapture', '--test-threads=1']) if found else
                          self.status('The test %s was not found in the compiled programs' % name, error=True))
            self._build_test([last[0], 'test', '--no-run', '--message-format=json'], root,
                             lambda out: threading.Thread(target=built, args=(out,), daemon=True).start())
        else:
            self.status('Tests of %s cannot be debugged one by one' % fw, error=True)

    def _tests_not_compiled(self):
        self.status('The tests do not compile: see the Build window', error=True)
        self.show_bottom('Build', focus=False)

    def _cargo_test(self, programs, name, cwd, path):
        """(program, full name of the test): the same function name can be in several programs."""
        res = None
        stem = os.path.splitext(os.path.basename(path))[0]
        for src, exe in sorted(programs, key=lambda p: os.path.realpath(p[0]) != os.path.realpath(path)):
            try:
                r = subprocess.run(self.place_command([exe, '--list', '--format', 'terse'], cwd), capture_output=True, cwd=cwd, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                continue
            names = [line[:-6] for line in self.place_output(r.stdout.decode('utf-8', 'replace')).splitlines() if line.endswith(': test')]
            names = [n for n in names if n.split('::')[-1] == name]
            best = next((n for n in names if stem in n.split('::')), names[0] if names else None)
            if best and (os.path.realpath(src) == os.path.realpath(path) or stem in best.split('::')):
                return exe, best
            res = res or (best and (exe, best))
        return res

    def _build_test(self, cmd, cwd, then):
        if self.build_running:
            return
        self.build_running = True
        self.status('Compiling the tests…')
        project, lang = self.project, self.buf.lang

        def work():
            from .javatools import Diagnostic
            from .languages import parse_cargo_json
            t0 = time.time()
            try:
                r = subprocess.run(self.place_command(cmd, cwd), capture_output=True, cwd=cwd, timeout=1800)
                out, err, ok = r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace'), r.returncode == 0
            except (OSError, subprocess.TimeoutExpired) as e:
                out, err, ok = '', str(e), False
            if lang == 'rust':
                diags = [Diagnostic(sev, p, row, col, ln, msg) for p, row, col, ln, sev, msg, _ in parse_cargo_json(out, cwd)[0]]
            else:
                diags = [Diagnostic(sev, p, row, col, 1, msg) for p, row, col, sev, msg in parse_tool_output(lang, out + err, cwd)]
            ms = int((time.time() - t0) * 1000)
            self.post(lambda: project is self.project and self.c_build_done(ok, '' if ok or diags else err, ms, cmd, lambda: then(out), diags=diags))
        threading.Thread(target=work, daemon=True).start()

    def tests_key(self, k):
        items, sel = self.lists.get('Tests', []), self.list_sel.get('Tests', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'D' and target and target[0] == 'test':
            if self.test_open(target):
                self.debug_test_at_caret()
            return True
        return super().tests_key(k)

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'Run':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Run Tests')
                items.insert(at + 1, ('Debug Test at Caret', 'D in Tests', self.debug_test_at_caret))
        return menus
