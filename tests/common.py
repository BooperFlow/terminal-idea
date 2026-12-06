"""What the editor tests share: check(), temporary folders, pumping the IDE, stand-ins of programs (docker, ssh, claude…)."""
import json
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import faulthandler

faulthandler.enable()                   # a crash in C code (ctypes, COM) shows where it was

from harness import HOME, keys, make_app, screen_text, typed
from tidea import textfile
from tidea.buffer import Buffer

FAILS = []


def check(name, cond, info=''):
    print(('  ok    ' if cond else '  FAIL  ') + name + ('   ' + repr(info) if info != '' and not cond else ''))
    if not cond:
        FAILS.append(name)


def build_text(a):
    """What the Build window shows."""
    c = getattr(a, 'build_console', None)
    return ''.join(t for line in c.snapshot() for _, t in line) if c else ''


class Dir:
    """A temporary project folder."""

    def __init__(self, **files):
        self.root = os.path.realpath(tempfile.mkdtemp(dir=HOME))

    def path(self, name):
        return os.path.join(self.root, *name.split('/'))

    def write(self, name, data):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def read(self, name):
        with open(self.path(name), 'rb') as f:
            return f.read()


def press(app, label):
    """Press a button of the top dialog."""
    d = app.popups.pop()
    next(fn for text, fn in d.buttons if text.startswith(label))()


def idle(app):
    """The user has not touched the keyboard for a minute."""
    app.last_activity = time.time() - 60
    app._last_autosave_check = app._last_recovery = 0
    app.autosave_tick()


VIM = [   # text with | at the caret, keys, result (checked against Neovim)
    ('one |two three', 'dw', 'one |three'), ('one |two', 'dw', 'one| '), ('|one two three', '2dw', '|three'), ('o|ne two', 'cwX^', 'o|X two'),
    ('one t|wo three', 'diw', 'one | three'), ('one t|wo three', 'daw', 'one |three'), ('f(a, |b) x', 'di(', 'f(|) x'), ('f(a, |b) x', 'ca(Q^', 'f|Q x'),
    ('x = "a |b" y', 'ci"z^', 'x = "|z" y'), ('a|bc', 'x', 'a|c'), ('ab|c', 'x', 'a|b'), ('|abcdef', '3x', '|def'), ('a|bc', 'rz', 'a|zc'),
    ('|a\nb\nc', 'dd', '|b\nc'), ('a\nb\n|c', 'dd', 'a\n|b'), ('|a\nb\nc', '2dd', '|c'), ('|a\nb', 'ddp', 'b\n|a'), ('a\n|b', 'ddP', '|b\na'),
    ('|a\nb\nc', 'dj', '|c'), ('a\nb\n|c', 'dk', '|a'), ('|only', 'dd', '|'), ('a |b c', 'D', 'a| '), ('a |b c', 'Cz^', 'a |z'),
    ('|a b', 'yiwP', '|aa b'), ('|ab', 'yyp', 'ab\n|ab'), ('|a\nb', 'yjP', '|a\nb\na\nb'), ('|a\n  b', 'J', 'a| b'), ('|a\nb\nc', '3J', 'a b| c'),
    ('|abc', '~~', 'AB|c'), ('a |word', 'gUiw', 'a |WORD'), ('|AB c', 'guu', '|ab c'), ('|a\nb', '>>', '    |a\nb'), ('    |a', '<<', '|a'),
    ('|a b c d', 'dw.', '|c d'), ('|a a', 'cwX^w.', 'X |X'), ('|a\nb', 'Ax^j.', 'ax\nb|x'), ('|a', '3ix^', 'xx|xa'),
    ('|a', 'ox^', 'a\n|x'), ('|a', 'Ox^', '|x\na'), ('|a', '2ox^', 'a\nx\n|x'), ('|abc abc', 'fc', 'ab|c abc'), ('|abc abc', '2fc', 'abc ab|c'),
    ('|abc,d', 'dt,', '|,d'), ('a(|b(c)d)e', '%', 'a(b(c|)d)e'),
    ('|ab cd', 'yewviwp', 'ab a|b'), ('|a\nb', 'yyjVp', 'a\n|a'), ('|a b', 'xu', '|a b'), ('|a b', 'xxuu', '|a b'), ('|a b', 'dwu', '|a b'),
    ('|x\ny', '"ayyj"_dd"ap', 'x\n|x'), ('|foo a foo', '*', 'foo a |foo'), ('|a.b', 'qqxq@q', '|b'), ('|a\na\na', 'qqA!^jq2@q', 'a!\na!\na|!'),
    ('|<b>x</b>', 'fxcitQ^', '<b>|Q</b>'), ('{\n  |a\n  b\n}', 'di{', '{\n|}'), ('|a b', 'в$', '|') , ('|a b', 'чч', '|b'),
    ('|ab\nab\nab', '¤jjIx^', '|xab\nxab\nxab'), ('a|b\nab', '¤jd', '|a\na'), ('|ab\nc', '¤j$Ax^', '|abx\ncx'), ('|ab\nab', '¤jcX^', '|Xb\nXb'),
    ('|ab\ncd', '¤jy$p', 'ab|a\ncdc'), ('|ab\ncd', '¤jlrz', '|zz\nzz'), ('|abc\n\nabc', 'l¤jjd', 'a|c\n\nac'), ('|ab\ncd', '¤jlU', '|AB\nCD'),
    ('|a b\na b', '¤jIx^u', '|a b\na b'), ('|ab\nab\nab\nab', '¤jIx^jj.', 'xab\nxab\n|xab\nxab'),
    ('|a b\na a', ':%s/a/z/g\n', 'z b\n|z z'), ('|ab', ':s/\\(b\\)/x/\n', '|ab'), ('|ab', ':s/(b)/[\\1&]/\n', '|a[bb]'), ('|a\nb\nc', ':2\n', 'a\n|b\nc'),
    ('|a\nb\nc', ':2,3d\n', '|a'), ('|a\nb\nc', 'Vj:d\n', '|c'), ('|a b c', '/c\n', 'a b |c'), ('|c b c', '/c\nn', '|c b c'), ('|a b', 'i\n^', '\n|a b'),
]


def pump(a, until, timeout=10):
    """Run the main loop without keys until something is true."""
    t = time.time()
    while time.time() - t < timeout:
        a.process_queue()
        a.overlay_tick()
        a.draw()
        if until():
            return True
        time.sleep(0.02)
    return False


def fake_kernel_test():
    from tidea import notebook
    d = Dir()
    cells = [['print hello\n', 'value 42'], ['input name?\n', 'html <b>x</b>'], ['sleep 30'], ['error boom\n', 'print never']]
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': c} for c in cells] +
          [{'cell_type': 'markdown', 'metadata': {}, 'source': ['# Notes']}],
          'metadata': {'kernelspec': {'name': 'fake', 'language': 'kotlin', 'display_name': 'Fake Kotlin'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('k.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['k.ipynb'])
    b = a.buf

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))

    def run(i):
        b.move_to(b.cells()[i][1] + 1, 0)
        a.run_cells('one')
    try:
        check('jupyter: the cells of Kotlin are marked with its comments', b.lines[:3] == ['// %%', 'print hello', 'value 42'] and '// # Notes' in b.lines and
              b.comment_prefix == '//', b.lines)
        run(0)
        check('jupyter: a cell runs in the kernel', pump(a, lambda: a.kernels and not kernel().busy, 60) and out(0) == ['hello', '42'] and
              b.cells()[0][0]['execution_count'] == 1, (out(0), a.status_text))
        run(1)
        check('jupyter: the kernel asks', pump(a, lambda: a.popups, 20))
        typed(a, 'ann')
        keys(a, 'Enter')
        check('jupyter: the answer and a result in HTML', pump(a, lambda: not kernel().busy, 20) and out(1) == ['got ann', 'html'] and
              b.cells()[1][0]['outputs'][-1]['data']['text/html'] == ['<b>x</b>'], out(1))
        run(2)
        pump(a, lambda: False, 0.5)
        a.action_stop()
        check('jupyter: Stop interrupts the cell', pump(a, lambda: not kernel().busy, 15) and out(2) == ['KeyboardInterrupt'], out(2))
        run(3)
        check('jupyter: an error stops the cell', pump(a, lambda: not kernel().busy, 15) and out(3) == ['FakeError: boom'] and 'failed' in a.status_text, out(3))
        a.save_buffer(b)
        saved = json.loads(d.read('k.ipynb'))
        check('jupyter: saved with the results and the kernel', saved['metadata']['kernelspec']['name'] == 'fake' and
              saved['cells'][0]['source'] == ['print hello\n', 'value 42'] and saved['cells'][0]['outputs'][0]['text'] == ['hello\n'], saved['cells'][0])
        a.kernel_dialog()
        names = [i.label for i in a.popups[-1].items]
        check('jupyter: Notebook Kernel… lists the IDE\'s Python and the installed kernels', names[0].startswith('Python') and 'Fake Kotlin' in names, names)
        a.popups[-1].on_select(a.popups[-1].items[0])
        a.popups.clear()
        check('jupyter: back to Python: the marks become those of Python', b.lines[0] == '# %%' and b.language == 'python', b.lines[:3])
        proc = kernel().proc if a.kernels else None
        check('jupyter: the old kernel ends', proc is None or pump(a, lambda: proc.poll() is not None, 10))
    finally:
        a.stop_services()


def dying_kernel_test(j):
    """A kernel that ends at once is started again; one that always ends says why in the cell."""
    from tidea import notebook
    d = Dir()
    flag = d.path('died')
    fake = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fake_kernel.py')
    d.write('dying.py', ('import os, sys, runpy\nif not os.path.exists(%r):\n    open(%r, "w").write("x")\n    print("cannot bind", flush=True)\n'
                         '    sys.exit(3)\nrunpy.run_path(%r, run_name="__main__")\n' % (flag, flag, fake)).encode())
    j.write('kernels/dying/kernel.json', json.dumps({'argv': [sys.executable, d.path('dying.py'), '{connection_file}'], 'display_name': 'Dying',
                                                     'language': 'kotlin'}).encode())
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['print hello']}],
          'metadata': {'kernelspec': {'name': 'dying', 'language': 'kotlin'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('k.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['k.ipynb'])

    def out():
        return [line for o in a.buf.cells()[0][0]['outputs'] for line in notebook.output_text(o)]
    try:
        a.buf.move_to(1, 0)
        a.run_cells('one')
        k = next(iter(a.kernels.values()))
        check('jupyter: a kernel that ends at once is started again', pump(a, lambda: not k.busy, 30) and out() == ['hello'] and k.jk.starts == 2,
              (out(), k.jk.starts))
        j.write('kernels/dying/kernel.json', json.dumps({'argv': [sys.executable, '-c', 'print("boom: a module is missing"); raise SystemExit(1)',
                                                                  '{connection_file}'], 'display_name': 'Dying', 'language': 'kotlin'}).encode())
        a.restart_notebook()
        a.run_cells('one')
        check('jupyter: one that always ends says why', pump(a, lambda: not a.kernels or not next(iter(a.kernels.values())).busy, 30) and
              'boom: a module is missing' in out() and 'has ended' in a.status_text, (out(), a.status_text))
    finally:
        a.stop_services()


def ipykernel_test(spec):
    from tidea import notebook
    d = Dir()
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['import time\nprint(6 * 7)\n21 * 2']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['while True:\n    time.sleep(0.05)']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['name = input("who? ")\nname.upper()']}],
          'metadata': {'kernelspec': {'name': spec['name'], 'language': 'python', 'display_name': spec.get('display_name', '')}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('i.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['i.ipynb'])
    b = a.buf
    b.jupyter_spec = spec

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))
    try:
        b.move_to(1, 0)
        a.run_cells('one')
        check('ipykernel: a cell runs', pump(a, lambda: a.kernels and not kernel().busy, 120) and out(0) == ['42', '42'], (out(0), a.status_text,
              a.kernels and ''.join(kernel().jk.output[-10:])))
        b.move_to(b.cells()[1][1] + 1, 0)
        a.run_cells('one')
        pump(a, lambda: False, 1)
        a.action_stop()
        check('ipykernel: Stop interrupts it', pump(a, lambda: not kernel().busy, 20) and 'KeyboardInterrupt' in str(out(1)), out(1))
        b.move_to(b.cells()[2][1] + 1, 0)
        a.run_cells('one')
        check('ipykernel: input() asks', pump(a, lambda: a.popups, 30))
        typed(a, 'ann')
        keys(a, 'Enter')
        check('ipykernel: and gets the answer', pump(a, lambda: not kernel().busy, 20) and out(2)[-1] == "'ANN'", out(2))
    finally:
        a.stop_services()


def r_kernel_test(spec):
    from tidea import notebook
    d = Dir()
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['x <- 6 * 7\nprint(x)\nx + 1']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['stop("boom")']}],
          'metadata': {'kernelspec': {'name': spec['name'], 'language': 'R', 'display_name': 'R'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('r.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['r.ipynb'])
    b = a.buf

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))
    try:
        b.move_to(1, 0)
        a.run_cells('one')
        check('R: a cell runs in IRkernel', pump(a, lambda: a.kernels and not kernel().busy, 180) and '[1] 42' in out(0) and '[1] 43' in out(0),
              (out(0), a.status_text, a.kernels and ''.join(kernel().jk.output[-10:])))
        b.move_to(b.cells()[1][1] + 1, 0)
        a.run_cells('one')
        check('R: an error', pump(a, lambda: not kernel().busy, 60) and 'boom' in str(out(1)), out(1))
    finally:
        a.stop_services()


FAKE_OPENCODE = r"""#!%s
import json, os, sys, time
args, here = sys.argv[1:], os.getcwd()
def out(kind, **data):
    print(json.dumps({'type': kind, 'timestamp': int(time.time() * 1000), 'sessionID': 'ses_1', **data}), flush=True)
def tool(name, inp, **state):
    out('tool_use', part={'tool': name, 'state': {'status': 'completed', 'input': inp, **state}})
def put(name, text):
    os.makedirs(os.path.dirname(os.path.join(here, name)), exist_ok=True)
    open(os.path.join(here, name), 'w').write(text)
if args[:2] == ['session', 'list']:
    print(json.dumps([{'id': 'ses_9', 'title': 'Old talk', 'updated': 1000, 'directory': here},
                      {'id': 'ses_8', 'title': 'Elsewhere', 'updated': 1000, 'directory': '/'}]))
    sys.exit()
if args[:2] == ['session', 'export']:
    print(json.dumps({'messages': [{'type': 'user', 'text': 'hi\n\n<ide_instructions>x'}, {'type': 'idle'},
                                   {'type': 'assistant', 'content': [{'type': 'text', 'text': 'hello'}, {'type': 'tool'}]}]}))
    sys.exit()
prompt = sys.stdin.read()
json.dump({'args': args, 'prompt': prompt, 'config': os.environ.get('OPENCODE_CONFIG_CONTENT', '')}, open(os.environ['FAKE_LOG'], 'w'))
if prompt.startswith('old version'):
    sys.exit('Unknown argument: standalone')
if prompt.startswith('wait'):
    out('text', part={'text': 'thinking'})
    time.sleep(60)
if prompt.startswith('broken'):
    out('error', error={'type': 'unknown', 'message': 'No model'})
    sys.exit(1)
out('step_start', part={})
if prompt.startswith('edit'):
    out('text', part={'text': 'Let me look.'})
    put('a.txt', 'changed\n')
    tool('edit', {'path': 'a.txt', 'oldString': 'x', 'newString': 'y'})
    put('new/b.txt', 'b\n')
    tool('write', {'path': os.path.join(here, 'new', 'b.txt'), 'content': 'b'})
    if os.path.exists('gone.txt'):
        os.remove('gone.txt')
    put('out/c.txt', 'generated\n')
    tool('patch', {'patchText': '*** Begin Patch\n*** Delete File: gone.txt\n*** Update File: out/c.txt\n*** End Patch'})
    out('tool_use', part={'tool': 'shell', 'state': {'status': 'error', 'input': {'command': 'rm -rf /'}, 'error': 'Permission denied: shell'}})
    out('step_finish', part={'cost': 0.5})
    out('step_start', part={})
out('text', part={'text': 'Done.'})
"""


FAKE_CLAUDE = r"""#!%s
import json, os, sys
prompt = sys.stdin.read()
def out(**ev):
    print(json.dumps(ev), flush=True)
json.dump({'args': sys.argv[1:], 'prompt': prompt, 'key': os.environ.get('ANTHROPIC_API_KEY')}, open(os.environ['FAKE_LOG'], 'w'))
out(type='system', subtype='init', session_id='c1')
out(type='assistant', message={'content': [{'type': 'text', 'text': 'Hello'}]})
out(type='result', session_id='c1', total_cost_usd=0.1, result='Hello', permission_denials=[{'tool_name': 'Bash', 'tool_input': {'command': 'rm x'}}])
"""


FAKE_DOCKER = r"""#!/bin/sh
# runs "in the container" on this computer and keeps a list of the commands
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  container) test -e "$FAKE_DOCKER_LOG.made"; exit ;;
  run) touch "$FAKE_DOCKER_LOG.made"; exit ;;
  rm) rm -f "$FAKE_DOCKER_LOG.made"; exit ;;
  compose) shift
    while :; do                               # the command itself, after -p and -f (their paths are random names)
      case "$1" in -p|-f) shift 2 ;; *) break ;; esac
    done
    case "$1" in
      version) ;;
      config) echo '{"services": {"db": {"image": "x"}, "app": {"ports": [{"target": 80, "published": "80"}]}}}' ;;
      ps) cat "$FAKE_DOCKER_LOG.up" 2>/dev/null ;;
      up) echo abc123 > "$FAKE_DOCKER_LOG.up" ;;
    esac; exit 0 ;;
  exec) shift ;;
  *) exit 0 ;;
esac
while :; do
  case "$1" in
    -i|-t|-it) shift ;;
    -w) cd "$2" || exit 1; shift 2 ;;
    -u) shift 2 ;;
    -e) export "$2"; shift 2 ;;
    *) break ;;
  esac
done
shift
export IN_CONTAINER=yes
exec setsid -w "$@"
"""


DEBUGGED = (('python', 'dbg.py', 'x = 1\ny = x + 1\nprint("end", y)\n', 2), ('c', 'dbg.c', '#include <stdio.h>\nint main(void) {\n    int y = 2;\n    printf("end %d\\n", y);\n    return 0;\n}\n', 3),
            ('javascript', 'dbg.js', 'const x = 1;\nconst y = x + 1;\nconsole.log("end", y);\n', 2),
            ('java', 'Dbg.java', 'public class Dbg {\n  public static void main(String[] a) {\n    int y = 2;\n    System.out.println("end " + y);\n  }\n}\n', 3))


def debug_in_container(a, d, text, langs=('python', 'c', 'javascript')):
    for lang, name, source, row in DEBUGGED:
        tool = {'c': 'gdb', 'javascript': 'node'}.get(lang)
        if lang not in langs or (tool and not shutil.which(tool) and not a.there_is(tool)):
            continue
        d.write(name, source.encode())
        a.refresh_index(force=True)
        a.open_file(d.path(name))
        a.breakpoints.clear()
        a.toggle_breakpoint(row)
        a.action_debug()
        pump(a, lambda: a.popups or a.debug and a.debug.suspended, 60)
        if a.popups and a.popups[-1].title == 'Debugger':           # gdb is installed on request
            press(a, 'Install It')
        ok = pump(a, lambda: a.debug and a.debug.suspended, 180)
        check('%s is debugged there' % lang, ok and a.debug.location == (d.path(name), row) and
              {v.name: v.value.strip() for v in a.debug.vars}.get('y') == '2', (a.status_text, a.debug and (a.debug.state, a.debug.location, [(v.name, v.value) for v in a.debug.vars]),
                                                                            text()[-900:], a.build_console.snapshot()[-6:] if getattr(a, 'build_console', None) else ''))
        if a.debug:
            a.debug.resume()
            check('%s: it ends there' % lang, pump(a, lambda: a.debug.state == 'terminated' and 'end 2' in text(), 30), (a.debug.state, text()))
    a.breakpoints.clear()


FAKE_PYTEST = b"""import runpy
def main(args):
    path, name = args[-1].split('::')
    runpy.run_path(path)[name]()
"""


FAKE_PYTEST_RUN = b"""import glob, os, runpy, sys, traceback
from xml.sax.saxutils import quoteattr
if __name__ == '__main__':
    out = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))
    cases = []
    for path in sorted(glob.glob('test_*.py')):
        for name, fn in runpy.run_path(path).items():
            if name.startswith('test_') and callable(fn):
                try:
                    fn()
                    cases.append('<testcase classname="%s" name="%s"/>' % (path[:-3], name))
                except Exception:
                    cases.append('<testcase classname="%s" name="%s"><failure message=%s/></testcase>' % (path[:-3], name, quoteattr(traceback.format_exc())))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, 'w').write('<testsuite>%s</testsuite>' % ''.join(cases))
"""


FAKE_JUNIT = {
    'org/junit/jupiter/api/Test.java': 'package org.junit.jupiter.api; import java.lang.annotation.*; @Retention(RetentionPolicy.RUNTIME) public @interface Test { }',
    'Launch.java': """public class Launch { public static void main(String[] a) throws Exception {
        String cp = "", sel = "";
        for (int i = 0; i < a.length; i++) { if (a[i].equals("--class-path")) cp = a[i + 1]; if (a[i].equals("--select-method")) sel = a[i + 1]; }
        java.util.List<java.net.URL> urls = new java.util.ArrayList<>();
        for (String p : cp.split(java.io.File.pathSeparator)) urls.add(new java.io.File(p).toURI().toURL());
        Class<?> c = new java.net.URLClassLoader(urls.toArray(new java.net.URL[0])).loadClass(sel.split("#")[0]);
        java.lang.reflect.Method m = c.getDeclaredMethod(sel.split("#")[1]); m.setAccessible(true);
        var k = c.getDeclaredConstructor(); k.setAccessible(true); m.invoke(k.newInstance()); } }""",
}


def junit_debug_test():
    import zipfile
    from tidea.javatools import javac_cmd
    lib, d = Dir(), Dir()
    for name, text in FAKE_JUNIT.items():
        lib.write(name, text.encode())
    r = subprocess.run(javac_cmd() + ['-nowarn', '-d', lib.path('out')] + [lib.path(n) for n in FAKE_JUNIT], capture_output=True, text=True)
    os.makedirs(d.path('lib'))
    with zipfile.ZipFile(d.path('lib/junit-platform-console-standalone.jar'), 'w') as z:
        z.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nMain-Class: Launch\n')
        for base, _, files in os.walk(lib.path('out')):
            for f in files:
                z.write(os.path.join(base, f), os.path.relpath(os.path.join(base, f), lib.path('out')).replace(os.sep, '/'))
    d.write('src/CalcTest.java', b'import org.junit.jupiter.api.Test;\npublic class CalcTest {\n    @Test\n    void one() { System.out.println("ONE"); }\n    @Test\n    void two() {\n'
            b'        int y = 2;\n        System.out.println("y=" + y);\n    }\n}\n')
    a = make_app(d.root, ['src/CalcTest.java'], services=True)
    a.refresh_index(force=True)
    a.toggle_breakpoint(7)
    a.buf.move_to(7, 0)
    a.action_debug()
    ok = pump(a, lambda: a.debug and a.debug.suspended, 90)
    check('java: one test stops at its breakpoint', ok and a.debug.location == (d.path('src/CalcTest.java'), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
          (r.stderr[-300:], a.status_text, a.run_console.snapshot()[-8:], a.build_console.snapshot()[-8:]))
    if a.debug:
        a.debug.resume()
        pump(a, lambda: a.debug.state == 'terminated', 30)
    a.stop_services()


POM = """<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion><groupId>t</groupId><artifactId>t</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.10.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>
"""


GRADLE = """plugins { id 'java' }
repositories { mavenCentral() }
dependencies { testImplementation 'org.junit.jupiter:junit-jupiter:5.10.2'
    testRuntimeOnly 'org.junit.platform:junit-platform-launcher' }
test { useJUnitPlatform() }
"""


def build_tool_debug_tests():
    for tool, name, text in (('mvn', 'pom.xml', POM), ('gradle', 'build.gradle', GRADLE)):
        if not os.environ.get('CI') or not shutil.which(tool) or sys.platform != 'linux':        # they download JUnit
            print('  skip  debugging a test with %s: not installed, or not on a CI machine' % tool)
            continue
        d = Dir()
        d.write(name, text.encode())
        path = 'src/test/java/CalcTest.java'
        d.write(path, b'import org.junit.jupiter.api.Test;\nclass CalcTest {\n    @Test\n    void one() { }\n    @Test\n    void two() {\n        int y = 2;\n'
                b'        System.out.println("y=" + y);\n    }\n}\n')
        a = make_app(d.root, [path], services=True)
        a.toggle_breakpoint(7)
        a.buf.move_to(7, 0)
        for pause in (20, 60, 120, 0):
            a.action_debug()
            ok = pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), 300) and a.debug.suspended
            if ok or not re.search('Too Many Requests|status code:? (429|50[0234])|Could not (transfer|GET|HEAD)|timed out', str(a.run_console.snapshot())):
                break
            print('  (Maven Central does not answer; trying again in %d s)' % pause, flush=True)
            time.sleep(pause)
        check('%s: one test stops at its breakpoint' % tool, ok and a.debug.location == (d.path(path), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
              (a.status_text, a.debug and (a.debug.state, a.debug.location), a.run_console.snapshot()[-15:]))
        if a.debug:
            a.debug.resume()
            check('%s: it ends' % tool, pump(a, lambda: a.debug.state == 'terminated', 90), a.debug.state)
        a.stop_services()


FAKE_SSH = r"""#!/bin/sh
# the "server" is another folder of this computer; sshfs is replaced by copying before and after
tty=no
while :; do case "$1" in -o) shift 2 ;; -q) shift ;; -tt) tty=yes; shift ;; *) break ;; esac; done
echo "$*" >> "$FAKE_SSH_LOG"
cp -au "$FAKE_MOUNT/." "$FAKE_SERVER/" 2>/dev/null
export IN_SSH=yes HOME="$FAKE_HOME"
[ $tty = yes ] && exec script -qec "$2" /dev/null
setsid -w sh -c "$2"
rc=$?
cp -au "$FAKE_SERVER/." "$FAKE_MOUNT/" 2>/dev/null
exit $rc
"""

FAKE_DOCKER_PS = "#!/usr/bin/env python3\nimport sys, json, time, os, subprocess\na = sys.argv[1:]\nlog = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calls.log')\nopen(log, 'a').write(' '.join(a) + '\\n')\nstate = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state.json')\nst = json.load(open(state)) if os.path.exists(state) else {'web': 'running', 'db': 'running', 'old': 'exited'}\ndef save(): json.dump(st, open(state, 'w'))\nC = {'web': ('nginx:1.27', 'shop', 'web', '0.0.0.0:8080->80/tcp, 0.0.0.0:5005->5005/tcp'), 'db': ('postgres:16', 'shop', 'db', ''), 'old': ('alpine', '', '', '')}\nif a[:2] == ['ps', '-a']:\n    for n, (img, proj, svc, ports) in C.items():\n        if n not in st: continue\n        up = st[n] == 'running'\n        labels = 'com.docker.compose.project=%s,com.docker.compose.service=%s' % (proj, svc) if proj else ''\n        print(json.dumps({'ID': n[:3] + '123', 'Names': 'shop-%s-1' % n if proj else n, 'Image': img, 'State': st[n], 'Status': 'Up 3 hours' if up else 'Exited (0) 2 days ago',\n                          'Ports': ports if up else '', 'Labels': labels}))\nelif a[0] == 'logs' or (a[0] == 'compose' and 'logs' in a):\n    for i in range(3):\n        print('2026-12-05 10:00:0%d INFO hello %d' % (i, i), flush=True)\n    print('2026-12-05 10:00:09 ERROR on stderr', file=sys.stderr, flush=True)\n    time.sleep(120)\nelif a[0] in ('stop', 'start', 'restart', 'rm'):\n    key = {'web123': 'web', 'db123': 'db', 'old123': 'old'}.get(a[-1], a[-1])\n    if key not in st: print('Error: No such container: %s' % a[-1], file=sys.stderr); sys.exit(1)\n    if a[0] == 'rm': del st[key]\n    else: st[key] = 'exited' if a[0] == 'stop' else 'running'\n    save(); print(a[-1])\nelif a[0] == 'exec':\n    os.execvp('sh', ['sh'])\nelif a[0] == 'inspect':\n    print('172.17.0.5 ')\nelif a[0] == 'compose':\n    print('compose ran', ' '.join(a), flush=True)\nelif a[0] == 'stats':\n    print(json.dumps({'Name': 'shop-web-1', 'ID': 'web123', 'CPUPerc': '12.50%', 'MemUsage': '48.2MiB / 7.6GiB'}))\nelif a[0] == 'images':\n    imgs = st.get('images', ['nginx:1.27', 'postgres:16'])\n    for i in imgs: print(json.dumps({'Repository': i.split(':')[0], 'Tag': i.split(':')[1], 'ID': 'sha256:' + str(abs(hash(i)))[:12], 'Size': '187MB', 'CreatedSince': '2 weeks ago'}))\nelif a[0] == 'rmi':\n    imgs = st.get('images', ['nginx:1.27', 'postgres:16'])\n    imgs.remove(a[1]); st['images'] = imgs; save(); print('Untagged:', a[1])\nelif a[:2] == ['volume', 'ls']:\n    for v in st.get('volumes', ['shop_data', 'cache']): print(json.dumps({'Name': v, 'Driver': 'local'}))\nelif a[:2] == ['volume', 'rm']:\n    vs = st.get('volumes', ['shop_data', 'cache']); vs.remove(a[2]); st['volumes'] = vs; save(); print(a[2])\nelif a[:2] == ['network', 'ls']:\n    for n in ('bridge', 'host', 'shop_default'): print(json.dumps({'Name': n, 'Driver': 'bridge', 'ID': n[:4] + 'abcdef01'}))\nelif a[:2] == ['network', 'rm']:\n    print('Error response from daemon: %s is a pre-defined network and cannot be removed' % a[2], file=sys.stderr); sys.exit(1)\nelif a[0] == 'run':\n    st['made'] = a; save(); print('f00dcafe1234')\n"

FAKE_KUBECTL = '#!/usr/bin/env python3\nimport sys, json, time, os, socket\na = sys.argv[1:]\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), \'calls.log\'), \'a\').write(\'kubectl \' + \' \'.join(a) + \'\\n\')\nif a[:2] == [\'config\', \'current-context\']:\n    print(\'kind-dev\')\nelif a[:2] == [\'get\', \'pods\']:\n    pod = lambda n, phase, ready, rc, waiting=None: {\'metadata\': {\'name\': n, \'namespace\': \'default\'}, \'spec\': {\'containers\': [{\'name\': \'app\'}]},\n        \'status\': {\'phase\': phase, \'containerStatuses\': [{\'name\': \'app\', \'ready\': ready, \'restartCount\': rc, \'state\': {\'waiting\': {\'reason\': waiting}} if waiting else {\'running\': {}}}]}}\n    print(json.dumps({\'items\': [pod(\'api-7d9f\', \'Running\', True, 0), pod(\'worker-1\', \'Running\', False, 7, \'CrashLoopBackOff\')]}))\nelif a[0] == \'logs\':\n    print(\'api line 1\', flush=True); time.sleep(120)\nelif a[0] == \'port-forward\':\n    local, inner = a[-1].split(\':\')\n    s = socket.socket(); s.bind((\'127.0.0.1\', int(local or 0))); s.listen(1)\n    print(\'Forwarding from 127.0.0.1:%d -> %s\' % (s.getsockname()[1], inner), flush=True)\n    time.sleep(120)\nelif a[0] == \'delete\':\n    print(\'pod "%s" deleted\' % a[2])\nelif a[0] == \'exec\':\n    os.execvp(\'sh\', [\'sh\'])\nelif a[:2] == [\'top\', \'pods\']:\n    print(\'api-7d9f   3m   41Mi\')\n'


REC_C = b"""#include <stdio.h>
int total = 0;
int add(int a, int b) {
    int s = a + b;
    total += s;
    return s;
}
int main(void) {
    int x = 1;
    for (int i = 0; i < 3; i++) {
        x = add(x, i);
    }
    printf("x=%d total=%d\\n", x, total);
    return 0;
}
"""


def rr_test():
    from tidea.debugmore import rr_ready
    why = rr_ready()
    if why is None:
        r = subprocess.run(['rr', 'record', '-o', os.path.join(HOME, 'rr-check'), 'true'], capture_output=True, text=True)
        if r.returncode:
            why = 'rr cannot record on this machine: %s' % (r.stderr.strip().splitlines() or ['?'])[-1]
    if why:
        print('  skip  %s' % why)
        return
    d = Dir()
    d.write('rec.c', REC_C)
    a = make_app(d.root, ['rec.c'])

    def st():
        s = a.debug
        return (s.state, s.location and s.location[1] + 1, s.reason, s.desc) if s else None

    def stopped(secs=60):
        return pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), secs) and a.debug.suspended
    try:
        a.toggle_breakpoint(4)
        a.debug_with_rr()
        check('rr: the recording is replayed and stops at the breakpoint', stopped(120) and st()[1] == 5 and a.debug.reversible,
              (st(), a.status_text, ''.join(t for line in a.run_console.snapshot() for _, t in line)[-500:]))
        out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('rr: the program ran while it was recorded', 'x=4 total=7' in out, out[-400:])
        a.debug.resume()
        check('rr: the next call', stopped() and st()[1] == 5 and {v.name: v.value for v in a.debug.vars}.get('b') == '1', st())
        a.step_back('continue')
        check('rr: back to the first call', stopped() and st()[1] == 5 and {v.name: v.value for v in a.debug.vars}.get('b') == '0', st())
        a.toggle_breakpoint(4)
        a.debug.resume()
        check('rr: the end of the recording', stopped() and 'end of the recording' in st()[3], st())
        a.step_back('over')
        check('rr: and back from there', stopped(), st())
    finally:
        a.stop_services()


class PtyClient:
    """A program in a terminal of its own (Linux, macOS), as a user would start it."""

    def __init__(self, argv, env, rows=30, cols=110):
        import fcntl
        import pty
        import termios
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
        self.out = b''
    def pump(self, secs=0.3):
        import select
        end = time.time() + secs
        while time.time() < end:
            if select.select([self.fd], [], [], 0.1)[0]:
                try: self.out += os.read(self.fd, 65536)
                except OSError: return False
        return True
    def text(self):
        return re.sub(r'\x1b\[[0-9;?<>]*[A-Za-z~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]', '', self.out.decode('utf-8', 'replace'))
    def wait_for(self, s, secs=20):
        end = time.time() + secs
        while time.time() < end:
            if s in self.text(): return True
            if not self.pump(0.3): break
        return s in self.text()
    def send(self, b): os.write(self.fd, b)
    def clear(self): self.out = b''
    def close(self, hangup=True):
        import signal
        if hangup:
            try: os.kill(self.pid, signal.SIGHUP)
            except OSError: pass
        try: os.close(self.fd)
        except OSError: pass
        try: os.waitpid(self.pid, 0)
        except OSError: pass


def pump_until(cond, secs):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


FAKE_SSH_COPY = """import os, sys
args = sys.argv[1:]
i = 0
while i < len(args) and args[i].startswith('-'):
    i += 2 if args[i] in ('-o', '-p', '-i', '-F', '-l') else 1
os.execvp('sh', ['sh', '-c', ' '.join(args[i + 1:])])
"""


LOGPOINT_PROGRAMS = {
    'python': ('p.py', b'def sq(v):\n    return v * v\n\ndef add(a, b):\n    return a + b\n\ntotal = 0\nfor i in range(3):\n    total = add(sq(i), sq(2))\nprint("total", total)\n', 8),
    'javascript': ('n.js', b'function sq(v) { return v * v; }\nfunction add(a, b) {\n  return a + b;\n}\nlet total = 0;\nfor (let i = 0; i < 3; i++) {\n'
                   b'  total = add(sq(i), sq(2));\n}\nconsole.log("total", total);\n', 6),
    'c': ('c.c', b'#include <stdio.h>\nint sq(int v) { return v * v; }\nint add(int a, int b) {\n    return a + b;\n}\nint main(void) {\n    int total = 0;\n'
          b'    for (int i = 0; i < 3; i++) {\n        total = add(sq(i), sq(2));\n    }\n    printf("total %d\\n", total);\n    return 0;\n}\n', 8),
    'java': ('src/Main.java', b'public class Main {\n    static int sq(int v) { return v * v; }\n    static int add(int a, int b) {\n        return a + b;\n    }\n'
             b'    public static void main(String[] args) {\n        int total = 0;\n        for (int i = 0; i < 3; i++) {\n            total = add(sq(i), sq(2));\n'
             b'        }\n        System.out.println("total " + total);\n    }\n}\n', 8),
}


def show_ignored_errors():
    """The errors the IDE went on after during the tests (errlog.note): each could be a feature that did nothing."""
    from tidea import errlog
    try:
        with open(errlog.path(), encoding='utf-8') as f:
            entries = f.read().split('\n\n')
    except OSError:
        return
    ignored = [e.strip() for e in entries if ' Ignored' in e.split('\n', 1)[0] and '/tests/' not in e.replace('\\', '/')]   # not the ones the tests make
    if ignored:
        print('Errors the IDE went on after (%s):' % errlog.path())
        for e in ignored:
            lines = e.split('\n')
            print('  %s\n      %s' % (lines[0][20:], lines[-1]))


# what the test modules take from here
__all__ = ['Buffer', 'Dir', 'FAILS', 'FAKE_CLAUDE', 'FAKE_DOCKER', 'FAKE_DOCKER_PS', 'FAKE_KUBECTL', 'FAKE_OPENCODE',
           'FAKE_PYTEST', 'FAKE_PYTEST_RUN', 'FAKE_SSH', 'FAKE_SSH_COPY', 'HOME', 'LOGPOINT_PROGRAMS', 'PtyClient', 'REC_C',
           'VIM', 'build_text', 'build_tool_debug_tests', 'check', 'debug_in_container', 'dying_kernel_test', 'fake_kernel_test',
           'idle', 'ipykernel_test', 'json', 'junit_debug_test', 'keys', 'make_app', 'os', 'press', 'pump', 'pump_until',
           'r_kernel_test', 'random', 're', 'rr_test', 'screen_text', 'show_ignored_errors', 'shutil', 'stat', 'struct',
           'subprocess', 'sys', 'tempfile', 'textfile', 'time', 'typed']
