"""Embedded terminal tool window: a shell on a pty plus a small VT100 subset emulator."""
import codecs
import os
import shlex
import shutil
import signal
import struct
import subprocess
import threading

from .osdep import WINDOWS, shell_command, kill_tree

_ANSI_16 = ['#000000', '#CD3131', '#0DBC79', '#E5E510', '#2472C8', '#BC3FBC', '#11A8CD', '#E5E5E5',
            '#666666', '#F14C4C', '#23D18B', '#F5F543', '#3B8EEA', '#D670D6', '#29B8DB', '#FFFFFF']


def ansi_hex(idx):
    if idx is None:
        return None
    if idx < 16:
        return _ANSI_16[idx]
    if idx < 232:
        i = idx - 16
        lv = [0, 95, 135, 175, 215, 255]
        return '#%02X%02X%02X' % (lv[i // 36], lv[(i // 6) % 6], lv[i % 6])
    v = 8 + 10 * (idx - 232)
    return '#%02X%02X%02X' % (v, v, v)


class TermEmu:
    def __init__(self, cols=80, rows=24, scrollback=3000):
        self.cols, self.rows, self.scrollback = cols, rows, scrollback
        self.lines = [[]]
        self.cy = self.cx = 0
        self.color = None
        self.bold = False
        self.pending = ''
        self.saved = (0, 0)
        self.version = 0

    def _line(self):
        while self.cy >= len(self.lines):
            self.lines.append([])
        return self.lines[self.cy]

    def _put(self, ch):
        if self.cx >= self.cols:
            self.cx = 0
            self.cy += 1
        line = self._line()
        while len(line) < self.cx:
            line.append((' ', None))
        cell = (ch, (self.color, self.bold) if (self.color is not None or self.bold) else None)
        if self.cx < len(line):
            line[self.cx] = cell
        else:
            line.append(cell)
        self.cx += 1

    def _screen_top(self):
        return max(0, len(self.lines) - self.rows)

    def feed(self, text):
        data = self.pending + text
        self.pending = ''
        i, n = 0, len(data)
        while i < n:
            c = data[i]
            if c == '\x1b':
                j = self._escape(data, i)
                if j is None:
                    self.pending = data[i:]
                    break
                i = j
                continue
            if c == '\n':
                self.cy += 1
                self._line()
            elif c == '\r':
                self.cx = 0
            elif c == '\b':
                self.cx = max(0, self.cx - 1)
            elif c == '\t':
                self.cx = min(self.cols - 1, (self.cx // 8 + 1) * 8)
            elif c in '\x07\x00\x0e\x0f':
                pass
            elif ord(c) >= 32:
                self._put(c)
            i += 1
        if len(self.lines) > self.scrollback:
            cut = len(self.lines) - self.scrollback
            del self.lines[:cut]
            self.cy = max(0, self.cy - cut)
        self.version += 1

    def _escape(self, d, i):
        if i + 1 >= len(d):
            return None
        k = d[i + 1]
        if k == '[':
            j = i + 2
            while j < len(d) and not ('\x40' <= d[j] <= '\x7e'):
                j += 1
            if j >= len(d):
                return None if j - i < 64 else j
            self._csi(d[i + 2:j], d[j])
            return j + 1
        if k == ']':
            j = i + 2
            while j < len(d):
                if d[j] == '\x07':
                    return j + 1
                if d[j] == '\x1b' and j + 1 < len(d) and d[j + 1] == '\\':
                    return j + 2
                j += 1
            return None if j - i < 512 else j
        if k in '()*+':
            return i + 3 if i + 2 < len(d) else None
        if k == '7':
            self.saved = (self.cy, self.cx)
        elif k == '8':
            self.cy, self.cx = self.saved
        return i + 2

    def _csi(self, params, final):
        private = params.startswith(('?', '>', '='))
        if private:
            return
        nums = [int(p) if p.isdigit() else None for p in params.split(';')] if params else []
        n1 = nums[0] if nums and nums[0] else 1
        if final == 'm':
            self._sgr(nums or [0])
        elif final == 'K':
            line = self._line()
            mode = nums[0] if nums and nums[0] is not None else 0
            if mode == 0:
                del line[self.cx:]
            elif mode == 1:
                for x in range(min(self.cx + 1, len(line))):
                    line[x] = (' ', None)
            else:
                line.clear()
        elif final == 'J':
            mode = nums[0] if nums and nums[0] is not None else 0
            if mode in (2, 3):
                self.lines = [[]]
                self.cy = self.cx = 0
            elif mode == 0:
                del self.lines[self.cy + 1:]
                del self._line()[self.cx:]
        elif final in 'Hf':
            r = (nums[0] if nums and nums[0] else 1) - 1
            c = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            self.cy = self._screen_top() + r
            self.cx = c
            self._line()
        elif final == 'A':
            self.cy = max(self._screen_top(), self.cy - n1)
        elif final == 'B':
            self.cy += n1
            self._line()
        elif final == 'C':
            self.cx = min(self.cols - 1, self.cx + n1)
        elif final == 'D':
            self.cx = max(0, self.cx - n1)
        elif final == 'G':
            self.cx = n1 - 1
        elif final == 'd':
            self.cy = self._screen_top() + n1 - 1
            self._line()
        elif final == 'P':
            del self._line()[self.cx:self.cx + n1]
        elif final == '@':
            line = self._line()
            line[self.cx:self.cx] = [(' ', None)] * n1
        elif final == 'X':
            line = self._line()
            for x in range(self.cx, min(len(line), self.cx + n1)):
                line[x] = (' ', None)

    def _sgr(self, nums):
        i = 0
        while i < len(nums):
            v = nums[i] or 0
            if v == 0:
                self.color, self.bold = None, False
            elif v == 1:
                self.bold = True
            elif v == 22:
                self.bold = False
            elif 30 <= v <= 37:
                self.color = v - 30
            elif 90 <= v <= 97:
                self.color = v - 90 + 8
            elif v == 39:
                self.color = None
            elif v == 38 and i + 2 < len(nums) and nums[i + 1] == 5:
                self.color = nums[i + 2]
                i += 2
            elif v == 38 and i + 4 < len(nums) and nums[i + 1] == 2:
                i += 4
            i += 1


class TerminalSession:
    """A shell for the Terminal tool window: pty on Linux/macOS, ConPTY (pywinpty) or pipes on Windows."""

    def __init__(self, app, cwd):
        self.app, self.cwd = app, cwd
        self.emu = TermEmu()
        self.lock = threading.Lock()
        self.master = None
        self.proc = None
        self.winpty = None
        self.pipe_line = None        # local line editing for the pipe fallback
        self.alive = False
        self.scroll = 0

    def start(self, cols, rows):
        self.emu = TermEmu(cols, rows)
        if WINDOWS:
            self._start_windows(cols, rows)
            return
        import pty  # noqa: F401 - POSIX only
        self.master, slave = os.openpty()
        self._winsize(cols, rows)
        cmd = shell_command()
        rem = self.app.remote() if hasattr(self.app, 'remote') else None
        if rem:          # remote project: the terminal is a shell on the server, in the project folder
            cmd = ['ssh', '-t', rem['host'], 'cd %s && exec "${SHELL:-/bin/sh}" -l' % shlex.quote(rem['path'])]
        if shutil.which('setsid'):
            cmd = ['setsid', '-c'] + cmd
        env = dict(os.environ, TERM='dumb', PAGER='cat', GIT_PAGER='cat', COLUMNS=str(cols), LINES=str(rows),
                   TERMINAL_IDEA='1')
        self.proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, cwd=self.cwd, env=env,
                                     close_fds=True)
        os.close(slave)
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()

    def _start_windows(self, cols, rows):
        env = dict(os.environ, TERMINAL_IDEA='1')
        try:
            from winpty import PtyProcess
            self.winpty = PtyProcess.spawn(list(shell_command()), cwd=self.cwd,
                                           dimensions=(rows, cols), env=env)
            self.alive = True
            threading.Thread(target=self._reader_winpty, daemon=True).start()
            return
        except Exception:  # noqa: BLE001 - pywinpty missing: plain pipes with local line editing
            self.winpty = None
        self.proc = subprocess.Popen(shell_command(), cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.pipe_line = ''
        self.alive = True
        threading.Thread(target=self._reader_pipe, daemon=True).start()

    def _winsize(self, cols, rows):
        try:
            import fcntl
            import termios
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
        except (OSError, ImportError):
            pass

    def resize(self, cols, rows):
        if (cols, rows) == (self.emu.cols, self.emu.rows):
            return
        self.emu.cols, self.emu.rows = cols, rows
        if self.winpty is not None:
            try:
                self.winpty.setwinsize(rows, cols)
            except Exception:  # noqa: BLE001
                pass
        elif self.master is not None:
            self._winsize(cols, rows)
            if self.proc and self.proc.poll() is None:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGWINCH)
                except OSError:
                    pass

    def _finish(self):
        self.alive = False
        with self.lock:
            self.emu.feed('\r\n[Process completed — press Enter to restart]\r\n')
        self.app.wake()

    def _reader(self):
        dec = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            try:
                data = os.read(self.master, 16384)
            except OSError:
                break
            if not data:
                break
            with self.lock:
                self.emu.feed(dec.decode(data))
            self.app.wake()
        try:
            self.proc.wait(timeout=1)
        except Exception:  # noqa: BLE001
            pass
        try:
            os.close(self.master)
        except OSError:
            pass
        self.master = None
        self._finish()

    def _reader_winpty(self):
        while True:
            try:
                text = self.winpty.read(16384)
            except EOFError:
                break
            except Exception:  # noqa: BLE001
                break
            if text:
                with self.lock:
                    self.emu.feed(text)
                self.app.wake()
            elif not self.winpty.isalive():
                break
        self.winpty = None
        self._finish()

    def _reader_pipe(self):
        dec = codecs.getincrementaldecoder('utf-8')('replace')
        while True:
            data = self.proc.stdout.read1(16384) if hasattr(self.proc.stdout, 'read1') else self.proc.stdout.read(1)
            if not data:
                break
            with self.lock:
                self.emu.feed(dec.decode(data).replace('\n', '\r\n'))
            self.app.wake()
        self._finish()

    def write(self, s):
        if self.winpty is not None:
            try:
                self.winpty.write(s)
            except Exception:  # noqa: BLE001
                pass
            return
        if self.pipe_line is not None:
            self._pipe_input(s)
            return
        if self.master is not None:
            try:
                os.write(self.master, s.encode('utf-8'))
            except OSError:
                pass

    def _pipe_input(self, s):
        for ch in s:
            if ch == '\r':
                line, self.pipe_line = self.pipe_line, ''
                with self.lock:
                    self.emu.feed('\r\n')
                try:
                    self.proc.stdin.write((line + '\r\n').encode('utf-8'))
                    self.proc.stdin.flush()
                except OSError:
                    pass
            elif ch == '\x7f':
                if self.pipe_line:
                    self.pipe_line = self.pipe_line[:-1]
                    with self.lock:
                        self.emu.feed('\b \b')
            elif ch == '\x03':
                kill_tree(self.proc)
            elif ch >= ' ':
                self.pipe_line += ch
                with self.lock:
                    self.emu.feed(ch)
        self.app.wake()

    def close(self):
        if self.winpty is not None:
            try:
                self.winpty.terminate(force=True)
            except Exception:  # noqa: BLE001
                pass
        elif self.proc and self.proc.poll() is None:
            if WINDOWS:
                kill_tree(self.proc, force=True)
            else:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGHUP)
                except OSError:
                    pass


KEYMAP = {
    'Enter': '\r', 'Backspace': '\x7f', 'Tab': '\t', 'Up': '\x1b[A', 'Down': '\x1b[B', 'Right': '\x1b[C',
    'Left': '\x1b[D', 'Home': '\x1b[H', 'End': '\x1b[F', 'Del': '\x1b[3~', 'PgUp': '\x1b[5~', 'PgDn': '\x1b[6~',
    'C-Space': '\x00', 'C-Backspace': '\x17', 'C-/': '\x1f', 'S-Tab': '\x1b[Z', 'C-Left': '\x1bb',
    'C-Right': '\x1bf', 'Insert': '\x1b[2~',
}


def key_to_bytes(key):
    if isinstance(key, tuple) and key[0] == 'Paste':
        return key[1]
    if key in KEYMAP:
        return KEYMAP[key]
    if len(key) == 1:
        return key
    if key.startswith('C-') and len(key) == 3 and key[2].isalpha():
        return chr(ord(key[2]) - 96)
    if key.startswith('M-') and len(key) == 3:
        return '\x1b' + key[2]
    return None
