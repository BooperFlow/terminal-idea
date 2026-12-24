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



# ---------------------------------------------------------------- new code in the running program
def _codes(code, out, prefix=''):
    """Every function in a compiled module by its qualified name (lambdas and comprehensions have no name to match).
    Python 3.10 and older have no co_qualname: the name is made as Python makes it, from what the code is in."""
    for c in code.co_consts:
        if hasattr(c, 'co_code'):
            name = getattr(c, 'co_qualname', None) or prefix + c.co_name
            if not name.endswith(('<lambda>', '>')) and '<' not in name.rsplit('.', 1)[-1]:
                out[name] = c
            function = c.co_flags & 0x1                 # CO_OPTIMIZED: a function; a class body has no such flag
            _codes(c, out, name + ('.<locals>.' if function else '.'))
    return out


SCRIPTS = []          # the namespaces of scripts the helper runs: they are no module in sys.modules


def _functions(names, path):
    """The functions of a module (its namespace) and of its classes: {qualified name: [function]} (a function may be found more than once)."""
    found = {}
    modname = names.get('__name__')

    def add(f):
        f = getattr(f, '__func__', f)
        code = getattr(f, '__code__', None)
        if code is not None and os.path.abspath(code.co_filename) == path:
            found.setdefault(f.__qualname__, [])
            if f not in found[f.__qualname__]:
                found[f.__qualname__].append(f)

    def visit_class(cls, seen):
        if cls in seen:
            return
        seen.add(cls)
        for v in list(vars(cls).values()):
            if isinstance(v, property):
                for g in (v.fget, v.fset, v.fdel):
                    if g:
                        add(g)
            elif isinstance(v, type) and v.__module__ == modname:
                visit_class(v, seen)
            elif callable(v) or isinstance(v, (staticmethod, classmethod)):
                add(v)
    seen = set()
    for v in list(names.values()):
        if isinstance(v, type) and v.__module__ == modname:
            visit_class(v, seen)
        elif callable(v):
            add(v)
    return found


def reload_code(paths):
    """The changed functions of these files get their new code; new functions and classes are added. -> [[file, changed, added, kept]]
    Calls that have begun end with the old code; the code at the top of a module is not run again."""
    import ast
    import linecache
    rows = []
    for path in paths:
        path = os.path.abspath(path)
        spaces = [vars(m) for m in list(sys.modules.values()) if os.path.abspath(getattr(m, '__file__', None) or '') == path]
        spaces += [ns for ns in SCRIPTS if os.path.abspath(ns.get('__file__') or '') == path and not any(ns is s for s in spaces)]
        if not spaces:
            continue
        with open(path, 'rb') as f:
            source = f.read()
        tree = ast.parse(source, path)
        new = _codes(compile(tree, path, 'exec'), {})
        linecache.checkcache(path)
        changed, added, kept = 0, [], []
        for names in spaces:
            for qualname, funcs in _functions(names, path).items():
                code = new.get(qualname)
                if code is None:
                    continue
                for f in funcs:
                    if f.__code__.co_code == code.co_code and f.__code__.co_consts == code.co_consts and f.__code__.co_firstlineno == code.co_firstlineno:
                        continue
                    if f.__code__.co_freevars != code.co_freevars:
                        kept.append(qualname)          # other variables of the enclosing function: only a restart gives it the new code
                        continue
                    f.__code__ = code
                    changed += 1
            # new functions and classes at the top of the module
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name not in names:
                    exec(compile(ast.Module([node], []), path, 'exec'), names)
                    added.append(node.name)
                elif isinstance(node, ast.ClassDef) and isinstance(names.get(node.name), type):
                    cls = names[node.name]
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name not in vars(cls):
                            ns = {}
                            exec(compile(ast.Module([item], []), path, 'exec'), names, ns)
                            fn = ns[item.name]
                            fn.__qualname__ = '%s.%s' % (cls.__qualname__, item.name)
                            setattr(cls, item.name, fn)
                            added.append('%s.%s' % (node.name, item.name))
        rows.append([path, changed, added, sorted(set(kept))])
    return rows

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
        self.logpoints = {}                     # (path, line) -> expression printed without stopping
        self.step_target = None                 # (function, frame, line) of a smart step into
        self.first = True
        threading.Thread(target=self._reader, daemon=True).start()

    # ---------------------------------------------------------------- channel
    def send(self, obj):
        with self.lock:
            self.cout.write(json.dumps(obj) + '\n')         # ASCII: a file name can be no UTF-8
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
            elif cmd == 'reload':                          # new code, also while it runs
                try:
                    self.reply(req, reload_code(req.get('paths') or []))
                except Exception as e:  # noqa: BLE001 - a syntax error, for example
                    self.reply(req, error='%s: %s' % (type(e).__name__, e))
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
            self.logpoints.pop((path, line), None)
            return []
        self.clear_break(path, line)
        import linecache
        if not linecache.getline(path, line).strip():
            self.send({'event': 'bpstate', 'path': path, 'line': line, 'state': 'invalid'})
            return []
        self.set_break(path, line, cond=req.get('cond') or None)
        if req.get('log'):
            self.logpoints[(path, line)] = req['log']
        else:
            self.logpoints.pop((path, line), None)
        self.send({'event': 'bpstate', 'path': path, 'line': line, 'state': 'verified'})
        self.retrace()
        return []

    def retrace(self):
        """bdb stops tracing when it goes on without breakpoints: a new one turns it on again in every thread of the program."""
        if not getattr(self, 'trace_off', False):
            return
        self.trace_off = False

        def wake(frame, event, arg):
            sys.settrace(self.trace_dispatch)            # calls made from now on in this thread
            frame.f_trace = self.trace_dispatch
            return self.trace_dispatch(frame, event, arg)
        threading.settrace(self.trace_dispatch)
        if hasattr(threading, 'settrace_all_threads'):          # Python 3.12+: a frame alone is not traced without it
            threading.settrace_all_threads(self.trace_dispatch)
            sys.settrace(None)                                 # but not this thread of the helper
        me = threading.get_ident()
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            while frame:
                if not self._is_internal(frame) and frame.f_trace is None:
                    frame.f_trace = wake
                frame = frame.f_back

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
        target = self.step_target
        if target and not self.break_here(frame):
            name, origin, line = target
            if frame.f_code.co_name == name and frame.f_back is origin:
                self.step_target = None                 # there: it stops at the first line
            elif frame is origin and frame.f_lineno == line or frame is not origin and self._called_from(frame, origin):
                self.set_step()                         # still the line, or a call it makes on the way
                return
            else:
                self.step_target = None                 # it was not called: it stops where it is
        else:
            self.step_target = None
        key = (self.canonic(frame.f_code.co_filename), frame.f_lineno)
        if key in self.logpoints and self.get_break(*key):
            expr = self.logpoints[key]
            try:
                value = _repr.repr(eval(expr, frame.f_globals, frame.f_locals))
            except Exception as e:  # noqa: BLE001 - the error is what is logged
                value = '%s: %s' % (type(e).__name__, e)
            self.send({'event': 'log', 'path': key[0], 'line': key[1], 'text': '%s = %s' % (expr, value)})
            if not self.stop_here(frame):
                return                                  # a logpoint: the program goes on
        reason = 'breakpoint' if self.break_here(frame) or self.get_break(self.canonic(frame.f_code.co_filename), frame.f_lineno) else 'step'
        self.interaction(frame, None, reason, '')

    @staticmethod
    def _called_from(frame, origin):
        f = frame.f_back
        while f is not None:
            if f is origin:
                return True
            f = f.f_back
        return False

    def user_return(self, frame, value):
        pass

    def user_exception(self, frame, exc_info):
        pass

    def set_continue(self):
        if self.exc_names or not hasattr(threading, 'settrace_all_threads'):
            # keep tracing: raised exceptions of the chosen classes stop the program, and older Pythons cannot turn it on again from here
            self._set_stopinfo(self.botframe, None, -1)
        else:
            super().set_continue()
            self.trace_off = not self.breaks          # bdb has stopped tracing: a new breakpoint turns it on again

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
                    if kind.startswith('into:'):        # into that call of the line, past the others
                        self.step_target = (kind[5:], f, f.f_lineno)
                        self.set_step()
                    elif kind == 'into':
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
                    self.stopped_by_ide = True
                    self.set_quit()
                    return
                if cmd == 'restart':
                    line = self.restart(frame, int(req.get('frame', 0)))
                    self.reply(req, [])
                    self.line_of[id(frame)] = line
                    self.send({'event': 'suspended', 'reason': 'step', 'path': self.canonic(frame.f_code.co_filename), 'line': line, 'desc': ''})
                    continue
                self.reply(req, self.query(req))
            except Exception as e:  # noqa: BLE001 - report evaluation errors to the IDE
                self.reply(req, error='%s: %s' % (type(e).__name__, e))

    def restart(self, frame, index):
        """Go back to the first line of the function (Python can only jump inside the frame that is running; the variables keep their values)."""
        top = self.stack[0] if self.stack else frame
        if index != 0 or top is not frame:
            raise ValueError('in Python only the function that is running can start again')
        code = frame.f_code
        if code.co_name == '<module>':
            raise ValueError('a module cannot start again')
        import dis
        lines = sorted({ln for _, ln in dis.findlinestarts(code) if ln and ln > code.co_firstlineno})
        if not lines:
            raise ValueError('the function has no lines')
        frame.f_lineno = lines[0]
        return lines[0]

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
                if f.f_code.co_name == '<module>' and k in ('In', 'Out', 'display', '_') or k.startswith('__') or type(v).__name__ in ('module', 'function', 'builtin_function_or_method', 'type') and f.f_code.co_name == '<module>':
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


def attach_child(port):
    """Before the program begins: it tells the IDE who it is and waits for its breakpoints."""
    import socket
    sock = socket.create_connection(('127.0.0.1', port), timeout=30)
    sock.settimeout(None)
    dbg = LiveDebugger(sock.makefile('r', encoding='utf-8'), sock.makefile('w', encoding='utf-8'))
    dbg.trace_everything()

    def forked():                               # a copy made by fork is not debugged: it would share the connection
        sys.settrace(None)
        threading.settrace(None)
    if hasattr(os, 'register_at_fork'):
        os.register_at_fork(after_in_child=forked)
    argv = getattr(sys, 'orig_argv', None) or [sys.executable] + sys.argv     # orig_argv: Python 3.10 and newer
    dbg.send({'event': 'started', 'pid': os.getpid(), 'argv': argv})
    dbg.started.wait(30)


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
    SCRIPTS.append(glb)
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
elif __name__ == 'tidea_child':           # a Python program started by the one that is debugged
    attach_child(globals()['PORT'])
