"""Text buffer with caret, selection, undo/redo and IntelliJ-style editing actions."""
import itertools
import os
import re
import time

from . import editorconfig, markup, textfile
from .highlight import Highlighter
from .textfile import FileChanged, decode_bytes  # noqa: F401 - part of this module's interface
from .util import TAB, is_ident_char, vcol, col_from_vcol

PAIRS = {'(': ')', '[': ']', '{': '}', '"': '"', "'": "'"}
CLOSERS = set(')]}')
_ids = itertools.count(1)


def indent_of(line):
    return line[:len(line) - len(line.lstrip(' \t'))]


class Buffer:
    def __init__(self, path=None, text='', encoding='utf-8', raw=None):
        """raw: the bytes the text was read from; without them the file is read to notice later changes on disk."""
        self.path = os.path.realpath(path) if path else None
        self.uid = next(_ids)            # caches use it: id() is reused after a buffer is closed
        self.edit_time = 0.0
        self.overlays = {}               # decorations, see overlays.py
        self.format = textfile.Format(text, encoding)
        self.chosen_encoding = None      # set by File > File Encoding…
        self.lines = textfile.normalize(text).split('\n')
        self.row = self.col = 0
        self.anchor = None
        self.linewise = False            # Vim's V: the selection covers whole lines
        self.pref_vcol = None
        self.top = self.hscroll = 0
        self.undo_stack, self.redo_stack = [], []
        self.last_kind, self.last_time = None, 0.0
        self.change_id = next(_ids)
        self.saved_id = self.change_id
        self.version = 0
        self._lang = (None, None)
        self._indent = (None, '')
        self.hl = Highlighter(self)
        self.diags = []
        self.mtime = os.path.getmtime(self.path) if self.path and os.path.exists(self.path) else 0
        if raw is None:
            raw = self.disk_bytes()
        self.disk_digest = None if raw is None else textfile.digest(raw)
        self.outline, self.outline_busy = None, False        # structure from the language server
        self.conflict = False            # changed on disk while it has unsaved edits: autosave leaves it alone
        self.find_matches = []
        self._nlines = len(self.lines)
        self.line_shift_hook = None      # called with (row, delta) when lines are inserted/removed
        self.claude_marks = set()        # rows changed by Claude (gutter marker until the next edit)
        self.claude_marks_version = -1

    @classmethod
    def load(cls, path, data=None):
        if data is None:
            with textfile.open_regular(path) as f:
                data = f.read()
        if path.lower().endswith('.ipynb'):
            from .notebook import NotebookBuffer, read_notebook
            nb = read_notebook(data)
            if nb is not None:
                return NotebookBuffer(path, nb, data)
        text, fmt = textfile.parse(data)
        b = cls(path, text, raw=data)
        b.format = fmt if data else editorconfig.new_format(b.path)
        return b

    # ---------- basic info ----------
    @property
    def encoding(self):
        return self.format.encoding

    @property
    def eol(self):
        return self.format.eol

    @property
    def name(self):
        return os.path.basename(self.path) if self.path else 'untitled'

    @property
    def modified(self):
        return self.change_id != self.saved_id

    @property
    def is_java(self):
        return bool(self.path and self.path.endswith('.java'))

    @property
    def lang(self):
        if self._lang[0] != self.path:
            from .languages import lang_of
            self._lang = (self.path, lang_of(self.path))
        return self._lang[1]

    @property
    def syntax(self):
        """Highlighting of files without a language: 'json', 'yaml', 'html'… or None."""
        return markup.syntax_of(self.path)

    @property
    def indent(self):
        """One step of indentation: from .editorconfig, like the rest of the file, or usual for the language."""
        configured = editorconfig.configured_indent(self.path)
        if configured:
            return configured
        key = (self.path, self.version // 50)
        if self._indent[0] != key:
            self._indent = (key, editorconfig.found_indent(self.lines) or editorconfig.usual_indent(self.path))
        return self._indent[1]

    @property
    def comment_prefix(self):
        from .languages import COMMENT
        if self.lang == 'asm' and self.path.lower().endswith('.s'):
            return '//' if self.path.endswith('.S') else '#'
        if not self.lang and self.syntax in markup.COMMENTS:
            return markup.COMMENTS[self.syntax][0]
        return COMMENT.get(self.lang, '#' if self.path and self.path.endswith(('.sh', '.yml', '.yaml', '.toml', '.properties', '.cfg', '.ini', 'Makefile')) else '//')

    def text(self):
        return '\n'.join(self.lines)

    def disk_bytes(self):
        """Current bytes of the file, or None when there is none (or it cannot be read)."""
        if not self.path:
            return None
        try:
            with textfile.open_regular(self.path) as f:
                return f.read()
        except OSError:
            return None

    def disk_changed(self):
        """Did something else change the file since it was read or saved here? (a deleted file is not a conflict)"""
        data = self.disk_bytes()
        return data is not None and textfile.digest(data) != self.disk_digest

    def _on_disk(self, data):
        self.disk_digest = textfile.digest(data)
        self.saved_id = self.change_id
        self.last_kind = None            # typing after a save is a new undo step
        self.conflict = False
        self.mtime = os.path.getmtime(self.path)

    def encode(self):
        """-> (bytes of the file, encoding)"""
        return self.format.encode(self.lines)

    def decode(self, data):
        return textfile.parse(data, self.chosen_encoding)

    def save(self, overwrite=False):
        """Write the file; raises FileChanged when it was changed on disk (unless overwrite) and OSError."""
        if not self.path:
            return False
        self.tidy()
        data, enc = self.encode()
        disk = None if overwrite else self.disk_bytes()
        if disk is not None and textfile.digest(disk) != self.disk_digest:
            if disk != data:
                raise FileChanged('%s was changed on disk' % self.name)
            self._on_disk(data)
            return True
        textfile.write_bytes(self.path, data)
        self.format.encoding = enc
        if self.format.mixed:
            self.format.set_eols(self.format.join(self.lines))
        self._on_disk(data)
        return True

    def tidy(self):
        """What .editorconfig asks for before saving; the lines with a caret stay as they are."""
        rules = editorconfig.rules(self.path)
        lines = self.lines
        if rules.get('trim_trailing_whitespace') == 'true':
            keep = {self.row} | {c[0] for c in getattr(self, 'carets', None) or []} | ({self.anchor[0]} if self.anchor else set())
            lines = [line if i in keep else line.rstrip(' \t') for i, line in enumerate(lines)]
        if rules.get('insert_final_newline') == 'true' and lines[-1]:
            lines = lines + ['']
        if lines != self.lines:
            self.lines, self._nlines = lines, len(lines)
            self.version += 1
            self.hl.invalidate(0)

    def reload(self):
        with open(self.path, 'rb') as f:
            data = f.read()
        text, fmt = self.decode(data)
        self.snapshot('reload')
        self.format = fmt
        self.lines = text.split('\n')
        self._nlines = len(self.lines)
        self.changed(0)
        self._on_disk(data)
        self.clamp()

    # ---------- undo ----------
    def snapshot(self, kind='edit'):
        now = time.time()
        if kind == 'type' and self.last_kind == 'type' and now - self.last_time < 1.5:
            self.last_time = now
            return
        self.undo_stack.append((list(self.lines), self.row, self.col, self.anchor, self.change_id))
        limit = max(20, min(500, 4_000_000 // max(1, len(self.lines))))
        if len(self.undo_stack) > limit:
            del self.undo_stack[:len(self.undo_stack) - limit]
        self.redo_stack.clear()
        self.last_kind, self.last_time = kind, now

    def _restore(self, src, dst):
        if not src:
            return False
        dst.append((list(self.lines), self.row, self.col, self.anchor, self.change_id))
        old = self.lines
        self.lines, self.row, self.col, self.anchor, cid = src.pop()
        self.lines = list(self.lines)    # Vim mode may still hold this undo step
        self._nlines = len(self.lines)
        self.carets = []                 # their positions belong to the other text
        delta = len(self.lines) - len(old)
        if delta and self.line_shift_hook:
            n = min(len(old), len(self.lines))
            row = next((i for i in range(n) if old[i] != self.lines[i]), n)
            self.line_shift_hook(max(0, row - 1), delta)
        self.hl.invalidate(0)
        self.version += 1
        self.edit_time = time.time()
        self.change_id = cid
        self.last_kind = None
        self.clamp()
        return True

    def undo(self):
        return self._restore(self.undo_stack, self.redo_stack)

    def redo(self):
        return self._restore(self.redo_stack, self.undo_stack)

    def changed(self, row):
        self.change_id = next(_ids)
        self.version += 1
        self.edit_time = time.time()
        self.hl.invalidate(max(0, row))
        n = len(self.lines)
        if n != getattr(self, '_nlines', n) and self.line_shift_hook:
            self.line_shift_hook(row, n - self._nlines)
        self._nlines = n

    def touch(self):
        """Mark as modified although the text is the same (other encoding or line endings)."""
        self.change_id = next(_ids)

    def clamp(self):
        self.row = max(0, min(self.row, len(self.lines) - 1))
        self.col = max(0, min(self.col, len(self.lines[self.row])))
        if self.anchor:
            r = max(0, min(self.anchor[0], len(self.lines) - 1))
            self.anchor = (r, max(0, min(self.anchor[1], len(self.lines[r]))))

    # ---------- selection ----------
    def sel(self):
        if self.linewise and self.anchor is not None:
            r1, r2 = sorted((self.anchor[0], self.row))
            return (r1, 0), (r2, len(self.lines[r2]))
        if self.anchor is None or self.anchor == (self.row, self.col):
            return None
        a, b = self.anchor, (self.row, self.col)
        return (a, b) if a <= b else (b, a)

    def sel_text(self):
        s = self.sel()
        return self.get_range(*s) if s else ''

    def get_range(self, a, b):
        (r1, c1), (r2, c2) = a, b
        if r1 == r2:
            return self.lines[r1][c1:c2]
        parts = [self.lines[r1][c1:]] + self.lines[r1 + 1:r2] + [self.lines[r2][:c2]]
        return '\n'.join(parts)

    def select_all(self):
        self.anchor = (0, 0)
        self.row = len(self.lines) - 1
        self.col = len(self.lines[-1])

    def sel_rows(self):
        s = self.sel()
        if not s:
            return self.row, self.row
        (r1, _), (r2, c2) = s
        if c2 == 0 and r2 > r1:
            r2 -= 1
        return r1, r2

    # ---------- primitive edits (callers snapshot first) ----------
    def delete_range(self, a, b):
        (r1, c1), (r2, c2) = a, b
        self.lines[r1:r2 + 1] = [self.lines[r1][:c1] + self.lines[r2][c2:]]
        self.row, self.col = r1, c1
        self.anchor = None
        self.changed(r1)

    def delete_sel(self):
        s = self.sel()
        if s:
            self.delete_range(*s)
            return True
        self.anchor = None
        return False

    def insert(self, text):
        """Insert raw text at caret (replacing selection)."""
        self.delete_sel()
        line = self.lines[self.row]
        before, after = line[:self.col], line[self.col:]
        parts = text.split('\n')
        r0 = self.row
        if len(parts) == 1:
            self.lines[self.row] = before + text + after
            self.col += len(text)
        else:
            new = [before + parts[0]] + parts[1:-1] + [parts[-1] + after]
            self.lines[self.row:self.row + 1] = new
            self.row += len(parts) - 1
            self.col = len(parts[-1])
        self.pref_vcol = None
        self.changed(r0)

    def replace_line(self, row, text):
        self.lines[row] = text
        self.changed(row)

    def set_text(self, text):
        self.snapshot('set')
        self.lines = text.split('\n')
        self.anchor = None
        self.changed(0)
        self.clamp()

    # ---------- movement ----------
    def _begin_move(self, select):
        if select:
            if self.anchor is None:
                self.anchor = (self.row, self.col)
        else:
            self.anchor = None
            self.linewise = False

    def move_to(self, row, col, select=False, keep_pref=False):
        self._begin_move(select)
        self.row = max(0, min(row, len(self.lines) - 1))
        self.col = max(0, min(col, len(self.lines[self.row])))
        if not keep_pref:
            self.pref_vcol = None
        self.last_kind = None

    def left(self, select=False):
        s = self.sel()
        if s and not select:
            self.move_to(*s[0])
        elif self.col > 0:
            self.move_to(self.row, self.col - 1, select)
        elif self.row > 0:
            self.move_to(self.row - 1, len(self.lines[self.row - 1]), select)
        else:
            self.move_to(self.row, self.col, select)

    def right(self, select=False):
        s = self.sel()
        if s and not select:
            self.move_to(*s[1])
        elif self.col < len(self.lines[self.row]):
            self.move_to(self.row, self.col + 1, select)
        elif self.row < len(self.lines) - 1:
            self.move_to(self.row + 1, 0, select)
        else:
            self.move_to(self.row, self.col, select)

    def vertical(self, d, select=False):
        if self.pref_vcol is None:
            self.pref_vcol = vcol(self.lines[self.row], self.col)
        r = self.row + d
        if r < 0:
            self.move_to(0, 0, select, keep_pref=False)
            return
        if r >= len(self.lines):
            self.move_to(len(self.lines) - 1, len(self.lines[-1]), select)
            return
        self.move_to(r, col_from_vcol(self.lines[r], self.pref_vcol), select, keep_pref=True)

    def home(self, select=False):
        line = self.lines[self.row]
        first = len(indent_of(line))
        self.move_to(self.row, 0 if self.col == first else first, select)

    def end(self, select=False):
        self.move_to(self.row, len(self.lines[self.row]), select)

    def word_left(self, select=False):
        r, c = self.row, self.col
        if c == 0:
            if r > 0:
                self.move_to(r - 1, len(self.lines[r - 1]), select)
            return
        line = self.lines[r]
        while c > 0 and line[c - 1] in ' \t':
            c -= 1
        if c > 0 and is_ident_char(line[c - 1]):
            while c > 0 and is_ident_char(line[c - 1]):
                c -= 1
        elif c > 0:
            c -= 1
        self.move_to(r, c, select)

    def word_right(self, select=False):
        r, c = self.row, self.col
        line = self.lines[r]
        if c >= len(line):
            if r < len(self.lines) - 1:
                self.move_to(r + 1, 0, select)
            return
        if is_ident_char(line[c]):
            while c < len(line) and is_ident_char(line[c]):
                c += 1
        elif line[c] not in ' \t':
            c += 1
        while c < len(line) and line[c] in ' \t':
            c += 1
        self.move_to(r, c, select)

    # ---------- smart typing ----------
    def _in_string_before(self, line, col):
        q = None
        i = 0
        while i < col:
            ch = line[i]
            if q:
                if ch == '\\':
                    i += 1
                elif ch == q:
                    q = None
            elif ch in '"\'':
                q = ch
            elif line.startswith('//', i):
                return 'comment'
            i += 1
        return q

    def type_char(self, ch):
        self.snapshot('type')
        s = self.sel()
        if s and ch in PAIRS:
            text = self.get_range(*s)
            if '\n' not in text or ch in '({[':
                self.delete_range(*s)
                self.insert(ch + text + PAIRS[ch])
                self.anchor = (s[0][0], s[0][1] + 1)
                self.col -= 1
                return
        self.delete_sel()
        line = self.lines[self.row]
        nxt = line[self.col] if self.col < len(line) else ''
        prv = line[self.col - 1] if self.col > 0 else ''
        ctx = self._in_string_before(line, self.col)
        if ch in CLOSERS and nxt == ch and not ctx:
            self.col += 1
            self.changed(self.row)
            return
        if ch in '"\'':
            if ctx == ch and nxt == ch:
                self.col += 1
                self.changed(self.row)
                return
            if not ctx and not is_ident_char(prv) and prv not in '"\'' and (not nxt or nxt in ' \t)]};,+'):
                self.insert(ch + ch)
                self.col -= 1
                return
            self.insert(ch)
            return
        if ch in '([{' and not ctx and (not nxt or nxt in ' \t)]};,.'):
            self.insert(ch + PAIRS[ch])
            self.col -= 1
            return
        if ch == '}' and not line[:self.col].strip() and self.lang != 'python' and self.syntax not in ('yaml', 'html', 'text', 'log'):
            self.insert(ch)
            self.reindent_line(self.row)
            return
        self.insert(ch)

    def newline(self):
        self.snapshot('enter')
        unit = self.indent
        self.delete_sel()
        line = self.lines[self.row]
        before, after = line[:self.col], line[self.col:]
        ind = indent_of(line)
        stripped = before.rstrip()
        # javadoc / block comment continuation
        bs = before.strip()
        if bs.startswith('/**') and '*/' not in line and not self._comment_closed_below():
            self.lines[self.row] = before.rstrip()
            self.insert('\n' + ind + ' * \n' + ind + ' */')
            self.row -= 1
            self.col = len(ind) + 3
            return
        in_comment = self.hl.kind_at(self.row, self.col) in ('comment', 'doc')
        if self.lang == 'python':
            code = re.sub(r'\s*#.*$', '', before).rstrip() if '#' in before and not in_comment else before.rstrip()
            extra = ''
            if code.endswith(':'):
                extra = unit
            elif re.match(r'\s*(return|pass|break|continue|raise)\b', code) and ind.endswith(unit):
                ind = ind[:-len(unit)]
            after_s = after.lstrip(' \t')
            if code.endswith(('(', '[', '{')) and after_s[:1] == PAIRS.get(code[-1]):
                self.lines[self.row] = before.rstrip(' \t')
                self.lines.insert(self.row + 1, indent_of(line) + unit)
                self.lines.insert(self.row + 2, indent_of(line) + after_s)
                self.changed(self.row)
                self.row += 1
                self.col = len(indent_of(line) + unit)
                self.anchor = None
                return
            if code.endswith(('(', '[', '{')):
                extra = unit
            if not before.strip():
                ind = before
            new_before = before.rstrip(' \t') if before.strip() else before
            self.lines[self.row] = new_before + after_s
            self.col = len(new_before)
            self.insert('\n' + ind + extra)
            return
        if in_comment and (bs.startswith('*') and not bs.startswith('*/') or bs.startswith('/*')):
            cind = ind if bs.startswith('*') else ind + ' '
            self.insert('\n' + cind + '* ')
            return
        extra = ''
        if self.lang == 'asm' and stripped.endswith(':') and ind == '':
            extra = unit
        if stripped.endswith(('{', '(', '[')) or re.match(r'\s*(case\b.*|default\s*):\s*$', stripped):
            extra = unit
        after_s = after.lstrip(' \t')
        if stripped.endswith(('{', '(', '[')) and after_s[:1] == PAIRS[stripped[-1]]:
            self.lines[self.row] = before.rstrip(' \t')
            self.lines.insert(self.row + 1, ind + extra)
            self.lines.insert(self.row + 2, ind + after_s)
            self.changed(self.row)
            self.row += 1
            self.col = len(ind + extra)
            self.anchor = None
            return
        if not before.strip():
            ind = before
        new_before = before.rstrip(' \t') if before.strip() else before
        self.lines[self.row] = new_before + after_s
        self.col = len(new_before)
        self.insert('\n' + ind + extra)

    def _comment_closed_below(self):
        for r in range(self.row + 1, min(len(self.lines), self.row + 200)):
            t = self.lines[r].strip()
            if t.startswith('*/') or t.endswith('*/'):
                return True
            if not t.startswith('*'):
                return False
        return False

    def backspace(self):
        self.snapshot('type')
        if self.delete_sel():
            return
        line = self.lines[self.row]
        if self.col == 0:
            if self.row > 0:
                pr = self.row - 1
                pc = len(self.lines[pr])
                self.delete_range((pr, pc), (self.row, 0))
            return
        before = line[:self.col]
        if not before.strip():
            unit = len(self.indent.replace('\t', ' ' * TAB))
            blanks = len(before) - len(before.rstrip(' '))
            target = len(before) - (1 if not blanks else min(blanks, (vcol(line, self.col) - 1) % unit + 1))
            self.delete_range((self.row, target), (self.row, self.col))
            return
        prv, nxt = line[self.col - 1], line[self.col:self.col + 1]
        if prv in PAIRS and nxt == PAIRS[prv]:
            self.delete_range((self.row, self.col - 1), (self.row, self.col + 1))
            return
        self.delete_range((self.row, self.col - 1), (self.row, self.col))

    def delete(self):
        self.snapshot('del')
        if self.delete_sel():
            return
        line = self.lines[self.row]
        if self.col < len(line):
            self.delete_range((self.row, self.col), (self.row, self.col + 1))
        elif self.row < len(self.lines) - 1:
            nxt = self.lines[self.row + 1]
            strip = len(indent_of(nxt)) if line.strip() else 0
            self.delete_range((self.row, self.col), (self.row + 1, strip))

    def delete_word_left(self):
        self.snapshot('edit')
        if self.delete_sel():
            return
        r, c = self.row, self.col
        self.word_left()
        self.delete_range((self.row, self.col), (r, c))

    def delete_word_right(self):
        self.snapshot('edit')
        if self.delete_sel():
            return
        r, c = self.row, self.col
        self.word_right()
        self.delete_range((r, c), (self.row, self.col))

    # ---------- line operations ----------
    def tab(self):
        self.snapshot('edit')
        s = self.sel()
        if s and s[0][0] != s[1][0]:
            self.indent_lines(1)
            return
        self.delete_sel()
        v = vcol(self.lines[self.row], self.col)
        unit = self.indent
        self.insert(unit if unit == '\t' else ' ' * (len(unit) - v % len(unit)))

    def indent_lines(self, d):
        r1, r2 = self.sel_rows()
        had_sel = self.sel() is not None
        unit = self.indent
        size = len(self.lines[self.row])
        for r in range(r1, r2 + 1):
            line = self.lines[r]
            if d > 0:
                if line.strip():
                    self.lines[r] = unit + line
            else:
                ind = indent_of(line)
                rm = 1 if ind.startswith('\t') else min(len(ind) - len(ind.lstrip(' ')), len(unit) if unit != '\t' else TAB)
                self.lines[r] = line[rm:]
        if had_sel:
            self.anchor = (r1, 0)
            self.row, self.col = r2, len(self.lines[r2])
        else:
            self.col = max(0, self.col + len(self.lines[self.row]) - size)
        self.changed(r1)
        self.clamp()

    def unindent(self):
        self.snapshot('edit')
        self.indent_lines(-1)

    def duplicate(self):
        self.snapshot('edit')
        s = self.sel()
        if s:
            text = self.get_range(*s)
            self.anchor = None
            self.move_to(*s[1])
            self.insert(text)
            self.anchor = s[1]
            return
        self.lines.insert(self.row + 1, self.lines[self.row])
        self.row += 1
        self.changed(self.row - 1)

    def delete_lines(self):
        self.snapshot('edit')
        r1, r2 = self.sel_rows()
        del self.lines[r1:r2 + 1]
        if not self.lines:
            self.lines = ['']
        self.anchor = None
        self.row = min(r1, len(self.lines) - 1)
        self.col = min(self.col, len(self.lines[self.row]))
        self.changed(r1)

    def toggle_comment(self):
        self.snapshot('edit')
        r1, r2 = self.sel_rows()
        had_sel = self.sel() is not None
        rows = [r for r in range(r1, r2 + 1) if self.lines[r].strip()]
        if not rows:
            rows = [r1]
        cp = self.comment_prefix
        end = markup.COMMENTS.get(self.syntax, ('', ''))[1] if not self.lang else ''
        all_commented = all(self.lines[r].lstrip().startswith(cp) for r in rows)
        for r in rows:
            line = self.lines[r]
            if end:                      # /* … */ and <!-- … --> around the text
                a = len(indent_of(line))
                text = line[a:].rstrip()
                if all_commented:
                    text = text[len(cp):].strip()
                    text = text[:-len(end)].rstrip() if text.endswith(end) else text
                else:
                    text = '%s %s %s' % (cp, text, end)
                self.lines[r] = line[:a] + text
            elif all_commented:
                i = line.index(cp)
                rest = line[i + len(cp):]
                if cp == '#' and rest.startswith(' '):
                    rest = rest[1:]
                self.lines[r] = line[:i] + rest
            else:
                self.lines[r] = (cp + ' ' + line) if cp == '#' else cp + line
        self.changed(r1)
        if had_sel:
            self.anchor = (r1, 0)
            self.row, self.col = r2, len(self.lines[r2])
        else:
            self.clamp()
            if self.row < len(self.lines) - 1:
                self.vertical(1)
        self.clamp()

    def move_lines(self, d):
        r1, r2 = self.sel_rows()
        if (d < 0 and r1 == 0) or (d > 0 and r2 >= len(self.lines) - 1):
            return
        self.snapshot('edit')
        block = self.lines[r1:r2 + 1]
        del self.lines[r1:r2 + 1]
        self.lines[r1 + d:r1 + d] = block
        self.row += d
        if self.anchor:
            self.anchor = (self.anchor[0] + d, self.anchor[1])
        self.changed(min(r1, r1 + d))
        self.clamp()                     # a selection can end at the start of the line after the block

    def extend_selection(self):
        s = self.sel()
        line = self.lines[self.row]
        if not s:
            from .util import word_bounds
            a, b = word_bounds(line, self.col)
            if a == b:
                a, b = len(indent_of(line)), len(line.rstrip())
            self.anchor = (self.row, a)
            self.col = b
            return
        (r1, c1), (r2, c2) = s
        if r1 == r2:
            l = self.lines[r1]
            # expand to content inside nearest brackets/quotes on the line
            for o, c in (('"', '"'), ('(', ')'), ('[', ']'), ('{', '}'), ('<', '>')):
                i = l.rfind(o, 0, c1)
                j = l.find(c, c2)
                if i >= 0 and j >= 0 and (i + 1, j) != (c1, c2) and (i + 1 <= c1 and j >= c2):
                    if (i + 1, j) != (c1, c2):
                        self.anchor, self.row, self.col = (r1, i + 1), r1, j
                        return
            a, b = len(indent_of(l)), len(l.rstrip())
            if (c1, c2) != (a, b):
                self.anchor, self.row, self.col = (r1, a), r1, b
                return
        # expand to enclosing brace block
        depth = 0
        for r in range(r1 - 1, -1, -1):
            t = self.lines[r]
            depth += t.count('}') - t.count('{')
            if depth < 0:
                end = r2 + 1
                d2 = 0
                for e in range(r2 + 1, len(self.lines)):
                    t2 = self.lines[e]
                    d2 += t2.count('{') - t2.count('}')
                    if d2 < 0:
                        end = e
                        break
                end = min(end, len(self.lines) - 1)
                if (r + 1, 0) != (r1, c1) or end != r2:
                    self.anchor, self.row, self.col = (r + 1, 0), end, 0
                    if (r + 1, 0) == s[0] and (end, 0) == s[1]:
                        self.anchor, self.row, self.col = (r, 0), min(end, len(self.lines) - 1), len(self.lines[min(end, len(self.lines) - 1)])
                    return
        self.select_all()

    # ---------- indentation logic ----------
    def depth_before(self, row):
        """Brace nesting depth at the start of row (ignoring strings/comments)."""
        depth = 0
        for r in range(row):
            for s, e, k in self.hl.tokens(r):
                if k == 'op':
                    ch = self.lines[r][s]
                    if ch == '{':
                        depth += 1
                    elif ch == '}':
                        depth = max(0, depth - 1)
        return depth

    def reindent_line(self, row):
        depth = self.depth_before(row)
        line = self.lines[row]
        body = line.lstrip(' \t')
        if body.startswith('}'):
            depth = max(0, depth - 1)
        new = self.indent * depth + body
        delta = len(new) - len(line)
        self.lines[row] = new
        if self.row == row:
            self.col = max(0, self.col + delta)
        self.changed(row)
