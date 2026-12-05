"""Python debugger backend for Terminal IDEA (runs under the user's python3; stdlib only).

Usage: python3 -u pydebug_helper.py PORT script.py [args...]   (connects to the IDE on 127.0.0.1:PORT)
Control channel: JSON lines. Requests {"id", "cmd", ...} -> {"id", "rows"|"error"}; events {"event", ...}.
The program's own stdin/stdout/stderr are untouched (they go to the IDE console).
"""
import bdb
import json
import os
import queue
import reprlib
import sys
import threading
import traceback

HELPER = os.path.abspath(__file__)
_repr = reprlib.Repr()
_repr.maxstring = 300
_repr.maxother = 200
_repr.maxlist = _repr.maxtuple = _repr.maxdict = _repr.maxset = 12
SCALARS = (int, float, complex, bool, str, bytes, type(None))


class Debugger(bdb.Bdb):
    def __init__(self, cin, cout):
        super().__init__()
        self.cin, self.cout = cin, cout
        self.lock = threading.Lock()
        self.commands = queue.Queue()
        self.objects = {}
        self.stack = []
        self.started = threading.Event()
        self.stop_on_uncaught = True
        self.exc_names = set()
        self.first = True
        threading.Thread(target=self._reader, daemon=True).start()

    # ---------------------------------------------------------------- channel
    def send(self, obj):
        with self.lock:
            self.cout.write(json.dumps(obj, ensure_ascii=False) + '\n')
            self.cout.flush()

    def lines(self):
        try:
            yield from self.cin
        except (OSError, ValueError):               # the IDE is gone
            return

    def _reader(self):
        for line in self.lines():
            try:
                req = json.loads(line)
            except ValueError:
                continue
            cmd = req.get('cmd')
            if cmd in ('bp', 'bpdel', 'excbp'):           # allowed while running
                self.reply(req, self.breakpoint_cmd(req))
            elif cmd == 'run':
                self.reply(req, [])
                self.started.set()
            elif cmd == 'pause':
                self.set_step()
                self.reply(req, [])
            elif cmd == 'detach':
                self.reply(req, [])
                break
            else:
                self.commands.put(req)
        self.closed()

    def closed(self):
        self.commands.put({'cmd': 'stop'})
        self.started.set()

    def reply(self, req, rows=None, error=None):
        msg = {'id': req.get('id')}
        if error is not None:
            msg['error'] = error
        else:
            msg['rows'] = rows or []
        self.send(msg)

    # ---------------------------------------------------------------- breakpoints
    def breakpoint_cmd(self, req):
        cmd = req['cmd']
        if cmd == 'excbp':
            self.stop_on_uncaught = bool(req.get('on'))
            self.exc_names = set(req.get('names') or [])
            return []
        path, line = self.canonic(req['path']), int(req['line'])
        if cmd == 'bpdel':
            self.clear_break(path, line)
            return []
        self.clear_break(path, line)
        import linecache
        if not linecache.getline(path, line).strip():
            self.send({'event': 'bpstate', 'path': path, 'line': line, 'state': 'invalid'})
            return []
        self.set_break(path, line, cond=req.get('cond') or None)
        self.send({'event': 'bpstate', 'path': path, 'line': line, 'state': 'verified'})
        return []

    # ---------------------------------------------------------------- stopping
    def user_line(self, frame):
        if self._is_internal(frame):
            self.set_step()
            return
        if self.first:   # don't stop on the first line like pdb: run to the first breakpoint
            self.first = False
            if not self.break_here(frame):
                self.set_continue()
                return
        reason = 'breakpoint' if self.break_here(frame) or self.get_break(self.canonic(frame.f_code.co_filename), frame.f_lineno) else 'step'
        self.interaction(frame, None, reason, '')

    def user_return(self, frame, value):
        pass

    def user_exception(self, frame, exc_info):
        pass

    def set_continue(self):
        if self.exc_names:          # keep tracing so raised exceptions of the chosen classes stop the program
            self._set_stopinfo(self.botframe, None, -1)
        else:
            super().set_continue()

    def dispatch_exception(self, frame, arg):
        if self.exc_names and not self._is_internal(frame):
            et, ev, tb = arg
            names = set()
            for c in getattr(et, '__mro__', ()):
                names.add(c.__name__)
                names.add('%s.%s' % (c.__module__, c.__name__))
            if names & self.exc_names and not getattr(ev, '_tidea_seen', False):
                try:
                    ev._tidea_seen = True
                except Exception:  # noqa: BLE001
                    pass
                self.interaction(frame, None, 'exception', '%s: %s' % (et.__name__, ev))
                if self.quitting:
                    raise bdb.BdbQuit
                return self.trace_dispatch
        return super().dispatch_exception(frame, arg)

    def _is_internal(self, frame):
        fn = frame.f_code.co_filename
        return fn == HELPER or fn.startswith('<') or os.path.basename(fn) == 'bdb.py'

    def interaction(self, frame, tb, reason, desc):
        stack, _ = self.get_stack(frame, tb)
        self.stack = [f for f, _ in stack if not self._is_internal(f)][::-1]   # innermost first
        self.line_of = {id(f): ln for f, ln in stack}
        self.objects = {}
        top = self.stack[0] if self.stack else frame
        self.send({'event': 'suspended', 'reason': reason, 'path': self.canonic(top.f_code.co_filename),
                   'line': self.line_of.get(id(top), top.f_lineno), 'desc': desc})
        while True:
            req = self.commands.get()
            cmd = req.get('cmd')
            try:
                if cmd == 'continue':
                    self.reply(req, [])
                    self.set_continue()
                    return
                if cmd == 'step':
                    kind = req.get('kind')
                    f = self.stack[0] if self.stack else frame
                    self.reply(req, [])
                    if kind == 'into':
                        self.set_step()
                    elif kind == 'out':
                        self.set_return(f)
                    else:
                        self.set_next(f)
                    return
                if cmd == 'runto':
                    self.set_break(self.canonic(req['path']), int(req['line']), temporary=True)
                    self.reply(req, [])
                    self.set_continue()
                    return
                if cmd == 'stop':
                    self.reply(req, [])
                    self.set_quit()
                    return
                self.reply(req, self.query(req))
            except Exception as e:  # noqa: BLE001 - report evaluation errors to the IDE
                self.reply(req, error='%s: %s' % (type(e).__name__, e))

    # ---------------------------------------------------------------- inspection
    def query(self, req):
        cmd = req['cmd']
        if cmd == 'frames':
            rows = []
            for i, f in enumerate(self.stack):
                name = f.f_code.co_name
                rows.append([i, '<module>' if name == '<module>' else name, self.canonic(f.f_code.co_filename),
                             self.line_of.get(id(f), f.f_lineno)])
            return rows
        if cmd == 'vars':
            f = self.stack[int(req['frame'])]
            names = f.f_locals
            rows = []
            for k, v in list(names.items()):
                if k.startswith('__') or type(v).__name__ in ('module', 'function', 'builtin_function_or_method', 'type') and f.f_code.co_name == '<module>':
                    continue
                rows.append(self.var(k, v))
            return rows
        if cmd == 'children':
            obj = self.objects.get(int(req['ref']))
            if obj is None:
                raise ValueError('object is no longer available')
            return self.children(obj)
        if cmd == 'eval':
            f = self.stack[int(req['frame'])]
            value = eval(req['expr'], f.f_globals, f.f_locals)
            return [self.var(req['expr'], value)]
        if cmd == 'set':
            f = self.stack[int(req['frame'])]
            value = eval(req['expr'], f.f_globals, f.f_locals)
            name = req['name']
            if name in f.f_code.co_varnames or name in f.f_locals:
                f.f_locals[name] = value
                if sys.version_info < (3, 13):          # older Pythons: copy the dict back into the fast locals
                    import ctypes
                    ctypes.pythonapi.PyFrame_LocalsToFast(ctypes.py_object(f), ctypes.c_int(0))
            else:
                f.f_globals[name] = value
            return [self.var(name, value)]
        raise ValueError('unknown command %s' % cmd)

    def var(self, name, v):
        expandable = not isinstance(v, SCALARS) and (
            isinstance(v, (list, tuple, set, frozenset, dict)) and len(v) > 0 or hasattr(v, '__dict__') and not callable(v)
            or hasattr(v, '__slots__'))
        ref = ''
        if expandable:
            self.objects[id(v)] = v
            ref = str(id(v))
        if isinstance(v, str):
            value = repr(v) if len(v) <= 300 else repr(v[:300]) + '…'
        elif isinstance(v, (list, tuple, set, frozenset, dict)):
            value = '%s (%d) %s' % (type(v).__name__, len(v), _repr.repr(v))
        else:
            try:
                value = _repr.repr(v)
            except Exception:  # noqa: BLE001
                value = '<%s>' % type(v).__name__
        return [ref, str(name), type(v).__name__, value, 1 if expandable else 0]

    def children(self, obj):
        if isinstance(obj, dict):
            return [self.var(repr(k), v) for k, v in list(obj.items())[:500]]
        if isinstance(obj, (list, tuple)):
            return [self.var('[%d]' % i, v) for i, v in enumerate(obj[:500])]
        if isinstance(obj, (set, frozenset)):
            return [self.var('•', v) for v in list(obj)[:500]]
        rows = []
        attrs = dict(getattr(obj, '__dict__', {}))
        for s in getattr(type(obj), '__slots__', ()):
            if hasattr(obj, s):
                attrs[s] = getattr(obj, s)
        for k, v in attrs.items():
            rows.append(self.var(k, v))
        return rows


class LiveDebugger(Debugger):
    """In a program that is running already: it keeps tracing, and the program goes on when the IDE disconnects."""

    def __init__(self, cin, cout):
        self.detached = False
        self.turn = threading.RLock()           # one thread is shown at a time
        super().__init__(cin, cout)
        self.reset()
        self.first = False
        self.botframe = sys._getframe()
        while self.botframe.f_back:
            self.botframe = self.botframe.f_back
        self.set_continue()

    def set_continue(self):
        self._set_stopinfo(self.botframe, None, -1)

    def trace_everything(self):
        if hasattr(threading, 'settrace_all_threads'):
            threading.settrace_all_threads(self.trace_dispatch)
        else:
            threading.settrace(self.trace_dispatch)
        sys.settrace(self.trace_dispatch)
        self.mark()

    def mark(self):
        """Functions that have begun before are traced only when their frames say so."""
        me = threading.get_ident()
        for ident, frame in sys._current_frames().items():
            while frame:
                if not self._is_internal(frame) and (ident != me or frame.f_code.co_filename != HELPER):
                    frame.f_trace = self.trace_dispatch
                frame = frame.f_back

    def breakpoint_cmd(self, req):
        rows = super().breakpoint_cmd(req)
        if req['cmd'] == 'bp':
            self.mark()
        return rows

    def trace_dispatch(self, frame, event, arg):
        if self.detached:
            sys.settrace(None)
            frame.f_trace = None
            return None
        return super().trace_dispatch(frame, event, arg)

    def user_line(self, frame):
        if not self._is_internal(frame) and not self.detached:
            super().user_line(frame)

    def interaction(self, frame, tb, reason, desc):
        with self.turn:
            if not self.detached:
                super().interaction(frame, tb, reason, desc)

    def closed(self):
        self.detached = True
        self.clear_all_breaks()
        if hasattr(threading, 'settrace_all_threads'):
            threading.settrace_all_threads(None)
        threading.settrace(None)
        self.commands.put({'cmd': 'continue'})

    def reply(self, req, rows=None, error=None):
        try:
            super().reply(req, rows, error)
        except (OSError, ValueError):
            pass


def attach(port):
    import socket
    sock = socket.create_connection(('127.0.0.1', port), timeout=30)
    sock.settimeout(None)
    dbg = LiveDebugger(sock.makefile('r', encoding='utf-8'), sock.makefile('w', encoding='utf-8'))
    dbg.trace_everything()
    dbg.send({'event': 'started'})


def main():
    import socket
    sock = socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=30)
    sock.settimeout(None)
    cin = sock.makefile('r', encoding='utf-8')
    cout = sock.makefile('w', encoding='utf-8')
    script = os.path.abspath(sys.argv[2])
    sys.argv = [script] + sys.argv[3:]
    sys.path[0] = os.path.dirname(script)
    dbg = Debugger(cin, cout)
    dbg.send({'event': 'started'})
    dbg.started.wait()
    with open(script, 'rb') as f:
        code = compile(f.read(), script, 'exec')
    glb = {'__name__': '__main__', '__file__': script, '__builtins__': __builtins__}
    code_rc = 0
    try:
        dbg.run(code, glb)
    except bdb.BdbQuit:
        code_rc = 1
    except SystemExit as e:
        code_rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException as e:  # noqa: BLE001 - uncaught exception in the user's program
        tb = e.__traceback__
        if dbg.stop_on_uncaught and tb is not None:
            last = tb
            while last.tb_next:
                last = last.tb_next
            dbg.reset()
            try:
                dbg.interaction(last.tb_frame, tb, 'exception', '%s: %s' % (type(e).__name__, e))
            except bdb.BdbQuit:
                pass
        sys.settrace(None)
        traceback.print_exception(type(e), e, tb.tb_next if tb else None)
        code_rc = 1
    finally:
        sys.settrace(None)
        sys.stdout.flush()
        sys.stderr.flush()
    dbg.send({'event': 'terminated', 'code': code_rc})
    os._exit(code_rc)


if __name__ == '__main__':
    main()
elif __name__ == 'tidea_live':            # put into a running program by gdb
    attach(globals()['PORT'])
