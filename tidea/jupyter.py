"""Jupyter kernels of other languages (R, Julia, Kotlin…, also a Python with ipykernel): the kernels that Jupyter has installed are
started and talked to with Jupyter's messages. Their transport is ZeroMQ; the little of it this needs is here (ZMTP 3.0 over TCP
with the NULL mechanism: DEALER and SUB sockets), so nothing has to be installed for it."""
import datetime
import glob
import hashlib
import hmac
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .osdep import WINDOWS, kill_tree, popen_group_kwargs

DELIM = b'<IDS|MSG>'
INSTALL = {'r': 'R -e "install.packages(\'IRkernel\'); IRkernel::installspec()"', 'julia': 'julia -e "using Pkg; Pkg.add(\\"IJulia\\")"',
           'kotlin': 'pip install kotlin-jupyter-kernel', 'python': 'pip install ipykernel && python -m ipykernel install --user',
           'scala': 'install almond (https://almond.sh)', 'javascript': 'npm install -g tslab && tslab install'}


# ====================================================================== kernels that are installed
def kernel_dirs():
    home = os.path.expanduser('~')
    dirs = [d for d in os.environ.get('JUPYTER_PATH', '').split(os.pathsep) if d]
    if sys.platform == 'darwin':
        dirs.append(os.path.join(home, 'Library', 'Jupyter'))
    elif WINDOWS:
        dirs.append(os.path.join(os.environ.get('APPDATA', home), 'jupyter'))
    else:
        dirs.append(os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.join(home, '.local', 'share'), 'jupyter'))
    dirs.append(os.path.join(sys.prefix, 'share', 'jupyter'))
    if WINDOWS:
        dirs.append(os.path.join(os.environ.get('PROGRAMDATA', 'C:\\ProgramData'), 'jupyter'))
    else:
        dirs += ['/usr/local/share/jupyter', '/usr/share/jupyter', '/opt/homebrew/share/jupyter']
    return [os.path.join(d, 'kernels') for d in dirs]


def kernelspecs():
    """{name: kernel.json with 'name' and 'dir'} of the installed kernels; the first folder that has a name wins."""
    specs = {}
    for folder in kernel_dirs():
        for path in sorted(glob.glob(os.path.join(folder, '*', 'kernel.json'))):
            name = os.path.basename(os.path.dirname(path)).lower()
            if name in specs:
                continue
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get('argv'):
                specs[name] = dict(data, name=name, dir=os.path.dirname(path))
    return specs


def spec_for(meta, specs=None):
    """The kernel for a notebook's metadata: its kernelspec by name, or one of its language."""
    specs = kernelspecs() if specs is None else specs
    ks = (meta or {}).get('kernelspec') or {}
    lang = (ks.get('language') or ((meta or {}).get('language_info') or {}).get('name') or '').lower()
    if ks.get('name', '').lower() in specs:
        return specs[ks['name'].lower()]
    return next((s for s in specs.values() if (s.get('language') or '').lower() == lang), None)


# ====================================================================== ZeroMQ, the part that is needed
class Zmq:
    """One DEALER or SUB socket of ZeroMQ on TCP (ZMTP 3.0, NULL mechanism)."""

    def __init__(self, port, kind, identity=b'', host='127.0.0.1', timeout=10):
        self.kind = kind
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.sendall(b'\xff' + b'\0' * 8 + b'\x7f' + b'\x03\x00' + b'NULL'.ljust(20, b'\0') + b'\0' + b'\0' * 31)
        peer = self._exact(64)
        if peer[0] != 0xff or peer[9] != 0x7f or peer[10] < 3:
            raise OSError('it does not speak ZeroMQ 3')
        props = self._prop(b'Socket-Type', kind.encode()) + (self._prop(b'Identity', identity) if kind == 'DEALER' else b'')
        self._frame(b'\x05READY' + props, command=True)
        while True:
            flags, body = self._read_frame()
            if flags & 4:
                if body[1:1 + body[0]] == b'READY':
                    break
                if body[1:1 + body[0]] == b'ERROR':
                    raise OSError('ZeroMQ: %s' % body[7:].decode('utf-8', 'replace'))
        self.sock.settimeout(None)
        self.lock = threading.Lock()
        if kind == 'SUB':
            self.send([b'\x01'])                    # subscribe to every message (ZMTP 3.0 does it with a message)

    @staticmethod
    def _prop(name, value):
        return bytes([len(name)]) + name + struct.pack('>I', len(value)) + value

    def _exact(self, n):
        data = b''
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise OSError('closed')
            data += chunk
        return data

    def _frame(self, data, more=False, command=False):
        flags = (1 if more else 0) | (4 if command else 0) | (2 if len(data) > 255 else 0)
        size = struct.pack('>Q', len(data)) if len(data) > 255 else bytes([len(data)])
        self.sock.sendall(bytes([flags]) + size + data)

    def _read_frame(self):
        flags = self._exact(1)[0]
        size = struct.unpack('>Q', self._exact(8))[0] if flags & 2 else self._exact(1)[0]
        return flags, self._exact(size)

    def send(self, frames):
        with self.lock:
            for i, f in enumerate(frames):
                self._frame(f, more=i < len(frames) - 1)

    def recv(self):
        """The frames of the next message (commands such as PING are skipped)."""
        frames = []
        while True:
            flags, body = self._read_frame()
            if flags & 4:
                continue
            frames.append(body)
            if not flags & 1:
                return frames

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# ====================================================================== Jupyter's messages
class Session:
    def __init__(self, key):
        self.key = key
        self.id = uuid.uuid4().hex

    def sign(self, parts):
        if not self.key:
            return b''
        h = hmac.new(self.key, digestmod=hashlib.sha256)
        for p in parts:
            h.update(p)
        return h.hexdigest().encode()

    def message(self, kind, content, parent=None):
        header = {'msg_id': uuid.uuid4().hex, 'username': 'tidea', 'session': self.id, 'msg_type': kind, 'version': '5.3',
                  'date': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        parts = [json.dumps(x).encode() for x in (header, parent or {}, {}, content)]
        return header, [DELIM, self.sign(parts)] + parts

    def parse(self, frames):
        """-> (header, parent header, content) or None when it is no message or its signature is wrong."""
        try:
            i = frames.index(DELIM)
        except ValueError:
            return None
        parts = frames[i + 2:i + 6]
        if len(parts) < 4 or self.key and not hmac.compare_digest(frames[i + 1], self.sign(parts)):
            return None
        header, parent, _, content = (json.loads(p.decode('utf-8', 'replace') or '{}') for p in parts)
        return header, parent, content


def plain(data):
    """The results of a kernel as the notebook keeps them: {mime type: text}."""
    res = {}
    for k, v in (data or {}).items():
        if isinstance(v, str):
            res[k] = v
        elif isinstance(v, list):
            res[k] = ''.join(map(str, v))
        else:
            res[k] = json.dumps(v)
    res.setdefault('text/plain', '')
    return res


class JupyterKernel:
    """A kernel of Jupyter for a notebook: Kernel's interface (run, interrupt, stop) with Jupyter's messages."""
    there = False

    def __init__(self, app, b, spec, folder, on_event, on_ended):
        self.app, self.b, self.spec = app, b, spec
        self.on_event, self.on_ended = on_event, on_ended
        self.key = uuid.uuid4().hex.encode()
        self.session = Session(self.key)
        self.folder, self.starts, self.stopping = folder, 0, False
        self.output = []
        self.current = None                  # msg_id of the request that runs
        self.state = {}
        self.ready = threading.Event()
        self.error = None
        self.info, self.iopub_seen = None, False
        self.life = threading.Lock()         # starting and stopping the process: a start again after stop() starts nothing
        self._start()

    def _start(self):
        """The kernel on free ports. One that ends before it answers is started once more (a port may have been taken meanwhile)."""
        self.starts += 1
        spec, folder = self.spec, self.folder
        self.ports = {name: free_port() for name in ('shell', 'iopub', 'stdin', 'control', 'hb')}
        conn = dict({'%s_port' % k: v for k, v in self.ports.items()}, ip='127.0.0.1', key=self.key.decode(), transport='tcp',
                    signature_scheme='hmac-sha256', kernel_name=spec['name'])
        if getattr(self, 'conn_file', None):           # of the start before: its key is not needed any more
            try:
                os.remove(self.conn_file)
            except OSError:
                pass
        fd, self.conn_file = tempfile.mkstemp(prefix='tidea-kernel-', suffix='.json')
        with os.fdopen(fd, 'w') as f:
            json.dump(conn, f)
        argv = [a.replace('{connection_file}', self.conn_file).replace('{resource_dir}', spec['dir']) for a in spec['argv']]
        env = dict(os.environ, **{k: str(v) for k, v in (spec.get('env') or {}).items()})
        with self.life:
            if self.stopping:                   # stopped while the kernel that ended at once was about to start again
                return
            self.proc = proc = subprocess.Popen(argv, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                stderr=subprocess.STDOUT, **popen_group_kwargs())
        threading.Thread(target=self._log, args=(proc,), daemon=True).start()
        threading.Thread(target=self._connect, args=(proc,), daemon=True).start()

    def _log(self, proc):
        for raw in proc.stdout:
            self.output.append(raw.decode('utf-8', 'replace'))
            del self.output[:-60]
        proc.wait()
        if proc is not self.proc:
            return
        if not self.ready.is_set() and not self.stopping and self.starts < 2:
            self.output.append('(the kernel ended at once, exit code %s: it is started again)\n' % proc.returncode)
            for s in ('shell', 'iopub', 'stdin', 'control'):
                if getattr(self, s, None):
                    getattr(self, s).close()
                    setattr(self, s, None)
            self._start()
            return
        self.ready.set()
        self.on_ended()

    def _connect(self, proc):
        """The kernel opens its ports when it has started (a JVM or Julia takes a while)."""
        ident = self.session.id.encode()
        ports = self.ports                              # those of this start
        end = time.time() + 120
        while True:
            socks = {}
            try:
                socks['shell'] = Zmq(ports['shell'], 'DEALER', ident)
                socks['iopub'] = Zmq(ports['iopub'], 'SUB')
                socks['stdin'] = Zmq(ports['stdin'], 'DEALER', ident)      # the same identity: input requests come to it
                socks['control'] = Zmq(ports['control'], 'DEALER', ident)
                if proc is not self.proc:
                    raise OSError('started again')
                for name, sock in socks.items():
                    setattr(self, name, sock)
                break
            except OSError as e:
                for sock in socks.values():
                    sock.close()
                if proc is not self.proc:
                    return                              # it was started again
                if proc.poll() is not None or time.time() > end:
                    if proc.poll() is not None and self.starts < 2 and not self.stopping:
                        return                          # _log starts it again
                    self.error = 'the kernel did not start: %s' % (''.join(self.output[-5:]).strip() or e)
                    self.ready.set()
                    return
                time.sleep(0.3)
        for name in ('shell', 'iopub', 'stdin', 'control'):
            threading.Thread(target=self._reader, args=(name,), daemon=True).start()
        # the subscription reaches the kernel a moment later: ask until the answer and the messages of iopub come
        while not (self.info and self.iopub_seen) and time.time() < end and proc.poll() is None:
            self.request('shell', 'kernel_info_request', {})
            for _ in range(10):
                if self.info and self.iopub_seen:
                    break
                time.sleep(0.05)
        if self.info and self.iopub_seen:
            self.ready.set()
        elif proc is not self.proc or proc.poll() is not None and self.starts < 2 and not self.stopping:
            return                                      # started again (by _log)
        else:
            self.error = 'the kernel does not answer'
            self.ready.set()

    def request(self, channel, kind, content, parent=None):
        header, frames = self.session.message(kind, content, parent)
        try:
            getattr(self, channel).send(frames)
        except (OSError, AttributeError):
            pass
        return header

    def _reader(self, name):
        sock = getattr(self, name)
        while True:
            try:
                frames = sock.recv()
            except OSError:
                return
            msg = self.session.parse(frames)
            if msg:
                self._message(name, *msg)

    def _message(self, channel, header, parent, content):
        kind = header.get('msg_type')
        if channel == 'iopub':
            self.iopub_seen = True
        if kind == 'kernel_info_reply':
            self.info = content
            return
        if parent.get('msg_id') != self.current or self.current is None:
            return
        if channel == 'stdin' and kind == 'input_request':
            self.input_parent = header
            self.on_event({'event': 'input', 'prompt': content.get('prompt', '')})
        elif kind == 'stream':
            self.on_event({'event': 'stream', 'name': content.get('name', 'stdout'), 'text': content.get('text', '')})
        elif kind == 'execute_result':
            self.on_event({'event': 'result', 'data': plain(content.get('data')), 'n': content.get('execution_count') or 0})
        elif kind in ('display_data', 'update_display_data'):
            self.on_event({'event': 'display', 'data': plain(content.get('data'))})
        elif kind == 'error':
            self.state['failed'] = True
            self.on_event({'event': 'error', 'ename': content.get('ename', ''), 'evalue': content.get('evalue', ''),
                           'traceback': content.get('traceback') or []})
        elif kind == 'execute_reply':
            self.state['reply'] = content
            if content.get('status') != 'ok':
                self.state['failed'] = True
            self._maybe_done()
        elif kind == 'status' and content.get('execution_state') == 'idle':
            self.state['idle'] = True
            self._maybe_done()

    def _maybe_done(self):
        if 'reply' in self.state and self.state.get('idle'):
            reply, failed = self.state['reply'], self.state.get('failed')
            self.current, self.state = None, {}
            self.on_event({'event': 'done', 'ok': not failed, 'n': reply.get('execution_count') or 0})

    def execute(self, code):
        def go():
            self.ready.wait(130)
            if self.error:
                self.on_event({'event': 'stream', 'name': 'stderr', 'text': self.error + '\n'})
                self.on_event({'event': 'done', 'ok': False, 'n': 0})
                self.stop()
                return
            self.state = {}
            header, frames = self.session.message('execute_request', {'code': code, 'silent': False, 'store_history': True,
                                                                      'user_expressions': {}, 'allow_stdin': True, 'stop_on_error': True})
            self.current = header['msg_id']
            try:
                self.shell.send(frames)
            except OSError as e:
                self.on_event({'event': 'stream', 'name': 'stderr', 'text': 'the kernel is gone: %s\n' % e})
                self.on_event({'event': 'done', 'ok': False, 'n': 0})
        threading.Thread(target=go, daemon=True).start()

    def answer(self, text):
        if text is None:
            self.interrupt()
            return
        self.request('stdin', 'input_reply', {'value': text}, getattr(self, 'input_parent', None))

    def interrupt(self):
        if self.spec.get('interrupt_mode') == 'message' or WINDOWS:
            self.request('control', 'interrupt_request', {})
        elif self.proc.poll() is None:
            import signal
            self.proc.send_signal(signal.SIGINT)

    def stop(self, wait=False):
        """Ask the kernel to end; one that does not within 3 s is killed. wait: now (the IDE ends: a thread would end with it
        and leave the kernel running), else in the background."""
        with self.life:
            self.stopping = True
        if self.proc.poll() is None:
            self.request('control', 'shutdown_request', {'restart': False})

            def later():
                try:
                    self.proc.wait(3)
                except subprocess.TimeoutExpired:
                    kill_tree(self.proc, force=True)
            later() if wait else threading.Thread(target=later, daemon=True).start()
        for s in ('shell', 'iopub', 'stdin', 'control'):
            if getattr(self, s, None):
                getattr(self, s).close()
        try:
            os.remove(self.conn_file)
        except OSError:
            pass
