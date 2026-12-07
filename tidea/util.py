"""Small shared helpers: display width, fuzzy matching, clipboard, paths."""
import base64
import os
import re
import shutil
import sys
import subprocess
import unicodedata

from . import errlog

TAB = 4


def cw(ch):
    o = ord(ch)
    if o < 0x300:
        return 1
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1


def _narrow_class():
    """A regex class of the printable characters below U+3000 that take one cell each (Latin, Cyrillic, box drawing…)."""
    runs, start = [], None
    for o in range(0x20, 0x3000):
        one = not (0x7f <= o < 0xa0) and cw(chr(o)) == 1
        if one and start is None:
            start = o
        elif not one and start is not None:
            runs.append((start, o - 1))
            start = None
    if start is not None:
        runs.append((start, 0x2fff))
    return ''.join(re.escape(chr(a)) + ('-' + re.escape(chr(b)) if b > a else '') for a, b in runs)


narrow = re.compile('[%s]*' % _narrow_class()).fullmatch      # narrow(s) -> a match when each character is one cell


def swidth(s):
    if s.isascii() or narrow(s):
        return len(s)
    return sum(cw(c) for c in s)


def clip(s, width):
    """Clip string to a display width."""
    if width <= 0:
        return ''
    if s.isascii():
        return s[:width]
    w = 0
    for i, c in enumerate(s):
        w += cw(c)
        if w > width:
            return s[:i]
    return s


def pad(s, width):
    s = clip(s, width)
    return s + ' ' * (width - swidth(s))


def vcol(line, col):
    """Visual column of character index col (tabs expanded)."""
    v = 0
    for ch in line[:col]:
        v += TAB - v % TAB if ch == '\t' else cw(ch)
    return v


def col_from_vcol(line, target):
    v = 0
    for i, ch in enumerate(line):
        w = TAB - v % TAB if ch == '\t' else cw(ch)
        if v + w > target:
            return i if target - v < (w + 1) // 2 or w == 1 else i + 1
        v += w
    return len(line)


IDENT = r'(?:[^\W\d]|\$)[\w$]*'   # a Java identifier, Unicode-aware (Cyrillic etc.)
_QUALIFIER = re.compile(r'(?<![\w$.])((?:(?:[^\W\d]|\$)[\w$]*\.)+)(?=[^\W\d]|\$)')


def strip_packages(t):
    """java.util.Map.Entry -> Map.Entry, утилиты.Счётчик -> Счётчик (drops lower-case package segments)."""
    def repl(m):
        segs = m.group(1).split('.')[:-1]
        keep, seen_class = [], False
        for s in segs:
            seen_class = seen_class or s[:1].isupper()
            if seen_class:
                keep.append(s)
        return ''.join(s + '.' for s in keep)
    return _QUALIFIER.sub(repl, t or '')


def is_ident_char(c):
    return c.isalnum() or c in '_$'


def word_bounds(line, col):
    """Bounds of the identifier at/just before col."""
    s = col
    if s > len(line):
        s = len(line)
    if (s >= len(line) or not is_ident_char(line[s])) and s > 0 and is_ident_char(line[s - 1]):
        s -= 1
    if s >= len(line) or not is_ident_char(line[s]):
        return col, col
    e = s
    while s > 0 and is_ident_char(line[s - 1]):
        s -= 1
    while e < len(line) and is_ident_char(line[e]):
        e += 1
    return s, e


def fuzzy(pattern, name):
    """IntelliJ-ish matcher: prefix > camel humps > substring > subsequence. Returns score or None."""
    if not pattern:
        return 0
    pl, nl = pattern.lower(), name.lower()
    if nl.startswith(pl):
        return 10000 - len(name) + (50 if name.startswith(pattern) else 0)
    i = -1
    for c in pl:                         # every kind of match needs the letters in this order
        i = nl.find(c, i + 1)
        if i < 0:
            return None
    # camel hump / word-start matching
    starts = [i for i, c in enumerate(name)
              if i == 0 or c.isupper() and not name[i - 1].isupper() or name[i - 1] in '_-./ $' or
              c.isdigit() and not name[i - 1].isdigit()]
    score = _humps(pl, nl, starts)
    if score is not None:
        return 6000 + score - len(name)
    idx = nl.find(pl)
    if idx >= 0:
        return 4000 - idx * 10 - len(name)
    # subsequence
    j, last, spread = 0, -1, 0
    for i, c in enumerate(nl):
        if j < len(pl) and c == pl[j]:
            if last >= 0:
                spread += i - last - 1
            last = i
            j += 1
    if j == len(pl):
        return 1000 - spread * 5 - len(name)
    return None


def _humps(pl, nl, starts):
    """Each pattern chunk must match from a word start, continuing within that word."""
    pi = 0
    score = 0
    si = 0
    while pi < len(pl):
        found = False
        while si < len(starts):
            s = starts[si]
            si += 1
            if nl[s] == pl[pi]:
                k = 0
                while pi < len(pl) and s + k < len(nl) and nl[s + k] == pl[pi] and (
                        k == 0 or si >= len(starts) or s + k < starts[si]):
                    k += 1
                    pi += 1
                score += k * 10
                found = True
                break
        if not found:
            return None
    return score


def fuzzy_positions(pattern, name):
    """Character positions in name to highlight for pattern (simple greedy)."""
    if not pattern:
        return set()
    pl, nl = pattern.lower(), name.lower()
    if nl.startswith(pl):
        return set(range(len(pl)))
    idx = nl.find(pl)
    if idx >= 0 and fuzzy(pattern, name) is not None and fuzzy(pattern, name) < 6000:
        return set(range(idx, idx + len(pl)))
    res, j = set(), 0
    for i, c in enumerate(nl):
        if j < len(pl) and c == pl[j]:
            res.add(i)
            j += 1
    return res


class Clipboard:
    def __init__(self, terminal=None):
        """terminal(text) writes to the terminal, which can fill the clipboard of the computer in front of the user (OSC 52)."""
        self.terminal = terminal
        self.text = ''
        self.whole_line = False
        self.windows = os.name == 'nt'
        if self.windows:
            self.copy_cmd = self.paste_cmd = None
        elif sys.platform == 'darwin' and shutil.which('pbcopy'):
            self.copy_cmd, self.paste_cmd = ['pbcopy'], ['pbpaste']
        elif os.environ.get('WAYLAND_DISPLAY') and shutil.which('wl-copy'):
            self.copy_cmd, self.paste_cmd = ['wl-copy'], ['wl-paste', '-n']
        elif os.environ.get('DISPLAY') and shutil.which('xclip'):
            self.copy_cmd, self.paste_cmd = ['xclip', '-selection', 'clipboard'], ['xclip', '-selection', 'clipboard', '-o']
        elif os.environ.get('DISPLAY') and shutil.which('xsel'):
            self.copy_cmd, self.paste_cmd = ['xsel', '-b', '-i'], ['xsel', '-b', '-o']
        else:
            self.copy_cmd = self.paste_cmd = None
        # over SSH the clipboard programs fill the clipboard of the server
        self.osc52 = not self.windows and bool(not self.copy_cmd or os.environ.get('SSH_CONNECTION'))
        self.tmux = bool(os.environ.get('TMUX') and shutil.which('tmux'))        # it does not let OSC 52 of programs through

    def _to_terminal(self, text):
        data = text.encode('utf-8', 'replace')
        if self.tmux:
            self._run(['tmux', 'load-buffer', '-w', '-'], data)
        elif self.terminal and len(data) <= 1 << 20:
            self.terminal('\x1b]52;c;%s\x07' % base64.b64encode(data).decode('ascii'))

    def _run(self, cmd, data):
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            p.stdin.write(data)
            p.stdin.close()
        except OSError:
            pass

    def set(self, text, whole_line=False):
        self.text, self.whole_line = text, whole_line
        if self.windows:
            try:
                from .osdep import win_clipboard_set
                win_clipboard_set(text)
            except Exception:  # noqa: BLE001
                errlog.note()
            return
        if self.osc52:
            self._to_terminal(text)
        if self.copy_cmd:
            self._run(self.copy_cmd, text.encode('utf-8', 'replace'))

    def get(self):
        if self.windows:
            try:
                from .osdep import win_clipboard_get
                t = win_clipboard_get()
                if t is not None and t != self.text:
                    self.text, self.whole_line = t, False
            except Exception:  # noqa: BLE001
                errlog.note()
            return self.text, self.whole_line
        if self.paste_cmd:
            try:
                r = subprocess.run(self.paste_cmd, capture_output=True, timeout=1)
                if r.returncode == 0:
                    t = r.stdout.decode('utf-8', 'replace').replace('\r\n', '\n')
                    if t != self.text:
                        self.text, self.whole_line = t, False
            except (OSError, subprocess.TimeoutExpired):
                pass
        return self.text, self.whole_line


def rel(path, root):
    try:
        r = os.path.relpath(path, root)
        return path if r.startswith('..') else r
    except ValueError:
        return path


def shorten_home(path):
    home = os.path.expanduser('~')
    return '~' + path[len(home):] if path.startswith(home) else path


def edit_line(text, pos, k):
    """Edit a one-line input: returns (text, pos) or None when the key is not an editing key."""
    pos = max(0, min(pos, len(text)))
    if isinstance(k, tuple) and k[0] == 'Paste':
        s = k[1]
        return text[:pos] + s + text[pos:], pos + len(s)
    if not isinstance(k, str):
        return None
    if len(k) == 1 and k.isprintable():
        return text[:pos] + k + text[pos:], pos + 1
    if k == 'Backspace':
        return (text[:pos - 1] + text[pos:], pos - 1) if pos else (text, pos)
    if k == 'Del':
        return text[:pos] + text[pos + 1:], pos
    if k == 'Left':
        return text, max(0, pos - 1)
    if k == 'Right':
        return text, min(len(text), pos + 1)
    if k in ('Home', 'C-a'):
        return text, 0
    if k in ('End', 'C-e'):
        return text, len(text)
    if k in ('C-Left', 'M-b'):
        p = pos
        while p > 0 and not is_ident_char(text[p - 1]):
            p -= 1
        while p > 0 and is_ident_char(text[p - 1]):
            p -= 1
        return text, p
    if k in ('C-Right', 'M-f'):
        p = pos
        while p < len(text) and not is_ident_char(text[p]):
            p += 1
        while p < len(text) and is_ident_char(text[p]):
            p += 1
        return text, p
    if k in ('C-Backspace', 'C-w'):
        p = pos
        while p > 0 and text[p - 1] == ' ':
            p -= 1
        while p > 0 and text[p - 1] != ' ':
            p -= 1
        return text[:p] + text[pos:], p
    if k == 'C-u':
        return text[pos:], 0
    if k == 'C-k':
        return text[:pos], pos
    return None
