"""Files too big for the editor, and logs: read-only, read from disk a piece at a time.

The lines are found in a background thread; only the start of every STEP-th line is kept, so a file of any size costs
little memory. A log view follows the end of the file (like tail -f), shows only the lines with a text or a level, and
finds text without reading the whole file into memory.
"""
import os
import re
import threading
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from itertools import accumulate

from .buffer import Buffer
from .util import user_regex
from .widgets import Field, InputDialog, ListItem, ListPopup

STEP = 128                      # the start of every STEP-th line is kept
CHUNK = 4 << 20                 # bytes read at once while the lines are counted or searched
MAX_LINE = 20000                # longer lines are shown cut
CACHE_BLOCKS = 256
ANSI = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]')
CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')
_CR_END = re.compile(r'\r+(?=\n|\Z)')

ERROR_RE = r'\b(?:ERROR|FATAL|CRITICAL|CRIT|SEVERE|PANIC|EMERG|ALERT|Traceback|Exception)\b|\blevel=(?:error|fatal|critical|panic)\b|"level":\s*"(?:error|fatal|critical|panic)"'
WARN_RE = r'\b(?:WARN|WARNING)\b|\blevel=warn(?:ing)?\b|"level":\s*"warn(?:ing)?"'
LEVELS = {'all': None, 'warn': re.compile(ERROR_RE + '|' + WARN_RE), 'error': re.compile(ERROR_RE)}
# the same words without \b: much faster over a big text; the lines found are checked with LEVELS
_HINT = 'ERROR|FATAL|CRIT|SEVERE|PANIC|EMERG|ALERT|Traceback|Exception|level='
LEVEL_HINTS = {'warn': re.compile(_HINT + '|WARN|"level"'), 'error': re.compile(_HINT + '|"level"')}
_LEVEL_WORD = re.compile(r'\b(ERROR|FATAL|CRITICAL|CRIT|SEVERE|PANIC|EMERG|ALERT|Traceback|WARN|WARNING|INFO|NOTICE|DEBUG|TRACE|FINE|FINER|FINEST)\b'
                         r'|\blevel=(\w+)|"level":\s*"(\w+)"')
_TIME = re.compile(r'\[?\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?\]?|\[?\d\d:\d\d:\d\d(?:[.,]\d+)?\]?'
                   r'|[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d')
_KIND = {'error': 'log_error', 'fatal': 'log_error', 'critical': 'log_error', 'crit': 'log_error', 'severe': 'log_error', 'panic': 'log_error',
         'emerg': 'log_error', 'alert': 'log_error', 'traceback': 'log_error', 'warn': 'log_warn', 'warning': 'log_warn', 'info': 'log_info',
         'notice': 'log_info', 'debug': 'log_debug', 'trace': 'log_debug', 'fine': 'log_debug', 'finer': 'log_debug', 'finest': 'log_debug'}


class UserMessage(Exception):
    """Shown in the status bar instead of an internal error."""


class ReadOnlyError(UserMessage):
    pass


def tokenize_log(line, state=0):
    """Colours of a log line: its time and its level. Every line on its own (no state)."""
    toks = []
    m = _TIME.match(line) or _TIME.search(line, 0, 40)
    if m:
        toks.append((m.start(), m.end(), 'log_time'))
    m = _LEVEL_WORD.search(line)
    if m:
        word = next(g for g in m.groups() if g)
        kind = _KIND.get(word.lower())
        if kind:
            s, e = m.span()
            if kind == 'log_error' and word.lower() == 'traceback':
                e = len(line)
            toks.append((s, e, kind))
    return toks, 0


def clean(text):
    """What is shown of raw text: no colour sequences of terminals, other control characters as ·."""
    if '\x1b' in text:
        text = ANSI.sub('', text)
    return CONTROL.sub('·', text) if CONTROL.search(text) else text


def cut(line):
    if len(line) > MAX_LINE:
        return line[:MAX_LINE] + ' … (%d more characters)' % (len(line) - MAX_LINE)
    return line


class LineIndex:
    """Where the lines of a file start. The file may grow (a log): scan() reads what is new."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.scanning = threading.Lock()        # one scan at a time: two would count the same lines twice
        self.reset()

    def reset(self):
        self.offsets = array('q', [0])      # start of the lines 0, STEP, 2*STEP…
        self.count = 0                       # complete lines; the line after them (maybe empty) is still being written
        self.end = 0                         # where that last line starts
        self.size = 0                        # the size of the file at the last scan
        self.ident = None
        self.generation = getattr(self, 'generation', 0) + 1

    @property
    def lines(self):
        return self.count + 1

    def stat(self):
        st = os.stat(self.path)
        return st.st_size, (st.st_dev, st.st_ino)

    def scan(self, progress=None, stop=None):
        """Read what was added to the file. -> 'grown', 'same' or 'rotated' (the file was replaced or cut: read again)."""
        with self.scanning:
            return self._scan(progress, stop)

    def _scan(self, progress=None, stop=None):
        size, ident = self.stat()
        rotated = self.ident is not None and (ident != self.ident or size < self.size)
        if rotated:
            with self.lock:
                self.reset()
        self.ident = ident
        if size == self.size and not rotated:
            return 'same'
        with open(self.path, 'rb') as f:
            pos = self.end
            pending = b''
            while not (stop and stop()):
                f.seek(pos + len(pending))
                data = f.read(CHUNK)
                if not data:
                    break
                data = pending + data
                last = data.rfind(b'\n')
                if last < 0:                     # one line longer than a chunk
                    pending = data if len(data) < 64 * CHUNK else b''
                    if not pending:              # a giant line: count it as one and go on from its end
                        nl = _find_newline(f, pos + len(data))
                        if nl < 0:
                            break
                        self._add(pos, [nl - pos + 1])
                        pos = nl + 1
                    continue
                pending = b''
                parts = data[:last].split(b'\n')
                self._add(pos, [len(p) + 1 for p in parts])
                pos += last + 1
                if progress:
                    progress(pos, size)
        self.size = max(size, self.end)
        return 'rotated' if rotated else 'grown'

    def _add(self, base, lengths):
        starts = [base + s for s in accumulate(lengths)]           # starts of the lines after them
        with self.lock:
            first = (self.count // STEP + 1) * STEP                 # the next line whose start is kept
            i = first - self.count - 1
            if i < len(starts):
                self.offsets.extend(starts[i::STEP])
            self.count += len(lengths)
            self.end = starts[-1]

    def block_span(self, block):
        """-> (start, end or None, number of lines) of a block of STEP lines."""
        with self.lock:
            start = self.offsets[block]
            end = self.offsets[block + 1] if block + 1 < len(self.offsets) else None
            n = min(STEP, self.lines - block * STEP)
        return start, end, n


def _find_newline(f, pos):
    f.seek(pos)
    while True:
        data = f.read(CHUNK)
        if not data:
            return -1
        i = data.find(b'\n')
        if i >= 0:
            return pos + i
        pos += len(data)


def read_lines(f, start, n, limit=MAX_LINE * 4):
    """n lines from start; each at most limit bytes (the rest of a longer line is skipped)."""
    f.seek(start)
    out = []
    for _ in range(n):
        raw = f.readline(limit)
        if raw and not raw.endswith(b'\n') and len(raw) == limit:
            extra = 0
            while True:
                more = f.readline(1 << 20)
                if not more or more.endswith(b'\n'):
                    extra += len(more)
                    break
                extra += len(more)
            text = raw.decode('utf-8', 'replace') + ' … (%d more bytes)' % extra
        else:
            text = raw.decode('utf-8', 'replace')
        out.append(cut(clean(text.rstrip('\n').rstrip('\r'))))
    return out


class BigLines:
    """The lines of a big file as a read-only sequence; with a filter only the lines that match."""

    def __init__(self, index):
        self.index = index
        self.cache = OrderedDict()
        self.shown = None                   # array of line numbers when a filter is on
        self.file = None
        self.transform = None               # what is shown of a line (a JSON log as a table)

    def __len__(self):
        return max(1, len(self.shown)) if self.shown is not None else self.index.lines     # the editor needs a line

    def number(self, i):
        """The line of the file shown at row i."""
        if self.shown is not None:
            return self.shown[i] if 0 <= i < len(self.shown) else (self.shown[-1] if self.shown else 0)
        return i

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        n = len(self)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        if self.shown is not None and not self.shown:
            return ''
        return self.line(self.number(i))

    def __iter__(self):
        for i in range(len(self)):
            yield self[i]

    def __setitem__(self, i, v):
        raise ReadOnlyError('This view is read-only')

    def line(self, num):
        block = num // STEP
        hit = self.cache.get(block)
        gen = (self.index.generation, self.index.count)
        if hit is not None and hit[1][0] == gen[0] and (hit[0] or hit[1] == gen):
            self.cache.move_to_end(block)
            return hit[2][num - block * STEP] if num - block * STEP < len(hit[2]) else ''
        start, end, n = self.index.block_span(block)
        try:
            with open(self.index.path, 'rb') as f:     # not kept open: the program writing a log may want to replace it (Windows)
                lines = read_lines(f, start, n)
        except (OSError, ValueError):
            lines = [''] * n
        if self.transform:
            lines = [cut(self.transform(x)) for x in lines]
        self.cache[block] = (end is not None and n == STEP, gen, lines)
        if len(self.cache) > CACHE_BLOCKS:
            self.cache.popitem(last=False)
        return lines[num - block * STEP] if num - block * STEP < len(lines) else ''

    def clear(self):
        self.cache.clear()
        self.close()                         # the file may have been replaced (a rotated log)

    def close(self):
        if self.file:
            self.file.close()
            self.file = None


class _Highlight:
    """Every line on its own: jumping to the end of a big file does not colour all lines before it."""

    def __init__(self, buf):
        self.buf = buf
        self.cache = {}

    def invalidate(self, row):
        self.cache.clear()

    def state_at(self, row):
        return 0

    def tokens(self, row):
        line = self.buf.lines[row]
        hit = self.cache.get(row)
        if hit is not None and hit[0] == line:
            return hit[1]
        toks, _ = tokenize_log(line)
        if len(self.cache) > 4000:
            self.cache.clear()
        self.cache[row] = (line, toks)
        return toks

    def kind_at(self, row, col):
        return None


class Stream:
    """A command whose output is written to a file: logs of servers, containers and pods."""

    def __init__(self, cmd, path, env=None, merge=False):
        """merge: the messages of the command (stderr) go into the file too (docker logs writes the program's stderr there)."""
        import subprocess
        self.cmd, self.path = cmd, path
        self.error = ''
        self.out = open(path, 'wb')
        kw = {'start_new_session': True} if os.name != 'nt' else {'creationflags': 0x08000000}
        self.proc = subprocess.Popen(cmd, stdout=self.out, stderr=subprocess.STDOUT if merge else subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     env=env, **kw)
        if not merge:
            threading.Thread(target=self._errors, daemon=True).start()

    def _errors(self):
        for raw in iter(self.proc.stderr.readline, b''):
            line = raw.decode('utf-8', 'replace').strip()
            if line and 'has been replaced' not in line and 'has appeared' not in line:
                self.error = line[-200:]

    @property
    def alive(self):
        return self.proc.poll() is None

    def stop(self):
        if self.alive:
            try:
                if os.name != 'nt':
                    import signal
                    os.killpg(self.proc.pid, signal.SIGTERM)
                else:
                    self.proc.terminate()
                self.proc.wait(3)
            except (OSError, Exception):  # noqa: BLE001
                self.proc.kill()
        self.out.close()


class BigBuffer(Buffer):
    """A file shown read-only, a piece at a time: big files and logs."""
    read_only = True
    big = True

    def __init__(self, path, label=None, stream=None):
        super().__init__(path, '', raw=b'')
        self.label, self.stream = label, stream
        self.stream_reported = False
        self.index = LineIndex(self.path)
        self.lines = BigLines(self.index)
        self._nlines = 1
        self.hl = _Highlight(self)
        self.follow = False
        self.filter = None                  # (text, regex, case, level) while lines are filtered
        self.loading = 0.0                  # part read while the lines are counted (1.0 = all)
        self.error = None
        self.missing = False
        self.search_gen = 0
        self.filter_done, self.filter_pending = True, None
        self.table = self.header = None
        self.seen = 1                           # lines when the caret was last placed: at the end means following

    # ---------- what the editor asks
    @property
    def name(self):
        return self.label or os.path.basename(self.path)

    @property
    def lang(self):
        return None

    @property
    def syntax(self):
        return 'log'

    @property
    def indent(self):
        return '    '

    def number(self, li):
        if self.lines.shown is not None and not self.lines.shown:
            return 0                            # no line matches the filter (yet)
        return self.lines.number(li) + 1

    def text(self):
        raise UserMessage('%s is too big to use as one piece of text' % self.name)

    def disk_bytes(self):
        return None

    def disk_changed(self):
        return False

    def snapshot(self, kind='edit'):
        raise ReadOnlyError('%s is read-only here%s' % (self.name, ' (it is too big to edit)' if not self.small else ''))

    def save(self, overwrite=False):
        return True

    def tidy(self):
        pass

    def reload(self):
        self.lines.clear()
        self.hl.invalidate(0)
        self.version += 1

    def get_range(self, a, b):
        if b[0] - a[0] > 200000:
            raise UserMessage('Select fewer than 200 000 lines to copy them')
        return super().get_range(a, b)

    @property
    def small(self):
        return self.index.end < (8 << 20)

    def close(self):
        self.lines.close()
        if self.stream or getattr(self, 'temp', False):
            if self.stream:
                self.stream.stop()
            try:
                os.remove(self.path)
            except OSError:
                pass

    # ---------- reading
    def start(self, done=None):
        """Count the lines in a background thread; done(error) is called in it at the end."""
        def work():
            t = [0.0]

            def progress(pos, size):
                self.loading = pos / max(1, size)
                if time.time() - t[0] > 0.2:
                    t[0] = time.time()
                    self.version += 1
            try:
                self.index.scan(progress)
                self.error = None
            except OSError as e:
                self.error = str(e)
            self.loading = 1.0
            self.lines.clear()
            if self.follow:
                self.to_end()
            self.seen = len(self.lines)
            self.version += 1
            if done:
                done(self.error)
        self.loading = 0.0
        threading.Thread(target=work, daemon=True).start()

    def refresh(self):
        """Read what was added to the file. -> 'grown', 'rotated', 'same' or 'missing'."""
        if self.loading < 1.0:
            return 'same'
        at_end = self.row >= self.seen - 1
        try:
            before = self.index.lines
            what = self.index.scan()
        except OSError:
            if not self.missing:
                self.missing = True
                return 'missing'
            return 'same'
        self.missing = False
        if what == 'same':
            return what
        self.lines.clear()
        if self.filter:
            if what == 'rotated':
                self.lines.shown = array('q')
                self.run_filter(0)
            elif not self.filter_done:
                self.filter_pending = min(before - 1, self.filter_pending if self.filter_pending is not None else before)
            else:
                self.run_filter(before - 1)
        self.version += 1
        self.hl.invalidate(0)
        if self.follow and (at_end or what == 'rotated'):
            self.to_end()
        else:
            self.clamp()
        self.seen = len(self.lines)
        return what

    def to_end(self):
        self.anchor = None
        self.row = max(0, len(self.lines) - 1)
        self.col = 0

    # ---------- filter and find
    def set_filter(self, text, regex=False, case=False, level='all'):
        """Only the lines with text (and a level); text '' and level 'all' show every line again."""
        keep = self.lines.number(self.row) if self.lines.shown is None or self.lines.shown else getattr(self, '_keep', 0)
        self._keep = keep                       # the line to stay at, also through a filter that shows nothing
        if not text and level == 'all':
            self.filter = None
            self.lines.shown = None
            self.search_gen += 1
            self.row, self.col, self.anchor = keep, 0, None
            self.seen = len(self.lines)
            self.version += 1
            self.hl.invalidate(0)
            return None
        field = None
        if text and not regex:
            from .logtable import field_filter, is_json_log
            field = field_filter(text)
            if field and not is_json_log(self.raw_head(50)):
                field = None                    # key=value in an ordinary log is text
        rx = compile_query(text, regex, case) if text and not field else None
        self.filter = (text, regex, case, level, rx, field)
        self.lines.shown = array('q')
        self.row, self.col, self.anchor = 0, 0, None
        self.version += 1
        self.hl.invalidate(0)
        self.run_filter(0, keep)
        return None

    def run_filter(self, first, keep=None):
        """Add the lines from first on that match the filter (in a thread when there are many)."""
        self.search_gen += 1
        gen = self.search_gen
        text, regex, case, level, rx, field = self.filter
        lv = LEVELS[level]
        shown = self.lines.shown
        if shown and shown[-1] >= first:            # the last line was still being written: test it again
            while shown and shown[-1] >= first:
                shown.pop()

        finder = re.compile(rx.pattern, rx.flags | re.M) if rx is not None else LEVEL_HINTS[level] if not field else None
        low = re.compile(re.escape(text.lower()), re.M) if rx is not None and not regex and not case else None
        test = lv.search if lv is not None else None
        if field:                               # user_id=42: the value finds the lines, the field decides
            from .logtable import matches, parse
            key, op, value = field
            finder = re.compile(re.escape(value), re.I | re.M) if op != '!=' and value else re.compile('^', re.M)
            low = None
            level_test = test

            def test(line):
                return matches(parse(line), key, op, value) and (level_test is None or level_test(line))

        def work():
            placed = keep is None
            for num, text in self.chunks(first, lambda: gen != self.search_gen):
                for j, _ in self.matching_lines(text, finder, test, shown=False, low=low):
                    shown.append(num + j)
                if not placed and shown and shown[-1] >= keep:
                    self.row = bisect_left(shown, keep)
                    placed = True
                self.version += 1
            if gen == self.search_gen:
                if not placed:
                    self.row = max(0, len(shown) - 1)
                if keep is not None:
                    self.seen = len(self.lines)
                self.filter_done = True
                self.version += 1
                pending, self.filter_pending = self.filter_pending, None
                if pending is not None:
                    self.run_filter(pending)
        self.filter_done = False
        self.filter_pending = None
        if self.index.lines - first < 5000:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def chunks(self, first, stop=None, back=False):
        """(number of the first line, text of its lines joined by \\n) from line first on (or back to the start), about CHUNK bytes at once."""
        idx = self.index
        total = idx.lines
        offs = idx.offsets
        nb = len(offs)
        block = min(max(first, 0), total - 1) // STEP
        with open(idx.path, 'rb') as f:
            while 0 <= block < nb and not (stop and stop()):
                if not back:
                    lo = block
                    hi = max(lo, bisect_right(offs, offs[lo] + CHUNK, lo) - 2)
                else:
                    hi = block
                    top = offs[hi + 1] if hi + 1 < nb else idx.end
                    lo = min(hi, max(0, bisect_left(offs, top - CHUNK, 0, hi + 1)))
                start = offs[lo]
                end = offs[hi + 1] if hi + 1 < nb else None
                n_lines = min(total, (hi + 1) * STEP) - lo * STEP
                base = lo * STEP
                if (end if end is not None else idx.end) - start > 16 * CHUNK:
                    text = '\n'.join(read_lines(f, start, n_lines))            # giant lines: only their beginning
                else:
                    f.seek(start)
                    data = f.read(end - start - 1 if end is not None else idx.end - start + MAX_LINE * 4)
                    text = data.decode('utf-8', 'replace')
                    if end is None:                     # the last line: up to its end, as far as it was counted
                        cut_at = -1
                        for _ in range(n_lines):
                            cut_at = text.find('\n', cut_at + 1)
                            if cut_at < 0:
                                break
                        if cut_at >= 0:
                            text = text[:cut_at]
                    elif n_lines > 0 and text.count('\n') != n_lines - 1:      # the file was changed meanwhile
                        text = '\n'.join(text.split('\n')[:n_lines])
                if not back and base < first:
                    skip = -1
                    for _ in range(first - base):
                        skip = text.find('\n', skip + 1)
                    text, base = text[skip + 1:], first
                elif back and base + n_lines > first + 1:
                    stop_at = -1
                    for _ in range(first + 1 - base):
                        stop_at = text.find('\n', stop_at + 1)
                    if stop_at >= 0:
                        text = text[:stop_at]
                yield base, text
                block = hi + 1 if not back else lo - 1

    @staticmethod
    def matching_lines(text, rx, test=None, shown=True, low=None):
        """(index, text) of the lines of a chunk where rx finds something (and test agrees), in order.
        shown: the text as it is shown (needed for columns); else the line is only checked where a match crosses lines.
        low: rx for lower-case text (plain text, case ignored): much faster than re.I where the text is ASCII."""
        if '\r' in text:
            text = _CR_END.sub('', text).replace('\r', '·')
        if '\x1b' in text:
            text = ANSI.sub('', text)          # as the lines are shown (the sequences keep no newline); other control characters stay
        hay, finder = (text.lower(), low) if low is not None and text.isascii() else (text, rx)
        pos, line_no, counted = 0, 0, 0
        n = len(text)
        while pos <= n:
            m = finder.search(hay, pos)
            if not m:
                return
            s = text.rfind('\n', 0, m.start()) + 1 if m.start() > pos else pos
            e = text.find('\n', m.start())
            if e < 0:
                e = n
            line_no += text.count('\n', counted, s)
            counted = s
            if shown:
                line = cut(clean(text[s:e].rstrip('\r')))
                if rx.search(line) and (test is None or test(line)):
                    yield line_no, line
            elif m.end() <= e and m.end() > m.start() or finder.search(hay[s:e]):
                if test is None or test(text[s:e]):
                    yield line_no, None
            pos = e + 1

    def search(self, rx, pos, d, stop=None, low=None):
        """The next match after pos (d=1) or the one before it (d=-1): (row, col1, col2) or None. Rows are shown rows."""
        row, col = pos
        num = self.lines.number(row)
        shown = self.lines.shown
        if shown is not None:
            rng = range(row + (d > 0 and 0), len(shown)) if d > 0 else range(row, -1, -1)
            for r in rng:
                line = self.lines[r]
                ms = [m for m in rx.finditer(line) if m.end() > m.start()]
                if r == row:
                    ms = [m for m in ms if (m.start() > col if d > 0 else m.start() < col)]
                if ms:
                    m = ms[0] if d > 0 else ms[-1]
                    return r, m.start(), m.end()
                if stop and r % 1000 == 0 and stop():
                    return None
            return None
        finder = re.compile(rx.pattern, rx.flags | re.M)
        for base, text in self.chunks(num, stop, back=d < 0):
            found = self.matching_lines(text, finder, low=low)
            if d < 0:
                found = reversed(list(found))
            for j, line in found:
                ms = [m for m in rx.finditer(line) if m.end() > m.start()]
                if base + j == num:
                    ms = [m for m in ms if (m.start() > col if d > 0 else m.start() < col)]
                if ms:
                    m = ms[0] if d > 0 else ms[-1]
                    return base + j, m.start(), m.end()
        return None

    def raw_head(self, n):
        """The first lines of the file as they are (not as a table)."""
        try:
            with open(self.path, 'rb') as f:
                return read_lines(f, 0, min(n, self.index.lines))
        except OSError:
            return []

    def set_table(self, on):
        """A JSON log as a table (True), or as it is. -> the Table, or None when the log is no JSON."""
        from .logtable import Table, is_json_log
        if on:
            sample = self.raw_head(400)
            if not is_json_log(sample):
                return None
            self.table = Table(sample)
            self.header = self.table.header()
            self.lines.transform = self.table.row
        else:
            self.table = self.header = None
            self.lines.transform = None
        self.lines.cache.clear()
        self.hl.invalidate(0)
        self.version += 1
        return self.table

    def visible_matches(self, rx, top, height):
        out = []
        for r in range(max(0, top - 50), min(len(self.lines), top + height + 50)):
            for m in rx.finditer(self.lines[r]):
                if m.end() > m.start():
                    out.append((r, m.start(), m.end()))
        return out


def compile_query(text, regex=False, case=False, words=False):
    pat = text if regex else re.escape(text)
    if words:
        pat = r'\b' + pat + r'\b'
    return user_regex(pat, 0 if case else re.I, in_thread=True)


def is_big(path, limit):
    try:
        return os.path.getsize(path) > limit
    except OSError:
        return False


def binary(path):
    try:
        with open(path, 'rb') as f:
            return b'\0' in f.read(8192)
    except OSError:
        return False



def size_text(n):
    for unit in ('bytes', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return ('%d %s' if unit == 'bytes' else '%.1f %s') % (n, unit)
        n /= 1024


class BigFileMixin:
    """Opening big files, the log view (follow, filter) and finding text in them."""

    def open_big(self, path, follow=False):
        if binary(path):
            self.status('%s looks like a binary file' % os.path.basename(path), error=True)
            return None
        b = BigBuffer(path)
        b.follow = follow

        def done(error):
            if error:
                self.post(lambda: self.status('Cannot read %s: %s' % (b.name, error), error=True))
            elif b.follow:
                b.to_end()
                self.follow_caret = True
            self.dirty = True
        b.start(done)
        if not follow:
            self.status('%s is big (%s): it is open for reading only' % (b.name, size_text(os.path.getsize(path))))
        return b

    def open_stream(self, cmd, label, env=None, merge=False):
        """The output of a command (tail -F over ssh, docker logs -f…) in the log view; the command ends with the tab."""
        from .project import CACHE_HOME
        folder = os.path.join(CACHE_HOME, 'logs')
        os.makedirs(folder, exist_ok=True)
        for old in os.listdir(folder):                 # copies left by an IDE that ended without closing them
            p = os.path.join(folder, old)
            try:
                if time.time() - os.path.getmtime(p) > 86400 and not any(getattr(b, 'path', None) == p for b in self.buffers):
                    os.remove(p)
            except OSError:
                pass
        path = os.path.join(folder, '%s-%d-%d.log' % (re.sub(r'[^\w.-]', '_', label)[:60], os.getpid(), int(time.time() * 1000) % 10 ** 9))
        try:
            stream = Stream(cmd, path, env, merge)
        except OSError as e:
            self.status('Cannot start %s: %s' % (cmd[0], e), error=True)
            return None
        b = BigBuffer(path, label, stream)
        b.follow = True
        b.start(lambda error: setattr(self, 'dirty', True))
        insert_at = self.cur + 1 if self.cur >= 0 else len(self.buffers)
        self.buffers.insert(insert_at, b)
        self.cur = insert_at
        self.focus = 'editor'
        return b

    def open_text(self, text, label):
        """A text (a thread dump, a report) in a read-only tab; it is gone with the tab."""
        from .project import CACHE_HOME
        folder = os.path.join(CACHE_HOME, 'logs')
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, '%s-%d-%d.txt' % (re.sub(r'[^\w.-]', '_', label)[:60], os.getpid(), int(time.time() * 1000) % 10 ** 9))
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
        except OSError as e:
            self.status('Cannot write %s: %s' % (path, e), error=True)
            return None
        b = BigBuffer(path, label)
        b.temp = True
        b.index.scan()
        b.loading = 1.0
        b.seen = len(b.lines)
        insert_at = self.cur + 1 if self.cur >= 0 else len(self.buffers)
        self.buffers.insert(insert_at, b)
        self.cur = insert_at
        self.focus = 'editor'
        return b

    def big_buffers(self):
        return [b for b in self.buffers if getattr(b, 'big', False)]

    def big_tick(self):
        """Read what was added to the files in the log view (twice a second)."""
        now = time.time()
        if now - getattr(self, '_big_tick', 0) < 0.5:
            return
        self._big_tick = now
        for b in self.big_buffers():
            v = b.version
            what = b.refresh()
            if what == 'rotated':
                self.status('%s was replaced or cut: it is read again' % b.name)
            elif what == 'missing':
                self.status('%s was deleted' % b.name, error=True)
            if b.stream and not b.stream.alive and not b.stream_reported:
                b.stream_reported = True
                b.follow = False
                rc = b.stream.proc.returncode
                self.status('%s: %s' % (b.name, b.stream.error or 'the command ended (%d)' % rc) if rc else '%s: the command ended' % b.name,
                            error=bool(rc))
                self.dirty = True
            if b.version != v or b.loading < 1.0:
                if b is self.buf and b.follow and b.row >= len(b.lines) - 1:
                    self.follow_caret = True
                self.dirty = True
        b = self.buf
        if b is not None and getattr(b, 'big', False) and not b.filter_done:
            self.dirty = True

    def status_right(self):
        """Shown at the right of the status bar for the log view."""
        b = self.buf
        if b is None or not getattr(b, 'big', False):
            return ''
        parts = []
        if b.loading < 1.0:
            parts.append('reading %d%%' % (b.loading * 100))
        if b.filter:
            parts.append(('filter: %d lines' % len(b.lines.shown), '' if b.filter_done else '…'))
        if b.follow:
            parts.append('following')
        parts.append('read-only')
        from .i18n import trm
        return ' · '.join(trm(x[0]) + x[1] if isinstance(x, tuple) else
                          trm('reading') + x[7:] if x.startswith('reading') else trm(x) for x in parts)

    def big_find(self, d, inclusive=False):
        b, fb = self.buf, self.findbar
        if b is None or fb is None or not fb.find.text:
            return
        try:
            rx = compile_query(fb.find.text, fb.regex, fb.case, fb.words)
        except re.error as e:
            self.status('Bad regex: %s' % e, error=True)
            return
        low = None if fb.regex or fb.case else compile_query(fb.find.text.lower(), False, True, fb.words)
        s = b.sel()
        pos = s[0] if s else (b.row, b.col)
        if inclusive:
            pos = (pos[0], pos[1] - 1)
        self._find_gen = gen = getattr(self, '_find_gen', 0) + 1
        self.status('Searching…')

        def work():
            stop = lambda: gen != self._find_gen or b not in self.buffers
            m = b.search(rx, pos, d, stop, low)
            wrapped = False
            if m is None and not stop():
                m = b.search(rx, (0, -1) if d > 0 else (len(b.lines) - 1, 1 << 30), d, stop, low)
                wrapped = m is not None
            self.post(lambda: done(m, wrapped))

        def done(m, wrapped):
            if gen != self._find_gen or b is not self.buf:
                return
            if m is not None and b.table:                 # the columns of the table are not those of the file
                hit = rx.search(b.lines[m[0]])
                m = (m[0], hit.start(), hit.end()) if hit else (m[0], 0, 0)
            if m is None:
                self.status('No matches')
            else:
                self.select_match(*m)
                n = b.number(m[0])
                self.status(('Found at line %d (from the start)' if d > 0 else 'Found at line %d (from the end)') % n if wrapped else 'Found at line %d' % n)
            self.dirty = True
        threading.Thread(target=work, daemon=True).start()

    # ---------- commands
    def open_as_log(self):
        """The current file in the log view: it follows the end of the file."""
        b = self.buf
        if b is None or not b.path:
            self.status('Open a file first')
            return
        if getattr(b, 'big', False):
            self.toggle_follow()
            return
        if b.modified:
            self.status('Save %s first' % b.name, error=True)
            return
        r = self.remote() if hasattr(self, 'remote') else None
        if r and (b.path + os.sep).startswith(os.path.realpath(r['mount']) + os.sep):
            # sshfs keeps the size of files for a while: tail on the server sees what is added at once
            nb = self.open_stream(self.remote_command(r, ['tail', '-n', '+1', '-F', b.path], None, {}), b.name)
            if nb is not None:
                self.buffers.remove(b)
                self.cur = self.buffers.index(nb)
                self.status('%s: the end of the file on %s is followed' % (nb.name, r['host']))
            return
        nb = self.open_big(b.path, follow=True)
        if nb is None:
            return
        i = self.buffers.index(b)
        self.buffers[i] = nb
        self.cur = i
        self.status('%s: the end of the file is followed (tail -f); Filter Lines… shows only some lines' % nb.name)

    def toggle_follow(self):
        b = self.buf
        if b is None or not getattr(b, 'big', False):
            self.open_as_log()
            return
        b.follow = not b.follow
        if b.follow:
            b.to_end()
            self.follow_caret = True
        self.status('Following the end of %s' % b.name if b.follow else 'Not following the end of %s' % b.name)

    def filter_lines_dialog(self):
        b = self.buf
        if b is None or not getattr(b, 'big', False):
            self.open_as_log()
            b = self.buf
            if b is None or not getattr(b, 'big', False):
                return
        levels = ['every line', 'warnings and errors', 'errors only']
        cur = b.filter or ('', False, False, 'all', None, None)
        kinds, cases = ['plain text', 'regular expression'], ['ignored', 'matters']
        fields = [Field('Show only lines with (empty = all):', cur[0]),
                  Field('Level:', choices=levels, chosen=levels[['all', 'warn', 'error'].index(cur[3])]),
                  Field('Text is:', choices=kinds, chosen=kinds[int(cur[1])]), Field('Case:', choices=cases, chosen=cases[int(cur[2])])]

        def ok(vals):
            text, level, kind, case = vals
            regex = kind == 'regular expression'
            if text and regex:
                try:
                    user_regex(text, in_thread=True)
                except re.error as e:
                    return 'Bad regex: %s' % e
            b.set_filter(text, regex, case == 'matters', {'every line': 'all', 'warnings and errors': 'warn', 'errors only': 'error'}[level])
            self.follow_caret = True
            self.status('All lines are shown' if not b.filter else 'Only the lines that match are shown; their numbers are those in the file')
            return None
        self.popups.append(InputDialog('Filter Lines of %s' % b.name, fields, ok, width=76,
                                       hint='JSON logs: field=value, field!=value, field~part (user_id=42) · Errors: ERROR, FATAL, CRITICAL… · Warnings: WARN'))

    def toggle_table(self):
        b = self.buf
        if b is None or not getattr(b, 'big', False):
            self.open_as_log()
            b = self.buf
            if b is None or not getattr(b, 'big', False):
                return
            if b.loading < 1.0:
                b.index.scan()
                b.loading = 1.0
        if b.table:
            b.set_table(False)
            self.status('The log is shown as it is')
        elif b.set_table(True):
            self.status('Columns: %s; Filter Lines… takes field=value (user_id=42, level!=info, msg~timeout)' % ', '.join(b.table.columns))
        else:
            self.status('This log is not written as JSON (one object a line)', error=True)

    def errors_over_time(self):
        """Errors and warnings of the log by time; Enter goes to the first of a moment."""
        b = self.buf
        if b is None or not getattr(b, 'big', False):
            self.open_as_log()
            b = self.buf
            if b is None or not getattr(b, 'big', False):
                return
            if b.loading < 1.0:
                b.index.scan()
                b.loading = 1.0
        from .logtable import bar, buckets, severity, time_of
        table = b.table
        self.status('Counting the errors…')

        def work():
            items, untimed = [], 0
            hint = re.compile(r'error|warn|fatal|crit|severe|panic|emerg|alert|traceback|exception|"level"|level=|"severity"', re.I)
            for num, text in b.chunks(0):
                for j, line in b.matching_lines(text, hint):
                    kind = severity(line, table)
                    if kind:
                        t = time_of(line, table)
                        if t is None:
                            untimed += 1
                        else:
                            items.append((t, kind, num + j))
            self.post(lambda: show(items, untimed))

        def show(items, untimed):
            if not items:
                self.status('No errors or warnings with a time in this log (%d without a time)' % untimed if untimed else 'No errors or warnings with a time in this log')
                return
            import time as _t
            rows = buckets(items)
            top = max(r[2] + r[3] for r in rows)
            day = _t.strftime('%Y-%m-%d', _t.localtime(rows[0][0])) != _t.strftime('%Y-%m-%d', _t.localtime(rows[-1][1]))
            fmt = '%m-%d %H:%M' if day else '%H:%M:%S'
            out = []
            for start, end, errors, warnings, first in rows:
                label = '%s–%s' % (_t.strftime(fmt, _t.localtime(start)), _t.strftime(fmt, _t.localtime(end)))
                detail = ('%d errors' % errors if errors else '') + (', ' if errors and warnings else '') + ('%d warnings' % warnings if warnings else '')
                out.append(ListItem('%s %s' % (label, bar(errors + warnings, top)), detail, first, 'error' if errors else 'warning' if warnings else None))
            total_e, total_w = sum(r[2] for r in rows), sum(r[3] for r in rows)

            def go(it):
                if it.value is None:
                    return
                if b.filter:
                    b.set_filter('', level='all')
                b.row, b.col, b.anchor = it.value, 0, None
                self.follow_caret = True
            self.status('%d errors and %d warnings (%d without a time are not counted)' % (total_e, total_w, untimed) if untimed else
                        '%d errors and %d warnings' % (total_e, total_w))
            self.popups.append(ListPopup('Errors over Time — %s' % b.name, out, go, filterable=False, width=96))
        threading.Thread(target=work, daemon=True).start()

    def show_all_lines(self):
        b = self.buf
        if b is not None and getattr(b, 'big', False) and b.filter:
            b.set_filter('', level='all')
            self.follow_caret = True
            self.status('All lines are shown')

    def add_menus(self, menus):
        b = self.buf
        big = b is not None and getattr(b, 'big', False)
        entries = [('Follow the End of File (tail -f)' if not (big and b.follow) else 'Stop Following the End of File', '', self.toggle_follow),
                   ('Filter Lines…', '', self.filter_lines_dialog),
                   ('Show the Log as Text' if big and b.table else 'Show a JSON Log as a Table', '', self.toggle_table),
                   ('Errors over Time…', '', self.errors_over_time)]
        if big and b.filter:
            entries.append(('Show All Lines', '', self.show_all_lines))
        for title, items in menus:
            if title == 'View':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Switch Editor Pane')
                items[at + 1:at + 1] = [None] + entries
