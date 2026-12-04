"""The debuggers inside a container or on a server: their helpers run there too and talk to the IDE through `docker exec` or ssh, so no ports
are needed."""
import io
import os
import re
import socket
import subprocess
import tarfile
import threading
import uuid

from .debugger import DebugError, PtyProgram
from .osdep import kill_tree, popen_group_kwargs

FOLDER = '/tmp/.tidea-debug'
# Python: the helper connects to this relay, the relay talks to the IDE
RELAY = '''import os, socket, sys, threading
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen(1)
s.settimeout(60)
print(s.getsockname()[1], flush=True)
c = s.accept()[0]
c.settimeout(None)
def send():
    while True:
        data = os.read(0, 65536)
        if not data:
            os._exit(0)
        c.sendall(data)
threading.Thread(target=send, daemon=True).start()
while True:
    data = c.recv(65536)
    if not data:
        break
    os.write(1, data)
'''
BRIDGE = 'const s=require("net").connect(%d,"127.0.0.1");process.stdin.pipe(s);s.pipe(process.stdout);s.on("close",()=>process.exit());s.on("error",()=>process.exit(1))'


def needs_gdb(lang):
    return lang in ('c', 'cpp', 'rust', 'go', 'asm')


def copy(app, files):
    """Put files of this computer into FOLDER of the container or server."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w') as tar:
        for path in files:
            with open(path, 'rb') as f:
                content = f.read()
            info = tarfile.TarInfo(os.path.basename(path))
            info.size, info.mode = len(content), 0o644
            tar.addfile(info, io.BytesIO(content))
    try:
        r = subprocess.run(app.place_command(['sh', '-c', 'mkdir -p %s && tar xof - -C %s' % (FOLDER, FOLDER)], None), input=data.getvalue(),
                           capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DebugError(str(e))
    if r.returncode != 0:
        raise DebugError('cannot copy the debugger: %s' % r.stderr.decode('utf-8', 'replace').strip()[-200:])


def start(app, cmd, **streams):
    return subprocess.Popen(app.place_command(cmd, None), stderr=subprocess.DEVNULL, **streams, **popen_group_kwargs())


def java_helper(app, folder):
    version = app.java_there()
    if 0 < version < 17:
        raise DebugError('it needs Java 17 or newer, there is Java %d' % version)
    copy(app, [os.path.join(folder, f) for f in os.listdir(folder) if f.endswith('.class')])
    return app.place_command(['java', '-XX:+UseSerialGC', '-cp', FOLDER, 'IdeaDebugger'], None)


def python_relay(app, helper):
    """(process, port there, path of the helper there)"""
    copy(app, [helper])
    proc = start(app, ['python3', '-c', RELAY], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        port = int(proc.stdout.readline())
    except ValueError:
        kill_tree(proc, force=True)
        raise DebugError('there is no python3')
    return proc, port, FOLDER + '/' + os.path.basename(helper)


def node_socket(app, port):
    """A socket connected to a port there."""
    ours, theirs = socket.socketpair()
    start(app, ['node', '-e', BRIDGE % port], stdin=theirs, stdout=theirs)
    theirs.close()
    ours.settimeout(20)
    return ours


class PlacePty(PtyProgram):
    """The terminal of a program debugged with gdb: it belongs to the container or server, `docker exec -t` or `ssh -t` connects it with the console."""

    def __init__(self, app, console, on_exit):
        self.known, self.head = threading.Event(), ''
        self.holder = None
        self.marks = []
        super().__init__(app, console, on_exit)
        self.holder = subprocess.Popen(app.place_command(['sh', '-c', 'readlink /proc/self/fd/0 || tty; stty -echo 2>/dev/null; exec sleep 1000000'], None, mark=self.mark(), tty=True),
                                       stdin=self.slave, stdout=self.slave, stderr=self.slave, start_new_session=True)
        if not self.known.wait(20):
            self.end()
            raise DebugError('there is no terminal: %s' % self.head.strip()[-200:])

    def mark(self):
        self.marks.append('/tmp/.tidea-%s' % uuid.uuid4().hex[:12])
        return self.marks[-1]

    def _pump(self):
        import codecs
        dec = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            try:
                data = os.read(self.master, 8192)
            except OSError:
                break
            if not data:
                break
            text = dec.decode(data).replace('\r\n', '\n')
            if not self.known.is_set():
                self.head += text
                m = re.search(r'(/dev/\S+)\n', self.head)
                if not m:
                    continue
                self.slave_name, text = m.group(1), self.head[m.end():]
                self.known.set()
            text = re.sub(r'warning: GDB: Failed to set controlling terminal: [^\n]*\n', '', text)
            if text:
                self.console.write(text, 'out')
                self.app.wake()

    def end(self):
        from .containers import KILL
        marks, self.marks = self.marks, []
        for m in marks:
            start(self.app, ['sh', '-c', KILL % m], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        kill_tree(self.holder, force=True)

    def finished(self, code):
        first = self.exit_code is None
        super().finished(code)
        if first:
            self.end()
