"""Sessions that survive a dropped SSH connection (Linux and macOS).

Started over SSH, the IDE runs in a process of its own with a terminal of its own (a pty); the terminal of the SSH login only shows it,
like tmux or dtach. When the connection drops, the IDE and the programs it runs go on; `tidea` attaches to it again and the screen is
drawn anew. File → Detach (Keep Running) leaves it on purpose. The socket of a session can only be used by its user.
"""
import errno
import hashlib
import hmac
import threading
import json
import os
import re
import secrets
import select
import signal
import socket
import struct
import sys
import time
from .hooks import Part

WINDOWS = os.name == 'nt'
DETACH = b'\x1b]777;tidea-detach\x07'          # written by the IDE (with the key, see mark()): the server lets the terminal go
DETACHED = b'\x1b]777;tidea-detached\x07'      # sent by the server to the terminal it lets go


def folder():
    """Where the sockets are: a path to a socket may have about 100 characters (104 on macOS), so a long cache folder is not used."""
    from .project import CACHE_HOME
    d = os.path.join(CACHE_HOME, 'sessions')
    if WINDOWS:                                         # %LOCALAPPDATA% belongs to the user; there a session is a port and a key
        os.makedirs(d, exist_ok=True)
        return d
    if len(d) > 70:
        d = os.path.join('/tmp', 'tidea-%d' % os.getuid())
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.stat(d)
    if st.st_uid != os.getuid():
        raise OSError('%s belongs to another user' % d)
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


def key_of(path):
    where = os.path.realpath(os.path.expanduser(path)) if path else ''
    return hashlib.sha1(where.encode('utf-8', 'replace')).hexdigest()[:12]


def socket_path(key):
    return os.path.join(folder(), key + '.sock')


def connect(path, timeout=None):
    """A connection to the server of a session: its Unix socket, or on Windows its port with the key that only this user can read."""
    if not WINDOWS:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError:
            s.close()
            raise
        return s
    with open(path, encoding='utf-8') as f:
        info = json.load(f)
    s = socket.create_connection(('127.0.0.1', int(info['port'])), timeout=timeout)
    s.sendall(frame(b't', info['token'].encode()))
    return s


def listen(path):
    """The socket of a server: a Unix socket only the user reaches; on Windows a local port and a key in a file of the user."""
    if not WINDOWS:
        old = os.umask(0o077)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            os.remove(path)
        except OSError:
            pass
        try:
            srv.bind(path)
        finally:
            os.umask(old)
        srv.listen(8)
        return srv, None
    import secrets
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(8)
    token = secrets.token_hex(16)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'port': srv.getsockname()[1], 'token': token}, f)
    os.replace(tmp, path)
    return srv, token


def alive(path):
    try:
        s = connect(path, timeout=2)
    except (OSError, ValueError, KeyError):
        return False
    try:
        s.sendall(frame(b'p', b''))                 # a ping: not an attach
        return True
    except OSError:
        return False
    finally:
        s.close()


def sessions():
    """[(socket path, project path, started)] of the sessions that run, the newest first; dead sockets are removed."""
    res = []
    for name in os.listdir(folder()):
        if not name.endswith('.sock'):
            continue
        p = os.path.join(folder(), name)
        info = p[:-5] + '.info'
        if alive(p):
            try:
                with open(info, encoding='utf-8') as f:
                    where = f.read().strip()
            except OSError:
                where = ''
            res.append((p, where, os.path.getmtime(p)))
        else:
            for x in (p, info):
                try:
                    os.remove(x)
                except OSError:
                    pass
    return sorted(res, key=lambda x: -x[2])


def wanted(args):
    """Started over SSH in a terminal, not in a session already, and not turned off."""
    if os.environ.get('TIDEA_SESSION') or getattr(args, 'no_session', False):
        return False
    if WINDOWS:
        import importlib.util
        if importlib.util.find_spec('winpty') is None:          # the IDE of a session runs in a console of its own (ConPTY)
            return False
    if not (os.environ.get('SSH_CONNECTION') or os.environ.get('SSH_TTY')) and not getattr(args, 'session', False):
        return False
    try:
        from .updater import settings
        return settings().get('ssh_sessions', True) is not False
    except Exception:  # noqa: BLE001 - settings that cannot be read: the default
        return True


def frame(kind, payload):
    return kind + struct.pack('>I', len(payload)) + payload


def winsize(fd):
    if WINDOWS:
        try:
            cols, rows = os.get_terminal_size(fd)
            return rows, cols
        except OSError:
            return 24, 80
    import fcntl
    import termios
    try:
        rows, cols = struct.unpack('HHHH', fcntl.ioctl(fd, termios.TIOCGWINSZ, b'\0' * 8))[:2]
        return rows or 24, cols or 80
    except OSError:
        return 24, 80


def set_winsize(fd, rows, cols):
    import fcntl
    import termios
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))


# ====================================================================== the server: the IDE in a pty of its own
class PosixIde:
    """The IDE of a session on a pty of its own."""

    def __init__(self, argv, env, rows, cols):
        import pty
        self.pid, self.master = pty.fork()
        if self.pid == 0:
            signal.signal(signal.SIGHUP, signal.SIG_DFL)    # the server ignores it; the IDE must not
            os.environ.clear()
            os.environ.update(env)
            try:
                os.execv(argv[0], argv)
            finally:
                os._exit(127)
        set_winsize(self.master, rows, cols)

    def fileno(self):
        return self.master

    def read(self):
        try:
            return os.read(self.master, 65536)
        except OSError:
            return b''

    def write(self, data):
        os.write(self.master, data)

    def resize(self, rows, cols):
        set_winsize(self.master, rows, cols)
        self.redraw()

    def redraw(self):
        try:
            os.kill(self.pid, signal.SIGWINCH)
        except OSError:
            pass

    def end(self):
        """The IDE loses its terminal, saves and ends; it is waited for, so no zombie is left even where nobody else would
        collect it (a container without init)."""
        try:
            os.close(self.master)                       # a hang-up and the end of its input
        except OSError:
            pass
        for _ in range(100):
            try:
                if os.waitpid(self.pid, os.WNOHANG)[0]:
                    return
            except ChildProcessError:
                return
            time.sleep(0.1)
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except OSError:
            pass


class WindowsIde:
    """The IDE of a session in a console of its own (ConPTY through pywinpty); its output comes through a socket pair, so the
    server waits for it and for its terminals in one select."""

    def __init__(self, argv, env, rows, cols):
        from winpty import PtyProcess
        self.size = (rows, cols)
        self.proc = PtyProcess.spawn(argv, env=env, dimensions=(rows, cols))
        self.rsock, self.wsock = socket.socketpair()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while True:
            try:
                data = self.proc.read(65536)
            except Exception:  # noqa: BLE001 - EOFError when the IDE has ended
                break
            if data:
                try:
                    self.wsock.sendall(data.encode('utf-8', 'surrogateescape'))
                except OSError:
                    break
        try:
            self.wsock.close()
        except OSError:
            pass

    def fileno(self):
        return self.rsock.fileno()

    def read(self):
        try:
            return self.rsock.recv(65536)
        except OSError:
            return b''

    def write(self, data):
        self.proc.write(data.decode('utf-8', 'replace'))

    def resize(self, rows, cols):
        self.size = (rows, cols)
        self.proc.setwinsize(rows, cols)

    def redraw(self):
        """The IDE draws everything again when its size changes: a column less, then back."""
        rows, cols = self.size
        self.proc.setwinsize(rows, max(10, cols - 1))
        time.sleep(0.15)
        self.proc.setwinsize(rows, cols)

    def end(self):
        try:
            self.proc.terminate(force=False)
        except Exception:  # noqa: BLE001
            pass
        for _ in range(50):
            if not self.proc.isalive():
                return
            time.sleep(0.1)
        try:
            self.proc.terminate(force=True)
        except Exception:  # noqa: BLE001
            pass


def serve(sock_path, argv, env, rows, cols, where):
    """Runs in a process that has left the terminal: the IDE in a terminal of its own, and the socket for the terminals that show it."""
    from .term import SETUP
    ide = (WindowsIde if WINDOWS else PosixIde)(argv, env, rows, cols)
    srv, token = listen(sock_path)
    with open(sock_path[:-5] + '.info', 'w', encoding='utf-8') as f:
        f.write(where)
    hub = Hub(sock_path, ide, SETUP.encode(), token, env.get('TIDEA_SESSION_KEY', ''))
    hub.listeners.append(srv)
    try:
        while True:
            try:
                ready = select.select([ide] + hub.listeners + list(hub.clients), [], [], 5)[0]
            except InterruptedError:
                continue
            if ide in ready:
                data = ide.read()
                if not data:
                    break                               # the IDE has ended
                hub.output(data)
            for lst in [x for x in hub.listeners if x in ready]:
                hub.accept(lst)
            for c in [x for x in list(hub.clients) if x in ready]:
                hub.receive(c)
    finally:
        for x in (sock_path, sock_path[:-5] + '.info', sock_path[:-5] + '.guests'):
            try:
                os.remove(x)
            except OSError:
                pass
        hub.close()
        ide.end()


GUESTS_TYPE = re.compile(rb'\x1b\]777;tidea-guests-type;([0-9a-f]*);([01])\x07')
# The marks of the IDE carry a key that only the IDE and its server know (TIDEA_SESSION_KEY, taken out of the environment
# at once): a program whose output reaches the terminal unchanged (git clone, Claude Code full screen) cannot forge one.
KEY = os.environ.pop('TIDEA_SESSION_KEY', '')


def mark(name, *args):
    """A mark of the IDE for its server: \\x1b]777;tidea-NAME;KEY;ARGS\\x07."""
    return '\x1b]777;tidea-%s;%s\x07' % (name, ';'.join((KEY,) + tuple(str(a) for a in args)))
MARK = b'\x1b]777;'


def log(*what):
    """TIDEA_SESSION_LOG=file: what the session and its IDE say to each other, for finding what goes wrong."""
    path = os.environ.get('TIDEA_SESSION_LOG')
    if path:
        try:
            with open(path, 'a', encoding='utf-8') as f:
                f.write('%.3f %d %s\n' % (time.time(), os.getpid(), ' '.join(str(w) for w in what)))
        except OSError:
            pass


def split_mark(data):
    """(what can be handled now, what waits): a mark of the IDE (detach, guests, share) cut in two by a read waits for its
    end, or it would be neither seen nor kept from the terminals. Ordinary escape codes go on at once."""
    i = data.rfind(b'\x1b')
    if i < 0 or len(data) - i > 512:
        return data, b''
    tail = data[i:]
    if b'\x07' in tail or not (MARK.startswith(tail) or tail.startswith(MARK)):
        return data, b''
    return data[:i], tail
SHARE = re.compile(rb'\x1b\]777;tidea-share;([0-9a-f]*);([\w.-]*)\x07')
DETACH_KEYED = re.compile(rb'\x1b\]777;tidea-detach;([0-9a-f]*)\x07')


def peer_uid(conn):
    """The user of the other end of a local socket, or None where it cannot be told."""
    try:
        if sys.platform.startswith('linux'):
            data = conn.getsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_PEERCRED', 17), struct.calcsize('3i'))
            return struct.unpack('3i', data)[1]
        if sys.platform == 'darwin':
            data = conn.getsockopt(0, 0x001, 76)               # SOL_LOCAL, LOCAL_PEERCRED: struct xucred
            return struct.unpack('Ii', data[:8])[1]
    except OSError:
        pass
    return None


class Hub:
    """The terminals that show a session: the owner (the one who started or took it) and guests who watch it, and type when
    the owner lets them. Guests of another user come through a socket of their own, which only that user may use."""

    def __init__(self, sock_path, ide, setup, token=None, key=''):
        self.sock_path, self.ide, self.setup, self.token = sock_path, ide, setup, token
        self.key = key.encode()             # the marks of the IDE carry it; others are left out and do nothing
        self.listeners = []
        self.clients = {}                   # socket -> {'role': 'owner'|'guest', 'buf': bytes, 'uid': …}
        self.guests_type = False
        self.share = None                   # (socket, path, folder, user)
        self.held = b''                     # the beginning of a mark of the IDE that the next output completes
        self.write_state()

    def owner(self):
        return next((c for c, v in self.clients.items() if v['role'] == 'owner'), None)

    def send(self, c, data):
        try:
            c.sendall(data)
            return True
        except OSError:
            self.drop(c)
            return False

    def drop(self, c):
        if self.clients.pop(c, None) is not None:
            try:
                c.close()
            except OSError:
                pass
            self.write_state()

    def output(self, data):
        if b'777' in self.held + data:
            whole = self.held + data
            log('hub: output with a mark', [whole[max(0, i - 4):i + 60] for i in [m.start() for m in re.finditer(rb'\x1b\]777', whole)]],
                'held before:', self.held[:40], 'size:', len(data))
        data, self.held = split_mark(self.held + data)
        if self.held:
            log('hub: holds', self.held[:80])
        mine = lambda m: bool(self.key) and hmac.compare_digest(m.group(1), self.key)
        detach = any(mine(m) for m in DETACH_KEYED.finditer(data))
        data = DETACH_KEYED.sub(b'', data)
        for m in GUESTS_TYPE.finditer(data):
            log('hub: guests type mark', 'with the key' if mine(m) else 'without the key: left out')
            if mine(m):
                self.guests_type = m.group(2) == b'1'
                log('hub: guests type', self.guests_type)
                self.write_state()
        data = GUESTS_TYPE.sub(b'', data)
        for m in SHARE.finditer(data):
            if mine(m):
                self.open_share(m.group(2).decode())
        data = SHARE.sub(b'', data)
        for c in list(self.clients):
            self.send(c, data)
        owner = self.owner()
        if detach and owner is not None:
            self.send(owner, DETACHED)
            self.drop(owner)

    def accept(self, lst):
        conn, _ = lst.accept()
        if self.token and not self.check_token(conn):
            conn.close()                    # Windows: who does not know the key of the user is no terminal of the session
            return
        kind, _ = peek(conn)
        if kind == b'p':                    # a ping
            conn.close()
            return
        shared = self.share is not None and lst is self.share[0]
        if shared:
            uid = peer_uid(conn)
            if uid is None or uid != self.share[4]:
                conn.close()                # only the user the session was shared with
                return
        role = 'guest' if kind == b'g' or shared else 'owner'
        if role == 'owner':
            old = self.owner()
            if old is not None:             # another terminal of the owner takes it over
                self.send(old, b'\r\n' + DETACHED)
                self.drop(old)
        self.clients[conn] = {'role': role, 'buf': b'', 'shared': shared}
        if self.send(conn, self.setup):
            self.ide.redraw()                           # the IDE draws everything again, for everybody
        self.write_state()

    def receive(self, c):
        info = self.clients.get(c)
        if info is None:
            return
        try:
            chunk = c.recv(65536)
        except OSError:
            chunk = b''
        if not chunk:                       # that terminal is gone: the IDE goes on
            self.drop(c)
            return
        info['buf'] += chunk
        while len(info['buf']) >= 5:
            kind, size = info['buf'][:1], struct.unpack('>I', info['buf'][1:5])[0]
            if len(info['buf']) < 5 + size:
                break
            payload, info['buf'] = info['buf'][5:5 + size], info['buf'][5 + size:]
            if kind == b'd' and (info['role'] == 'owner' or self.guests_type):
                self.ide.write(payload)
            elif kind == b'w' and info['role'] == 'owner':                 # the size is the owner's
                r, cols = struct.unpack('>HH', payload)
                self.ide.resize(r, cols)

    def check_token(self, conn):
        conn.settimeout(3)
        try:
            head = b''
            while len(head) < 5:
                part = conn.recv(5 - len(head))
                if not part:
                    return False
                head += part
            size = struct.unpack('>I', head[1:5])[0]
            if head[:1] != b't' or size > 200:
                return False
            body = b''
            while len(body) < size:
                part = conn.recv(size - len(body))
                if not part:
                    return False
                body += part
            import hmac
            return hmac.compare_digest(body, self.token.encode())
        except (OSError, struct.error):
            return False
        finally:
            conn.settimeout(None)

    def open_share(self, user):
        """A socket that one more user of this computer may use to watch: /tmp/tidea-share-…/s.sock."""
        import pwd
        import tempfile
        self.close_share()
        if not user:
            self.write_state()
            return
        try:
            uid = pwd.getpwnam(user).pw_uid
        except KeyError:
            self.write_state(error='there is no user %s here' % user)
            return
        folder = tempfile.mkdtemp(prefix='tidea-share-', dir='/tmp')
        os.chmod(folder, 0o711)                         # others may reach the socket by its name, not list the folder
        path = os.path.join(folder, 's.sock')
        lst = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        lst.bind(path)
        os.chmod(path, 0o666)                           # the user is checked when it connects
        lst.listen(4)
        self.share = (lst, path, folder, user, uid)
        self.listeners.append(lst)
        self.write_state()

    def close_share(self):
        if self.share:
            lst, path, folder = self.share[:3]
            if lst in self.listeners:
                self.listeners.remove(lst)
            lst.close()
            for c, v in list(self.clients.items()):
                if v['role'] == 'guest' and v.get('shared'):
                    self.drop(c)
            for x in (path, folder):
                try:
                    os.remove(x) if x == path else os.rmdir(x)
                except OSError:
                    pass
            self.share = None

    def write_state(self, error=None):
        """What the IDE shows about its guests: sessions/<key>.guests"""
        state = {'guests': sum(1 for v in self.clients.values() if v['role'] == 'guest'), 'typing': self.guests_type,
                 'share': self.share[1] if self.share else None, 'user': self.share[3] if self.share else None, 'error': error}
        try:
            tmp = self.sock_path[:-5] + '.guests.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(state, f)
            os.replace(tmp, self.sock_path[:-5] + '.guests')
            log('hub: state', state, self.sock_path[:-5] + '.guests')
        except OSError as e:
            log('hub: state not written', e)

    def close(self):
        for c in list(self.clients):
            self.drop(c)
        self.close_share()

def peek(conn):
    """The first frame of a new connection is kept for the loop (a ping is answered by closing)."""
    conn.settimeout(2)
    try:
        head = conn.recv(5, socket.MSG_PEEK)
    except OSError:
        head = b''
    conn.settimeout(None)
    return head[:1], head


def self_command():
    """How this program is started again: the AppImage (its own mount), the frozen program, or python -m tidea."""
    if os.environ.get('APPIMAGE'):
        return [os.environ['APPIMAGE']]
    if getattr(sys, 'frozen', False):
        return [sys.executable]
    return [sys.executable, '-m', 'tidea']


def start(path, ide_args):
    """A new session in the background (a process of its own, out of the terminal): -> its socket."""
    import subprocess
    key = key_of(path)
    if alive(socket_path(key)):
        key += '-%d' % int(time.time())
    sock = socket_path(key)
    rows, cols = winsize(sys.stdout.fileno())
    where = os.path.realpath(os.path.expanduser(path)) if path else ''
    cmd = self_command() + ['--session-serve', sock, str(rows), str(cols), where or '-'] + ide_args
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if WINDOWS:
        # out of the console and, where it is allowed, out of the job of the SSH login: the end of the login does not end it
        flags = 0x00000008 | 0x00000200 | 0x08000000              # DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW
        try:
            subprocess.Popen(cmd, creationflags=flags | 0x01000000, **quiet)      # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **quiet)
    else:
        subprocess.Popen(cmd, start_new_session=True, **quiet)
    for _ in range(200):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    return sock


def _terminated(*_):
    raise SystemExit(0)                                 # through the finally of serve(): the IDE is ended and waited for


def serve_main(sock, rows, cols, where, ide_args):
    if not WINDOWS:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, _terminated)
    serve(sock, self_command() + ide_args, dict(os.environ, TIDEA_SESSION=sock, TIDEA_SESSION_KEY=secrets.token_hex(16)), int(rows), int(cols),
          '' if where == '-' else where)
    return 0


# ====================================================================== the terminal that shows a session
LEAVE = b'\x1d'                                       # Ctrl+]: a guest leaves


class Marks:
    """What the server sends, without its markers; a marker may come in two pieces."""

    def __init__(self):
        self.tail = b''

    def feed(self, data):
        """-> (bytes to show, True when the terminal was let go)"""
        buf = self.tail + data
        if DETACHED in buf:
            self.tail = b''
            return buf.split(DETACHED)[0], True
        hold = next((k for k in range(min(len(buf), len(DETACHED) - 1), 0, -1) if DETACHED.startswith(buf[-k:])), 0)
        out, self.tail = (buf[:-hold], buf[-hold:]) if hold else (buf, b'')
        return out, False


def attach_windows(sock, guest=False):
    """The console of Windows shows a session: its keys come as text with VT sequences (as the IDE reads them)."""
    from .term import RESTORE, Terminal
    s = connect(sock)
    term = Terminal()
    term._win_start()
    out = sys.stdout.buffer
    size = term.size()
    s.sendall(frame(b'g' if guest else b'w', struct.pack('>HH', *size)))
    state = {'how': 'ended'}

    def keys():
        while 'stop' not in state:
            text = term._win_read(0.2)
            if not text:
                if term.size() != size and not guest:
                    state['size'] = term.size()
                    try:
                        s.sendall(frame(b'w', struct.pack('>HH', *state['size'])))
                    except OSError:
                        return
                continue
            data = text.encode('utf-8')
            if guest and LEAVE in data:
                state['how'] = 'left'
                s.close()
                return
            try:
                s.sendall(frame(b'd', data))
            except OSError:
                return
    threading.Thread(target=keys, daemon=True).start()
    marks = Marks()
    try:
        while True:
            try:
                data = s.recv(65536)
            except OSError:
                break
            if not data:
                break
            shown, let_go = marks.feed(data)
            out.write(shown)
            out.flush()
            if let_go:
                state['how'] = 'detached'
                break
    finally:
        state['stop'] = True
        s.close()
        term._win_stop()
    if state['how'] in ('detached', 'left'):
        out.write(RESTORE.encode())
        out.flush()
    return state['how']


def attach(sock, guest=False):
    """-> 'ended' (the IDE has ended), 'detached', 'left' (a guest) or 'dropped'."""
    if WINDOWS:
        return attach_windows(sock, guest)
    import termios
    import tty
    from .term import RESTORE
    s = connect(sock)
    s.sendall(frame(b'g' if guest else b'w', struct.pack('>HH', *winsize(sys.stdout.fileno()))))
    fd_in, fd_out = sys.stdin.fileno(), sys.stdout.fileno()
    saved = termios.tcgetattr(fd_in)
    tty.setraw(fd_in, termios.TCSANOW)
    resized = []
    old = signal.signal(signal.SIGWINCH, lambda *a: resized.append(1))
    how, marks = 'ended', Marks()
    try:
        while True:
            if resized and not guest:
                resized.clear()
                s.sendall(frame(b'w', struct.pack('>HH', *winsize(fd_out))))
            try:
                ready = select.select([fd_in, s], [], [])[0]
            except InterruptedError:
                continue
            if fd_in in ready:
                data = os.read(fd_in, 65536)
                if not data:
                    how = 'dropped'
                    break
                if guest and LEAVE in data:
                    how = 'left'
                    break
                s.sendall(frame(b'd', data))
            if s in ready:
                data = s.recv(65536)
                if not data:
                    break
                shown, let_go = marks.feed(data)
                os.write(fd_out, shown)
                if let_go:
                    how = 'detached'
                    break
    except OSError as e:
        if e.errno not in (errno.EIO, errno.EBADF):
            raise
        how = 'dropped'
    finally:
        signal.signal(signal.SIGWINCH, old)
        termios.tcsetattr(fd_in, termios.TCSADRAIN, saved)
        s.close()
    if how in ('detached', 'left'):
        os.write(fd_out, RESTORE.encode())
    return how


def run(path, ide_args, attach_to=None):
    """tidea over SSH: attach to the session of this folder (or the only one), or start one."""
    sock = attach_to
    if sock is None:
        mine = socket_path(key_of(path))
        found = sessions()
        if os.path.exists(mine) and alive(mine):
            sock = mine
        elif not path and len(found) == 1:
            sock = found[0][0]
    if sock is None:
        sock = start(path, ide_args)
        if not os.path.exists(sock):
            return None                                 # it did not start: the IDE runs without a session
    how = attach(sock)
    if how == 'detached':
        print('Terminal IDEA goes on in the background. `tidea` shows it again.')
    elif how == 'dropped':
        pass
    return 0


def join(target):
    """tidea --join [socket or session]: watch a session of this user, or one that another user shared."""
    sock = target
    if not target or not os.path.exists(target):
        found = sessions()
        if target:
            found = [x for x in found if os.path.basename(x[0])[:-5].startswith(target) or x[1] == os.path.realpath(target)]
        if not found:
            print('No session to join. Its owner can share it: File → Share Session…')
            return 1
        sock = found[0][0]
    print('Joining; Ctrl+] leaves.', flush=True)
    time.sleep(0.5)
    how = attach(sock, guest=True)
    if how == 'left':
        print('You have left the session; it goes on.')
    return 0


def list_sessions():
    found = sessions()
    if not found:
        print('No sessions of Terminal IDEA run.')
    for sock, where, started in found:
        print('%s  %s  %s' % (os.path.basename(sock)[:-5], time.strftime('%Y-%m-%d %H:%M', time.localtime(started)), where or '(welcome screen)'))
    return 0


class SessionPart(Part):
    """The session of this IDE: guests, sharing, detaching. An object of its own: app.session_ui."""
    def guests_state(self):
        sock = os.environ.get('TIDEA_SESSION')
        if not sock:
            return None
        try:
            with open(sock[:-5] + '.guests', encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def session_tick(self):
        """Guests who come and go are told in the status bar."""
        if not os.environ.get('TIDEA_SESSION') or time.time() - getattr(self.app, '_guests_time', 0) < 1:
            return
        self.app._guests_time = time.time()
        st = self.guests_state() or {}
        n = st.get('guests', 0)
        if n != getattr(self.app, '_guests', 0):
            came = n > getattr(self.app, '_guests', 0)
            if st.get('typing'):
                self.app.status('A guest watches this session (%d)' % n if came else 'A guest has left (%d left)' % n)
            else:
                self.app.status('A guest watches this session (%d); guests only watch' % n if came else 'A guest has left (%d left); guests only watch' % n)
            self.app._guests = n
            self.app.dirty = True
        if st.get('error') and st.get('error') != getattr(self.app, '_guests_error', None):
            self.app.status('Not shared: %s' % st['error'], error=True)
        self.app._guests_error = st.get('error')

    def toggle_guests_type(self):
        st = self.guests_state() or {}
        on = not st.get('typing')
        log('ide: guests type', on, 'state read:', st, os.environ.get('TIDEA_SESSION'), 'key:', bool(KEY))
        self.app.term.write(mark('guests-type', int(on)))
        self.app.status('Guests may type now' if on else 'Guests only watch')

    def share_session_dialog(self):
        from .widgets import Field, InputDialog
        st = self.guests_state() or {}

        def ok(vals):
            user = vals[0].strip()
            if user and not re.fullmatch(r'[\w.-]+', user):
                return 'Type the name of a user of this computer'
            self.app.term.write(mark('share', user))
            if not user:
                self.app.status('The session is not shared any more')
                return None

            def told():
                st2 = self.guests_state() or {}
                if st2.get('share'):
                    cmd = 'tidea --join %s' % st2['share']
                    self.app.clipboard.set(cmd)
                    self.app.status('%s joins with: %s (copied)' % (user, cmd))
            self.app.post(lambda: self.app.post(told))
            return None
        self.app.popups.append(InputDialog('Share Session', [Field('Another user of this computer (empty = stop sharing):', st.get('user') or '')], ok,
                                       width=76, hint='Users of your own account join with: tidea --join'))

    def detach_session(self):
        if not os.environ.get('TIDEA_SESSION'):
            self.app.status('This IDE does not run in a session: it ends with its terminal (start it with --session, or over SSH)')
            return
        self.app.save_all(quiet=True)
        self.app.term.write(mark('detach'))
        self.app.status('Detached: `tidea` shows it again')

    def add_menus(self, menus):
        if os.environ.get('TIDEA_SESSION'):
            st = self.guests_state() or {}
            for title, items in menus:
                if title == 'File':
                    at = next((i for i, it in enumerate(items) if it and it[0] == 'Exit'), len(items))
                    items[at:at] = [('Detach (Keep Running)', '', self.detach_session)] + \
                        ([] if WINDOWS else [('Share Session…', '', self.share_session_dialog)]) + \
                        [('Guests Only Watch' if st.get('typing') else 'Guests May Type', '', self.toggle_guests_type)]
