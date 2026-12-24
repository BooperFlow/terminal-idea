"""Embedded terminal tool window: a shell on a pty plus an xterm-compatible emulator (TERM=xterm-256color)."""
import codecs
import os
import re
import shlex
import signal
import struct
import subprocess
import threading
from itertools import repeat

from .osdep import WINDOWS, BackgroundWriter, shell_command, kill_tree
from .util import swidth
from . import errlog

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


# DEC special graphics (ESC ( 0): box drawing used by mc, htop, dialog …
_DEC_GRAPHICS = dict(zip('`afgjklmnopqrstuvwxyz{|}~',
                         '◆▒°±┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·'))


# runs of characters that take one cell each (ASCII, Latin, Cyrillic, box drawing)
_STRING_END = re.compile('[\x07\x18\x1a\x1b]')        # where a string for the terminal (a title, the clipboard…) can end
_NARROW = re.compile('[ -~\xa1-\xac\xae-\u02ff\u0400-\u0482\u048a-\u052f\u2500-\u259f]+')


def _cell_width(ch):
    from .util import cw
    return cw(ch)


class TermEmu:
    """xterm-compatible screen: main buffer with scrollback, alternate screen, scroll regions, colors.

    Cells are (char, style); style is None or (fg, bg, flags) with '#RRGGBB' colors and flags from 'bdiur'.
    A wide character is followed by a ('', style) placeholder cell.
    """

    def __init__(self, cols=80, rows=24, scrollback=5000):
        self.cols, self.rows, self.scrollback = max(2, cols), max(2, rows), scrollback
        self.main = [[] for _ in range(self.rows)]
        self.alt = None
        self.row = self.col = 0
        self.wrap_pending = False
        self.top, self.bot = 0, self.rows - 1
        self.fg = self.bg = None
        self.flags = ''
        self.saved = (0, 0, None, None, '')
        self.app_cursor = False
        self.bracketed_paste = False
        self.autowrap = True
        self.cursor_visible = True
        self.graphics = False
        self.last_char = ' '
        self.pending = ''
        self.string = None           # inside an OSC, DCS, APC, PM or SOS: its letter; nothing of it is shown
        self.version = 0
        self.respond = None          # callback(text): answers to terminal queries (cursor position, attributes)

    # ------------------------------------------------------------ geometry
    @property
    def lines(self):
        return self.alt if self.alt is not None else self.main

    @property
    def base(self):
        return 0 if self.alt is not None else len(self.main) - self.rows

    @property
    def cy(self):
        return self.base + self.row

    @property
    def cx(self):
        return self.col

    def _line(self, r=None):
        return self.lines[self.base + (self.row if r is None else r)]

    def resize(self, cols, rows):
        cols, rows = max(2, cols), max(2, rows)
        if (cols, rows) == (self.cols, self.rows):
            return
        if self.alt is not None:
            self.alt = (self.alt + [[] for _ in range(rows)])[:rows]
        absrow = len(self.main) - self.rows + self.row if self.alt is None else None
        # main buffer: keep the text, drop blank lines below the cursor first when the screen gets shorter
        while len(self.main) < rows:
            self.main.append([])
        if absrow is not None:
            while len(self.main) - rows > absrow and len(self.main) > rows and not any(c[0].strip() for c in self.main[-1]):
                self.main.pop()
            self.row = max(0, min(rows - 1, absrow - (len(self.main) - rows)))
        else:
            self.row = min(self.row, rows - 1)
        self.cols, self.rows = cols, rows
        self.col = min(self.col, cols - 1)
        self.top, self.bot = 0, rows - 1
        self.wrap_pending = False
        self.version += 1

    # ------------------------------------------------------------ output
    def _style(self):
        if self.fg is None and self.bg is None and not self.flags:
            return None
        return (self.fg, self.bg, self.flags)

    def _blank(self):
        st = (None, self.bg, '') if self.bg else None
        return (' ', st)

    def _put(self, ch):
        if self.graphics:
            ch = _DEC_GRAPHICS.get(ch, ch)
        w = _cell_width(ch)
        if w == 0:                                   # combining mark: attach to the previous cell
            line = self._line()
            x = min(self.col - (0 if self.wrap_pending else 1), len(line) - 1)
            if 0 <= x < len(line) and len(line[x][0]) < 8:
                line[x] = (line[x][0] + ch, line[x][1])
            return
        if self.wrap_pending and self.autowrap:
            self.col = 0
            self._linefeed()
        self.wrap_pending = False
        if w == 2 and self.col == self.cols - 1 and self.autowrap:
            self.col = 0
            self._linefeed()
        if self.col + w > self.cols:                 # no room for a wide character and no wrapping
            self.col = self.cols - w
        line = self._line()
        while len(line) < self.col + w:
            line.append((' ', None))
        st = self._style()
        self._split_wide(line, self.col, self.col + w)
        line[self.col] = (ch, st)
        if w == 2:
            line[self.col + 1] = ('', st)
        self.last_char = ch
        self.col += w
        if self.col >= self.cols:
            self.col = self.cols - 1
            self.wrap_pending = True

    @staticmethod
    def _split_wide(line, start, end):
        """Cells start..end are about to be overwritten: the other half of a wide character at the edges becomes a space."""
        if 0 < start < len(line) and line[start][0] == '':
            line[start - 1] = (' ', line[start - 1][1])
        if end < len(line) and line[end][0] == '':
            line[end] = (' ', line[end][1])

    def _put_run(self, text):
        """The same as _put for each character, for text of one-cell characters."""
        st = self._style()
        i, n = 0, len(text)
        while i < n:
            if self.wrap_pending:
                self.col = 0
                self._linefeed()
                self.wrap_pending = False
            col = self.col
            end = min(self.cols, col + n - i)
            line = self._line()
            if len(line) < col:
                line.extend([(' ', None)] * (col - len(line)))
            elif len(line) > col:
                self._split_wide(line, col, end)
            line[col:end] = zip(text[i:i + end - col], repeat(st))
            i += end - col
            self.col = end
            if end >= self.cols:
                self.col = self.cols - 1
                self.wrap_pending = True
        self.last_char = text[-1]

    def _scroll_up(self, n=1):
        top, bot = self.top, self.bot
        n = max(1, min(n, bot - top + 1))
        if self.alt is None and top == 0 and bot == self.rows - 1:
            for _ in range(n):
                self.main.append([])
            if len(self.main) > self.scrollback + self.rows:
                del self.main[:len(self.main) - self.scrollback - self.rows]
            return
        buf, b = self.lines, self.base
        del buf[b + top:b + top + n]
        buf[b + bot - n + 1:b + bot - n + 1] = [[] for _ in range(n)]

    def _scroll_down(self, n=1):
        top, bot = self.top, self.bot
        n = max(1, min(n, bot - top + 1))
        buf, b = self.lines, self.base
        del buf[b + bot - n + 1:b + bot + 1]
        buf[b + top:b + top] = [[] for _ in range(n)]

    def _linefeed(self):
        if self.row == self.bot:
            self._scroll_up(1)
        elif self.row < self.rows - 1:
            self.row += 1

    def feed(self, text):
        data = self.pending + text
        self.pending = ''
        i, n = 0, len(data)
        while i < n:
            if self.string:
                i = self._skip_string(data, i)
                continue
            c = data[i]
            if c == '\x1b':
                j = self._escape(data, i)
                if j is None:
                    self.pending = data[i:]
                    break
                i = j
                continue
            if c in '\n\x0b\x0c':
                self.wrap_pending = False
                self._linefeed()
            elif c == '\r':
                self.col = 0
                self.wrap_pending = False
            elif c == '\b':
                self.col = max(0, self.col - 1)
                self.wrap_pending = False
            elif c == '\t':
                self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)
            elif c == '\x0e' or c == '\x0f':
                pass
            elif c >= ' ' and c != '\x7f':
                m = None if self.graphics or not self.autowrap else _NARROW.match(data, i)
                if m:
                    self._put_run(m.group())
                    i = m.end()
                    continue
                self._put(c)
            i += 1
        self.version += 1

    # ------------------------------------------------------------ escape sequences
    def _skip_string(self, d, i):
        """Inside a string for the terminal, however long and in how many pieces it comes: -> where the text goes on. It ends at
        ST (and an OSC at BEL), when it is cancelled, or where another escape sequence begins."""
        while True:
            m = _STRING_END.search(d, i)
            if m is None:
                return len(d)
            i, c = m.end(), m.group()
            if c == '\x07' and self.string != ']':
                continue
            if c == '\x1b':
                if i >= len(d):
                    self.pending = c                 # what follows decides
                    return i
                if d[i] == '\x1b':                   # doubled: a sequence for the terminal outside tmux
                    i += 1
                    continue
                i = i + 1 if d[i] == '\\' else i - 1
            self.string = None
            return i

    def _restore(self):
        """Back to the saved cursor; the window may have become smaller since."""
        self.row, self.col, self.fg, self.bg, self.flags = self.saved
        self.row, self.col = min(self.row, self.rows - 1), min(self.col, self.cols - 1)
        self.wrap_pending = False

    def _escape(self, d, i):
        if i + 1 >= len(d):
            return None
        k = d[i + 1]
        if k == '[':
            j = i + 2
            while j < len(d) and not ('\x40' <= d[j] <= '\x7e'):
                j += 1
            if j >= len(d):
                return None if j - i < 128 else j
            self._csi(d[i + 2:j], d[j])
            return j + 1
        if k in ']P_^X':                 # OSC, DCS, APC, PM, SOS
            self.string = k
            return i + 2
        if k in '()*+':
            if i + 2 >= len(d):
                return None
            if k == '(':
                self.graphics = d[i + 2] == '0'
            return i + 3
        if k == '#' or k == '%' or k == ' ':
            return i + 3 if i + 2 < len(d) else None
        if k == '7':
            self.saved = (self.row, self.col, self.fg, self.bg, self.flags)
        elif k == '8':
            self._restore()
        elif k == 'D':
            self._linefeed()
        elif k == 'E':
            self.col = 0
            self._linefeed()
        elif k == 'M':
            if self.row == self.top:
                self._scroll_down(1)
            elif self.row > 0:
                self.row -= 1
        elif k == 'c':
            respond, version = self.respond, self.version
            self.__init__(self.cols, self.rows, self.scrollback)
            self.respond, self.version = respond, version         # queries are still answered after a reset
        return i + 2

    def _csi(self, params, final):
        private = params[:1] if params[:1] in '?>=<' else ''
        if private:
            params = params[1:]
        params = ''.join(ch for ch in params if ch in '0123456789;:')
        nums = []
        for p in params.replace(':', ';').split(';') if params else []:
            nums.append((min(int(p), 65535) if len(p) < 6 else 65535) if p else None)    # a program's output decides them
        n1 = nums[0] if nums and nums[0] else 1
        if private == '?':
            if final in 'hl':
                for v in nums:
                    self._mode(v, final == 'h')
            return
        if private == '>':
            if final == 'c' and self.respond:
                self.respond('\x1b[>1;10;0c')
            return
        if private:
            return
        self.wrap_pending = False if final not in 'm' else self.wrap_pending
        if final == 'm':
            self._sgr(nums or [0])
        elif final in 'Hf':
            self.row = max(0, min(self.rows - 1, (nums[0] if nums and nums[0] else 1) - 1))
            self.col = max(0, min(self.cols - 1, (nums[1] if len(nums) > 1 and nums[1] else 1) - 1))
        elif final == 'A':
            self.row = max(self.top if self.row >= self.top else 0, self.row - n1)
        elif final in 'Be':
            self.row = min(self.bot if self.row <= self.bot else self.rows - 1, self.row + n1)
        elif final in 'Ca':
            self.col = min(self.cols - 1, self.col + n1)
        elif final == 'D':
            self.col = max(0, self.col - n1)
        elif final == 'E':
            self.row, self.col = min(self.rows - 1, self.row + n1), 0
        elif final == 'F':
            self.row, self.col = max(0, self.row - n1), 0
        elif final in 'G`':
            self.col = max(0, min(self.cols - 1, n1 - 1))
        elif final == 'd':
            self.row = max(0, min(self.rows - 1, n1 - 1))
        elif final == 'J':
            mode = nums[0] if nums and nums[0] is not None else 0
            if mode == 0:
                self._split_wide(self._line(), self.col, self.cols)
                del self._line()[self.col:]
                for r in range(self.row + 1, self.rows):
                    self.lines[self.base + r] = []
            elif mode == 1:
                for r in range(0, self.row):
                    self.lines[self.base + r] = []
                line = self._line()
                self._split_wide(line, 0, self.col + 1)
                for x in range(min(self.col + 1, len(line))):
                    line[x] = self._blank()
            elif mode == 2:
                for r in range(self.rows):
                    self.lines[self.base + r] = []
            elif mode == 3 and self.alt is None:
                del self.main[:self.base]
        elif final == 'K':
            line = self._line()
            mode = nums[0] if nums and nums[0] is not None else 0
            if mode == 0:
                self._split_wide(line, self.col, self.cols)
                del line[self.col:]
                if self.bg:
                    line.extend([self._blank()] * (self.cols - len(line)))
            elif mode == 1:
                self._split_wide(line, 0, self.col + 1)
                for x in range(min(self.col + 1, len(line))):
                    line[x] = self._blank()
            else:
                line[:] = [self._blank()] * self.cols if self.bg else []
        elif final == 'L':
            if self.top <= self.row <= self.bot:
                buf, b = self.lines, self.base
                n = min(n1, self.bot - self.row + 1)
                del buf[b + self.bot - n + 1:b + self.bot + 1]
                buf[b + self.row:b + self.row] = [[] for _ in range(n)]
                self.col = 0
        elif final == 'M':
            if self.top <= self.row <= self.bot:
                buf, b = self.lines, self.base
                n = min(n1, self.bot - self.row + 1)
                del buf[b + self.row:b + self.row + n]
                buf[b + self.bot - n + 1:b + self.bot - n + 1] = [[] for _ in range(n)]
                self.col = 0
        elif final == 'P':
            self._split_wide(self._line(), self.col, self.col + n1)
            del self._line()[self.col:self.col + n1]
        elif final == '@':
            line = self._line()
            while len(line) < self.col:
                line.append((' ', None))
            self._split_wide(line, self.col, self.col)
            line[self.col:self.col] = [(' ', None)] * min(n1, self.cols)     # what goes past the screen is cut off anyway
            self._split_wide(line, self.cols, self.cols)
            del line[self.cols:]
        elif final == 'X':
            line = self._line()
            while len(line) < min(self.cols, self.col + n1):
                line.append((' ', None))
            self._split_wide(line, self.col, self.col + n1)
            for x in range(self.col, min(len(line), self.col + n1)):
                line[x] = self._blank()
        elif final == 'S':
            self._scroll_up(n1)
        elif final == 'T':
            self._scroll_down(n1)
        elif final == 'r':
            top = (nums[0] if nums and nums[0] else 1) - 1
            bot = (nums[1] if len(nums) > 1 and nums[1] else self.rows) - 1
            if 0 <= top < bot < self.rows:
                self.top, self.bot = top, bot
                self.row, self.col = 0, 0
        elif final == 's':
            self.saved = (self.row, self.col, self.fg, self.bg, self.flags)
        elif final == 'u':
            self._restore()
        elif final == 'b':
            for _ in range(min(n1, 1000)):
                self._put(self.last_char)
        elif final == 'n' and self.respond:
            if nums and nums[0] == 6:
                self.respond('\x1b[%d;%dR' % (self.row + 1, self.col + 1))
            elif nums and nums[0] == 5:
                self.respond('\x1b[0n')
        elif final == 'c' and self.respond:
            self.respond('\x1b[?62;22c')

    def _mode(self, v, on):
        if v == 1:
            self.app_cursor = on
        elif v == 7:
            self.autowrap = on
        elif v == 25:
            self.cursor_visible = on
        elif v == 2004:
            self.bracketed_paste = on
        elif v in (47, 1047, 1049):
            if on and self.alt is None:
                if v == 1049:
                    self.saved = (self.row, self.col, self.fg, self.bg, self.flags)
                self.main_state = (self.row, self.col, self.top, self.bot)
                self.alt = [[] for _ in range(self.rows)]
                self.top, self.bot = 0, self.rows - 1
            elif not on and self.alt is not None:
                self.alt = None
                self.row, self.col, self.top, self.bot = getattr(self, 'main_state', (0, 0, 0, self.rows - 1))
                self.row, self.top, self.bot = min(self.row, self.rows - 1), 0, self.rows - 1
                self.col = min(self.col, self.cols - 1)
                if v == 1049:
                    self._restore()
        elif v == 1048:
            if on:
                self.saved = (self.row, self.col, self.fg, self.bg, self.flags)
            else:
                self._restore()

    def _sgr(self, nums):
        i = 0
        flags = set(self.flags)
        while i < len(nums):
            v = nums[i] or 0
            if v == 0:
                self.fg = self.bg = None
                flags = set()
            elif v == 1:
                flags.add('b')
            elif v == 2:
                flags.add('d')
            elif v == 3:
                flags.add('i')
            elif v in (4, 21):
                flags.add('u')
            elif v == 7:
                flags.add('r')
            elif v == 22:
                flags -= {'b', 'd'}
            elif v == 23:
                flags.discard('i')
            elif v == 24:
                flags.discard('u')
            elif v == 27:
                flags.discard('r')
            elif 30 <= v <= 37:
                self.fg = ansi_hex(v - 30)
            elif 90 <= v <= 97:
                self.fg = ansi_hex(v - 90 + 8)
            elif v == 39:
                self.fg = None
            elif 40 <= v <= 47:
                self.bg = ansi_hex(v - 40)
            elif 100 <= v <= 107:
                self.bg = ansi_hex(v - 100 + 8)
            elif v == 49:
                self.bg = None
            elif v in (38, 48, 58) and i + 1 < len(nums):
                kind = nums[i + 1]
                color, used = None, 1
                if kind == 5 and i + 2 < len(nums):
                    color, used = ansi_hex(nums[i + 2] or 0), 2
                elif kind == 2:
                    rest = [x for x in nums[i + 2:i + 6] if x is not None]
                    if len(nums) > i + 5 and nums[i + 2] is None:      # 38:2::r:g:b
                        rest = [x or 0 for x in nums[i + 3:i + 6]]
                        used = 5
                    else:
                        rest = [x or 0 for x in nums[i + 2:i + 5]]
                        used = 4
                    if len(rest) == 3:
                        color = '#%02X%02X%02X' % tuple(max(0, min(255, x)) for x in rest)
                if v == 38:
                    self.fg = color
                elif v == 48:
                    self.bg = color
                i += used
            i += 1
        self.flags = ''.join(sorted(flags))


class TerminalSession:
    """A shell for the Terminal tool window: pty on Linux/macOS, ConPTY (pywinpty) or pipes on Windows."""

    def __init__(self, app, cwd, cmd=None, label=None, env=None):
        self.app, self.cwd = app, cwd
        self.base_env = env                          # the environment of the program (an assistant's own), else the IDE's
        self.cmd, self.label = cmd, label            # another program than the shell: a shell in a container or a pod
        self.emu = TermEmu()
        self.lock = threading.Lock()
        self.master = None
        self.out = None              # what goes to the program (BackgroundWriter)
        self.tty = None              # the name of its terminal (/dev/pts/7)
        self.proc = None
        self.winpty = None
        self.pipe_line = None        # local line editing for the pipe fallback
        self.alive = False
        self.scroll = 0

    def start(self, cols, rows):
        self.emu = TermEmu(cols, rows)
        self.emu.respond = self.write
        if WINDOWS:
            self._start_windows(cols, rows)
            return
        import fcntl
        import termios
        self.master, slave = os.openpty()
        self._winsize(cols, rows)
        cmd = shell_command()
        rem = self.app.remote() if hasattr(self.app, 'remote') else None
        if self.cmd:
            cmd = self.cmd
        elif rem:          # remote project: the terminal is a shell on the server, in the project folder
            cmd = ['ssh', '-t', rem['host'], 'cd %s && exec "${SHELL:-/bin/sh}" -l' % shlex.quote(rem['path'])]
        elif getattr(self.app, 'container', None):
            cmd = self.app.container_shell()

        def own_terminal():          # job control and Ctrl+C; there is no setsid command on macOS
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        env = dict(self.base_env or os.environ, TERM='xterm-256color', COLORTERM='truecolor', TERMINAL_IDEA='1', TERM_PROGRAM='TerminalIDEA')
        for k in ('COLUMNS', 'LINES', 'PAGER', 'GIT_PAGER'):
            env.pop(k, None)
        self.proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, cwd=self.cwd, env=env,
                                     close_fds=True, start_new_session=True, preexec_fn=own_terminal)
        self.tty = os.ttyname(slave)
        os.close(slave)
        self.out = BackgroundWriter(lambda data, fd=self.master: self._write_all(fd, data))
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()

    @staticmethod
    def _write_all(fd, data):
        while data:
            data = data[os.write(fd, data):]

    def _show(self, text):
        """Output of the program. A sequence the emulator fails on must not end the thread that reads: the terminal would stand still."""
        with self.lock:
            try:
                self.emu.feed(text)
            except Exception:  # noqa: BLE001
                errlog.note()

    def _start_windows(self, cols, rows):
        env = dict(self.base_env or os.environ, TERMINAL_IDEA='1')
        try:
            from winpty import PtyProcess
            self.winpty = PtyProcess.spawn(list(self.cmd or shell_command()), cwd=self.cwd,
                                           dimensions=(rows, cols), env=env)
            self.alive = True
            threading.Thread(target=self._reader_winpty, daemon=True).start()
            return
        except Exception:  # noqa: BLE001 - pywinpty missing: plain pipes with local line editing
            self.winpty = None
        self.proc = subprocess.Popen(self.cmd or shell_command(), cwd=self.cwd, env=env, stdin=subprocess.PIPE,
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
        with self.lock:
            self.emu.resize(cols, rows)
        if self.winpty is not None:
            try:
                self.winpty.setwinsize(rows, cols)
            except Exception:  # noqa: BLE001
                errlog.note()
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
            self.emu.string = None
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
            self._show(dec.decode(data))
            self.app.wake()
        try:
            self.proc.wait(timeout=1)
        except Exception:  # noqa: BLE001
            pass
        master, self.master = self.master, None
        self.out.drop()
        self.out.close()
        if self.out.join(1):                 # else a program in the background still holds the terminal: its number is not free yet
            try:
                os.close(master)
            except OSError:
                pass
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
                self._show(text)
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
            self._show(dec.decode(data).replace('\n', '\r\n'))
            self.app.wake()
        self._finish()

    def write(self, s):
        if self.winpty is not None:
            try:
                self.winpty.write(s)
            except Exception:  # noqa: BLE001
                errlog.note()
            return
        if self.pipe_line is not None:
            self._pipe_input(s)
            return
        if self.master is not None and self.out is not None:
            if s == '\x03' and self.out.stuck():
                self._interrupt()
            self.out.put(s.encode('utf-8', 'replace'))

    def _interrupt(self):
        """Ctrl+C while the program does not take what was pasted: the key would wait behind the text. The rest is dropped, here and
        in the system (a shell would run those lines as commands after the program), as the system does at a Ctrl+C it sees."""
        if b'\x1b[201~' in self.out.drop():
            self.out.put(b'\x1b[201~')           # the end of the paste: else the program takes every key for a part of it
        if not self._signals():
            return                              # the program reads the key itself, after what it has got
        import termios
        try:
            tty = os.open(self.tty, os.O_RDWR | os.O_NOCTTY)
            try:
                for fd, queue in ((tty, termios.TCIFLUSH), (self.master, termios.TCOFLUSH), (tty, termios.TCIFLUSH)):
                    termios.tcflush(fd, queue)
            finally:
                os.close(tty)
        except (OSError, TypeError, termios.error):
            pass
        late = threading.Timer(0.7, self._still_stuck)
        late.daemon = True
        late.start()

    def _signals(self):
        """Does Ctrl+C interrupt here (and is no key for the program)?"""
        try:
            import termios
            return bool(termios.tcgetattr(self.master)[3] & termios.ISIG)
        except (TypeError, ValueError, OSError, termios.error):
            return False

    def _still_stuck(self):
        """The key did not get through: the signal without it."""
        if self.out.stuck() and self._signals():
            try:
                os.killpg(os.tcgetpgrp(self.master), signal.SIGINT)
            except (OSError, TypeError):
                pass

    def _pipe_input(self, s):
        for ch in s:
            if ch == '\r':
                line, self.pipe_line = self.pipe_line, ''
                with self.lock:
                    self.emu.feed('\r\n')
                try:
                    self.proc.stdin.write((line + '\r\n').encode('utf-8', 'replace'))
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
    'C-Space': '\x00', 'C-Backspace': '\x17', 'C-/': '\x1f', 'S-Tab': '\x1b[Z', 'Insert': '\x1b[2~', 'Esc': '\x1b',
    'C-Left': '\x1b[1;5D', 'C-Right': '\x1b[1;5C', 'C-Up': '\x1b[1;5A', 'C-Down': '\x1b[1;5B',
    'S-Left': '\x1b[1;2D', 'S-Right': '\x1b[1;2C', 'S-Up': '\x1b[1;2A', 'S-Down': '\x1b[1;2B',
    'C-Del': '\x1b[3;5~', 'C-Home': '\x1b[1;5H', 'C-End': '\x1b[1;5F',
    'F1': '\x1bOP', 'F2': '\x1bOQ', 'F3': '\x1bOR', 'F4': '\x1bOS', 'F5': '\x1b[15~', 'F6': '\x1b[17~', 'F7': '\x1b[18~',
    'F8': '\x1b[19~', 'F9': '\x1b[20~', 'F10': '\x1b[21~', 'F11': '\x1b[23~', 'F12': '\x1b[24~',
}
APP_CURSOR = {'Up': '\x1bOA', 'Down': '\x1bOB', 'Right': '\x1bOC', 'Left': '\x1bOD', 'Home': '\x1bOH', 'End': '\x1bOF'}


def key_to_bytes(key, emu=None):
    """Key name -> bytes for the shell (application cursor keys and bracketed paste follow the emulator's modes)."""
    if isinstance(key, tuple) and key[0] == 'Paste':
        if emu is not None and emu.bracketed_paste:
            return '\x1b[200~' + key[1] + '\x1b[201~'
        return key[1]
    if emu is not None and emu.app_cursor and key in APP_CURSOR:
        return APP_CURSOR[key]
    if key in KEYMAP:
        return KEYMAP[key]
    if len(key) == 1:
        return key
    if key.startswith('C-') and len(key) == 3 and key[2].isalpha():
        return chr(ord(key[2]) - 96)
    if key.startswith('C-M-') and len(key) == 5 and key[4].isalpha():
        return '\x1b' + chr(ord(key[4]) - 96)
    if key.startswith('M-') and len(key) == 3:
        return '\x1b' + key[2]
    if key.startswith('M-S-') and len(key) == 5:
        return '\x1b' + key[4].upper()
    return None


class TerminalTabsMixin:
    """Several terminals in the Terminal window: the shell, and shells in containers, pods…"""

    def all_terminals(self):
        tabs = getattr(self, 'terminals', None)
        if tabs is None:
            tabs = self.terminals = []
        if self.terminal is not None and self.terminal not in tabs:
            tabs.insert(0, self.terminal)
        return tabs

    def open_terminal(self, cmd, label, cwd=None):
        """A new terminal tab running cmd; it is shown and gets the keys."""
        tabs = self.all_terminals()
        self.show_bottom('Terminal', focus=True)
        y0, x0, h, w = self.r_bottom
        term = TerminalSession(self, cwd or (self.project.root if self.project else os.path.expanduser('~')), cmd, label)
        try:
            term.start(max(10, (w or self.W) - 2), max(3, (h or 12) - 2))
        except OSError as e:
            self.status('Cannot start %s: %s' % (cmd[0], e), error=True)
            return None
        tabs.append(term)
        self.terminal = term
        return term

    def switch_terminal(self, i):
        tabs = self.all_terminals()
        if tabs:
            self.terminal = tabs[i % len(tabs)]
            self.show_bottom('Terminal', focus=True)

    def close_terminal(self, term):
        tabs = self.all_terminals()
        term.close()
        if term in tabs:
            i = tabs.index(term)
            tabs.remove(term)
            if self.terminal is term:
                self.terminal = tabs[min(i, len(tabs) - 1)] if tabs else None      # none left: the window starts a shell again

    def close_all_terminals(self):
        for term in list(self.all_terminals()):
            term.close()
        self.terminals = []
        self.terminal = None

    def terminal_tab_name(self, term, i):
        from .i18n import trm
        name = term.label or (trm('Shell') if i == 0 else trm('Shell %d') % (i + 1))
        return name if term.alive else '%s (%s)' % (name, trm('ended'))

    def draw_terminal_tabs(self, y, x0, w):
        """The tabs of the terminals on row y, when there are several. -> True when drawn."""
        tabs = self.all_terminals()
        if len(tabs) < 2 and not (tabs and tabs[0].label):
            return False
        t = self.theme
        self.put(y, x0, ' ' * w, t.attr('dim', 'panel_bg'))
        x = x0 + 1
        for i, term in enumerate(tabs):
            cur = term is self.terminal
            text = ' %s ' % self.terminal_tab_name(term, i)
            if x + swidth(text) + 2 > x0 + w:
                break
            self.put(y, x, text, t.attr('bright' if cur else 'dim', 'tab_active_bg' if cur else 'panel_bg', 'b' if cur else ''))
            self.click.append((y, x, x + swidth(text), lambda i=i: self.switch_terminal(i)))
            x += swidth(text)
            if term.label or i > 0:
                self.put(y, x, '×', t.attr('dim', 'panel_bg'))
                self.click.append((y, x, x + 1, lambda term=term: self.close_terminal(term)))
                x += 1
            x += 1
        if x + 3 <= x0 + w:
            self.put(y, x, ' + ', t.attr('accent', 'panel_bg', 'b'))
            self.click.append((y, x, x + 3, lambda: self.open_terminal(None, None)))
        return True
