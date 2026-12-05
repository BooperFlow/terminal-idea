"""Debugging programs that are already running: attaching to a process, and replacing the code of Java classes."""
import base64
import io
import json
import os
import queue
import re
import shutil
import subprocess
import threading

from . import buildsys, debugplace
from .debugger import DebugError, DebugSession, GdbBackend, JavaBackend, PtyProgram, PythonBackend, elsewhere
from .debugx import NodeBackend
from .javatools import Console, helper_dir, java_bin
from .osdep import WINDOWS, popen_group_kwargs
from .widgets import Field, InputDialog, ListItem, ListPopup

# one line per process of the user: number, program, arguments (tabs between them)
PROCESSES = r'''if [ -d /proc/self ]; then
for p in /proc/[0-9]*; do e=$(readlink $p/exe 2>/dev/null) && [ -n "$e" ] && printf '%s\t%s\t%s\n' "${p#/proc/}" "$e" "$(tr '\0\n' '\t ' < $p/cmdline 2>/dev/null)"; done
else ps -xww -o pid= -o args= | sed 's/^ *\([0-9]*\)  *\([^ ]*\)/\1	\2	\2/'; fi'''
WINDOWS_PROCESSES = ('[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process | Where-Object ExecutablePath | '
                     'ForEach-Object { "{0}`t{1}`t{2}" -f $_.ProcessId, $_.ExecutablePath, $_.CommandLine }')
# Python: its code must not run while the interpreter is in the middle of something. With the GIL it waits for a safe moment, without it the thread sleeps
PYTHON_ATTACH = '''set confirm off
thread 1
if ((int(*)(void))PyGILState_Check)()
call ((int(*)(void*,const char*))Py_AddPendingCall)((void*)&PyRun_SimpleString, "{code}")
else
set $gil = ((int(*)(void))PyGILState_Ensure)()
call ((int(*)(const char*))PyRun_SimpleString)("{code}")
call ((void(*)(int))PyGILState_Release)($gil)
end
'''
NODE_URL = '''const pid=%d,port=%d;if(pid&&!port)process._debugProcess(pid);let n=0;(function ask(){
require("http").get({host:%s,port:port||9229,path:"/json/list"},r=>{let s="";r.on("data",d=>s+=d);r.on("end",()=>{console.log(JSON.parse(s)[0].webSocketDebuggerUrl)})})
.on("error",e=>{if(++n<30)setTimeout(ask,100);else{console.error(e.message);process.exit(1)}})})()'''


class AttachedProgram(PtyProgram):
    """A program the IDE has not started: no console, and Stop leaves it running."""

    def __init__(self, app, console, on_exit, detach):
        self.app, self.console, self.on_exit, self.detach = app, console, on_exit, detach
        self.exit_code = self.gdb = None
        self.slave_name = None

    def finished(self, code):
        if self.exit_code is None:
            self.exit_code = code
            self.console.write('\nThe debugger is disconnected\n', 'sys')
            self.app.post(lambda: self.on_exit and self.on_exit(self))

    def send(self, text):
        pass

    def close_stdin(self):
        pass

    def stop(self):
        if self.exit_code is None:
            try:
                self.detach()
            except (DebugError, OSError, AttributeError):          # not connected yet
                pass
            self.finished(0)


class Live:
    program = None
    cancelled = False

    def stop(self):
        self.cancelled = True               # it may still be connecting
        if self.program:
            self.program.stop()


class JavaLive(Live, JavaBackend):
    booted = False

    def attach(self, console, on_exit):
        self.program = AttachedProgram(self.app, console, on_exit, lambda: self._req('DETACH', timeout=3))
        there = elsewhere(self.app)
        cmd = debugplace.java_helper(self.app, helper_dir()) if there else [java_bin(), '-XX:+UseSerialGC', '-cp', helper_dir(), 'IdeaDebugger']
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **popen_group_kwargs())
        from .debugger import _LineChannel
        self.chan = _LineChannel(self.proc, self._event, self._parse)
        self._req('ATTACH', self.rc['host'], str(self.rc['port']))
        self._event(['STARTED'])
        return self.program

    def _event(self, f):
        if f[0] == 'STARTED':
            if self.booted:                 # it waited for the debugger: the same event comes from it too
                return
            self.booted = True
        if f[0] == 'TERMINATED':
            self.program.finished(0)
        super()._event(f)


class PythonLive(Live, PythonBackend):
    def attach(self, console, on_exit):
        self.program = AttachedProgram(self.app, console, on_exit, lambda: self.wfile and self._req('detach', timeout=3))
        if elsewhere(self.app):
            relay, port, helper = debugplace.python_relay(self.app, self.HELPER)
            self.wfile, rfile = io.TextIOWrapper(relay.stdin, encoding='utf-8'), io.TextIOWrapper(relay.stdout, encoding='utf-8')
        else:
            import socket
            srv = socket.socket()
            srv.bind(('127.0.0.1', 0))
            srv.listen(1)
            srv.settimeout(20)
            port, helper = srv.getsockname()[1], self.HELPER
        start = 'exec(compile(open(%r, encoding="utf-8").read(), %r, "exec"), {"__name__": "tidea_live", "__file__": %r, "PORT": %d})' % (helper, helper, helper, port)
        code = "exec(bytes.fromhex('%s').decode())" % start.encode().hex()           # nothing in it needs quoting
        script = os.path.join(self.app.project.cfg_dir, 'attach.gdb')
        os.makedirs(os.path.dirname(script), exist_ok=True)
        with open(script, 'w') as f:
            f.write(PYTHON_ATTACH.format(code=code))
        try:
            place = script
            if elsewhere(self.app):
                debugplace.copy(self.app, [script])
                place = debugplace.FOLDER + '/attach.gdb'
            r = subprocess.run(self.app.place_command(['gdb', '-q', '-nx', '-batch', '-p', str(self.rc['pid']), '-x', place], None),
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        except subprocess.TimeoutExpired:
            raise DebugError('gdb did not answer')
        finally:
            os.remove(script)
        out = (r.stdout + r.stderr).decode('utf-8', 'replace')
        if 'No symbol "PyGILState' in out or 'ptrace' in out or r.returncode:
            raise DebugError(explain(out))
        if not elsewhere(self.app):
            try:
                conn, _ = srv.accept()
            except OSError:
                raise DebugError('the program does not answer: its main thread is busy')
            finally:
                srv.close()
            conn.settimeout(None)
            self.wfile, rfile = conn.makefile('w', encoding='utf-8'), conn.makefile('r', encoding='utf-8')

        def read():
            self._read(rfile)
            self.program.finished(0)
        threading.Thread(target=read, daemon=True).start()
        return self.program


class GdbLive(Live, GdbBackend):
    attached = False

    def attach(self, console, on_exit):
        if not elsewhere(self.app) and not shutil.which('gdb'):
            raise DebugError('gdb is not installed')
        self.program = AttachedProgram(self.app, console, on_exit, self._detach)
        self.done, self.first_stop = queue.Queue(), threading.Event()
        self._start(self.app.place_command(['gdb', '--interpreter=mi3', '-q', '-nx'], None), None, None)
        try:
            error = self.done.get(timeout=60)
        except queue.Empty:
            error = 'gdb did not answer'
        if error:
            self.close()
            raise DebugError(explain(error))
        return self.program

    def terminal_options(self):
        return ()

    def begin(self):
        try:
            self._req('-target-attach %d' % self.rc['pid'], timeout=50)
            self.first_stop.wait(10)                            # gdb reports it after its answer
            for path, row in list(self.bp_numbers):             # now the program is known
                cond = self.app.breakpoints.get(path, {}).get(row)
                self.set_breakpoint(path, row, cond)
            self.attached = True
            self._req('-exec-continue')
            self.done.put('')
        except DebugError as e:
            self.done.put(str(e))

    def _stopped(self, res):
        if self.attached:
            super()._stopped(res)
        self.first_stop.set()                                   # the stop of attaching itself is not shown

    def _detach(self):
        if not self.session.suspended:
            self.attached = False
            self._req('-exec-interrupt --all', timeout=3)
        for command in ('-break-delete', '-target-detach', '-gdb-exit'):
            for _ in range(20):
                try:
                    self._req(command, timeout=3)
                    break
                except DebugError as e:
                    if 'running' not in str(e):
                        break
                    threading.Event().wait(0.1)


class NodeLive(Live, NodeBackend):
    started = True

    def attach(self, console, on_exit):
        self.program = AttachedProgram(self.app, console, on_exit, self._detach)
        self.started = True
        pid, port = self.rc.get('pid', 0), self.rc.get('port', 0)
        node = 'node' if elsewhere(self.app) else shutil.which('node') or shutil.which('nodejs')
        if not node:
            raise DebugError('Node.js is not installed')
        try:
            r = subprocess.run(self.app.place_command([node, '-e', NODE_URL % (pid, port, json.dumps(self.rc.get('host', '127.0.0.1')))], None),
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        except subprocess.TimeoutExpired:
            raise DebugError('Node.js did not answer')
        url = r.stdout.decode('utf-8', 'replace').strip().split('\n')[-1]
        if not url.startswith('ws://'):
            raise DebugError(r.stderr.decode('utf-8', 'replace').strip()[-200:] or 'Node.js did not answer')
        self._attach(url)
        if not self.ws:
            raise DebugError('Node.js did not answer')
        if pid and self._req('Runtime.evaluate', expression='process.pid').get('result', {}).get('value') != pid:
            self.ws.close()
            raise DebugError('another program uses port 9229')
        return self.program

    def _reader(self):
        super()._reader()
        self.program.finished(0)

    def _detach(self):
        if self.ws:
            self._safe('Debugger.disable')
            self.ws.close()


BACKENDS = {'java': JavaLive, 'python': PythonLive, 'javascript': NodeLive}


def explain(error):
    if 'No symbol "PyGILState' in error:
        return 'this Python has no symbols'
    if 'ptrace' in error or 'not permitted' in error:
        return 'the system does not allow it: sudo sysctl kernel.yama.ptrace_scope=0'
    return error.strip()[-200:]


def program_kind(pid, exe, args, roots):
    """The way to debug a process: {'lang', 'pid', …}, or None when it is not a program of the user."""
    name = re.sub(r'\.exe$', '', os.path.basename(exe.replace('\\', '/') if WINDOWS else exe).lower())
    line = ' '.join(args)
    if name in ('java', 'javaw'):
        m = re.search(r'jdwp=\S*address=(?:([\w.*-]+):)?(\d+)', line)
        return {'lang': 'java', 'pid': pid, 'host': '127.0.0.1', 'port': int(m.group(2)) if m else 0}
    if re.fullmatch(r'python[\d.]*w?|pypy[\d.]*', name):
        return {'lang': 'python', 'pid': pid}
    if name in ('node', 'nodejs'):
        m = re.search(r'--inspect(?:-brk)?=(?:[\w.]+:)?(\d+)', line)
        return {'lang': 'javascript', 'pid': pid, 'port': int(m.group(1)) if m else 0}
    return {'lang': 'cpp', 'pid': pid} if any(exe.startswith(r.rstrip('/\\') + ('\\' if WINDOWS else '/')) for r in roots) else None


class LiveDebugMixin:
    def processes(self):
        """[(what is shown, how to debug it)]; programs of the project come first."""
        here = not self.container and not self.remote()
        cmd = ['powershell', '-NoProfile', '-Command', WINDOWS_PROCESSES] if WINDOWS else self.place_command(['sh', '-c', PROCESSES], None)
        out = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=30).stdout.decode('utf-8', 'replace')
        root = self.there(self.project.root)
        res = []
        for line in out.splitlines():
            f = line.rstrip('\t').split('\t')
            if len(f) < 3 or not f[0].isdigit() or here and int(f[0]) == os.getpid():
                continue
            how = program_kind(int(f[0]), f[1], f[2:], [root] + ([os.path.expanduser('~')] if here else []))
            if how:
                shown = ' '.join([os.path.basename(f[2])] + f[3:]).replace(root + '/', '')
                res.append((root not in line, -int(f[0]), shown, how))
        return [(shown, how) for _, _, shown, how in sorted(res, key=lambda x: x[:2])]

    def attach_dialog(self):
        if not self.project:
            return
        self.build_here = False
        self.status('Looking for running programs…')

        def work():
            try:
                found = self.processes()
            except (OSError, subprocess.TimeoutExpired):
                found = []
            self.post(lambda: show(found))

        def show(found):
            names = {'java': 'Java', 'python': 'Python', 'javascript': 'Node.js', 'cpp': 'C, C++, Rust, Go'}
            items = [ListItem(shown[:90], '%s, %d' % (names[how['lang']], how['pid']), how, 'run') for shown, how in found]
            items.append(ListItem('Another computer…', 'Java or Node.js by its address', None, 'action'))
            self.status('')
            self.popups.append(ListPopup('Attach to Process', items, lambda it: self.attach_to(it.value) if it.value else self.attach_address(), width=110))
        threading.Thread(target=work, daemon=True).start()

    def attach_address(self):
        def ok(vals):
            m = re.fullmatch(r'(?:([\w.-]+):)?(\d+)', vals[1].strip())
            if not m:
                return 'Type an address like host:5005'
            self.attach_to({'lang': 'java' if vals[0] == 'Java' else 'javascript', 'host': m.group(1) or '127.0.0.1', 'port': int(m.group(2))})
            return None
        self.popups.append(InputDialog('Attach to Process', [Field('Program:', choices=['Java', 'Node.js']), Field('Address (host:port):', 'localhost:5005')], ok, width=72,
                                       hint='Java: -agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=*:5005 · Node.js: --inspect=0.0.0.0:9229'))

    def attach_to(self, how):
        lang = how['lang']
        if lang == 'java' and not how['port']:
            self.status('Start this program with -agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=5005', error=True)
            return
        if lang == 'python' and (WINDOWS or not (self.there_is('gdb') if elsewhere(self) else shutil.which('gdb'))):
            self.status('Attaching to Python needs gdb and Linux', error=True)
            return
        if self.debug and self.debug.active:
            self.debug.stop()
        rc = dict(how, name='%s %s' % (lang, how.get('pid') or '%s:%d' % (how.get('host'), how['port'])), file='')
        backend = BACKENDS.get(lang, GdbLive)(self, rc)
        self.bp_hits = {}
        self.run_console, self.run_input, self.run_scroll = Console(), '', 0
        self.run_console.write('Attaching to %s\n' % rc['name'], 'sys')
        session = self.debug = DebugSession(self, backend)
        session.pane = 'console'
        console = self.run_console
        self.show_bottom('Debug', focus=False)

        def exited(prog):
            if self.debug is session:
                session.on_terminated()

        def work():
            try:
                program = backend.attach(console, exited)
            except (DebugError, OSError, RuntimeError) as e:
                error = str(e)
                self.post(lambda: failed(error))
                return
            self.post(lambda: ready(program))

        def failed(error):
            session.on_terminated()
            if self.debug is session:
                self.status('Cannot attach: %s' % error, error=True)
                console.write('%s\n' % error, 'err')

        def ready(program):
            if self.debug is not session or backend.cancelled:
                program.exit_code = None                # stopped while it was connecting: now it can be disconnected
                program.stop()
                return
            self.run_session = program
            if session.state == 'starting':
                session.state = 'running'
            self.status('Attached — breakpoints work now; Ctrl+F2 disconnects, the program goes on')
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ new code in a running Java program
    def action_build(self, then=None):
        if then is None and self.debug and self.debug.active and type(self.debug.backend) in (JavaBackend, JavaLive):
            self.reload_classes()
            return None
        return super().action_build(then)

    def reload_classes(self):
        """Compile next to the classes the program runs from, then replace the ones that differ."""
        if self.build_running or not self.builder:
            return
        self.save_all(quiet=True)
        self.build_running = True
        self.status('Building…')
        out, session = os.path.join(self.project.root, 'out', 'reload'), self.debug
        self.builder.build(lambda ok, diags, ms, err: self.java_built(ok, diags, ms, err, lambda: self.replace_classes(session, out)), out)

    def replace_classes(self, session, out):
        homes = [d for d in self.project.run_classpath().split(os.pathsep) if os.path.isdir(d)]
        if buildsys.detect(self.project.root) in ('maven', 'gradle'):
            homes.sort(key=lambda d: d == self.project.out_dir)
        changed = {}
        for folder, _, files in os.walk(out):
            for f in files:
                if f.endswith('.class'):
                    rel = os.path.relpath(os.path.join(folder, f), out)
                    home = next((d for d in homes if os.path.isfile(os.path.join(d, rel))), None)
                    new = read(os.path.join(out, rel))
                    if not home or read(os.path.join(home, rel)) != new:
                        changed[rel] = (home or next(iter(homes), self.project.out_dir), new)
        if not changed:
            self.status('The running program has this code already')
            return

        def work():
            rows = [x for rel, (_, data) in changed.items() for x in (rel[:-6].replace(os.sep, '.'), base64.b64encode(data).decode())]
            try:
                for rel, (home, data) in changed.items():            # classes that are not loaded yet come from here
                    if not os.path.exists(os.path.join(home, rel)):
                        write(os.path.join(home, rel), data)
                n = int(session.backend._req('REDEFINE', *rows, timeout=60)[0][1])
                for rel, (home, data) in changed.items():
                    write(os.path.join(home, rel), data)
                error = ''
            except (DebugError, OSError) as e:
                n, error = 0, str(e)
            self.post(lambda: done(n, error))

        def done(n, error):
            if 'SCHEMA' in error:
                self.status('Only changes inside methods reach a running program: start it again (Ctrl+F5)', error=True)
            elif error:
                self.status('The code was not replaced: %s' % error, error=True)
            else:
                self.status('The running program has the new code (%d classes); calls that have begun end with the old one' % n)
        threading.Thread(target=work, daemon=True).start()

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'Run':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Debug')
                items[at + 1:at + 1] = [('Attach to Process…', '', self.attach_dialog), ('Replace Code While Debugging (Java)', 'Ctrl+F9', self.replace_code)]
        return menus

    def replace_code(self):
        if self.debug and self.debug.active and type(self.debug.backend) in (JavaBackend, JavaLive):
            self.reload_classes()
        else:
            self.status('Start a Java program with the debugger first (Shift+F9)')


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)
