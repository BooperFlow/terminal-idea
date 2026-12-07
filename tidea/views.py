"""Tool windows in windows of their own (View > Open in a New Window…): the Terminal, Claude, the output of a program,
Problems… on another screen.

The IDE listens on a socket only its user can reach (a key is needed too). `tidea --view ADDRESS KEY` in a new terminal
window connects, says its size and sends its keys and clicks; the IDE draws that tool window for it, with the code that
draws it at the bottom of the IDE, and sends the frames. Closing the window (or Ctrl+Q there) ends the view only.
"""
import hmac
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager

from . import errlog
from .hooks import Part
from .osdep import WINDOWS

TERMINALS = [  # (program, arguments before the command)
    ('x-terminal-emulator', ['-T', '{title}', '-e']), ('gnome-terminal', ['--title={title}', '--']), ('kgx', ['--title={title}', '--']),
    ('ptyxis', ['--new-window', '--']), ('konsole', ['-e']), ('xfce4-terminal', ['-T', '{title}', '-x']), ('kitty', ['--title', '{title}']),
    ('alacritty', ['-T', '{title}', '-e']), ('foot', ['--title={title}']), ('wezterm', ['start', '--']), ('tilix', ['-t', '{title}', '-e']),
    ('mate-terminal', ['-t', '{title}', '-x']), ('terminator', ['-T', '{title}', '-x']), ('xterm', ['-T', '{title}', '-e'])]


def new_window(argv, title, env=None):
    """Start argv in a new terminal window -> a word for how ('tmux', 'gnome-terminal'…), or None when nothing can open one."""
    env = dict(os.environ, **(env or {}))
    if os.environ.get('TMUX') and shutil.which('tmux'):
        subprocess.Popen(['tmux', 'new-window', '-n', title[:20], ' '.join(shlex.quote(a) for a in argv)], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return 'tmux'
    if WINDOWS:
        wt = shutil.which('wt.exe') or shutil.which('wt')
        if wt:
            subprocess.Popen([wt, '-w', 'new', '--title', title] + argv, env=env)
            return 'Windows Terminal'
        subprocess.Popen(['cmd', '/c', 'start', title] + argv, env=env)
        return 'console'
    if sys.platform == 'darwin':
        script = 'cd %s; %s' % (shlex.quote(os.getcwd()), ' '.join(shlex.quote(a) for a in argv))
        exports = 'export PYTHONPATH=%s; ' % shlex.quote(env['PYTHONPATH']) if env.get('PYTHONPATH') else ''
        subprocess.Popen(['osascript', '-e', 'tell application "Terminal" to do script %s' % json.dumps(exports + script),
                          '-e', 'tell application "Terminal" to activate'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return 'Terminal'
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return None
    for prog, before in ([(os.environ['TERMINAL'], ['-e'])] if os.environ.get('TERMINAL') else []) + TERMINALS:
        exe = shutil.which(prog)
        if exe:
            subprocess.Popen([exe] + [a.replace('{title}', title) for a in before] + argv, env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return os.path.basename(prog)
    return None


class View:
    """One window of its own: a tool window of the IDE, the socket to its terminal, its own screen."""

    def __init__(self, app, conn, tab, h, w):
        from .screen import Screen
        self.app, self.conn, self.tab = app, conn, tab
        self.h, self.w = h, w
        self.closed = False
        self.lock = threading.Lock()
        self.screen = Screen(app.theme, write=self.send)
        self.term = None                     # the Terminal window: a shell of its own
        self.click = []
        self.bsel = self.bsel_anchor = self.mouse_down = None      # text selected with the mouse, as at the bottom of the IDE

    def send(self, data):
        if self.closed:
            return
        try:
            with self.lock:
                self.conn.sendall(data)
        except OSError:
            self.closed = True

    def close(self):
        self.closed = True
        if self.term is not None:
            self.term.close()
        try:
            self.conn.close()
        except OSError:
            pass


class Views(Part):
    """The windows of their own of this IDE. An object of its own: app.views."""

    def __init__(self, app):
        super().__init__(app)
        self.list = []
        self.keys = {}                       # one-time key -> the tool window it is for
        self.srv = None
        self.address = None

    # ---------- the socket
    def listen(self):
        if self.srv is not None:
            return
        if WINDOWS:
            srv = socket.socket()
            srv.bind(('127.0.0.1', 0))
            self.address = 'tcp:%d' % srv.getsockname()[1]
        else:
            from .session import folder
            path = os.path.join(folder(), 'view-%d.sock' % os.getpid())
            try:
                os.remove(path)
            except OSError:
                pass
            old = os.umask(0o077)
            try:
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(path)
            finally:
                os.umask(old)
            self.address = path
        srv.listen(8)
        self.srv = srv
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.srv is not None:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._hello, args=(conn,), daemon=True).start()

    def _hello(self, conn):
        """The first line: {"key", "h", "w"}; a key that is not one of ours (or used already) ends the connection."""
        try:
            conn.settimeout(10)
            f = conn.makefile('rb')
            hello = json.loads(f.readline().decode('utf-8') or '{}')
            conn.settimeout(None)
        except (OSError, ValueError):
            conn.close()
            return
        key = str(hello.get('key', ''))
        tab = next((t for k, t in list(self.keys.items()) if hmac.compare_digest(k, key)), None)
        if tab is None:
            conn.close()
            return
        self.keys.pop(next(k for k in self.keys if hmac.compare_digest(k, key)), None)
        view = View(self.app, conn, tab, max(5, int(hello.get('h', 24))), max(20, int(hello.get('w', 80))))
        self.app.post(lambda: self._opened(view))
        try:
            for line in f:
                try:
                    msg = json.loads(line.decode('utf-8'))
                except ValueError:
                    continue
                self.app.post(lambda msg=msg: self.event(view, msg))
        except OSError:
            pass
        self.app.post(lambda: self.closed(view))

    def _opened(self, view):
        self.list.append(view)
        self.app.status('%s is in a window of its own now' % view.tab)
        self.app.dirty = True

    def closed(self, view):
        view.close()
        if view in self.list:
            self.list.remove(view)
        self.app.dirty = True

    # ---------- opening one
    def open(self, tab):
        """Show the tool window tab in a new terminal window."""
        try:
            self.listen()
        except OSError as e:
            self.app.status('Cannot open a window: %s' % e, error=True)
            return
        from .session import self_command
        key = secrets.token_hex(16)
        self.keys[key] = tab
        argv = self_command() + ['--view', self.address, key]
        env = {}
        if not getattr(sys, 'frozen', False) and not os.environ.get('APPIMAGE'):
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            env['PYTHONPATH'] = here + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')
        how = new_window(argv, '%s — Terminal IDEA' % tab, env)
        if how:
            self.app.status('%s opens in a new window (%s)…' % (tab, how))
        else:
            from .widgets import TextViewer
            cmd = ' '.join(shlex.quote(a) for a in argv)
            if env.get('PYTHONPATH'):
                cmd = 'PYTHONPATH=%s %s' % (shlex.quote(env['PYTHONPATH']), cmd)
            self.app.clipboard.set(cmd)
            import textwrap
            width = max(30, min(80, self.app.W - 12))        # a long path of Python: the whole command, in lines
            self.app.popups.append(TextViewer('%s in a window of its own' % tab, [
                'No window can be opened here (no graphical session, not in tmux).',
                'Run this in another terminal (it is in the clipboard):', ''] +
                textwrap.wrap(cmd, width, break_long_words=True, break_on_hyphens=False)))

    def choose(self):
        """View > Open in a New Window…: which tool window."""
        from .widgets import ListItem, ListPopup
        tabs = self.app.visible_bottom_tabs()
        items = [ListItem(t, '', t, 'action') for t in tabs]
        self.app.popups.append(ListPopup('Open in a New Window', items, lambda it: self.open(it.value), width=50))

    def add_menus(self, menus):
        from .hooks import menu_add
        menu_add(menus, 'View', 'Hide Active Tool Window', [('Open in a New Window…', '', self.choose)], before=True)

    # ---------- drawing and keys
    @contextmanager
    def as_view(self, view):
        """For a moment the IDE draws and takes keys for this window: its size, its tool window, its terminal."""
        app = self.app
        names = ('screen', 'H', 'W', 'bottom_tab', 'focus', 'click', 'terminal', 'r_bottom', 'r_project', 'zoomed', 'bsel',
                 'bsel_anchor', 'mouse_down')
        saved = {n: getattr(app, n, None) for n in names}
        try:
            app.screen, app.H, app.W = view.screen, view.h, view.w
            app.bottom_tab, app.focus, app.click = view.tab, 'bottom', []
            app.terminal, app.r_bottom, app.r_project, app.zoomed = view.term, (0, 0, view.h, view.w), (0, 0, 0, 0), None
            app.bsel, app.bsel_anchor, app.mouse_down = view.bsel, view.bsel_anchor, view.mouse_down
            yield
        finally:
            view.click = app.click
            view.bsel, view.bsel_anchor, view.mouse_down = app.bsel, app.bsel_anchor, app.mouse_down
            for n, v in saved.items():
                setattr(app, n, v)

    def draw(self):
        """After the IDE has drawn itself: each window of its own."""
        for view in list(self.list):
            if view.closed:
                self.closed(view)
                continue
            try:
                self._draw(view)
            except Exception:  # noqa: BLE001 - one window that fails does not stop the IDE
                errlog.note('drawing a window of its own')

    def _draw(self, view):
        app = self.app
        t = app.theme
        with self.as_view(view):
            view.screen.resize(view.h, view.w)
            view.screen.clear()
            title = ' ⧉ %s — %s · Ctrl+Q closes this window ' % (view.tab, app.project.name if app.project else 'Terminal IDEA')
            app.put(0, 0, ' ' * view.w, t.attr('panel_fg', 'status_bg'))
            app.put(0, 0, title, t.attr('bright', 'status_bg', 'b'), w=view.w)
            body = (1, 0, view.h - 1, view.w)
            if view.tab == 'Terminal':
                if view.term is None:
                    from .terminal import TerminalSession
                    view.term = TerminalSession(app, app.project.root if app.project else os.path.expanduser('~'))
                    view.term.start(max(10, view.w - 2), max(3, view.h - 1))
                    app.terminal = view.term
                cursor = app.draw_session(view.term, 1, 0, view.h - 1, view.w, True)
            else:
                cursor = app.draw_tab_body(view.tab, body)
            app.draw_bsel()
            view.screen.flush(cursor)

    def event(self, view, msg):
        if view.closed:
            return
        app = self.app
        if 'size' in msg:
            view.h, view.w = max(5, int(msg['size'][0])), max(20, int(msg['size'][1]))
            view.screen.invalidate()
        elif 'k' in msg:
            k = msg['k']
            if isinstance(k, list):
                k = tuple(k)                 # ('Paste', text) comes as a list in JSON
            if not (isinstance(k, str) or len(k) == 2 and k[0] == 'Paste' and isinstance(k[1], str)):
                return
            if k == 'C-q':
                self.closed(view)
                return
            if view.bsel and k not in ('FocusIn', 'FocusOut'):
                copy = k in ('C-c', 'C-S-c', 'C-Insert', 'M-w')
                if copy:
                    with self.as_view(view):
                        app.bsel_copy()
                view.bsel = None
                if copy:
                    app.dirty = True
                    return
            with self.as_view(view):
                if view.tab == 'Terminal' and view.term is not None:
                    if not app.terminal_key(k):
                        fn = app.global_keymap().get(k)
                        fn and fn()
                else:
                    fn = app.global_keymap().get(k)
                    if fn and k not in ('Up', 'Down', 'Enter', 'Esc'):
                        fn()
                    else:
                        app.bottom_key(k)
        elif 'm' in msg:
            from . import term as curses
            x, y, bstate = msg['m']
            with self.as_view(view):
                if bstate & curses.BUTTON4_PRESSED or bstate & curses.BUTTON5_PRESSED:
                    app.scroll_at(max(1, y), x, -3 if bstate & curses.BUTTON4_PRESSED else 3)   # as at the bottom of the IDE
                    app.bsel = None
                elif bstate & curses.HOVER:
                    return
                elif bstate & curses.BUTTON1_RELEASED:
                    if app.mouse_down:
                        app.bsel_mouse('release', y, x)      # a selection is copied when the button is let go
                    app.mouse_down = None
                elif bstate & curses.REPORT_MOUSE_POSITION:
                    if app.mouse_down:
                        app.bsel_mouse('drag', y, x)
                elif bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    app.bsel_mouse('press', y, x)
                    app.mouse_down = ('bsel',) if app.bsel_anchor else None
                    for ry, x1, x2, cb in reversed(view.click):
                        if ry == y and x1 <= x < x2:
                            cb()
                            break
        app.dirty = True

    def on_stop_services(self):
        for view in list(self.list):
            view.close()
        self.list = []
        srv, self.srv = self.srv, None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if self.address and not self.address.startswith('tcp:'):
            try:
                os.remove(self.address)
            except OSError:
                pass


# ====================================================================== the window of its own (tidea --view)
def connect(address):
    if address.startswith('tcp:'):
        return socket.create_connection(('127.0.0.1', int(address[4:])), timeout=10)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(address)
    return s


def view_main(address, key):
    """Show a tool window of a running IDE in this terminal until it is closed."""
    from .term import Mouse, Terminal
    try:
        s = connect(address)
    except OSError as e:
        print('Terminal IDEA is not running there any more: %s' % e)
        return 1
    s.settimeout(None)
    term = Terminal()
    term.start()
    h, w = term.size()
    try:
        s.sendall((json.dumps({'key': key, 'h': h, 'w': w}) + '\n').encode())
        done = threading.Event()

        def frames():
            while True:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b''
                if not data:
                    done.set()
                    term.write('')
                    return
                term.write(data)                # bytes as they come: a character cut by a read is whole on the screen
        threading.Thread(target=frames, daemon=True).start()
        while not done.is_set():
            k = term.read_key(100)
            if k is None:
                continue
            if k == 'Resize':
                h, w = term.size()
                msg = {'size': [h, w]}
            elif isinstance(k, Mouse):
                msg = {'m': [k.x, k.y, k.bstate]}
            else:
                msg = {'k': k}
            try:
                s.sendall((json.dumps(msg) + '\n').encode())
            except OSError:
                break
            if msg.get('k') == 'C-q':
                break
    finally:
        term.stop()
        try:
            s.close()
        except OSError:
            pass
    return 0
