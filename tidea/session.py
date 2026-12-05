"""Sessions that survive a dropped SSH connection (Linux and macOS).

Started over SSH, the IDE runs in a process of its own with a terminal of its own (a pty); the terminal of the SSH login only shows it,
like tmux or dtach. When the connection drops, the IDE and the programs it runs go on; `tidea` attaches to it again and the screen is
drawn anew. File → Detach (Keep Running) leaves it on purpose. The socket of a session can only be used by its user.
"""
import errno
import hashlib
import os
import select
import signal
import socket
import struct
import sys
import time

DETACH = b'\x1b]777;tidea-detach\x07'          # written by the IDE: the server lets the terminal go
DETACHED = b'\x1b]777;tidea-detached\x07'      # sent by the server to the terminal it lets go


def folder():
    """Where the sockets are: a path to a socket may have about 100 characters (104 on macOS), so a long cache folder is not used."""
    from .project import CACHE_HOME
    d = os.path.join(CACHE_HOME, 'sessions')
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


def alive(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(2)
        s.connect(path)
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
    if os.name == 'nt' or os.environ.get('TIDEA_SESSION') or getattr(args, 'no_session', False):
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
def serve(sock_path, argv, env, rows, cols, where):
    """Runs in a process that has left the terminal (setsid): the IDE on a pty, and the socket for the terminals that show it."""
    import pty
    from .term import SETUP
    pid, master = pty.fork()
    if pid == 0:
        signal.signal(signal.SIGHUP, signal.SIG_DFL)    # the server ignores it; the IDE must not
        os.environ.clear()
        os.environ.update(env)
        try:
            os.execv(argv[0], argv)
        finally:
            os._exit(127)
    set_winsize(master, rows, cols)
    old = os.umask(0o077)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        os.remove(sock_path)
    except OSError:
        pass
    srv.bind(sock_path)
    os.umask(old)
    srv.listen(4)
    with open(sock_path[:-5] + '.info', 'w', encoding='utf-8') as f:
        f.write(where)
    client, inbuf = None, b''
    try:
        while True:
            waits = [master, srv] + ([client] if client else [])
            try:
                ready = select.select(waits, [], [], 5)[0]
            except InterruptedError:
                continue
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b''
                if not data:
                    break                               # the IDE has ended
                detach = DETACH in data
                if detach:
                    data = data.replace(DETACH, b'')
                if client:
                    try:
                        client.sendall(data + (DETACHED if detach else b''))
                    except OSError:
                        client = None
                if detach and client:
                    client.close()
                    client = None
            if srv in ready:
                conn, _ = srv.accept()
                kind, _ = peek(conn)
                if kind == b'p':                        # a ping
                    conn.close()
                    continue
                if client:                              # another terminal takes the session over
                    try:
                        client.sendall(b'\r\n' + DETACHED)
                        client.close()
                    except OSError:
                        pass
                client, inbuf = conn, b''
                try:
                    client.sendall(SETUP.encode())
                except OSError:
                    client = None
                os.kill(pid, signal.SIGWINCH)           # the IDE draws everything again
            if client and client in ready:
                try:
                    chunk = client.recv(65536)
                except OSError:
                    chunk = b''
                if not chunk:                           # the terminal is gone: the IDE goes on
                    client.close()
                    client = None
                    continue
                inbuf += chunk
                while len(inbuf) >= 5:
                    kind, size = inbuf[:1], struct.unpack('>I', inbuf[1:5])[0]
                    if len(inbuf) < 5 + size:
                        break
                    payload, inbuf = inbuf[5:5 + size], inbuf[5 + size:]
                    if kind == b'd':
                        os.write(master, payload)
                    elif kind == b'w':
                        r, c = struct.unpack('>HH', payload)
                        set_winsize(master, r, c)
                        os.kill(pid, signal.SIGWINCH)
    finally:
        for x in (sock_path, sock_path[:-5] + '.info'):
            try:
                os.remove(x)
            except OSError:
                pass
        if client:
            client.close()
        end_ide(pid, master)


def end_ide(pid, master):
    """The server ends (the IDE has ended, or the server was told to end): the IDE loses its terminal, saves and ends;
    then it is waited for, so no zombie is left even where nobody else would collect it (a container without init)."""
    try:
        os.close(master)                                # the IDE gets a hang-up and the end of its input
    except OSError:
        pass
    for _ in range(100):
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
        except ChildProcessError:
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except OSError:
        pass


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
    subprocess.Popen(self_command() + ['--session-serve', sock, str(rows), str(cols), where or '-'] + ide_args,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    for _ in range(200):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    return sock


def _terminated(*_):
    raise SystemExit(0)                                 # through the finally of serve(): the IDE is ended and waited for


def serve_main(sock, rows, cols, where, ide_args):
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, _terminated)
    serve(sock, self_command() + ide_args, dict(os.environ, TIDEA_SESSION=sock), int(rows), int(cols), '' if where == '-' else where)
    return 0


# ====================================================================== the terminal that shows a session
def attach(sock):
    """-> 'ended' (the IDE has ended), 'detached' or 'dropped'."""
    import termios
    import tty
    from .term import RESTORE
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock)
    s.sendall(frame(b'w', struct.pack('>HH', *winsize(sys.stdout.fileno()))))
    fd_in, fd_out = sys.stdin.fileno(), sys.stdout.fileno()
    saved = termios.tcgetattr(fd_in)
    tty.setraw(fd_in, termios.TCSANOW)
    resized = []
    old = signal.signal(signal.SIGWINCH, lambda *a: resized.append(1))
    how, tail = 'ended', b''
    try:
        while True:
            if resized:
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
                s.sendall(frame(b'd', data))
            if s in ready:
                data = s.recv(65536)
                if not data:
                    break
                buf = tail + data
                if DETACHED in buf:
                    os.write(fd_out, buf.split(DETACHED)[0])
                    how = 'detached'
                    break
                hold = next((k for k in range(min(len(buf), len(DETACHED) - 1), 0, -1) if DETACHED.startswith(buf[-k:])), 0)
                out, tail = (buf[:-hold], buf[-hold:]) if hold else (buf, b'')     # a marker may come in two pieces
                os.write(fd_out, out)
    except OSError as e:
        if e.errno not in (errno.EIO, errno.EBADF):
            raise
        how = 'dropped'
    finally:
        signal.signal(signal.SIGWINCH, old)
        termios.tcsetattr(fd_in, termios.TCSADRAIN, saved)
        s.close()
    if how == 'detached':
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


def list_sessions():
    found = sessions()
    if not found:
        print('No sessions of Terminal IDEA run.')
    for sock, where, started in found:
        print('%s  %s  %s' % (os.path.basename(sock)[:-5], time.strftime('%Y-%m-%d %H:%M', time.localtime(started)), where or '(welcome screen)'))
    return 0


class SessionMixin:
    def detach_session(self):
        if not os.environ.get('TIDEA_SESSION'):
            self.status('This IDE does not run in a session: it ends with its terminal (start it with --session, or over SSH)')
            return
        self.save_all(quiet=True)
        self.term.write(DETACH.decode('ascii'))
        self.status('Detached: `tidea` shows it again')

    def menus_base(self):
        menus = super().menus_base()
        if os.environ.get('TIDEA_SESSION'):
            for title, items in menus:
                if title == 'File':
                    at = next((i for i, it in enumerate(items) if it and it[0] == 'Exit'), len(items))
                    items.insert(at, ('Detach (Keep Running)', '', self.detach_session))
        return menus
