"""More debugger backends: Node.js (JavaScript/TypeScript, Chrome DevTools Protocol over a WebSocket),
Kotlin (the IDE's JDI helper, like Java) and any Debug Adapter Protocol server (Delve for Go, lldb-dap for
C/C++/Rust where gdb is missing, e.g. macOS)."""
import base64
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from urllib.parse import quote, unquote, urlparse

from .debugger import DebugError, Frame, JavaBackend, elsewhere
from .javatools import RunSession
from .osdep import WINDOWS, kill_tree, popen_group_kwargs


# ====================================================================== minimal WebSocket client (RFC 6455)
class WebSocket:
    def __init__(self, url, timeout=10, sock=None):
        u = urlparse(url)
        self.sock = sock or socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + ('?' + u.query if u.query else '')
        self.sock.sendall(('GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                           'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n' % (path, u.hostname, u.port or 80, key)).encode())
        resp = b''
        while b'\r\n\r\n' not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError('websocket handshake failed')
            resp += chunk
        if b' 101 ' not in resp.split(b'\r\n', 1)[0]:
            raise OSError('websocket handshake refused: %s' % resp.split(b'\r\n', 1)[0].decode('latin-1'))
        self.buf = resp.split(b'\r\n\r\n', 1)[1]
        self.sock.settimeout(None)
        self.wlock = threading.Lock()

    def send(self, text):
        data = text.encode('utf-8')
        n = len(data)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack('>H', n)
        else:
            head.append(0x80 | 127)
            head += struct.pack('>Q', n)
        mask = os.urandom(4)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self.wlock:
            self.sock.sendall(bytes(head) + masked)

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError('closed')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        """Next text message, or None when the connection closes."""
        parts = []
        try:
            while True:
                b1, b2 = self._read(2)
                op, fin = b1 & 0x0F, b1 & 0x80
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack('>H', self._read(2))[0]
                elif n == 127:
                    n = struct.unpack('>Q', self._read(8))[0]
                mask = self._read(4) if b2 & 0x80 else None
                data = self._read(n)
                if mask:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if op == 8:
                    return None
                if op == 9:      # ping -> pong
                    with self.wlock:
                        self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                    continue
                if op in (0, 1, 2):
                    parts.append(data)
                    if fin:
                        return b''.join(parts).decode('utf-8', 'replace')
        except (OSError, ValueError):
            return None

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _js_escape(s):
    return re.sub(r'([.*+?^${}()|\[\]\\/])', r'\\\1', s)


def file_url(path):
    p = os.path.abspath(path).replace('\\', '/')
    if not p.startswith('/'):
        p = '/' + p
    return 'file://' + quote(p, safe='/:')


def url_path(url):
    if not url.startswith('file://'):
        return None
    p = unquote(urlparse(url).path)
    if WINDOWS and len(p) > 2 and p[0] == '/' and p[2] == ':':
        p = p[1:]
    return p


def _short(v):
    """CDP RemoteObject -> (type, display value, objectId or '')."""
    t = v.get('type', '')
    sub = v.get('subtype', '')
    if t == 'string':
        return 'string', json.dumps(v.get('value', ''), ensure_ascii=False), ''
    if t in ('number', 'boolean', 'bigint'):
        return t, str(v.get('unserializableValue') or v.get('description') or json.dumps(v.get('value'))), ''
    if t == 'undefined':
        return t, 'undefined', ''
    if sub == 'null':
        return 'null', 'null', ''
    return sub or t, v.get('description', t), v.get('objectId', '')


# ====================================================================== Node.js inspector
class NodeBackend:
    def __init__(self, app, rc):
        self.app, self.rc = app, rc
        self.session = None
        self.ws = None
        self.next_id = 0
        self.pending = {}
        self.scripts = {}           # scriptId -> path
        self.frames_raw = []
        self.started = False
        self.bp_ids = {}            # (path, row) -> breakpointId
        self.lock = threading.Lock()

    def launch(self, cmd, cwd, console, env, on_exit):
        # cmd = [node, *flags, script, *args] -> add --inspect-brk on a free port
        cmd = [cmd[0], '--inspect-brk=127.0.0.1:0'] + cmd[1:]

        def hook(text, kind):
            if self.ws or kind != 'err':
                return
            m = re.search(r'Debugger listening on (ws://\S+)', text)
            if m:
                threading.Thread(target=self._attach, args=(m.group(1),), daemon=True).start()
        self.program = RunSession(self.app, cmd, cwd, console, on_exit, env=env, on_text=hook)
        self.program.remote_ok = elsewhere(self.app)
        self.program.start()
        return self.program

    def _attach(self, url):
        try:
            sock = None
            if elsewhere(self.app):
                from .debugplace import node_socket
                sock = node_socket(self.app, urlparse(url).port)
            self.ws = WebSocket(url, sock=sock)
        except OSError as e:
            self.session.on_error('cannot connect to Node.js: %s' % e)
            return
        threading.Thread(target=self._reader, daemon=True).start()
        try:
            self._req('Runtime.enable')
            self._req('Debugger.enable')
            self._req('Debugger.setPauseOnExceptions', state='uncaught' if self.app.break_on_exceptions else 'none')
            for (path, row), cond in self.app.all_breakpoints(('javascript', 'typescript')):
                self.set_breakpoint(path, row, cond)
            self._req('Runtime.runIfWaitingForDebugger')
        except DebugError as e:
            self.session.on_error(str(e))

    def _reader(self):
        while True:
            msg = self.ws.recv()
            if msg is None:
                break
            try:
                m = json.loads(msg)
            except ValueError:
                continue
            if 'id' in m:
                q = self.pending.pop(m['id'], None)
                if q:
                    q.put(m)
            else:
                self._event(m.get('method', ''), m.get('params', {}))
        for q in list(self.pending.values()):
            q.put({'error': {'message': 'program exited'}})

    def _req(self, method, timeout=15, **params):
        if not self.ws:
            raise DebugError('not connected')
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            q = queue.Queue()
            self.pending[rid] = q
        try:
            self.ws.send(json.dumps({'id': rid, 'method': method, 'params': params}))
        except OSError:
            raise DebugError('program is not running')
        try:
            m = q.get(timeout=timeout)
        except queue.Empty:
            raise DebugError('Node.js did not answer %s' % method)
        if 'error' in m:
            raise DebugError(m['error'].get('message', 'error'))
        return m.get('result', {})

    def _event(self, method, p):
        if method == 'Runtime.executionContextDestroyed':
            # the script has finished: Node waits for the debugger to disconnect before it exits
            threading.Thread(target=self.ws.close, daemon=True).start()
        elif method == 'Debugger.scriptParsed':
            path = self.app.here(url_path(p.get('url', '')))
            if path:
                self.scripts[p['scriptId']] = path
        elif method == 'Debugger.paused':
            self.frames_raw = p.get('callFrames', [])
            reason = p.get('reason', 'other')
            if not self.started and reason in ('Break on start', 'other') and not p.get('hitBreakpoints'):
                self.started = True
                threading.Thread(target=lambda: self._safe('Debugger.resume'), daemon=True).start()
                return
            self.started = True
            top = self.frames_raw[0] if self.frames_raw else {}
            loc = top.get('location', {})
            path = self.scripts.get(loc.get('scriptId')) or self.app.here(url_path(top.get('url', '')))
            kind = 'breakpoint' if p.get('hitBreakpoints') else ('exception' if reason in ('exception', 'promiseRejection') else 'step')
            desc = ''
            if kind == 'exception':
                desc = (p.get('data') or {}).get('description', '').split('\n')[0]
            self.session.on_suspended('main', path, loc.get('lineNumber', 0) + 1, kind, desc)

    def _safe(self, method, **params):
        try:
            self._req(method, **params)
        except DebugError:
            pass

    def set_breakpoint(self, path, row, cond):
        self.remove_breakpoint(path, row)
        try:
            # match by folder + file name: the inspector's URL may spell the path differently (Windows short names, case)
            folder, name = os.path.split(self.app.there(path))
            pattern = '(^|/)' + _js_escape(os.path.basename(folder)) + '/' + _js_escape(name) + '$'
            log = self.app.logpoint(path, row) if hasattr(self.app, 'logpoint') else None
            if log:                                     # a logpoint: the condition prints and is false, so V8 does not stop
                printed = '(console.log(%s, (%s)), false)' % (json.dumps('\u2691 %s:%d %s =' % (os.path.basename(path), row + 1, log)), log)
                cond = '(%s) && %s' % (cond, printed) if cond else printed
            r = self._req('Debugger.setBreakpointByUrl', lineNumber=row, urlRegex=pattern, condition=cond or '')
            self.bp_ids[(path, row)] = r.get('breakpointId')
            self.session.on_bp_state(path, row, 'verified' if r.get('locations') else 'pending')
        except DebugError as e:
            self.session.on_error(str(e))

    def remove_breakpoint(self, path, row):
        bid = self.bp_ids.pop((path, row), None)
        if bid:
            self._safe('Debugger.removeBreakpoint', breakpointId=bid)

    def resume(self):
        self._req('Debugger.resume')

    def step(self, thread, kind):
        self._req({'over': 'Debugger.stepOver', 'into': 'Debugger.stepInto', 'out': 'Debugger.stepOut'}[kind])

    def restart_frame(self, thread, frame):
        if not 0 <= frame < len(self.frames_raw):
            raise DebugError('no such frame')
        self._req('Debugger.restartFrame', callFrameId=self.frames_raw[frame]['callFrameId'], mode='StepInto')

    def pause(self):
        self._req('Debugger.pause')

    def run_to(self, path, row):
        sid = next((k for k, v in self.scripts.items() if v == os.path.realpath(path)), None)
        if sid is None:
            raise DebugError('the script is not loaded')
        self._req('Debugger.continueToLocation', location={'scriptId': sid, 'lineNumber': row})

    def stop(self):
        if self.program:
            self.program.stop()

    def frames(self, thread):
        res = []
        for i, f in enumerate(self.frames_raw):
            loc = f.get('location', {})
            path = self.scripts.get(loc.get('scriptId')) or self.app.here(url_path(f.get('url', '')))
            line = loc.get('lineNumber', 0) + 1
            res.append(Frame(i, '%s:%d, %s' % (f.get('functionName') or '(anonymous)', line, os.path.basename(path or '?')), path, line))
        return res

    def _props(self, oid):
        r = self._req('Runtime.getProperties', objectId=oid, ownProperties=True, generatePreview=False)
        rows = []
        for p in r.get('result', []):
            if 'value' not in p or p.get('name') == '__proto__':
                continue
            t, val, child = _short(p['value'])
            rows.append((child, p['name'], t, val, bool(child)))
        return rows

    def variables(self, thread, frame):
        if frame >= len(self.frames_raw):
            return []
        f = self.frames_raw[frame]
        rows = []
        for sc in f.get('scopeChain', []):
            if sc.get('type') in ('local', 'closure', 'block', 'catch', 'script'):
                try:
                    rows += self._props(sc['object']['objectId'])
                except (DebugError, KeyError):
                    pass
        this = f.get('this')
        if this and this.get('type') == 'object' and this.get('objectId'):
            t, val, child = _short(this)
            rows.append((child, 'this', t, val, True))
        return rows

    def children(self, thread, ref):
        return self._props(ref)

    def evaluate(self, thread, frame, expr):
        if frame >= len(self.frames_raw):
            raise DebugError('not paused')
        r = self._req('Debugger.evaluateOnCallFrame', callFrameId=self.frames_raw[frame]['callFrameId'], expression=expr)
        if r.get('exceptionDetails'):
            raise DebugError(r['exceptionDetails'].get('exception', {}).get('description', 'error').split('\n')[0])
        t, val, child = _short(r.get('result', {}))
        return (child, expr, t, val, bool(child))

    def close(self):
        if self.ws:
            self.ws.close()


# ====================================================================== Debug Adapter Protocol
class _AdapterProgram:
    """Stands in for RunSession: the debug adapter runs the program and forwards its output."""

    def __init__(self, backend, console, on_exit):
        self.backend, self.console, self.on_exit = backend, console, on_exit
        self.exit_code = None
        self.started = time.time()

    @property
    def alive(self):
        return self.exit_code is None

    def finished(self, code):
        if self.exit_code is not None:
            return
        self.exit_code = code if code is not None else 0
        self.console.write('\nProcess finished with exit code %d\n' % self.exit_code, 'sys')
        self.backend.app.post(lambda: self.on_exit and self.on_exit(self))

    def send(self, text):
        self.console.write('(input is not supported in this debugger)\n', 'sys')

    def close_stdin(self):
        pass

    def stop(self):
        self.backend.stop()


class DapBackend:
    """kind: 'dlv' (Go, TCP), 'lldb' (lldb-dap / lldb-vscode, stdio)."""

    def __init__(self, app, rc, kind, exe, langs):
        self.app, self.rc, self.kind, self.exe, self.langs = app, rc, kind, exe, langs
        self.session = None
        self.proc = None
        self.sock = None
        self.seq = 0
        self.pending = {}
        self.lock = threading.Lock()
        self.thread = None
        self.var_refs = {}
        self.initialized = threading.Event()
        self.bps = {}            # path -> {row: cond}

    # transport
    def _write(self, msg):
        data = json.dumps(msg).encode('utf-8')
        frame = b'Content-Length: %d\r\n\r\n' % len(data) + data
        try:
            if self.sock:
                self.sock.sendall(frame)
            else:
                self.proc.stdin.write(frame)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            raise DebugError('debug adapter is gone')

    def _reader(self, rf):
        while True:
            length = None
            while True:
                try:
                    line = rf.readline()
                except OSError:              # reset by the stopped program (Windows)
                    line = b''
                if not line:
                    for q in list(self.pending.values()):
                        q.put({'success': False, 'message': 'debug adapter exited'})
                    self.program.finished(None)
                    return
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b'content-length:'):
                    length = int(line.split(b':', 1)[1])
            if length is None:
                continue
            try:
                m = json.loads(rf.read(length).decode('utf-8', 'replace'))
            except (OSError, ValueError):
                continue
            t = m.get('type')
            if t == 'response':
                q = self.pending.pop(m.get('request_seq'), None)
                if q:
                    q.put(m)
            elif t == 'event':
                self._event(m.get('event'), m.get('body') or {})
            elif t == 'request':       # runInTerminal etc.: not supported
                try:
                    self._write({'seq': 0, 'type': 'response', 'request_seq': m.get('seq'), 'command': m.get('command'),
                                 'success': False, 'message': 'not supported'})
                except DebugError:
                    pass

    def _req(self, command, timeout=20, **args):
        with self.lock:
            self.seq += 1
            seq = self.seq
            q = queue.Queue()
            self.pending[seq] = q
        self._write({'seq': seq, 'type': 'request', 'command': command, 'arguments': args})
        try:
            m = q.get(timeout=timeout)
        except queue.Empty:
            raise DebugError('debug adapter did not answer %s' % command)
        if not m.get('success'):
            raise DebugError(m.get('message') or (m.get('body') or {}).get('error', {}).get('format', 'failed'))
        return m.get('body') or {}

    # lifecycle
    def launch(self, cmd, cwd, console, env, on_exit):
        self.console = console
        self.program = _AdapterProgram(self, console, on_exit)
        program, args = cmd[0], cmd[1:]
        try:
            if self.kind == 'dlv':
                s = socket.socket()
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
                s.close()
                self.proc = subprocess.Popen([self.exe, 'dap', '--listen=127.0.0.1:%d' % port], cwd=cwd, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, **popen_group_kwargs())
                deadline = time.time() + 15
                while True:
                    try:
                        self.sock = socket.create_connection(('127.0.0.1', port), timeout=2)
                        break
                    except OSError:
                        if time.time() > deadline:
                            raise
                        time.sleep(0.1)
                self.sock.settimeout(None)
                rf = self.sock.makefile('rb')
            else:
                self.proc = subprocess.Popen([self.exe], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, env=env, **popen_group_kwargs())
                rf = self.proc.stdout
        except OSError as e:
            raise DebugError('cannot start %s: %s' % (os.path.basename(self.exe), e))
        threading.Thread(target=self._reader, args=(rf,), daemon=True).start()

        def boot():
            try:
                self.caps = self._req('initialize', clientID='tidea', clientName='Terminal IDEA', adapterID=self.kind, linesStartAt1=True,
                                      columnsStartAt1=True, pathFormat='path', supportsVariableType=True) or {}
                largs = {'program': program, 'args': args, 'cwd': cwd, 'stopOnEntry': False}
                if self.kind == 'dlv':
                    largs['mode'] = 'exec'
                    largs['outputMode'] = 'remote'     # program output comes back as DAP output events
                if env:
                    largs['env'] = {k: v for k, v in env.items() if k not in os.environ or os.environ[k] != v}
                threading.Thread(target=lambda: self._launch_req(largs), daemon=True).start()
                self.initialized.wait(15)
                for (path, row), cond in self.app.all_breakpoints(self.langs):
                    self.bps.setdefault(path, {})[row] = cond
                for path in list(self.bps):
                    self._send_bps(path)
                try:
                    self._req('setExceptionBreakpoints', filters=[])
                except DebugError:
                    pass
                self._req('configurationDone')
            except DebugError as e:
                self.session.on_error(str(e))
        threading.Thread(target=boot, daemon=True).start()
        return self.program

    def _launch_req(self, largs):
        try:
            self._req('launch', timeout=60, **largs)
        except DebugError as e:
            self.session.on_error('launch: %s' % e)
            self.program.finished(1)

    def _event(self, ev, b):
        s = self.session
        if ev == 'initialized':
            self.initialized.set()
        elif ev == 'output':
            cat = b.get('category', 'console')
            if cat in ('stdout', 'stderr') or b.get('output', '').startswith('\u2691'):   # and what logpoints print
                self.console.write(b.get('output', ''), 'out' if cat == 'stdout' else 'err')
                self.app.wake()
        elif ev == 'stopped':
            self.thread = b.get('threadId') or self.thread or 1
            reason = {'breakpoint': 'breakpoint', 'exception': 'exception', 'step': 'step', 'pause': 'pause',
                      'data breakpoint': 'breakpoint'}.get(b.get('reason'), 'step')

            def report():
                try:
                    st = self._req('stackTrace', threadId=self.thread, startFrame=0, levels=1).get('stackFrames', [])
                except DebugError:
                    st = []
                top = st[0] if st else {}
                path = (top.get('source') or {}).get('path')
                s.on_suspended(self.thread, os.path.realpath(path) if path else None, top.get('line', 0), reason, b.get('text', '') or b.get('description', ''))
            threading.Thread(target=report, daemon=True).start()
        elif ev == 'exited':
            self.program.finished(b.get('exitCode'))
        elif ev == 'terminated':
            self.program.finished(None)
            s.on_terminated(self.program.exit_code)

    def _send_bps(self, path):
        rows = self.bps.get(path, {})
        try:
            def spec(row, c):
                log = self.app.logpoint(path, row) if hasattr(self.app, 'logpoint') else None
                return dict({'line': row + 1}, **({'condition': c} if c else {}),
                            **({'logMessage': '\u2691 %s:%d %s = {%s}' % (os.path.basename(path), row + 1, log, log)} if log else {}))
            r = self._req('setBreakpoints', source={'path': path, 'name': os.path.basename(path)},
                          breakpoints=[spec(row, c) for row, c in sorted(rows.items())])
            for (row, _), bp in zip(sorted(rows.items()), r.get('breakpoints', [])):
                self.session.on_bp_state(path, row, 'verified' if bp.get('verified') else 'invalid')
        except DebugError as e:
            self.session.on_error(str(e))

    def set_breakpoint(self, path, row, cond):
        self.bps.setdefault(path, {})[row] = cond
        self._send_bps(path)

    def remove_breakpoint(self, path, row):
        self.bps.get(path, {}).pop(row, None)
        self._send_bps(path)

    def resume(self):
        self._req('continue', threadId=self.thread or 1)

    def step(self, thread, kind):
        self._req({'over': 'next', 'into': 'stepIn', 'out': 'stepOut'}[kind], threadId=thread or self.thread or 1)

    def pause(self):
        self._req('pause', threadId=self.thread or 1)

    # what the adapter can do (lldb-dap: data breakpoints; dlv: neither of them, unless its backend is rr)
    @property
    def restart_unsupported(self):
        return None if getattr(self, 'caps', {}).get('supportsRestartFrame') else '%s cannot start a function again' % os.path.basename(self.exe)

    def restart_frame(self, thread, frame):
        ids = getattr(self, '_frame_ids', [])
        if frame >= len(ids):
            raise DebugError('no such frame')
        self._req('restartFrame', frameId=ids[frame])

    @property
    def reversible(self):
        return bool(getattr(self, 'caps', {}).get('supportsStepBack'))

    def step_back(self, thread, kind):
        if kind == 'continue':
            self._req('reverseContinue', threadId=thread or self.thread or 1)
        else:
            self._req('stepBack', threadId=thread or self.thread or 1)

    @property
    def watch_unsupported(self):
        return None if getattr(self, 'caps', {}).get('supportsDataBreakpoints') else '%s cannot watch memory' % os.path.basename(self.exe)

    def add_watchpoint(self, thread, frame, expr, kind):
        ids = getattr(self, '_frame_ids', [])
        info = self._req('dataBreakpointInfo', name=expr, frameId=ids[frame] if frame < len(ids) else None)
        if not info.get('dataId'):
            raise DebugError(info.get('description') or 'it cannot be watched')
        self.data_bps = getattr(self, 'data_bps', [])
        access = {'write': 'write', 'read': 'read', 'access': 'readWrite'}[kind]
        if access not in (info.get('accessTypes') or [access]):
            raise DebugError('only %s can be watched' % ', '.join(info.get('accessTypes')))
        self.data_bps.append({'dataId': info['dataId'], 'accessType': access, 'expr': expr})
        self._send_data_bps()
        return expr

    def remove_watchpoint(self, number):
        self.data_bps = [b for b in getattr(self, 'data_bps', []) if b['expr'] != number]
        self._send_data_bps()

    def _send_data_bps(self):
        self._req('setDataBreakpoints', breakpoints=[{'dataId': b['dataId'], 'accessType': b['accessType']} for b in self.data_bps])

    def run_to(self, path, row):
        self.set_breakpoint(path, row, '')
        self._runto = (path, row)
        self.resume()

    def stop(self):
        try:
            self._req('disconnect', timeout=3, terminateDebuggee=True)
        except DebugError:
            pass
        kill_tree(self.proc, force=True)
        self.program.finished(None)

    def frames(self, thread):
        st = self._req('stackTrace', threadId=thread or self.thread or 1, startFrame=0, levels=60).get('stackFrames', [])
        self._frame_ids = [f.get('id') for f in st]
        res = []
        for i, f in enumerate(st):
            path = (f.get('source') or {}).get('path')
            res.append(Frame(i, '%s:%d' % (f.get('name', '?'), f.get('line', 0)), os.path.realpath(path) if path else None, f.get('line', 0)))
        if getattr(self, '_runto', None):
            p, r = self._runto
            self._runto = None
            self.remove_breakpoint(p, r)
        return res

    def _vars(self, ref):
        rows = []
        for v in self._req('variables', variablesReference=ref).get('variables', []):
            child = v.get('variablesReference', 0)
            rows.append((str(child) if child else '', v.get('name', ''), v.get('type', ''), v.get('value', ''), bool(child)))
        return rows

    def variables(self, thread, frame):
        ids = getattr(self, '_frame_ids', [])
        if frame >= len(ids):
            return []
        rows = []
        for sc in self._req('scopes', frameId=ids[frame]).get('scopes', []):
            if sc.get('expensive'):
                continue
            rows += self._vars(sc.get('variablesReference', 0))
        return rows

    def children(self, thread, ref):
        return self._vars(int(ref))

    def evaluate(self, thread, frame, expr):
        ids = getattr(self, '_frame_ids', [])
        r = self._req('evaluate', expression=expr, frameId=ids[frame] if frame < len(ids) else None, context='watch')
        child = r.get('variablesReference', 0)
        return (str(child) if child else '', expr, r.get('type', ''), r.get('result', ''), bool(child))

    def close(self):
        kill_tree(self.proc, force=True)


def lldb_dap():
    for n in ('lldb-dap', 'lldb-vscode'):
        p = shutil.which(n)
        if p:
            return p
    for v in range(30, 13, -1):
        p = shutil.which('lldb-dap-%d' % v) or shutil.which('lldb-vscode-%d' % v)
        if p:
            return p
    if os.path.exists('/usr/bin/xcrun'):
        try:
            r = subprocess.run(['xcrun', '-f', 'lldb-dap'], capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and os.path.exists(r.stdout.strip()):
                return r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def delve():
    p = shutil.which('dlv')
    if p:
        return p
    for d in ('~/go/bin', '/usr/local/go/bin'):
        q = os.path.join(os.path.expanduser(d), 'dlv' + ('.exe' if WINDOWS else ''))
        if os.path.isfile(q):
            return q
    return None


class KotlinBackend(JavaBackend):
    def _bp_target(self, path):
        pkg = ''
        try:
            with open(path, encoding='utf-8', errors='replace') as fh:
                m = re.search(r'^\s*package\s+([\w.]+)', fh.read(), re.M)
                pkg = m.group(1) if m else ''
        except OSError:
            pass
        return os.path.basename(path), pkg

    def _event(self, f):
        if f and f[0] == 'STARTED':
            # Kotlin breakpoints are not in all_breakpoints('java'): send them, then resume
            def boot():
                for (path, row), cond in self.app.all_breakpoints('kotlin'):
                    try:
                        self._bp(path, row, cond)
                    except DebugError:
                        pass
                try:
                    self._req('EXCBP', '1' if self.app.break_on_exceptions else '0')
                    self._req('RESUME')
                except DebugError as e:
                    self.session.on_error(str(e))
            threading.Thread(target=boot, daemon=True).start()
            return
        super()._event(f)


class DebugMixin:
    def start_debug(self, rc):
        lang = rc.get('lang', 'java')
        backend = None
        try:
            if lang in ('javascript', 'typescript'):
                cmd, cwd, env = self.program_command(rc)
                backend = NodeBackend(self, rc)
            elif lang == 'kotlin':
                from .languages import kotlin_main_class
                from .langx import out_paths
                from .javatools import java_bin
                src = self.rc_file(rc)
                if src.endswith('.kts'):
                    raise RuntimeError('Kotlin scripts (.kts) cannot be debugged; use a .kt file with main()')
                d, stem = out_paths(self.project.root, 'kotlin', src)
                import shlex
                cmd = [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0'] + \
                    shlex.split(rc.get('vm', '')) + ['-Dfile.encoding=UTF-8', '-cp', os.path.join(d, stem + '.jar'),
                                                       kotlin_main_class(src)] + shlex.split(rc.get('args', ''))
                cwd, env = self.rc_cwd(rc, os.path.dirname(src)), self.rc_env(rc)
                backend = KotlinBackend(self, rc)
            elif lang == 'go' and not self.debug_elsewhere() and delve() and not getattr(self, 'rr_next', False):
                cmd, cwd, env = self.program_command(rc)
                backend = DapBackend(self, rc, 'dlv', delve(), ('go',))
            elif lang in ('c', 'cpp', 'rust', 'go', 'asm') and not self.debug_elsewhere() and not shutil.which('gdb') and lldb_dap() and not getattr(self, 'rr_next', False):
                cmd, cwd, env = self.program_command(rc)
                backend = DapBackend(self, rc, 'lldb', lldb_dap(), ('c', 'cpp', 'rust', 'go', 'asm'))
        except (RuntimeError, ValueError) as e:
            self.status(str(e), error=True)
            return
        if backend is None:
            return super().start_debug(rc)
        self.bp_hits = {}
        from .debugger import DebugSession
        from .javatools import Console
        import shlex
        console = Console()
        self.run_console = console
        self.run_input = ''
        self.run_scroll = 0
        console.write('Debugging: ' + ' '.join(shlex.quote(c) for c in cmd) + '\n', 'sys')
        session = DebugSession(self, backend)
        self.debug = session
        session.pane = 'console'

        def exited(prog):
            if session.active:
                session.on_terminated(prog.exit_code)
        try:
            self.run_session = backend.launch(cmd, cwd, console, env, exited)
        except (DebugError, OSError) as e:
            self.debug = None
            self.status('Cannot start the debugger: %s' % e, error=True)
            return
        self.show_bottom('Debug', focus=False)
        self.status('Debugging %s — F8 step over, F7 step into, F9 resume, Ctrl+F2 stop' % rc['name'])

    def resolve_source(self, src):
        p = super().resolve_source(src)
        if p or not src or not self.project:
            return p
        base = os.path.basename(src)
        if base.endswith(('.kt', '.kts')):
            for f in self.project.walk_files(None, ('.kt', '.kts'), limit=5000):
                if f.endswith(os.sep + src.replace('/', os.sep)) or os.path.basename(f) == base:
                    return f
        return None
