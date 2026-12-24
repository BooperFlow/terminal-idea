"""Terminal control and input without curses (Linux/macOS via termios, Windows via the VT console mode).

Keys are returned as names: 'a', 'Enter', 'C-s', 'M-S-Up', 'S-F10', 'Paste' tuples, 'Resize',
and mouse events as Mouse objects. Escape sequences follow xterm (CSI/SS3, SGR mouse 1006, bracketed paste,
modifyOtherKeys / CSI-u for Ctrl+Shift+letter on terminals that send them).
"""
import codecs
import os
import sys
import time

WINDOWS = os.name == 'nt'

# mouse "bstate" bits (names kept from curses so the UI code reads the same)
BUTTON1_PRESSED = 0x2
BUTTON1_RELEASED = 0x1
BUTTON1_CLICKED = 0x4
BUTTON1_DOUBLE_CLICKED = 0x8
BUTTON3_PRESSED = 0x800
BUTTON4_PRESSED = 0x80000
BUTTON5_PRESSED = 0x200000
REPORT_MOUSE_POSITION = 0x10000000
BUTTON_SHIFT = 0x4000000
BUTTON_CTRL = 0x1000000
BUTTON_ALT = 0x8000000
HOVER = 0x20000000          # mouse moved without a button pressed (any-motion tracking)


class Mouse:
    __slots__ = ('x', 'y', 'bstate')

    def __init__(self, x, y, bstate):
        self.x, self.y, self.bstate = x, y, bstate


_TILDE = {'1': 'Home', '2': 'Insert', '3': 'Del', '4': 'End', '5': 'PgUp', '6': 'PgDn', '7': 'Home', '8': 'End',
          '11': 'F1', '12': 'F2', '13': 'F3', '14': 'F4', '15': 'F5', '17': 'F6', '18': 'F7', '19': 'F8', '20': 'F9',
          '21': 'F10', '23': 'F11', '24': 'F12'}
_LETTER = {'A': 'Up', 'B': 'Down', 'C': 'Right', 'D': 'Left', 'H': 'Home', 'F': 'End', 'E': 'Center',
           'P': 'F1', 'Q': 'F2', 'R': 'F3', 'S': 'F4'}
_CTRL = {'\t': 'Tab', '\r': 'Enter', '\n': 'Enter', '\x7f': 'Backspace', '\x08': 'C-Backspace', '\x00': 'C-Space',
         '\x1f': 'C-/', '\x1c': 'C-\\', '\x1d': 'C-]', '\x1e': 'C-^'}
_RU = 'йцукенгшщзхъфывапролджэячсмитьбюё'
_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
RU_TO_QWERTY = dict(zip(_RU, _EN))
RU_TO_QWERTY.update(zip(_RU.upper(), _EN.upper()))


def _number(text):
    """A number of an escape sequence, without what follows a colon; 0 when there is none."""
    text = text.split(':')[0]
    return int(text) if text.isascii() and text.isdigit() and len(text) < 10 else 0


def _mods(n):
    m = max(0, _number(n) - 1)
    return ('C-' if m & 4 else '') + ('M-' if m & 2 else '') + ('S-' if m & 1 else '')


def _char_name(ch):
    if ch in _CTRL:
        return _CTRL[ch]
    o = ord(ch)
    if o < 32:
        return 'C-' + chr(o + 96)
    return ch


class Decoder:
    """Turns input text into key names; feed() collects, events() yields complete keys."""

    def __init__(self):
        self.buf = ''
        self.paste = None
        self.last_click = (0, 0, 0.0)
        self.button_down = False

    def feed(self, text):
        self.buf += text

    def pending_escape(self):
        return self.buf.startswith('\x1b')

    def events(self, flush_escape=False):
        out = []
        while self.buf:
            if self.paste is not None:
                end = self.buf.find('\x1b[201~')
                if end < 0:
                    self.paste += self.buf
                    self.buf = ''
                    break
                self.paste += self.buf[:end]
                self.buf = self.buf[end + 6:]
                out.append(('Paste', self.paste.replace('\r\n', '\n').replace('\r', '\n')))
                self.paste = None
                continue
            ev, used = self._parse(self.buf, flush_escape)
            if used == 0:
                break
            self.buf = self.buf[used:]
            if ev is not None:
                out.append(ev)
        return out

    def _parse(self, s, flush):
        c = s[0]
        if c != '\x1b':
            return _char_name(c), 1
        if len(s) == 1:
            return ('Esc', 1) if flush else (None, 0)
        n = s[1]
        if n == '[':
            j = 2
            while j < len(s) and not ('\x40' <= s[j] <= '\x7e'):
                j += 1
            if j >= len(s):
                return ('Unknown', len(s)) if flush else (None, 0)
            body, final = s[2:j], s[j]
            if body.startswith('<') and final in 'Mm':
                return self._mouse(body[1:], final == 'M'), j + 1
            if body == '200' and final == '~':
                self.paste = ''
                return None, j + 1
            return self._csi(body, final), j + 1
        if n == 'O':
            if len(s) < 3:
                return ('M-S-o', 2) if flush else (None, 0)
            return _LETTER.get(s[2], 'Unknown'), 3
        if n == '\x1b':
            return 'Esc', 1
        name = _char_name(n)
        name = RU_TO_QWERTY.get(name, name)
        if len(name) == 1:
            return ('M-S-' + name.lower()) if name.isupper() else ('M-' + name), 2
        if name.startswith('C-'):
            return 'C-M-' + name[2:], 2
        return 'M-' + name, 2

    def _csi(self, body, final):
        params = body.split(';') if body else []
        if final == 'u' and params:                      # CSI-u (kitty / fixterms): code;mods u
            return self._coded(_number(params[0]), _mods(params[1]) if len(params) > 1 else '')
        if final == '~' and params and params[0] == '27' and len(params) >= 3:   # xterm modifyOtherKeys
            return self._coded(_number(params[2]), _mods(params[1]))
        if final == 'Z':
            return 'S-Tab'
        if not params and final in 'IO':
            return 'FocusIn' if final == 'I' else 'FocusOut'
        mods = _mods(params[1]) if len(params) > 1 else ''
        if final == '~':
            base = _TILDE.get(params[0] if params else '')
        else:
            base = _LETTER.get(final)
        if not base:
            return 'Unknown'
        return mods + base

    def _coded(self, code, mods):
        names = {9: 'Tab', 13: 'Enter', 27: 'Esc', 127: 'Backspace', 32: 'Space', 8: 'Backspace'}
        if code in names:
            base = names[code]
            if base == 'Space' and not mods:
                return ' '
            if base == 'Space':
                return mods + 'Space'
            return mods + base
        if not code or code > 0x10ffff or 0xd800 <= code <= 0xdfff:
            return 'Unknown'
        ch = chr(code)
        if 'S-' in mods and ch.isalpha():
            ch = ch.lower()
        ch = RU_TO_QWERTY.get(ch, ch)
        if not mods:
            return ch
        if mods == 'S-':
            return ch.upper()
        return mods + ch

    def _mouse(self, body, press):
        try:
            b, x, y = (int(v) for v in body.split(';'))
        except ValueError:
            return None
        x, y = x - 1, y - 1
        mod = 0
        if b & 4:
            mod |= BUTTON_SHIFT
        if b & 8:
            mod |= BUTTON_ALT
        if b & 16:
            mod |= BUTTON_CTRL
        motion = b & 32
        base = b & ~(4 | 8 | 16 | 32)
        if base == 64:
            return Mouse(x, y, BUTTON4_PRESSED | mod)
        if base == 65:
            return Mouse(x, y, BUTTON5_PRESSED | mod)
        if motion:
            if self.button_down:
                return Mouse(x, y, REPORT_MOUSE_POSITION | mod)
            return Mouse(x, y, HOVER | mod) if base == 3 else None
        if base == 2:
            return Mouse(x, y, BUTTON3_PRESSED | mod) if press else None
        if base != 0:
            return None
        if not press:
            self.button_down = False
            return Mouse(x, y, BUTTON1_RELEASED | mod)
        self.button_down = True
        now = time.time()
        lx, ly, lt = self.last_click
        state = BUTTON1_PRESSED
        if (lx, ly) == (x, y) and now - lt < 0.4:
            state |= BUTTON1_DOUBLE_CLICKED
            self.last_click = (x, y, 0.0)
        else:
            self.last_click = (x, y, now)
        return Mouse(x, y, state | mod)


SETUP = ('\x1b[?1049h'      # alternate screen
         '\x1b[22;0t'       # save window title
         '\x1b]0;Terminal IDEA\x07'
         '\x1b[?1003h\x1b[?1006h'   # mouse: buttons, drag and hover, SGR coordinates
         '\x1b[?1004h'      # focus in/out events (autosave when the terminal loses focus)
         '\x1b[?2004h'      # bracketed paste
         '\x1b[>4;1m'       # modifyOtherKeys: lets Ctrl+Shift+letter through where supported
         '\x1b[6 q'         # bar cursor
         '\x1b[?25l\x1b[2J')
RESTORE = ('\x1b[?2004l\x1b[?1004l\x1b[?1006l\x1b[?1003l\x1b[?1002l\x1b[>4;0m\x1b[0 q\x1b[0m\x1b[?25h'
           '\x1b[?1049l\x1b[23;0t')


class Terminal:
    """Raw input, VT output, size and resize events."""

    def __init__(self):
        self.decoder = Decoder()
        self.queue = []
        self.resized = False
        self.in_fd = sys.stdin.fileno()
        self.out_fd = sys.stdout.fileno()
        self._saved = None
        self._own = []                  # the real input and error output while the IDE has the screen
        self._last_size = None
        self._utf8 = codecs.getincrementaldecoder('utf-8')('replace')
        # wake(): another thread has something to show (output of a terminal, a window of its own, a language server):
        # read_key returns at once instead of at its timeout, at most about 60 times a second
        self._wake_r = self._wake_w = None
        self._wake_pending = self.woken = False
        self._last_woken = 0.0
        if not WINDOWS:
            try:
                self._wake_r, self._wake_w = os.pipe()
                os.set_blocking(self._wake_r, False)
                os.set_blocking(self._wake_w, False)
            except OSError:
                self._wake_r = self._wake_w = None

    def wake(self):
        if self._wake_w is None or self._wake_pending:
            return
        self._wake_pending = True
        try:
            os.write(self._wake_w, b'.')
        except OSError:                 # full: it is awake already
            pass

    # ------------------------------------------------------------ lifecycle
    def start(self):
        if WINDOWS:
            self._win_start()
        else:
            import signal
            import termios
            import tty
            self._hide()
            self._saved = termios.tcgetattr(self.in_fd)
            tty.setraw(self.in_fd, termios.TCSANOW)
            try:
                signal.signal(signal.SIGWINCH, self._on_winch)
            except (ValueError, OSError):
                pass
        self.write(SETUP)
        self._last_size = self.size()

    def stop(self):
        self.write(RESTORE)
        if WINDOWS:
            self._win_stop()
        elif self._saved is not None:
            import termios
            termios.tcsetattr(self.in_fd, termios.TCSADRAIN, self._saved)
            self._show()

    def _hide(self):
        """Programs started by the IDE do not read its keys, and no stray message gets onto the screen."""
        if self._own:
            return
        self._own = [os.dup(0), os.dup(2)]
        from .project import CACHE_HOME
        null = os.open(os.devnull, os.O_RDWR)
        os.dup2(null, 0)
        try:
            os.makedirs(CACHE_HOME, exist_ok=True)
            log = os.open(os.path.join(CACHE_HOME, 'messages.log'), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.dup2(log, 2)
            os.close(log)
        except OSError:
            os.dup2(null, 2)
        os.close(null)
        self.in_fd = self._own[0]

    def _show(self):
        if self._own:
            for fd, own in ((0, self._own[0]), (2, self._own[1])):
                os.dup2(own, fd)
                os.close(own)
            self._own, self.in_fd = [], 0

    def suspend(self):
        """Give the terminal to another full-screen program (e.g. Claude Code); resume() takes it back."""
        self.stop()

    def resume(self):
        self.start()

    def write(self, text):
        data = text.encode('utf-8', 'replace') if isinstance(text, str) else text
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.out_fd, view)
            except InterruptedError:
                continue
            except BlockingIOError:
                time.sleep(0.005)
                continue
            view = view[n:]

    def size(self):
        try:
            sz = os.get_terminal_size(self.out_fd)
            return sz.lines, sz.columns
        except OSError:
            return 24, 80

    def _on_winch(self, *_):
        self.resized = True

    # ------------------------------------------------------------ input
    def read_key(self, timeout_ms):
        """Next key / mouse event, or None after timeout."""
        if self.queue:
            return self.queue.pop(0)
        deadline = time.time() + max(0, timeout_ms) / 1000.0
        while True:
            if self.resized or (WINDOWS and self.size() != self._last_size):
                self.resized = False
                self._last_size = self.size()
                return 'Resize'
            remaining = deadline - time.time()
            text = self._read(max(0.0, remaining))
            if self.woken:
                self.woken = False
                if self.decoder.paste is None and not text:
                    now = time.time()
                    if now - self._last_woken >= 0.016:
                        self._last_woken = now
                        return None
                    deadline = min(deadline, self._last_woken + 0.016)     # soon, not at once: at most ~60 frames a second
            if text:
                self.decoder.feed(text)
                # an escape sequence may arrive in pieces: give it a moment, then treat a lone ESC as the Esc key
                if self.decoder.pending_escape() and len(self.decoder.buf) < 3:
                    more = self._read(0.03)
                    if more:
                        self.decoder.feed(more)
                evs = self.decoder.events()
                if not evs and self.decoder.buf:
                    more = self._read(0.03)
                    if more:
                        self.decoder.feed(more)
                    evs = self.decoder.events(flush_escape=not more)
                if evs:
                    self.queue.extend(evs)
                    return self.queue.pop(0)
            elif self.decoder.paste is not None:
                continue
            if time.time() >= deadline:
                return None

    def _read(self, timeout):
        if WINDOWS:
            return self._win_read(timeout)
        import select
        fds = [self.in_fd] if self._wake_r is None else [self.in_fd, self._wake_r]
        try:
            r, _, _ = select.select(fds, [], [], timeout)
        except InterruptedError:
            return ''
        if self._wake_r is not None and self._wake_r in r:
            self._wake_pending = False
            try:
                while os.read(self._wake_r, 4096):
                    pass
            except OSError:
                pass
            self.woken = True
            if self.in_fd not in r:
                return ''
        if not r:
            return ''
        try:
            data = os.read(self.in_fd, 65536)
        except (InterruptedError, BlockingIOError):
            return ''
        except OSError:                                 # EIO: the terminal has gone
            data = b''
        if not data:
            self.gone = True                            # end of input: the IDE ends instead of waiting for keys forever
            time.sleep(0.05)
            return ''
        return self._utf8.decode(data)

    # ------------------------------------------------------------ Windows console
    def _win_start(self):
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        self._k = k
        self._hin = k.GetStdHandle(-10)
        self._hout = k.GetStdHandle(-11)
        mode_in, mode_out = wintypes.DWORD(), wintypes.DWORD()
        k.GetConsoleMode(self._hin, ctypes.byref(mode_in))
        k.GetConsoleMode(self._hout, ctypes.byref(mode_out))
        self._saved = (mode_in.value, mode_out.value, k.GetConsoleCP(), k.GetConsoleOutputCP())
        ENABLE_VIRTUAL_TERMINAL_INPUT, ENABLE_EXTENDED_FLAGS, ENABLE_WINDOW_INPUT = 0x200, 0x80, 0x8
        k.SetConsoleMode(self._hin, ENABLE_VIRTUAL_TERMINAL_INPUT | ENABLE_EXTENDED_FLAGS | ENABLE_WINDOW_INPUT)
        ENABLE_PROCESSED_OUTPUT, ENABLE_VIRTUAL_TERMINAL_PROCESSING, DISABLE_NEWLINE_AUTO_RETURN = 0x1, 0x4, 0x8
        k.SetConsoleMode(self._hout, ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN)
        k.SetConsoleCP(65001)
        k.SetConsoleOutputCP(65001)
        self._pending_high = None

    def _win_stop(self):
        if self._saved:
            k = self._k
            k.SetConsoleMode(self._hin, self._saved[0])
            k.SetConsoleMode(self._hout, self._saved[1])
            k.SetConsoleCP(self._saved[2])
            k.SetConsoleOutputCP(self._saved[3])

    def _win_read(self, timeout):
        import ctypes
        from ctypes import wintypes

        class KEY_EVENT_RECORD(ctypes.Structure):
            _fields_ = [('bKeyDown', wintypes.BOOL), ('wRepeatCount', wintypes.WORD), ('wVirtualKeyCode', wintypes.WORD),
                        ('wVirtualScanCode', wintypes.WORD), ('uChar', wintypes.WCHAR), ('dwControlKeyState', wintypes.DWORD)]

        class EVENT(ctypes.Union):
            _fields_ = [('KeyEvent', KEY_EVENT_RECORD), ('pad', ctypes.c_byte * 16)]

        class INPUT_RECORD(ctypes.Structure):
            _fields_ = [('EventType', wintypes.WORD), ('Event', EVENT)]

        k = self._k
        if k.WaitForSingleObject(self._hin, int(timeout * 1000)) != 0:
            return ''
        n = wintypes.DWORD()
        if not k.GetNumberOfConsoleInputEvents(self._hin, ctypes.byref(n)) or n.value == 0:
            return ''
        recs = (INPUT_RECORD * n.value)()
        got = wintypes.DWORD()
        k.ReadConsoleInputW(self._hin, recs, n.value, ctypes.byref(got))
        out = []
        for i in range(got.value):
            r = recs[i]
            if r.EventType == 0x1 and r.Event.KeyEvent.bKeyDown:
                ch = r.Event.KeyEvent.uChar
                if not ch or ch == '\x00' and r.Event.KeyEvent.wVirtualKeyCode != 0x20:
                    continue
                code = ord(ch)
                if 0xD800 <= code <= 0xDBFF:
                    self._pending_high = ch
                    continue
                if 0xDC00 <= code <= 0xDFFF and self._pending_high:
                    ch = (self._pending_high + ch).encode('utf-16-le', 'surrogatepass').decode('utf-16-le')
                    self._pending_high = None
                out.append(ch * max(1, r.Event.KeyEvent.wRepeatCount))
            elif r.EventType == 0x4:      # WINDOW_BUFFER_SIZE_EVENT
                self.resized = True
        return ''.join(out)
