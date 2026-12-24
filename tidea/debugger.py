"""Debugger: language-neutral session state + backends (Java/JDI, Python/bdb, C/C++/gdb MI)."""
import codecs
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

from . import javaparse
from .javatools import RunSession, java_bin, helper_dir
from .osdep import WINDOWS, BackgroundWriter, kill_tree, popen_group_kwargs


class Var:
    __slots__ = ('ref', 'name', 'type', 'value', 'has_children', 'children', 'expanded', 'depth', 'error')

    def __init__(self, ref, name, type_, value, has_children, depth=0, error=False):
        self.ref, self.name, self.type, self.value = ref, name, type_, value
        self.has_children, self.depth, self.error = bool(has_children), depth, error
        self.children = None
        self.expanded = False


class Frame:
    __slots__ = ('index', 'name', 'path', 'line')

    def __init__(self, index, name, path, line):
        self.index, self.name, self.path, self.line = index, name, path, line


class DebugError(Exception):
    pass


# ====================================================================== session
class DebugSession:
    """UI-facing debugger state. Backend callbacks arrive on worker threads and are posted to the UI thread."""

    def __init__(self, app, backend):
        self.app = app
        self.backend = backend
        backend.session = self
        self.state = 'starting'
        self.thread = None
        self.frames = []
        self.frame_idx = 0
        self.vars = []
        self.watches = []
        self.watch_vals = []
        self.location = None
        self.reason = ''
        self.desc = ''
        self.pane = 'vars'          # frames | vars | console
        self.sel = {'frames': 0, 'vars': 0}
        self.top = {'frames': 0, 'vars': 0}
        self.bp_state = {}          # (path, row) -> verified | invalid | pending
        self.watchpoints = []       # [(number, expression, kind)] of memory

    @property
    def active(self):
        return self.state != 'terminated'

    @property
    def suspended(self):
        return self.state == 'suspended'

    # -------- called by backends (any thread)
    def on_suspended(self, thread, path, line, reason, desc=''):
        self.app.post(lambda: self._suspended(thread, path, line, reason, desc))

    def on_terminated(self, code=None):
        def done():
            if self.state == 'terminated':
                return
            self.state = 'terminated'
            self.frames, self.vars, self.location = [], [], None
            self.app.debug_terminated(self, code)
        self.app.post(done)

    def on_bp_state(self, path, row, state):
        def upd():
            self.bp_state[(path, row)] = state
        self.app.post(upd)

    def on_error(self, msg):
        self.app.post(lambda: self.app.status('Debugger: %s' % msg, error=True))

    def on_watchpoint_gone(self, number):
        def gone():
            self.watchpoints = [w for w in self.watchpoints if w[0] != number]
        self.app.post(gone)

    # -------- UI thread
    def _suspended(self, thread, path, line, reason, desc):
        if self.state == 'terminated':
            return
        self.state = 'suspended'
        self.thread, self.reason, self.desc = thread, reason, desc
        try:
            self.frames = self.backend.frames(thread)
        except DebugError as e:
            self.frames = []
            self.app.status('Debugger: %s' % e, error=True)
        if self.smart and self._smart_next(path, line, reason):
            return                                      # on the way to the chosen function: not shown
        self.frame_idx = 0
        self.sel['frames'] = 0
        # stop in user code: skip frames without sources (e.g. inside the JDK) when the reason is an exception
        if reason == 'exception':
            for i, f in enumerate(self.frames):
                if f.path and os.path.isfile(f.path):
                    self.frame_idx = self.sel['frames'] = i
                    break
        self.load_frame()
        self.app.debug_suspended(self)

    def load_frame(self):
        self.vars = []
        self.sel['vars'] = 0
        f = self.current_frame()
        self.location = (f.path, f.line - 1) if f and f.path and f.line and f.line > 0 else None
        if not self.frames:
            return
        try:
            self.vars = [Var(*row) for row in self.backend.variables(self.thread, self.frame_idx)]
        except DebugError as e:
            self.vars = [Var('', 'error', '', str(e), False, error=True)]
        self.eval_watches()

    def current_frame(self):
        return self.frames[self.frame_idx] if 0 <= self.frame_idx < len(self.frames) else None

    def select_frame(self, i):
        if 0 <= i < len(self.frames) and self.suspended:
            self.frame_idx = i
            self.sel['frames'] = i
            self.load_frame()

    def eval_watches(self):
        self.watch_vals = []
        for expr in self.watches:
            self.watch_vals.append(self.evaluate(expr))

    def evaluate(self, expr):
        if not self.suspended:
            return Var('', expr, '', 'not available while the program is running', False, error=True)
        try:
            row = self.backend.evaluate(self.thread, self.frame_idx, expr)
            v = Var(*row)
            v.name = expr
            return v
        except DebugError as e:
            return Var('', expr, '', str(e), False, error=True)

    def set_value(self, name, expr):
        if not self.suspended:
            raise DebugError('the program is running')
        fn = getattr(self.backend, 'set_value', None)
        if fn is None:
            raise DebugError('this debugger cannot change values')
        fn(self.thread, self.frame_idx, name, expr)
        self.load_frame()

    def toggle(self, var):
        if not var.has_children or not self.suspended:
            return
        if var.expanded:
            var.expanded = False
            return
        if var.children is None:
            try:
                var.children = [Var(*row, depth=var.depth + 1) for row in self.backend.children(self.thread, var.ref)]
            except DebugError as e:
                var.children = [Var('', 'error', '', str(e), False, var.depth + 1, error=True)]
        var.expanded = True

    def flat_vars(self):
        out = []

        def walk(vs):
            for v in vs:
                out.append(v)
                if v.expanded and v.children:
                    walk(v.children)
        for i, w in enumerate(self.watch_vals):
            out.append(w)
            if w.expanded and w.children:
                walk(w.children)
        walk(self.vars)
        return out

    def inline_values(self):
        """name -> short value for the current frame (shown at the end of editor lines)."""
        res = {}
        for v in self.vars:
            if v.name in ('this', 'self') or v.error:
                continue
            val = v.value if len(v.value) <= 40 else v.value[:39] + '…'
            res[v.name] = val
        return res

    def _running(self):
        self.state = 'running'
        self.frames, self.vars, self.location = [], [], None

    def resume(self):
        if self.suspended:
            self._running()
            self._call(self.backend.resume)

    def step(self, kind):
        if self.suspended:
            thread = self.thread
            self._running()
            self._call(lambda: self.backend.step(thread, kind))

    def pause(self):
        if self.state in ('starting', 'running'):
            self._call(self.backend.pause)

    def run_to(self, path, row):
        if self.suspended:
            self._running()
            self._call(lambda: self.backend.run_to(path, row))

    def stop(self):
        self._call(self.backend.stop)

    smart = None

    @staticmethod
    def function_of(frame):
        """The name of the function of a frame: 'add:7, rec.c' -> add; 'Main.twice:4' -> twice."""
        return re.split(r'[:,( ]', frame.name.strip())[0].split('.')[-1] if frame else ''

    def smart_step(self, target):
        """Step into the call of target on this line, past the other calls (they are stepped over)."""
        if not self.suspended or not self.frames:
            return
        if hasattr(self.backend, 'smart_step'):         # the debugger itself knows how
            thread = self.thread
            self._running()
            self._call(lambda: self.backend.smart_step(thread, target))
            return
        self.smart = {'target': target, 'line': self.location, 'depth': len(self.frames), 'left': 80}
        self.step('into')

    def _smart_next(self, path, line, reason):
        sm, frames = self.smart, self.frames
        sm['left'] -= 1
        here = (path, line - 1) if path else None
        depth = len(frames)
        done = None
        if reason in ('breakpoint', 'exception') or sm['left'] <= 0 or not frames:
            done = 'stopped'
        elif depth > sm['depth'] and self.function_of(frames[0]) == sm['target']:
            done = 'arrived'
        elif depth > sm['depth']:
            thread = self.thread
            self._running()
            self._call(lambda: self.backend.step(thread, 'out'))        # another call of the line: back out of it
            return True
        elif depth == sm['depth'] and here == sm['line']:
            thread = self.thread
            self._running()
            self._call(lambda: self.backend.step(thread, 'into'))       # the next call of the line
            return True
        else:
            done = 'missed'
        self.smart = None
        if done == 'missed':
            self.app.status('%s was not called on that line' % sm['target'], error=True)
        return False

    def restart_frame(self):
        """The selected function starts again: its call is made again and the program stops at its start."""
        if not self.suspended:
            return False
        fn = getattr(self.backend, 'restart_frame', None)
        why = getattr(self.backend, 'restart_unsupported', None)
        if fn is None or why:
            self.app.status(why or 'This debugger cannot start a function again', error=True)
            return False
        thread, i = self.thread, self.frame_idx
        try:
            fn(thread, i)
        except DebugError as e:
            self.app.status('The function was not started again: %s' % e, error=True)
            return False
        self._running()
        return True

    @property
    def reversible(self):
        return bool(getattr(self.backend, 'reversible', False))

    def step_back(self, kind):
        """kind: over, into, out or continue — backwards, in a recorded program."""
        if not self.suspended:
            return
        if not self.reversible:
            self.app.status('Going back needs a recording: Run > Record from Here (C, C++, Rust, Go on Linux) or Debug with Recording (rr)', error=True)
            return
        thread = self.thread
        try:
            self.backend.step_back(thread, kind)
        except DebugError as e:
            self.app.status('Debugger: %s' % e, error=True)
            return
        self._running()

    def record(self):
        fn = getattr(self.backend, 'record', None)
        why = getattr(self.backend, 'record_unsupported', 'Only programs debugged with gdb are recorded') if fn else 'Only programs debugged with gdb are recorded'
        if why or not self.suspended:
            self.app.status(why or 'Stop the program first (a breakpoint, or Pause)', error=True)
            return False
        try:
            fn(self.thread)
        except DebugError as e:
            self.app.status('The program is not recorded: %s' % e, error=True)
            return False
        return True

    def add_watchpoint(self, expr, kind='write'):
        fn = getattr(self.backend, 'add_watchpoint', None)
        why = getattr(self.backend, 'watch_unsupported', None) if fn else 'This debugger cannot watch memory'
        if why or not self.suspended:
            self.app.status(why or 'Stop the program first: the expression is read where it stops', error=True)
            return None
        try:
            number = fn(self.thread, self.frame_idx, expr, kind)
        except DebugError as e:
            self.app.status('Not watched: %s' % e, error=True)
            return None
        self.watchpoints.append((number, expr, kind))
        return number

    def remove_watchpoint(self, number):
        self.watchpoints = [w for w in self.watchpoints if w[0] != number]
        self._call(lambda: self.backend.remove_watchpoint(number))

    def set_breakpoint(self, path, row, cond):
        self._call(lambda: self.backend.set_breakpoint(path, row, cond))

    def remove_breakpoint(self, path, row):
        self._call(lambda: self.backend.remove_breakpoint(path, row))

    def _call(self, fn):
        try:
            fn()
        except DebugError as e:
            self.app.status('Debugger: %s' % e, error=True)


# ====================================================================== Java (JDI)
class _LineChannel:
    """Request/response + async events over a line-based child process."""

    def __init__(self, proc, on_event, parse):
        self.proc, self.on_event, self.parse = proc, on_event, parse
        self.pending = {}
        self.lock = threading.Lock()
        self.counter = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n') if isinstance(raw, bytes) else raw.rstrip('\r\n')
            if line:
                self.parse(self, line)
        for q in list(self.pending.values()):
            q.put(None)
        self.on_event(['TERMINATED'])

    def deliver(self, rid, rows):
        q = self.pending.pop(rid, None)
        if q:
            q.put(rows)


def _esc(s):
    return str(s).replace('\\', '\\\\').replace('\t', '\\t').replace('\n', '\\n')


def _unesc(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == '\\' and i + 1 < len(s):
            n = s[i + 1]
            out.append('\t' if n == 't' else '\n' if n == 'n' else n)
            i += 2
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def elsewhere(app):
    return app.debug_elsewhere()


class JavaBackend:
    def __init__(self, app, rc):
        self.app, self.rc = app, rc
        self.session = None
        self.proc = None
        self.chan = None
        self.rows = {}
        self.port_found = False

    # launch: program with a JDWP agent, then attach the JDI helper
    def launch(self, cmd, cwd, console, env, on_exit):
        def hook(text, kind):
            if self.port_found or kind != 'out':
                return
            m = re.search(r'Listening for transport dt_socket at address:\s*(?:[\d.]+:)?(\d+)', text)
            if m:
                self.port_found = True
                threading.Thread(target=self._attach, args=(m.group(1),), daemon=True).start()
        self.program = RunSession(self.app, cmd, cwd, console, on_exit, env=env, on_text=hook)
        self.program.remote_ok = elsewhere(self.app)
        port = self.rc.get('port')              # the program does not say when it is ready (Maven keeps its output)
        self.port_found = bool(port)
        self.program.start()
        if port:
            threading.Thread(target=self._attach, args=(str(port), True), daemon=True).start()
        return self.program

    def _attach(self, port, wait=False):
        try:
            hdir = helper_dir()
            if elsewhere(self.app):
                from .debugplace import java_helper
                helper = java_helper(self.app, hdir)
            else:
                helper = [java_bin(), '-XX:+UseSerialGC', '-cp', hdir, 'IdeaDebugger']
            self.proc = subprocess.Popen(helper, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **popen_group_kwargs())
        except (OSError, RuntimeError, DebugError) as e:
            self.session.on_error('cannot start the Java debugger: %s' % e)
            return
        self.chan = _LineChannel(self.proc, self._event, self._parse)
        while True:
            try:
                self._req('ATTACH', '127.0.0.1', port)
                return
            except DebugError as e:
                if not wait:
                    self.session.on_error(str(e))
                    return
            time.sleep(0.4)
            if not self.program.alive:
                return

    def _parse(self, chan, line):
        f = [_unesc(x) for x in line.split('\t')]
        if f[0] == 'E':
            self._event(f[1:])
        elif f[0] == 'R':
            self.rows.setdefault(f[1], []).append(f[2:])
        elif f[0] == 'END':
            chan.deliver(f[1], self.rows.pop(f[1], []))

    def _req(self, *args, timeout=20):
        if not self.chan:
            raise DebugError('debugger is not connected')
        with self.chan.lock:
            self.chan.counter += 1
            rid = str(self.chan.counter)
            q = queue.Queue()
            self.chan.pending[rid] = q
            try:
                self.proc.stdin.write(('\t'.join(_esc(a) for a in (rid,) + args) + '\n').encode('utf-8', 'replace'))
                self.proc.stdin.flush()
            except OSError:
                raise DebugError('debugger process is gone')
        try:
            rows = q.get(timeout=timeout)
        except queue.Empty:
            raise DebugError('debugger did not answer')
        if rows is None:
            raise DebugError('debugger exited')
        for r in rows:
            if r[0] == 'X':
                raise DebugError(r[1] if len(r) > 1 else 'error')
        return rows

    def _event(self, f):
        kind = f[0]
        s = self.session
        if kind == 'STARTED':
            def boot():   # not on the reader thread: requests need it to deliver the answers
                for (path, row), cond in self.app.all_breakpoints('java'):
                    try:
                        self._bp(path, row, cond)
                    except DebugError:
                        pass
                try:
                    self._req('EXCBP', '1' if self.app.break_on_exceptions else '0')
                    for name in getattr(self.app, 'exception_classes', []):
                        self._req('EXCCLASS', name)
                    for spec in getattr(self.app, 'field_watches', []):
                        if '.' in spec:
                            cls, field = spec.rsplit('.', 1)
                            self._req('FIELDWATCH', cls, field)
                    if getattr(self.app, 'karel_trace', False):
                        self._req('KARELTRACE', '1')
                    self._req('RESUME', 'start')
                except DebugError as e:
                    s.on_error(str(e))
            threading.Thread(target=boot, daemon=True).start()
        elif kind == 'SUSPENDED':
            path = self.app.resolve_source(f[3]) if f[3] else None
            s.on_suspended(f[1], path, int(f[4]) if f[4].lstrip('-').isdigit() else 0, f[2], f[7] if len(f) > 7 else '')
        elif kind == 'BPSTATE':
            path = self._bp_paths.get((f[1], f[2], int(f[3]))) if hasattr(self, '_bp_paths') else None
            if path:
                s.on_bp_state(path, int(f[3]) - 1, f[4])
        elif kind == 'LOG' and hasattr(self.app, 'logpoint_line'):
            path = self.app.resolve_source(f[1]) if f[1] else None
            self.app.logpoint_line(path, int(f[2]) if f[2].isdigit() else 0, f[3])
        elif kind == 'KAREL':
            self.app.post(lambda: self.app.karel_frame(f[1], f[2]))
        elif kind == 'KARELWORLD':
            self.app.post(lambda: self.app.karel_world(f[1], f[2]))
        elif kind == 'TERMINATED':
            pass   # the program's own exit is reported by its RunSession
        elif kind == 'ERR':
            s.on_error(f[1])

    def _bp_target(self, path):
        try:
            with open(path, encoding='utf-8', errors='replace') as fh:
                info = javaparse.parse(fh.read())
            pkg = info.package
        except OSError:
            pkg = ''
        return os.path.basename(path), pkg

    def _bp(self, path, row, cond):
        name, pkg = self._bp_target(path)
        if not hasattr(self, '_bp_paths'):
            self._bp_paths = {}
        self._bp_paths[(name, pkg, row + 1)] = path
        log = self.app.logpoint(path, row) if hasattr(self.app, 'logpoint') else None
        self._req('BP', name, pkg, str(row + 1), cond or '', log or '')

    def set_breakpoint(self, path, row, cond):
        self._bp(path, row, cond)

    def remove_breakpoint(self, path, row):
        name, pkg = self._bp_target(path)
        self._req('BPDEL', name, pkg, str(row + 1))

    def resume(self):
        self._req('RESUME')

    def step(self, thread, kind):
        self._req('STEP', thread, kind)

    def restart_frame(self, thread, frame):
        self._req('RESTART', thread, str(frame))

    def pause(self):
        self._req('PAUSE')

    def run_to(self, path, row):
        name, pkg = self._bp_target(path)
        self._req('RUNTO', name, pkg, str(row + 1))

    def stop(self):
        try:
            self._req('STOP', timeout=3)
        except DebugError:
            pass
        if self.program:
            self.program.stop()

    def frames(self, thread):
        res = []
        for r in self._req('FRAMES', thread):
            if r[0] != 'F':
                continue
            idx, cls, method, src, line = int(r[1]), r[2], r[3], r[4], int(r[5])
            simple = cls.rsplit('.', 1)[-1]
            pkg = cls.rsplit('.', 1)[0] if '.' in cls else ''
            name = '%s:%d, %s%s' % (method, line, simple, (' (%s)' % pkg) if pkg else '')
            res.append(Frame(idx, name, self.app.resolve_source(src) if src else None, line))
        return res

    def _vars(self, rows):
        return [(r[1], r[2], r[3], r[4], r[5] == '1') for r in rows if r[0] == 'V']

    def variables(self, thread, frame):
        return self._vars(self._req('VARS', thread, str(frame)))

    def children(self, thread, ref):
        return self._vars(self._req('CHILDREN', thread, ref))

    def evaluate(self, thread, frame, expr):
        return self._vars(self._req('EVAL', thread, str(frame), expr))[0]

    def set_value(self, thread, frame, name, expr):
        self._req('SETVAR', thread, str(frame), name, expr)

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass


# ====================================================================== Python (bdb helper)
def lines_until_closed(rfile):
    """Lines of a connection; on Windows a stopped program resets it instead of closing it."""
    while True:
        try:
            line = rfile.readline()
        except OSError:
            return
        if not line:
            return
        yield line


class PythonBackend:
    HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pydebug_helper.py')

    def __init__(self, app, rc):
        self.app, self.rc = app, rc
        self.session = None
        self.program = None
        self.pending = {}
        self.counter = 0
        self.lock = threading.Lock()
        self.wfile = None

    def launch(self, cmd, cwd, console, env, on_exit):
        # cmd = [python, -u, *opts, script, *args] -> run the helper, which connects back over a local socket
        import socket
        if elsewhere(self.app):
            from .debugplace import python_relay
            relay, port, helper = python_relay(self.app, self.HELPER)
            self.program = RunSession(self.app, self._with_helper(cmd, helper, port), cwd, console, on_exit, env=env)
            self.program.remote_ok = True
            self.program.start()
            self.wfile = io.TextIOWrapper(relay.stdin, encoding='utf-8')
            threading.Thread(target=lambda: self._read(io.TextIOWrapper(relay.stdout, encoding='utf-8')), daemon=True).start()
            return self.program
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        srv.settimeout(30)
        port = srv.getsockname()[1]
        if getattr(self.app, 'debug_child_processes', True) and hasattr(self.app, 'debug_child'):
            env = self.follow_children(env)
        self.program = RunSession(self.app, self._with_helper(cmd, self.HELPER, port), cwd, console, on_exit, env=env)
        self.program.start()

        def accept():
            try:
                conn, _ = srv.accept()
            except OSError as e:
                self.session.on_error('the Python debugger did not connect: %s' % e)
                return
            finally:
                srv.close()
            conn.settimeout(None)
            self.wfile = conn.makefile('w', encoding='utf-8')
            self._read(conn.makefile('r', encoding='utf-8'))
        threading.Thread(target=accept, daemon=True).start()
        return self.program

    def follow_children(self, env):
        """Python programs this one starts connect to a socket of the IDE, each a debug session of its own."""
        import socket
        kids = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        kids.bind(('127.0.0.1', 0))
        kids.listen(8)
        self.kids = kids
        env = dict(env if env is not None else os.environ)
        here = os.path.join(os.path.dirname(self.HELPER), 'pychild')
        env['PYTHONPATH'] = here + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        env['TIDEA_DEBUG_CHILD_PORT'] = str(kids.getsockname()[1])
        env['TIDEA_DEBUG_HELPER'] = self.HELPER

        def accept():
            while True:
                try:
                    conn, _ = kids.accept()
                except OSError:
                    return                              # closed: the program has ended
                conn.settimeout(None)
                self.app.post(lambda conn=conn: self.app.debug_child(self, conn))
        threading.Thread(target=accept, daemon=True).start()
        return env

    def close_children(self):
        kids = getattr(self, 'kids', None)
        if kids is not None:
            self.kids = None
            try:
                kids.close()
            except OSError:
                pass

    @staticmethod
    def _with_helper(cmd, helper, port):
        py, rest = cmd[0], cmd[1:]
        opts = []
        while rest and rest[0].startswith('-'):
            opts.append(rest.pop(0))
        return [py] + opts + [helper, str(port)] + rest

    def _read(self, rfile):
        for line in lines_until_closed(rfile):
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if 'event' in m:
                self._event(m)
            else:
                q = self.pending.pop(m.get('id'), None)
                if q:
                    q.put(m)
                elif m.get('error'):                # the answer to what was only told
                    self.app.post(lambda e=m['error']: self.app.status('Debugger: %s' % e, error=True))
        for q in list(self.pending.values()):
            q.put({'error': 'program exited'})

    def _tell(self, cmd, **kw):
        """Send a command without waiting for the answer: a program inside one long call of C code (a regular expression, a sort)
        answers only after it, and the IDE must not stand still meanwhile."""
        if self.wfile is None:
            raise DebugError('the program is still starting')
        with self.lock:
            self.counter += 1
            kw.update(id=self.counter, cmd=cmd)
            try:
                self.wfile.write(json.dumps(kw) + '\n')
                self.wfile.flush()
            except (OSError, ValueError, AttributeError):
                raise DebugError('program is not running')

    def _req(self, cmd, timeout=20, **kw):
        with self.lock:
            self.counter += 1
            rid = self.counter
            q = queue.Queue()
            self.pending[rid] = q
            kw.update(id=rid, cmd=cmd)
            deadline = time.time() + 10
            while self.wfile is None and time.time() < deadline:
                time.sleep(0.02)
            try:
                self.wfile.write(json.dumps(kw) + '\n')
                self.wfile.flush()
            except (OSError, ValueError, AttributeError):
                raise DebugError('program is not running')
        try:
            m = q.get(timeout=timeout)
        except queue.Empty:
            raise DebugError('debugger did not answer')
        if 'error' in m:
            raise DebugError(m['error'])
        return m.get('rows', [])

    def _event(self, m):
        e = m['event']
        s = self.session
        if e == 'started':
            def boot():
                try:
                    for (path, row), cond in self.app.all_breakpoints('python'):
                        self.set_breakpoint(path, row, cond)
                    self._req('excbp', on=self.app.break_on_exceptions, names=list(getattr(self.app, 'exception_classes', [])))
                    self._req('run')
                    self.app.post(lambda: s.state == 'starting' and s._running())    # it runs now
                except DebugError as ex:
                    s.on_error(str(ex))
            threading.Thread(target=boot, daemon=True).start()
        elif e == 'suspended':
            s.on_suspended('main', self.app.here(m['path']), m['line'], m['reason'], m.get('desc', ''))
        elif e == 'bpstate':
            s.on_bp_state(self.app.here(m['path']), m['line'] - 1, m['state'])
        elif e == 'log' and hasattr(self.app, 'logpoint_line'):
            self.app.logpoint_line(self.app.here(m['path']), m['line'], m['text'])

    def set_breakpoint(self, path, row, cond):
        if self.wfile is None:
            return                          # it gets all of them when it has started
        log = self.app.logpoint(path, row) if hasattr(self.app, 'logpoint') else None
        self._tell('bp', path=self.app.there(path), line=row + 1, cond=cond or '', log=log or '')

    def remove_breakpoint(self, path, row):
        if self.wfile is not None:
            self._tell('bpdel', path=self.app.there(path), line=row + 1)

    def resume(self):
        self._req('continue')

    def step(self, thread, kind):
        self._req('step', kind=kind)

    def smart_step(self, thread, target):
        self._req('step', kind='into:' + target)        # the helper steps until that function is called from the line

    def restart_frame(self, thread, frame):
        self._req('restart', frame=frame)

    def pause(self):
        self._tell('pause')

    def run_to(self, path, row):
        self._req('runto', path=self.app.there(path), line=row + 1)

    def stop(self):
        if self.session.suspended:                  # a running program does not look at this command: it would only be waited for
            try:
                self._req('stop', timeout=2)
            except DebugError:
                pass
        if self.program:
            self.program.stop()

    def frames(self, thread):
        return [Frame(r[0], '%s:%d, %s' % (r[1], r[3], os.path.basename(r[2])), self.app.here(r[2]), r[3])
                for r in self._req('frames')]

    def variables(self, thread, frame):
        return [tuple(r) for r in self._req('vars', frame=frame)]

    def children(self, thread, ref):
        return [tuple(r) for r in self._req('children', ref=ref)]

    def evaluate(self, thread, frame, expr):
        return tuple(self._req('eval', frame=frame, expr=expr)[0])

    def set_value(self, thread, frame, name, expr):
        self._req('set', frame=frame, name=name, expr=expr)

    def close(self):
        self.close_children()


# ====================================================================== C / C++ (gdb MI)
_MI_STR = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _mi_cstr(s, i):
    j = i + 1
    out = bytearray()      # gdb escapes non-ASCII bytes as octal (\320\270 = UTF-8 of 'и')
    while j < len(s):
        c = s[j]
        if c == '\\' and j + 1 < len(s):
            n = s[j + 1]
            if n in '01234567':
                k = j + 1
                while k < len(s) and k < j + 4 and s[k] in '01234567':
                    k += 1
                out.append(int(s[j + 1:k], 8) & 0xFF)
                j = k
                continue
            esc = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', 'e': '\x1b', 'a': '\a', 'b': '\b', 'f': '\f', 'v': '\v'}.get(n)
            out += (esc if esc is not None else '\\' + n).encode('utf-8')
            j += 2
            continue
        if c == '"':
            return out.decode('utf-8', 'replace'), j + 1
        out += c.encode('utf-8')
        j += 1
    return out.decode('utf-8', 'replace'), j


def _mi_value(s, i):
    c = s[i]
    if c == '"':
        return _mi_cstr(s, i)
    if c == '{':
        res = {}
        i += 1
        while i < len(s) and s[i] != '}':
            k, v, i = _mi_result(s, i)
            res[k] = v
            if i < len(s) and s[i] == ',':
                i += 1
        return res, i + 1
    if c == '[':
        res = []
        i += 1
        while i < len(s) and s[i] != ']':
            if s[i] in '"{[':
                v, i = _mi_value(s, i)
            else:
                _, v, i = _mi_result(s, i)
            res.append(v)
            if i < len(s) and s[i] == ',':
                i += 1
        return res, i + 1
    raise ValueError('bad MI value at %d' % i)


def _mi_result(s, i):
    j = s.index('=', i)
    key = s[i:j]
    v, k = _mi_value(s, j + 1)
    return key, v, k


def parse_mi(line):
    """'12^done,a="1",b={c="2"}' -> ('12', '^', 'done', {...})."""
    m = re.match(r'^(\d*)([\^*+=~@&])(.*)$', line)
    if not m:
        return None
    token, kind, rest = m.groups()
    if kind in '~@&':
        text, _ = _mi_cstr(rest, 0) if rest.startswith('"') else (rest, 0)
        return token, kind, text, {}
    cls, _, tail = rest.partition(',')
    results = {}
    i = 0
    while tail and i < len(tail):
        k, v, i = _mi_result(tail, i)
        results[k] = v
        if i < len(tail) and tail[i] == ',':
            i += 1
    return token, kind, cls, results


class PtyProgram:
    """The debugged program's terminal (gdb runs it on this pty): console output + stdin, like RunSession."""

    def __init__(self, app, console, on_exit):
        self.app, self.console, self.on_exit = app, console, on_exit
        import termios
        self.master, slave = os.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO       # the IDE echoes input itself
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        self.slave_name = os.ttyname(slave)
        self.slave = slave
        self.exit_code = None
        self.gdb = None
        self.input = BackgroundWriter(self._write)
        threading.Thread(target=self._pump, daemon=True).start()

    @property
    def alive(self):
        return self.exit_code is None

    def _pump(self):
        dec = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            try:
                data = os.read(self.master, 8192)
            except OSError:
                break
            if not data:
                break
            self.console.write(dec.decode(data).replace('\r\n', '\n'), 'out')
            self.app.wake()

    def finished(self, code):
        if self.exit_code is not None:
            return
        self.exit_code = code
        time.sleep(0.05)
        if self.console.partial:
            self.console.write('\n', 'out')
        self.console.write('\nProcess finished with exit code %d\n' % code, 'sys')
        self.app.post(lambda: self.on_exit and self.on_exit(self))

    def _write(self, data):
        while data:
            data = data[os.write(self.master, data):]

    def send(self, text):
        self.input.put(text.encode('utf-8', 'replace'))

    def close_stdin(self):
        self.send('\x04')

    def stop(self):
        kill_tree(self.gdb, force=True)
        self.finished(137 if self.exit_code is None else self.exit_code)


class ConsoleProgram(PtyProgram):
    """Windows: gdb starts the program in its own console window (there is no pty to attach it to)."""

    def __init__(self, app, console, on_exit):
        self.app, self.console, self.on_exit = app, console, on_exit
        self.exit_code = None
        self.gdb = None
        self.slave_name = None
        console.write('(The program runs in its own console window while debugging on Windows.)\n', 'sys')

    def send(self, text):
        pass

    def close_stdin(self):
        pass


LOG_MARK = '@@tidea-log@@'              # what gdb prints for a logpoint begins with it (ASCII: MI escapes the rest)


class GdbBackend:
    pausing = False
    recording = False           # gdb's process record, or a replay of rr: the program can go back
    after_stop = None           # what to do at the next stop instead of showing it (starting a function again)

    def __init__(self, app, rc):
        self.app, self.rc = app, rc
        self.session = None
        self.proc = None
        self.pending = {}
        self.counter = 0
        self.lock = threading.Lock()
        self.bp_numbers = {}
        self.varobjs = []
        self.register_names = None
        self.program = None

    def launch(self, cmd, cwd, console, env, on_exit):
        if elsewhere(self.app):
            from .debugplace import PlacePty
            self.program = PlacePty(self.app, console, on_exit)
            return self._start(self.app.place_command(['gdb', '--interpreter=mi3', '-q', '-nx', '--args'] + cmd, cwd, env, self.program.mark()), None, None)
        gdb = shutil.which('gdb')
        if not gdb:
            raise DebugError('gdb is not installed: sudo apt install gdb')
        if self.rc.get('lang') == 'rust' and shutil.which('rust-gdb') and not WINDOWS:
            gdb = shutil.which('rust-gdb')       # gdb with Rust pretty-printers (Vec, String, Option, …)
        self.program = ConsoleProgram(self.app, console, on_exit) if WINDOWS else PtyProgram(self.app, console, on_exit)
        return self._start([gdb, '--interpreter=mi3', '-q', '-nx', '--args'] + cmd, cwd, env)

    def _start(self, cmd, cwd, env):
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     **popen_group_kwargs())
        self.program.gdb = self.proc
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._boot, daemon=True).start()
        return self.program

    def terminal_options(self):
        if WINDOWS:
            return ('-gdb-set new-console on',)
        tty = ('-inferior-tty-set %s' % self.program.slave_name,)
        return ('-gdb-set disable-randomization off',) + tty if elsewhere(self.app) else tty

    def begin(self):
        self._req('-exec-run')

    def _boot(self):
        try:
            # mi-async: gdb listens while the program runs (Pause, new breakpoints)
            extra = ('-interpreter-exec console "handle SIGURG nostop noprint pass"',) if self.rc.get('lang') == 'go' else ()   # preemption of goroutines
            for c in ('-gdb-set mi-async on', '-gdb-set confirm off', '-gdb-set pagination off', '-gdb-set print pretty off',
                      '-enable-pretty-printing') + extra + self.terminal_options():
                try:
                    self._req(c)
                except DebugError:
                    pass
            for (path, row), cond in self.app.all_breakpoints(('c', 'cpp', 'rust', 'go', 'asm')):
                try:
                    self.set_breakpoint(path, row, cond)
                except DebugError:
                    self.session.on_bp_state(path, row, 'invalid')
            self.begin()
        except DebugError as e:
            self.session.on_error(str(e))
            self.program.finished(1)

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            if not line or line.startswith('(gdb)'):
                continue
            try:
                rec = parse_mi(line)
            except (ValueError, IndexError):
                rec = None
            if not rec:
                continue
            token, kind, cls, res = rec
            if kind == '&' and ('Process record' in cls or 'record' in cls and 'not support' in cls):
                self.record_error = cls.strip()
            if kind == '~' and (cls.startswith(LOG_MARK) or getattr(self, 'log_line', None) is not None):
                self.log_line = (getattr(self, 'log_line', None) or '') + cls       # what a logpoint prints comes in pieces
                if '\n' in self.log_line:
                    line, self.log_line = self.log_line.split('\n', 1)[0], None
                    m = re.match(re.escape(LOG_MARK) + r' (\S+):(\d+) (.*)', line)
                    if m and hasattr(self.app, 'logpoint_line'):          # gdb drops the space at the end of an echo
                        self.app.logpoint_line(m.group(1), int(m.group(2)), re.sub(r' =(?=\S)', ' = ', m.group(3), count=1))
            if kind == '^' and token in self.pending:
                self.pending.pop(token).put((cls, res))
            elif kind == '*' and cls == 'stopped':
                self._stopped(res)
            elif kind == '*' and cls == 'running':
                self.app.post(lambda s=self.session: s.state == 'starting' and s._running())
        for q in list(self.pending.values()):
            q.put(('error', {'msg': 'gdb exited'}))
        if self.program:
            self.program.finished(self.program.exit_code if self.program.exit_code is not None else 0)

    def _stopped(self, res):
        reason = res.get('reason', '')
        if reason.startswith('exited'):
            code = int(res.get('exit-code', '0'), 8) if res.get('exit-code') else 0
            self.program.finished(code)
            try:
                self.proc.stdin.write(b'-gdb-exit\n')
                self.proc.stdin.flush()
            except OSError:
                pass
            return
        frame = res.get('frame', {})
        path = frame.get('fullname')
        line = int(frame.get('line', 0) or 0)
        thread = res.get('thread-id', '1')
        after, self.after_stop = self.after_stop, None
        if after and reason in ('function-finished', 'end-stepping-range', ''):
            threading.Thread(target=lambda: self._quiet(after + ' --thread %s' % thread), daemon=True).start()
            return
        kind = {'breakpoint-hit': 'breakpoint', 'end-stepping-range': 'step', 'function-finished': 'step',
                'signal-received': 'exception', 'location-reached': 'step', 'watchpoint-trigger': 'breakpoint',
                'read-watchpoint-trigger': 'breakpoint', 'access-watchpoint-trigger': 'breakpoint', 'watchpoint-scope': 'step',
                'no-history': 'step'}.get(reason, 'pause')
        desc = ''
        if reason == 'signal-received' and self.recording and res.get('signal-name') in ('0', 'SIGTRAP') and not self.pausing:
            # gdb's recording stops the program before it ends (exit_group)
            kind, desc, self.at_exit = 'pause', 'The program is about to end: Resume ends it (the recording stops), b and B go back', True
        elif reason == 'signal-received' and self.pausing:
            kind = 'pause'
        elif reason == 'signal-received':
            desc = '%s (%s)' % (res.get('signal-name', ''), res.get('signal-meaning', ''))
        elif reason.endswith('watchpoint-trigger'):
            wpt = res.get('wpt') or res.get('hw-rwpt') or res.get('hw-awpt') or {}
            value = res.get('value') or {}
            exp = wpt.get('exp') or self.watch_numbers.get(wpt.get('number'), '?')
            if 'old' in value and 'new' in value:
                desc = '%s changes: %s → %s' % (exp, value['old'], value['new'])
            elif 'new' in value:
                desc = '%s is written: %s' % (exp, value['new'])
            else:
                desc = '%s is read: %s' % (exp, value.get('value', '?'))
        elif reason == 'watchpoint-scope':
            exp = self.watch_numbers.pop(res.get('wpnum'), '?')
            self.session.on_watchpoint_gone(res.get('wpnum'))
            desc = '%s is no longer watched: its function has ended' % exp
        elif reason == 'no-history':
            desc = 'The start of the recording' if self.went_back else (
                'Here the recording ends: Resume ends the program' if getattr(self, 'at_exit', False) else 'Here the recording ends: Resume runs on and records')
        elif not reason and getattr(self, 'record_error', None):
            desc = '%s; the recording has stopped' % self.record_error
            self.recording = False
        self.record_error = None
        self.pausing = False
        self.session.on_suspended(thread, self.app.here(path), line, kind, desc)

    def _quiet(self, cmd):
        try:
            self._req(cmd)
        except DebugError as e:
            self.session.on_error(str(e))

    # ---------- recording, going back, watching memory
    went_back = False

    @property
    def reversible(self):
        return self.recording

    @property
    def restart_unsupported(self):
        if self.recording:
            return None
        return 'In C, C++, Rust and Go a function starts again while the program is recorded: Run > Record from Here'

    @property
    def record_unsupported(self):
        if self.recording:
            return 'The program is recorded already'
        if not sys.platform.startswith('linux'):
            return 'gdb records programs on Linux only'
        return None

    def record(self, thread):
        for c in ('-interpreter-exec console "record full"', '-gdb-set record full stop-at-limit off', '-gdb-set record full insn-number-max 2000000'):
            self._req(c)
        self.recording = True

    def step_back(self, thread, kind):
        self._clear_varobjs()
        self.went_back = True
        cmd = {'into': '-exec-step', 'over': '-exec-next', 'out': '-exec-finish', 'continue': '-exec-continue'}[kind]
        self._req('%s --thread %s --reverse' % (cmd, thread))          # the options of MI come before those of the command

    def restart_frame(self, thread, frame):
        """Back to the call of the function (in the recording), then into it again."""
        self._clear_varobjs()
        self.went_back = True
        self.after_stop = '-exec-step'
        try:
            self._req('-exec-finish --thread %s --frame %d --reverse' % (thread, frame))
        except DebugError:
            self.after_stop = None
            raise

    watch_numbers = {}

    def add_watchpoint(self, thread, frame, expr, kind):
        opt = {'write': '', 'read': '-r ', 'access': '-a '}[kind]
        res = self._req('-break-watch --thread %s --frame %d %s%s' % (thread, frame, opt, self._q(self._expr(expr))))
        wpt = res.get('wpt') or res.get('hw-rwpt') or res.get('hw-awpt') or {}
        number = wpt.get('number')
        if not number:
            raise DebugError('gdb did not set it')
        self.watch_numbers = dict(self.watch_numbers, **{number: expr})
        return number

    def remove_watchpoint(self, number):
        self.watch_numbers.pop(number, None)
        self._req('-break-delete %s' % number)

    def _req(self, cmd, timeout=20):
        with self.lock:
            self.counter += 1
            token = str(self.counter)
            q = queue.Queue()
            self.pending[token] = q
            try:
                self.proc.stdin.write(('%s%s\n' % (token, cmd)).encode('utf-8'))
                self.proc.stdin.flush()
            except OSError:
                raise DebugError('gdb is not running')
        try:
            cls, res = q.get(timeout=timeout)
        except queue.Empty:
            raise DebugError('gdb did not answer')
        if cls == 'error':
            raise DebugError(res.get('msg', 'gdb error'))
        return res

    @staticmethod
    def _q(s):
        """A C string of gdb/MI: a line break in a name or condition must not end the command and start another."""
        return '"%s"' % s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')

    def set_breakpoint(self, path, row, cond):
        old = self.bp_numbers.pop((path, row), None)
        if old:
            self._req('-break-delete %s' % old)
        res = self._req('-break-insert -f %s%s' % ('-c %s ' % self._q(cond) if cond else '', self._q('%s:%d' % (self.app.there(path), row + 1))))
        bk = res.get('bkpt', {})
        self.bp_numbers[(path, row)] = bk.get('number')
        log = self.app.logpoint(path, row) if hasattr(self.app, 'logpoint') else None
        if log and bk.get('number'):          # a logpoint: gdb prints and goes on by itself
            mark = '%s %s:%d %s = ' % (LOG_MARK, os.path.basename(path), row + 1, log)
            self._req('-break-commands %s "silent" %s %s "echo \\n" "continue"' % (
                bk['number'], self._q('echo ' + mark.replace('\\', '\\\\')), self._q('output ' + self._expr(log))))
        self.session.on_bp_state(path, row, 'pending' if bk.get('pending') else 'verified')

    def remove_breakpoint(self, path, row):
        num = self.bp_numbers.pop((path, row), None)
        if num:
            self._req('-break-delete %s' % num)

    def _clear_varobjs(self):
        for v in self.varobjs:
            try:
                self._req('-var-delete %s' % v, timeout=5)
            except DebugError:
                pass
        self.varobjs = []

    def resume(self):
        self._clear_varobjs()
        self.went_back = False
        if self.recording and getattr(self, 'at_exit', False) and not isinstance(self, RrBackend):
            self._req('-interpreter-exec console "record stop"')
            self.recording = False
        self._req('-exec-continue')

    def step(self, thread, kind):
        self._clear_varobjs()
        self.went_back = False
        cmd = {'into': '-exec-step', 'out': '-exec-finish'}.get(kind, '-exec-next')
        try:
            self._req('%s --thread %s' % (cmd, thread))
        except DebugError as e:
            if kind == 'out':      # "finish" in the outermost frame: just continue
                self._req('-exec-continue')
            else:
                raise e

    def pause(self):
        self.pausing = True
        self._req('-exec-interrupt --all')

    def run_to(self, path, row):
        self._clear_varobjs()
        self._req('-break-insert -t %s' % self._q('%s:%d' % (self.app.there(path), row + 1)))
        self._req('-exec-continue')

    def stop(self):
        try:
            self._req('-interpreter-exec console "kill"', timeout=3)
        except DebugError:
            pass
        if self.program:
            self.program.stop()

    def frames(self, thread):
        res = self._req('-stack-list-frames --thread %s' % thread)
        out = []
        for fr in res.get('stack', []):
            line = int(fr.get('line', 0) or 0)
            name = '%s:%d, %s' % (fr.get('func', '??'), line, os.path.basename(fr.get('file', fr.get('from', '?'))))
            path = fr.get('fullname')
            out.append(Frame(int(fr.get('level', len(out))), name, self.app.here(path), line))
        return out

    def _varobj_rows(self, thread, frame, names):
        rows = []
        for name in names:
            try:
                r = self._req('-var-create --thread %s --frame %s - * %s' % (thread, frame, self._q(name)))
            except DebugError as e:
                rows.append(('', name, '', str(e), False))
                continue
            self.varobjs.append(r.get('name'))
            numchild = int(r.get('numchild', '0') or 0)
            rows.append((r.get('name') if numchild else '', name, r.get('type', ''), r.get('value', ''), numchild > 0))
        return rows

    def registers(self, thread, frame):
        """The general registers, for assembly: [('', name, '', value, False)]."""
        if self.register_names is None:
            names = self._req('-data-list-register-names').get('register-names', [])
            self.register_names = {n: i for i, n in enumerate(names) if re.fullmatch(
                r'r(?:[abcd]x|[sd]i|[bs]p|ip|\d+)|e(?:[abcd]x|[sd]i|[bs]p|ip|flags)|x\d+|sp|pc|cpsr', n or '')}
        numbers = ' '.join(str(i) for i in self.register_names.values())
        at = '--thread %s --frame %s' % (thread, frame)
        values = {}
        for fmt in 'xN':                        # hexadecimal, and the way gdb shows them (decimal, flags)
            for r in self._req('-data-list-register-values %s --skip-unavailable %s %s' % (at, fmt, numbers)).get('register-values', []):
                values.setdefault(r.get('number'), []).append(r.get('value', ''))
        rows = []
        for name, i in self.register_names.items():
            v = values.get(str(i))
            if v:
                shown = v[-1] if name in ('eflags', 'cpsr') else '%s  %s' % (v[0], v[-1]) if v[0] != v[-1] else v[0]
                rows.append(('', name, '', shown, False))
        return rows

    def _expr(self, text):
        """In assembly a register may be written without the $ of gdb."""
        if self.rc.get('lang') != 'asm':
            return text
        names = self.register_names or {}
        return re.sub(r'(?<![\w$%])%?([a-z]\w*)', lambda m: '$' + m.group(1) if m.group(1) in names else m.group(), text)

    def variables(self, thread, frame):
        if self.rc.get('lang') == 'asm':
            return self.registers(thread, frame)
        res = self._req('-stack-list-variables --thread %s --frame %s --no-values' % (thread, frame))
        names = [v.get('name') for v in res.get('variables', []) if v.get('name')]
        return self._varobj_rows(thread, frame, names)

    def children(self, thread, ref):
        res = self._req('-var-list-children --all-values %s 0 500' % ref)
        rows = []
        for ch in res.get('children', []):
            numchild = int(ch.get('numchild', '0') or 0)
            exp = ch.get('exp', '')
            if exp in ('public', 'private', 'protected') and numchild:   # C++ access-specifier pseudo nodes
                rows += self.children(thread, ch.get('name'))
                continue
            rows.append((ch.get('name') if numchild else '', exp, ch.get('type', ''), ch.get('value', ''), numchild > 0))
        return rows

    def evaluate(self, thread, frame, expr):
        row = self._varobj_rows(thread, frame, [self._expr(expr)])[0]
        return row[:1] + (expr,) + row[2:]

    def set_value(self, thread, frame, name, expr):
        self._req('-stack-select-frame %d' % frame)
        self._req('-data-evaluate-expression %s' % self._q('%s = %s' % (self._expr(name), self._expr(expr))))

    def close(self):
        kill_tree(self.proc, force=True)


class RrProgram(PtyProgram):
    """The program while rr records it, then the replay: Stop ends the one that runs."""
    recorder = None

    def stop(self):
        if self.recorder and self.recorder.poll() is None:
            kill_tree(self.recorder, force=True)
        if self.gdb:
            kill_tree(self.gdb, force=True)
        self.finished(137 if self.exit_code is None else self.exit_code)


class RrBackend(GdbBackend):
    """rr records the whole program (its output and input are in the Debug console), then gdb replays the recording:
    breakpoints, steps and runs work forwards and backwards, and every replay is the same."""
    recording = True

    def launch(self, cmd, cwd, console, env, on_exit):
        import tempfile
        rr = shutil.which('rr')
        if not rr:
            raise DebugError('rr is not installed: sudo apt install rr')
        self.trace = os.path.join(tempfile.mkdtemp(prefix='tidea-rr-'), 'trace')
        self.program = RrProgram(self.app, console, on_exit)
        console.write('Recording with rr; when the program ends, its recording is replayed in the debugger\n', 'sys')
        slave = self.program.slave
        self.program.recorder = subprocess.Popen([rr, 'record', '-o', self.trace] + cmd, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                                 start_new_session=True)

        def replay():
            code = self.program.recorder.wait()
            if self.program.exit_code is not None:      # stopped while it was recorded
                return
            if not os.path.isdir(self.trace):
                console.write('rr did not record the program (exit code %d)\n' % code, 'err')
                self.program.finished(code)
                return
            console.write('\n(recorded; exit code %d) Replaying: breakpoints stop it; b steps back, B continues backwards\n' % code, 'sys')
            self._start([rr, 'replay', self.trace, '--', '--interpreter=mi3', '-q', '-nx'], cwd, env)
        threading.Thread(target=replay, daemon=True).start()
        return self.program

    def terminal_options(self):
        return ()

    def begin(self):
        self._req('-exec-continue')

    @property
    def record_unsupported(self):
        return 'rr records the whole program already'

    def _stopped(self, res):
        reason = res.get('reason', '')
        if reason.startswith('exited') or (reason == 'signal-received' and res.get('signal-name') == 'SIGKILL'):
            # the end of the recording: the replay stays there, and goes back from there
            self.session.on_suspended(res.get('thread-id', '1'), None, 0, 'pause', 'The end of the recording: Continue Backwards (B) goes back')
            return
        super()._stopped(res)

    def close(self):
        super().close()
        import shutil as sh
        sh.rmtree(os.path.dirname(self.trace), ignore_errors=True)
