"""Own frame renderer: a cell buffer diffed against the previous frame and written in one go.

curses is kept for input only. ncurses' output optimizer scrolls regions with the terminal's scroll commands,
which makes the terminal paint the exposed lines with its default (black) background for a moment and moves
whole lines (the project view included). Here every changed cell is written with its exact colors, the frame
is sent with a single write, wrapped in synchronized-output mode, with the cursor hidden while drawing.
"""
import os

from .util import cw, is_mark, narrow


class Screen:
    def __init__(self, theme, fd=1, write=None):
        self.theme = theme
        self.fd = fd
        self.write = write                  # where a frame goes when it is not a file descriptor (a window of its own)
        self.h = self.w = 0
        self.cells = []
        self.prev = None
        self.blank = (' ', theme.attr('fg', 'bg'))
        self.cursor_visible = None
        self.block_cursor = self.drawn_block = False       # Vim's normal mode

    def resize(self, h, w):
        if (h, w) != (self.h, self.w):
            self.h, self.w = h, w
            self.prev = None

    def invalidate(self):
        """Repaint everything on the next flush (after resize, external programs, …)."""
        self.prev = None

    def clear(self):
        blank = self.blank
        self.cells = [[blank] * self.w for _ in range(self.h)]

    def put(self, y, x, text, style, maxw=None):
        if y < 0 or y >= self.h or not text:
            return
        row = self.cells[y]
        end = self.w if maxw is None else min(self.w, x + maxw)
        if x >= 0 and (text.isprintable() if text.isascii() else narrow(text)):   # the usual case: one cell a character, at once
            n = min(len(text), end - x)
            if n <= 0:
                return
            if x > 0 and row[x][0] == '':          # overwriting the right half of a wide char
                row[x - 1] = (' ', row[x - 1][1])
            row[x:x + n] = [(ch, style) for ch in (text if n == len(text) else text[:n])]
            if x + n < self.w and row[x + n][0] == '':
                row[x + n] = (' ', style)
            return
        last = x - 1 if x < end else -1                  # the cell a mark belongs to: also the end of what was drawn before
        for ch in text:
            if ch < ' ' or '\x7f' <= ch < '\xa0' or ch in '\u2028\u2029':     # the terminal would obey them (U+009B begins a command)
                ch = ' '
            wdt = cw(ch)
            if wdt == 0:
                self._mark(row, last, ch)
                continue
            if x >= end:
                break
            if x < 0:
                last, x = -1, x + wdt
                continue
            if x + wdt > end:
                break
            if row[x][0] == '' and x > 0:          # overwriting the right half of a wide char
                row[x - 1] = (' ', row[x - 1][1])
            row[x] = (ch, style)
            if wdt == 2:
                row[x + 1] = ('', style)
            elif x + 1 < self.w and row[x + 1][0] == '':
                row[x + 1] = (' ', style)
            last, x = x, x + wdt

    @staticmethod
    def _mark(row, x, ch):
        """A mark goes into the cell of its letter; characters that are not seen are left out: terminals do not agree on them."""
        if 0 < x < len(row) and row[x][0] == '':
            x -= 1
        if 0 <= x < len(row) and row[x][0][:1].isalnum() and len(row[x][0]) < 8 and is_mark(ch):
            row[x] = (row[x][0] + ch, row[x][1])

    def flush(self, cursor=None):
        out = ['\x1b[?2026h\x1b[?25l']
        full = self.prev is None or len(self.prev) != self.h
        if full:
            out.append('\x1b[0m\x1b[H')
        cur_style = None
        sgr = self.theme.sgr
        for y in range(self.h):
            row = self.cells[y]
            old = None if full else self.prev[y]
            if old is not None and old == row:
                continue
            x = 0
            w = self.w
            while x < w:
                if old is not None and row[x] == old[x]:
                    x += 1
                    continue
                # a run of changed cells (stop at the first unchanged one)
                start = x
                if start > 0 and row[start][0] == '':
                    start -= 1                     # never start in the middle of a wide character
                out.append('\x1b[%d;%dH' % (y + 1, start + 1))
                x = start
                while x < w and (old is None or row[x] != old[x] or (x + 1 < w and row[x + 1][0] == '')):
                    ch, style = row[x]
                    if ch == '':
                        x += 1
                        continue
                    if style != cur_style:
                        out.append(sgr(style))
                        cur_style = style
                    out.append(ch)
                    x += 1
        out.append('\x1b[0m')
        if cursor and 0 <= cursor[0] < self.h and 0 <= cursor[1] < self.w:
            out.append('\x1b[%d;%dH\x1b[?25h' % (cursor[0] + 1, cursor[1] + 1))
            self.cursor_visible = True
        else:
            self.cursor_visible = False
        out.append('\x1b[?2026l')
        if self.block_cursor != self.drawn_block:
            self.drawn_block = self.block_cursor
            out.append('\x1b[2 q' if self.block_cursor else '\x1b[6 q')
        data = ''.join(out).encode('utf-8', 'replace')
        if self.write is not None:
            self.write(data)
            self.prev = [list(r) for r in self.cells]
            return
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
            except InterruptedError:
                continue
            except BlockingIOError:
                import select
                select.select([], [self.fd], [], 1)
                continue
            view = view[n:]
        self.prev = [list(r) for r in self.cells]
