"""Vim mode of the editor (View > Vim Mode): normal, insert, visual and visual-line modes, operators with motions and text
objects, counts, registers, marks, macros, repeat with '.', searching and the most used ':' commands.

VimMixin decides which keys Vim gets; everything else (menus, F-keys, Alt and most Ctrl shortcuts) stays with the IDE."""
import re

from . import editorx
from .term import RU_TO_QWERTY
from .util import col_from_vcol, time_limit, to_int, user_regex, vcol

DIGITS = tuple('0123456789')            # str.isdigit() is true for ², a key of French keyboards
from .widgets import LineEdit, Popup, TextViewer

CTRL_KEYS = {'C-r', 'C-d', 'C-u', 'C-f', 'C-b', 'C-e', 'C-y', 'C-o', 'C-v'}       # taken from the IDE outside insert mode
NAMED = {'Left': 'h', 'Right': 'l', 'Up': 'k', 'Down': 'j', 'Home': '0', 'End': '$', 'Backspace': 'BS', 'Enter': '+', 'Del': 'x',
         'PgDn': 'C-f', 'PgUp': 'C-b', ' ': 'SP'}
RU_KEYS = dict(RU_TO_QWERTY, **{'Ж': ':', 'Б': '<', 'Ю': '>', 'Э': '"', 'Х': '{', 'Ъ': '}', 'Ё': '~', '№': '#'})
OPERATORS = {'d', 'c', 'y', '>', '<', '=', 'gu', 'gU', 'g~', 'gc'}
PAIR_OBJECTS = {'(': '()', ')': '()', 'b': '()', '[': '[]', ']': '[]', '{': '{}', '}': '{}', 'B': '{}', '<': '<>', '>': '<>'}
FAR = 10 ** 9
VISUAL = ('visual', 'vline', 'vblock')
JUMPS = {'gg', 'G', '%', '{', '}', 'n', 'N', '*', '#', "'", '`', 'H', 'M', 'L'}        # Ctrl+O goes back

HELP = '''Vim mode — what works

Modes        i I a A o O s S C   insert     v V Ctrl+V   visual: characters, lines, block (I and A type on every line)     gv   last selection
Motions      h j k l  w b e ge  W B E  0 ^ $  gg G  { }  %  H M L  f F t T ; ,  n N  * #  '<mark>  `<mark>
Operators    d c y  > < =  gu gU g~  gc (comment)    with a motion or a text object; doubled = whole line (dd, yy, gcc)
Text objects iw aw iW aW  i" a" i' i`  i( i[ i{ i<  (a… includes the brackets)  ip ap  it at
Editing      x X r J ~ D Y p P  u Ctrl+R  .  counts everywhere (3dw, d2j)
Registers    "a … "z, "A appends, "0 last yank, "_ nothing; the unnamed one is the clipboard of the IDE
Macros       qa … q records, @a plays, @@ again      Marks   ma, 'a
View         Ctrl+D/U  Ctrl+F/B  Ctrl+E/Y  zz zt zb  zo zc za zR zM
IDE          gd declaration   K documentation   gt gT tabs   Ctrl+O back   ZZ save and close   ZQ close
Commands     :w :w! :q :q! :wq :x :wa :qa :wqa  :e file  :42  :s/a/b/g  :%s/a/b/g  :'<,'>s…  :5,9d  :5,9y  :noh  :sp :bn :bp
             / and ? search. Patterns are Python regular expressions; \\< and \\> also match word borders.

All letters work in the Russian keyboard layout too. Menus, F-keys and Alt/Ctrl shortcuts stay as they are.'''


class NeedMore(Exception):
    """The command is not complete yet."""


class Invalid(Exception):
    """No such command, or the motion is impossible here."""


class Keys:
    def __init__(self, keys):
        self.keys, self.i = keys, 0

    def next(self):
        if self.i >= len(self.keys):
            raise NeedMore
        self.i += 1
        return self.keys[self.i - 1]

    def peek(self):
        if self.i >= len(self.keys):
            raise NeedMore
        return self.keys[self.i]

    def count(self):
        """A number before a command (0 alone is a motion); None when there is none."""
        n = ''
        while self.peek() in DIGITS and (n or self.peek() != '0'):
            n += self.next()
        return to_int(n, None, 99999)


def char_class(c, big):
    return 0 if c.isspace() else 1 if big or c.isalnum() or c == '_' else 2


class CommandLine(Popup):
    """The : and / line at the bottom of the screen."""

    def __init__(self, vim, prompt, text=''):
        self.vim, self.prompt = vim, prompt
        self.edit = LineEdit(text)
        self.history = vim.history.setdefault('/' if prompt in '/?' else ':', [])
        self.hpos = len(self.history)

    def key(self, app, k):
        if k == 'Esc' or (k in ('Backspace', 'C-h') and not self.edit.text):
            self.done = True
        elif k == 'Enter':
            self.done = True
            text = self.edit.text
            if text and (not self.history or self.history[-1] != text):
                self.history.append(text)
            self.vim.submit(self.prompt, text)
        elif k in ('Up', 'Down'):
            self.hpos = max(0, min(len(self.history), self.hpos + (1 if k == 'Down' else -1)))
            self.edit.set(self.history[self.hpos] if self.hpos < len(self.history) else '')
        else:
            self.edit.key(k)
        return True

    def draw(self, app):
        a = app.theme.attr('bright', 'status_bg')
        app.put(app.H - 1, 0, self.prompt + ' ' * app.W, a)
        return app.H - 1, self.edit.draw(app, app.H - 1, 1, app.W - 2, a)


class Vim:
    def __init__(self, app):
        self.app = app
        self.mode = 'normal'             # normal, insert, visual, vline, vblock
        self.block_text = None           # text copied as a block
        self.b = None
        self.pending = []
        self.start = None                # where the visual selection began
        self.want = None                 # display column for j and k
        self.last_find = None            # (f/F/t/T, char)
        self.search = None               # (regex, direction)
        self.registers = {}
        self.history = {}
        self.last_visual = None
        self.repeatable = None           # what '.' does
        self.replaying = False
        self.session = None              # insert mode: how it began
        self.recording = None            # (register, keys)
        self.macros = {}
        self.last_macro = None
        self.depth = 0
        self.failed = False              # the last command was impossible: stops a macro
        self.own_undo = False            # the command arranged its own undo steps
        self.insert_count = 1
        self.block_rows, self.block_home = (), None
        self.seen = None                 # caret, selection and text as Vim left them

    # ---------------------------------------------------------------- keys
    def attach(self):
        """Follow tab switches and selections made with the mouse or Shift+arrows."""
        b = self.app.buf
        if b is not self.b:
            if self.b is not None and self.session:
                self.leave_insert()
            self.b, self.mode, self.pending, self.start = b, 'normal', [], None
        if self.mode in VISUAL and self.seen != (b.row, b.col, b.anchor, b.version):
            if self.mode == 'vblock':
                b.carets = []
            self.mode, self.start, b.linewise = 'normal', None, False         # a click, Shift+arrows or an IDE action
        if self.mode == 'normal' and b.sel():
            lo, hi = b.sel()
            forward = b.anchor == lo
            end = (hi[0], hi[1] - 1) if hi[1] else (hi[0] - 1, max(0, len(b.lines[hi[0] - 1]) - 1))
            self.mode, self.start = 'visual', lo if forward else end
            if forward:
                b.row, b.col = end

    def key(self, k):
        """True when Vim used the key."""
        if not isinstance(k, str) or k in ('FocusIn', 'FocusOut', 'Resize'):
            return False
        self.attach()
        b = self.b
        if self.mode == 'insert':
            if k in ('Esc', 'C-c') and not (k == 'C-c' and b.sel()):
                self.app.completion = None
                self.leave_insert()
                return True
            if k == 'C-w':
                b.delete_word_left()
                return True
            return False
        if editorx.carets(b) and self.mode != 'vblock':   # several carets: plain editing
            return False
        if k == 'Esc':
            if self.pending or self.mode != 'normal':
                self.pending = []
                self.leave_visual()
                return True
            return False
        if self.pending and self.pending[-1] in ('f', 'F', 't', 'T', 'r') and self.pending[-2:-1] != ['"']:
            k = {'Enter': '\n', 'Tab': '\t'}.get(k, k)        # this key is the character to find or to put
            if len(k) > 1:
                self.pending = []
                return True
        else:
            k = NAMED.get(k, k)
            if len(k) > 1 and k not in CTRL_KEYS and k not in ('BS', 'SP', 'Tab'):
                self.pending = []
                return False
            k = RU_KEYS.get(k, k)
        self.pending.append(k)
        self.app.follow_caret = True
        self.run()
        return True

    def run(self):
        keys = list(self.pending)
        b = self.b
        before = b.version
        try:
            action = self.parse(Keys(keys))
        except NeedMore:
            return
        except Invalid:
            self.pending = []
            self.failed = True
            return
        self.pending = []
        self.own_undo = False
        self.insert_count = 1
        self.block_home = None           # the caret returns to where I or A began
        self.block_rows = ()             # the lines that repeat the inserted text, with their columns
        visual = self.mode in VISUAL
        shape = self.visual_shape() if visual else None
        base = self.undo_base()
        try:
            action()
        except Invalid:
            self.failed = True
        if self.app.buf is not b:
            return
        if self.mode == 'insert':
            if self.session is None:
                self.begin_insert(base, keys, shape)
        else:
            if b.version != before and not self.own_undo:
                self.one_undo_step(base)
                if not self.replaying:
                    self.repeatable = (keys, None, shape)
            self.settle()

    def settle(self):
        """The caret stands on a character; the selection includes it."""
        b = self.b
        b.clamp()
        if self.mode == 'normal':
            b.col = min(b.col, max(0, len(b.lines[b.row]) - 1))
        elif self.mode in VISUAL:
            b.linewise = self.mode == 'vline'
            b.col = min(b.col, max(0, len(b.lines[b.row]) - 1))
            cur = (b.row, b.col)
            r, c = self.start
            c = min(c, len(b.lines[r]))
            if self.mode == 'vblock':
                return self.show_block()
            b.anchor = (r, c) if cur >= (r, c) else (r, min(c + 1, len(b.lines[r])))
        while editorx.hidden_by(b, b.row) is not None:
            editorx.expand(b, b.row)
        self.seen = (b.row, b.col, b.anchor, b.version)

    def undo_base(self):
        """The undo stack and the text before a command; the caret goes back to where the command began."""
        b = self.b
        row, col = min(self.start, (b.row, b.col)) if self.start else (b.row, b.col)
        return list(b.undo_stack), (list(b.lines), row, col, None, b.change_id)

    def one_undo_step(self, base):
        b = self.b
        b.undo_stack = base[0] + [base[1]]
        b.last_kind = None
        del b.redo_stack[:]

    # ---------------------------------------------------------------- insert mode
    def begin_insert(self, base, keys, shape=None):
        b = self.b
        b.anchor = None
        b.linewise = False
        line = b.lines[b.row]
        self.session = {'base': base, 'keys': keys, 'shape': shape, 'version': base[1][4], 'count': self.insert_count, 'block': self.block_rows,
                        'home': self.block_home,
                        'before': b.lines[:b.row] + [line[:b.col]], 'after': [line[b.col:]] + b.lines[b.row + 1:]}

    def inserted(self):
        """Text typed since insert mode began, or None when the text around it changed too."""
        b, s = self.b, self.session
        pre, post = s['before'], s['after']
        n = len(b.lines) - len(pre) - len(post) + 2
        if n < 1 or b.lines[:len(pre) - 1] != pre[:-1] or b.lines[len(b.lines) - len(post) + 1:] != post[1:]:
            return None
        text = '\n'.join(b.lines[len(pre) - 1:len(pre) - 1 + n])
        if len(text) < len(pre[-1]) + len(post[0]) or not text.startswith(pre[-1]) or not text.endswith(post[0]):
            return None
        return text[len(pre[-1]):len(text) - len(post[0])]

    def leave_insert(self):
        b, s = self.b, self.session
        self.session = None
        self.mode = 'normal'
        if b is None:
            return
        b.anchor = None
        if s:
            block = s['block']
            self.session = s
            text = self.inserted()
            self.session = None
            if s['count'] > 1 and text and not self.replaying:
                self.insert_again(s, text, s['count'] - 1)
            if block and text and '\n' not in text:
                for r, v in block:                        # the other lines of a block get the same text
                    line = b.lines[r]
                    line += ' ' * (v - vcol(line, len(line)))
                    c = col_from_vcol(line, v)
                    b.lines[r] = line[:c] + text + line[c:]
                b.changed(min(r for r, _ in block))
            if b.change_id != s['version']:
                self.one_undo_step(s['base'])
            if not self.replaying:
                self.repeatable = (s['keys'], text, s['shape'])
        if s and s['home']:
            b.row, b.col = s['home']
        elif b.col > 0:
            b.col -= 1
        self.settle()

    def insert_again(self, session, text, n):
        """5ix: the text five times; 5ox: five new lines."""
        line = session['keys'][-1] in ('o', 'O')
        self.b.insert((('\n' + session['before'][-1] if line else '') + text) * n)

    def insert_mode(self, count=1):
        self.mode = 'insert'
        self.b.anchor = None
        self.insert_count = count

    def repeat(self, count):
        if not self.repeatable:
            return
        keys, text, shape = self.repeatable
        b = self.b
        if count:                                        # 3. replaces the old count
            q = Keys(keys)
            try:
                q.count()
            except NeedMore:
                pass
            keys = list(str(count)) + keys[q.i:]
        base = self.undo_base()
        self.replaying = True
        try:
            if shape:
                kind, rows, cols = shape
                self.mode, self.start = kind, (b.row, b.col)
                r = min(b.row + rows, len(b.lines) - 1)
                b.row, b.col = r, (b.col + min(cols, 9999) if rows == 0 or kind == 'vblock' else cols)
                self.want = FAR if cols == FAR else None
                self.settle()
            self.pending = list(keys)
            self.run()
            if self.mode == 'insert':
                if text:
                    b.insert(text)
                    self.insert_again(self.session, text, self.session['count'] - 1)
                self.leave_insert()
        finally:
            self.replaying = False
            self.own_undo = True
        if b.change_id != base[1][4]:
            self.one_undo_step(base)

    # ---------------------------------------------------------------- visual mode
    def visual_shape(self):
        b = self.b
        a, z = sorted([self.start, (b.row, b.col)])
        if self.mode == 'vblock':
            c1, c2 = self.block_columns()
            return self.mode, z[0] - a[0], FAR if c2 == FAR else c2 - c1
        return self.mode, z[0] - a[0], (z[1] - a[1] if z[0] == a[0] else z[1])

    def leave_visual(self):
        b = self.b
        if self.mode in VISUAL:
            self.last_visual = (self.mode, self.start, (b.row, b.col))
        if self.mode == 'vblock':
            b.carets = []
        self.mode, self.start = 'normal', None
        b.anchor, b.linewise = None, False
        self.settle()

    def enter_visual(self, mode):
        b = self.b
        if self.mode == mode:
            return self.leave_visual()
        if self.mode == 'vblock':
            b.carets = []
        if self.mode == 'normal':
            self.start = (b.row, b.col)
        self.mode = mode

    # ---------------------------------------------------------------- parser: keys -> function to run
    def parse(self, q):
        reg = None
        if q.peek() == '"':
            q.next()
            reg = q.next()
        count = q.count()
        if q.peek() == '"' and reg is None:
            q.next()
            reg = q.next()
        k = q.next()
        if k in ('g', 'z', 'Z'):
            k += q.next()
        n = count or 1
        b = self.b
        visual = self.mode in VISUAL

        if self.mode == 'vblock':
            action = self.parse_block(k, reg, n, q)
            if action:
                return action
        elif visual:
            if k in ('i', 'a'):
                obj = q.next()
                return lambda: self.select_object(k, obj, n)
            alias = {'x': 'd', 'X': 'd', 's': 'c', 'S': 'c', 'C': 'c', 'R': 'c', 'D': 'd', 'Y': 'y', 'u': 'gu', 'U': 'gU', '~': 'g~'}
            op = alias.get(k, k)
            if op in OPERATORS:
                return lambda: self.visual_op(op, reg, n, lines=k in 'XSCRDY')
            if k in 'pP':
                return lambda: self.visual_put(reg)
            if k == 'J':
                return lambda: self.visual_join()
            if k == 'o':
                return self.swap_ends
            if k == 'r':
                ch = q.next()
                return lambda: self.visual_replace(ch)
            if k == ':':
                return lambda: self.command_line(':', "'<,'>")
        if not visual and k in OPERATORS:
            return self.parse_operator(k, reg, count, q)

        simple = {
            'v': lambda: self.enter_visual('visual'), 'V': lambda: self.enter_visual('vline'), 'C-v': lambda: self.enter_visual('vblock'),
            'gv': self.reselect,
            ':': lambda: self.command_line(':'), '/': lambda: self.command_line('/'), '?': lambda: self.command_line('?'),
            'u': lambda: self.undo(b.undo, n), 'C-r': lambda: self.undo(b.redo, n), '.': lambda: self.repeat(count),
            'i': lambda: self.insert_mode(n), 'a': lambda: self.insert_at(b.col + (1 if b.lines[b.row] else 0), n),
            'I': lambda: self.insert_at(self.indent(b.row), n), 'gi': lambda: self.insert_mode(n), 'A': lambda: self.insert_at(len(b.lines[b.row]), n),
            'o': lambda: self.open_line(1, n), 'O': lambda: self.open_line(0, n),
            'x': lambda: self.delete_chars(b.col, b.col + n, reg), 'X': lambda: self.delete_chars(b.col - n, b.col, reg),
            's': lambda: self.delete_chars(b.col, b.col + n, reg, 'c'),
            'S': lambda: self.operate_lines('c', n, reg),
            'D': lambda: self.to_line_end('d', n, reg), 'C': lambda: self.to_line_end('c', n, reg),
            'Y': lambda: self.operate_lines('y', n, reg),
            'J': lambda: self.join(n), '~': lambda: self.toggle_case(n), 'p': lambda: self.put(reg, n, True), 'P': lambda: self.put(reg, n, False),
            'zz': lambda: self.scroll_to('zz'), 'zt': lambda: self.scroll_to('zt'), 'zb': lambda: self.scroll_to('zb'),
            'zc': lambda: editorx.collapse(b, b.row), 'zo': lambda: editorx.expand(b, b.row), 'za': lambda: self.app.fold_toggle(b.row),
            'zM': lambda: editorx.collapse_all(b), 'zR': lambda: editorx.expand_all(b),
            'gd': self.app.goto_declaration, 'K': self.app.quick_doc,
            'gt': lambda: self.app.switch_tab(self.app.cur + 1), 'gT': lambda: self.app.switch_tab(self.app.cur - 1),
            'ZZ': lambda: self.ex('x'), 'ZQ': lambda: self.ex('q!'), 'C-o': self.app.nav_go_back, 'Tab': self.app.nav_go_forward,
            'C-d': lambda: self.scroll_page(0.5, n), 'C-u': lambda: self.scroll_page(-0.5, n),
            'C-f': lambda: self.scroll_page(1, n), 'C-b': lambda: self.scroll_page(-1, n),
            'C-e': lambda: self.scroll_view(n), 'C-y': lambda: self.scroll_view(-n),
        }
        if k in simple and not (visual and k in ('i', 'a', 'I', 'A', 'o', 'O', 'p', 'P', 'x', 's', 'gi')):
            return simple[k]
        if k == 'r':
            ch = q.next()
            return lambda: self.replace_char(ch, n)
        if k == 'm':
            name = q.next()
            return lambda: self.marks().__setitem__(name, (b.row, b.col))
        if k == 'q':
            if self.recording is not None:
                return self.stop_recording
            name = q.next()
            return lambda: self.start_recording(name)
        if k == '@':
            name = q.next()
            return lambda: self.play(name, n)
        return self.parse_motion(k, count, q, lambda pos, kind: self.go(pos, k in JUMPS))

    def parse_operator(self, op, reg, count, q):
        b = self.b
        c2 = q.count()
        n = (count or 1) * (c2 or 1)
        given = count or c2
        k = q.next()
        if k in ('g', 'z'):
            k += q.next()
        if k in (op, op[-1]):                             # dd, gcc, gUU, gUgU
            return lambda: self.operate_lines(op, n, reg)
        if k in ('i', 'a'):
            obj = q.next()

            def on_object():
                lo, hi, kind = self.text_object(k, obj, n)
                self.operate(op, lo, hi, kind, reg)
            return on_object

        def apply(pos, kind):
            lo, hi = (b.row, b.col), pos
            if hi < lo:
                lo, hi = hi, lo
            if k in ('w', 'W') and hi[0] > lo[0] and not b.lines[hi[0]][:hi[1]].strip():
                r = hi[0] - 1                             # the last word of a line: its line break stays
                while r > lo[0] and not b.lines[r].strip() and b.lines[lo[0]][lo[1]:].strip() and n == 1:
                    r -= 1
                hi = (r, len(b.lines[r]))
            elif kind == 'excl' and hi[1] == 0 and hi[0] > lo[0]:
                hi = (hi[0] - 1, len(b.lines[hi[0] - 1]))
                if lo[1] <= self.indent(lo[0]):
                    kind = 'line'
            self.operate(op, lo, hi, self.whole_lines(op, lo, hi, kind), reg)
        if op == 'c' and k in ('w', 'W') and b.lines[b.row][b.col:b.col + 1].strip():
            return lambda: apply(self.word_end(b.row, b.col, k == 'W', n, stay=True), 'incl')      # cw works like ce
        return self.parse_motion(k, n if given else None, q, apply)

    def parse_motion(self, k, count, q, then):
        """k and the keys it needs -> function computing the target and passing it to then(position, kind)."""
        arg = None
        if k in ('f', 'F', 't', 'T', "'", '`'):
            arg = q.next()
            if len(arg) > 1:
                raise Invalid
        elif k not in self.MOTIONS:
            raise Invalid

        def move():
            pos, kind = self.motion(k, count, arg)
            if k not in ('j', 'k'):
                self.want = FAR if k == '$' else None
            then(pos, kind)
        return move

    MOTIONS = {'h', 'l', 'j', 'k', 'BS', 'SP', '0', '^', '$', '_', '+', '-', '|', 'w', 'W', 'b', 'B', 'e', 'E', 'ge', 'gE', 'gg', 'G', '{', '}', '%',
               'n', 'N', '*', '#', 'H', 'M', 'L', ';', ','}

    # ---------------------------------------------------------------- motions
    def indent(self, row):
        line = self.b.lines[row]
        return len(line) - len(line.lstrip())

    def go(self, pos, jump=True):
        b = self.b
        if jump and self.mode == 'normal' and pos[0] != b.row and b.path:
            self.app.nav_push()
        b.row, b.col = pos

    def motion(self, k, count, arg=None):
        b = self.b
        lines, r, c = b.lines, b.row, b.col
        n = count or 1
        last = len(lines) - 1
        if k == 'h':
            if c == 0:
                raise Invalid
            return (r, max(0, c - n)), 'excl'
        if k == 'l':
            return (r, min(len(lines[r]), c + n)), 'excl'
        if k in ('BS', 'SP'):
            for _ in range(n):
                if k == 'BS':
                    r, c = (r, c - 1) if c else (r - 1, max(0, len(lines[r - 1]) - 1)) if r else (0, 0)
                else:
                    r, c = (r, c + 1) if c + 1 < len(lines[r]) else (r + 1, 0) if r < last else (r, len(lines[r]))
            return (r, c), 'excl'
        if k in ('j', 'k'):
            if self.want is None:
                self.want = vcol(lines[r], c)
            t = r
            for _ in range(n):
                if k == 'j':
                    e = editorx.folds(b).get(t, t)
                    t2 = e + 1
                else:
                    t2 = editorx.prev_visible(b, t) if editorx.folds(b) else t - 1
                if not 0 <= t2 <= last:
                    break
                t = t2
            if t == r:
                raise Invalid
            return (t, len(lines[t]) if self.want == FAR else col_from_vcol(lines[t], self.want)), 'line'
        if k == '0':
            return (r, 0), 'excl'
        if k == '^':
            return (r, self.indent(r)), 'excl'
        if k == '$':
            t = min(last, r + n - 1)
            return (t, max(0, len(lines[t]) - 1)), 'incl' if lines[t] else 'excl'
        if k == '|':
            return (r, min(n - 1, max(0, len(lines[r]) - 1))), 'excl'
        if k in ('+', '-', '_'):
            t = r + (n if k == '+' else -n if k == '-' else n - 1)
            if not 0 <= t <= last:
                raise Invalid
            return (t, self.indent(t)), 'line'
        if k in ('gg', 'G'):
            t = min(last, count - 1) if count else 0 if k == 'gg' else last
            return (t, self.indent(t)), 'line'
        if k in ('H', 'M', 'L'):
            rows = editorx.visible_rows(b, b.top, self.app.text_rect[2] or 20)
            t = rows[min(n, len(rows)) - 1] if k == 'H' else rows[-min(n, len(rows))] if k == 'L' else rows[len(rows) // 2]
            return (t, self.indent(t)), 'line'
        if k in ('w', 'W'):
            for _ in range(n):
                r, c = self.word_start(r, c, k == 'W')
            return (r, c), 'excl'
        if k in ('b', 'B'):
            for _ in range(n):
                r, c = self.word_back(r, c, k == 'B')
            return (r, c), 'excl'
        if k in ('e', 'E'):
            return self.word_end(r, c, k == 'E', n), 'incl'
        if k in ('ge', 'gE'):
            for _ in range(n):
                r, c = self.word_end_back(r, c, k == 'gE')
            return (r, c), 'incl'
        if k in ('{', '}'):
            d = 1 if k == '}' else -1
            for i in range(n):
                if r == (last if d > 0 else 0) and (i or c in (0, len(lines[r])) if d < 0 else i or c >= len(lines[r]) - 1):
                    raise Invalid
                while 0 <= r + d <= last and not lines[r]:
                    r += d
                while 0 <= r + d <= last and lines[r]:
                    r += d
            return (r, len(lines[r]) if r == last and d > 0 else 0), 'excl'
        if k == '%':
            if count:
                t = min(last, max(0, (count * len(lines) + 99) // 100 - 1))
                return (t, self.indent(t)), 'line'
            return self.matching(r, c), 'incl'
        if k in ('f', 'F', 't', 'T'):
            self.last_find = (k, arg)
            return self.find_char(k, arg, n, False)
        if k in (';', ','):
            if not self.last_find:
                raise Invalid
            f, ch = self.last_find
            return self.find_char(f if k == ';' else f.swapcase(), ch, n, True)
        if k in ("'", '`'):
            pos = {'<': self.last_visual and min(self.last_visual[1:]), '>': self.last_visual and max(self.last_visual[1:])}.get(arg) or \
                self.marks().get(arg)
            if not pos:
                self.app.status('No mark %s' % arg, error=True)
                raise Invalid
            t = min(pos[0], last)
            return ((t, self.indent(t)), 'line') if k == "'" else ((t, min(pos[1], len(lines[t]))), 'excl')
        if k in ('*', '#'):
            m = next((m for m in re.finditer(r'\w+', lines[r]) if m.end() > c), None)
            if not m:
                raise Invalid
            self.set_search(r'\b%s\b' % re.escape(m.group()), 1 if k == '*' else -1)
            c = m.start()
            k = 'n'
        if k in ('n', 'N'):
            if not self.search:
                raise Invalid
            rx, d = self.search
            return self.find_match(rx, d if k == 'n' else -d, r, c, n), 'excl'
        raise Invalid

    def marks(self):
        if not hasattr(self.b, 'vim_marks'):
            self.b.vim_marks = {}
        return self.b.vim_marks

    def word_start(self, r, c, big):
        lines = self.b.lines
        line = lines[r]
        if c < len(line):
            k = char_class(line[c], big)
            while c < len(line) and k and char_class(line[c], big) == k:
                c += 1
        while True:
            while c < len(line) and line[c].isspace():
                c += 1
            if c < len(line):
                return r, c
            if r == len(lines) - 1:
                return r, len(line)
            r, c = r + 1, 0
            line = lines[r]
            if not line:                                  # an empty line counts as a word
                return r, 0

    def word_back(self, r, c, big):
        lines = self.b.lines
        while True:
            line = lines[r]
            while c > 0 and line[c - 1].isspace():
                c -= 1
            if c > 0:
                k = char_class(line[c - 1], big)
                while c > 0 and char_class(line[c - 1], big) == k:
                    c -= 1
                return r, c
            if r == 0:
                return 0, 0
            r -= 1
            c = len(lines[r])
            if c == 0:
                return r, 0

    def word_end(self, r, c, big, n, stay=False):
        """stay: an end under the caret counts (cw on the last letter of a word)."""
        lines = self.b.lines
        for i in range(n):
            if not (stay and i == 0):
                c += 1
            while c >= len(lines[r]) or lines[r][c].isspace():
                if c >= len(lines[r]):
                    if r == len(lines) - 1:
                        return r, max(0, len(lines[r]) - 1)
                    r, c = r + 1, 0
                else:
                    c += 1
            k = char_class(lines[r][c], big)
            while c + 1 < len(lines[r]) and char_class(lines[r][c + 1], big) == k:
                c += 1
        return r, c

    def word_end_back(self, r, c, big):
        lines = self.b.lines
        line = lines[r]
        if c < len(line):
            k = char_class(line[c], big)
            while c >= 0 and k and char_class(line[c], big) == k:
                c -= 1
        else:
            c = len(line) - 1
        while True:
            while c >= 0 and lines[r][c].isspace():
                c -= 1
            if c >= 0:
                return r, c
            if r == 0:
                return 0, 0
            r -= 1
            c = len(lines[r]) - 1
            if c < 0:
                return r, 0

    def find_char(self, k, ch, n, again):
        b = self.b
        line, c = b.lines[b.row], b.col
        if k in 'ft':
            i = c + (1 if again and k == 't' and line[c + 1:c + 2] == ch and n == 1 else 0)
            for _ in range(n):
                i = line.find(ch, i + 1)
                if i < 0:
                    raise Invalid
            return (b.row, i - (k == 't')), 'incl'
        i = c - (1 if again and k == 'T' and c > 0 and line[c - 1] == ch and n == 1 else 0)
        for _ in range(n):
            i = line.rfind(ch, 0, max(0, i))
            if i < 0:
                raise Invalid
        return (b.row, i + (k == 'T')), 'excl'

    def matching(self, r, c):
        lines = self.b.lines
        while c < len(lines[r]) and lines[r][c] not in '()[]{}':
            c += 1
        if c >= len(lines[r]):
            raise Invalid
        ch = lines[r][c]
        other = dict(zip('()[]{}', ')(][}{'))[ch]
        pos = self.scan(r, c, ch, other, 1 if ch in '([{' else -1)
        if not pos:
            raise Invalid
        return pos

    def scan(self, r, c, same, other, d):
        """Position of the bracket other that closes the one at (r, c)."""
        lines = self.b.lines
        depth = 0
        while 0 <= r < len(lines):
            line = lines[r]
            while 0 <= c < len(line):
                if line[c] == same:
                    depth += 1
                elif line[c] == other:
                    depth -= 1
                    if depth == 0:
                        return r, c
                c += d
            r += d
            if 0 <= r < len(lines):
                c = 0 if d > 0 else len(lines[r]) - 1
        return None

    # ---------------------------------------------------------------- search
    def set_search(self, pattern, d):
        pat = pattern.replace('\\<', r'\b').replace('\\>', r'\b')
        flags = 0 if re.search(r'(?<!\\)[A-Z]', pat) else re.I       # smartcase
        try:
            self.search = (user_regex(pat, flags), d)
        except re.error as e:
            self.app.status('Bad pattern: %s' % e, error=True)
            raise Invalid
        from .app import FindBar
        fb = self.app.findbar = FindBar(text=pat)               # highlights every match until Esc or :noh
        fb.find.selected = False
        fb.regex, fb.case = True, not flags

    def find_match(self, rx, d, r, c, n=1):
        lines = self.b.lines
        for _ in range(n):
            for i in range(len(lines) + 1):
                row = (r + d * i) % len(lines)
                try:
                    with time_limit():
                        cols = [m.start() for m in rx.finditer(lines[row]) if m.end() > m.start()]
                except re.error as e:
                    self.app.status('Bad pattern: %s' % e, error=True)
                    raise Invalid
                if i == 0:
                    cols = [x for x in cols if (x > c if d > 0 else x < c)]
                if cols:
                    r, c = row, cols[0 if d > 0 else -1]
                    break
            else:
                self.app.status('Pattern not found: %s' % rx.pattern, error=True)
                raise Invalid
        return r, c

    # ---------------------------------------------------------------- text objects
    def text_object(self, ia, obj, n=1):
        """-> (start, end, kind) around the caret."""
        b = self.b
        r, c = b.row, b.col
        line = b.lines[r]
        around = ia == 'a'
        if obj in ('w', 'W'):
            if not line:
                return (r, 0), (r, 0), 'excl'
            big = obj == 'W'
            c = min(c, len(line) - 1)
            k = char_class(line[c], big)
            s = e = c
            while s > 0 and char_class(line[s - 1], big) == k:
                s -= 1
            for i in range(n):
                if i:
                    e = min(e + 1, len(line) - 1)
                k = char_class(line[e], big)
                while e + 1 < len(line) and char_class(line[e + 1], big) == k:
                    e += 1
                if around:
                    e2 = e
                    while e2 + 1 < len(line) and (line[e2 + 1].isspace() if k else char_class(line[e2 + 1], big) == char_class(line[e + 1], big)):
                        e2 += 1
                    if e2 == e and k:                     # no space after the word: take the one before
                        while s > 0 and line[s - 1].isspace() and line[:s].strip():
                            s -= 1
                    e = e2
            return (r, s), (r, e), 'incl'
        if obj in ('"', "'", '`'):
            q = [i for i, ch in enumerate(line) if ch == obj and (len(line[:i]) - len(line[:i].rstrip('\\'))) % 2 == 0]
            pair = next(((x, y) for x, y in zip(q[::2], q[1::2]) if y >= c), None)
            if not pair:
                raise Invalid
            s, e = pair
            if not around:
                return (r, s + 1), (r, e), 'excl'
            e += 1
            while e < len(line) and line[e].isspace():
                e += 1
            return (r, s), (r, e), 'excl'
        if obj in PAIR_OBJECTS:
            o, cl = PAIR_OBJECTS[obj]
            if c < len(line) and line[c] == o:
                start = (r, c)
            else:
                start = self.opening(r, c, o, cl)
            for _ in range(n - 1):
                start = start and self.opening(start[0], start[1], o, cl)
            end = start and self.scan(start[0], start[1], o, cl, 1)
            if not end:
                raise Invalid
            if around:
                return start, end, 'incl'
            s = (start[0], start[1] + 1)
            if end[0] > start[0] and s[1] >= len(b.lines[s[0]]) and not b.lines[end[0]][:end[1]].strip():
                if end[0] - start[0] > 1:                 # the lines between the brackets
                    return (start[0] + 1, 0), (end[0] - 1, 0), 'line'
            return s, end, 'excl'
        if obj == 'p':
            blank = not line.strip()
            s = e = r
            while s > 0 and (not b.lines[s - 1].strip()) == blank:
                s -= 1
            while e + 1 < len(b.lines) and (not b.lines[e + 1].strip()) == blank:
                e += 1
            if around:
                e2 = e
                while e2 + 1 < len(b.lines) and (not b.lines[e2 + 1].strip()) != blank:
                    e2 += 1
                if e2 == e:
                    while s > 0 and (not b.lines[s - 1].strip()) != blank:
                        s -= 1
                e = e2
            return (s, 0), (e, 0), 'line'
        if obj == 't':
            return self.tag_object(around)
        raise Invalid

    def opening(self, r, c, o, cl):
        """The unclosed o before (r, c)."""
        depth = 0
        c -= 1
        while r >= 0:
            line = self.b.lines[r]
            while c >= 0:
                if c < len(line):
                    if line[c] == cl:
                        depth += 1
                    elif line[c] == o:
                        if depth == 0:
                            return r, c
                        depth -= 1
                c -= 1
            r -= 1
            c = len(self.b.lines[r]) - 1 if r >= 0 else -1
        return None

    def tag_object(self, around):
        b = self.b
        text = b.text()
        off = sum(len(l) + 1 for l in b.lines[:b.row]) + b.col
        stack, best = [], None
        for m in re.finditer(r'<(/?)([^\W\d][\w:.-]*)(?:"[^"]*"|\'[^\']*\'|[^<>"\'])*?(/?)>', text):
            if m.group(3):
                continue
            if not m.group(1):
                stack.append(m)
                continue
            while stack:
                o = stack.pop()
                if o.group(2) == m.group(2):
                    if o.start() <= off < m.end():
                        best = (o, m)
                    break
            if best:
                break
        if not best:
            raise Invalid
        s, e = (best[0].start(), best[1].end()) if around else (best[0].end(), best[1].start())

        def pos(i):
            return text.count('\n', 0, i), i - (text.rfind('\n', 0, i) + 1)
        return pos(s), pos(e), 'excl'

    # ---------------------------------------------------------------- operators
    def operate(self, op, lo, hi, kind, reg=None):
        """Apply an operator to the text between lo and hi ('incl', 'excl' or whole lines)."""
        b = self.b
        last = len(b.lines) - 1
        if kind == 'line':
            r1, r2 = lo[0], min(hi[0], last)
        else:
            if kind == 'incl':
                hi = (hi[0], hi[1] + 1)
            hi = (hi[0], min(hi[1], len(b.lines[hi[0]])))
            r1, r2 = lo[0], hi[0]
        if kind != 'line' and lo == hi:                   # nothing there (an empty line)
            if op == 'c':
                b.row, b.col = lo
                self.insert_mode()
            if op in ('d', 'c', 'y'):
                return
        if op in ('d', 'c', 'y'):
            text = '\n'.join(b.lines[r1:r2 + 1]) + '\n' if kind == 'line' else b.get_range(lo, hi)
            self.store(reg, text, kind == 'line', op == 'y')
        if op == 'y':
            if kind != 'line':
                b.row, b.col = lo
            elif r1 < b.row:
                b.row = r1
            return
        if op in ('d', 'c'):
            if kind != 'line':
                b.delete_range(lo, hi)
            elif op == 'c':
                ind = b.lines[r1][:self.indent(r1)]
                b.lines[r1:r2 + 1] = [ind]
                b.row, b.col = r1, len(ind)
                b.changed(r1)
            else:
                b.lines[r1:r2 + 1] = []
                if not b.lines:
                    b.lines = ['']
                b.row = min(r1, len(b.lines) - 1)
                b.col = self.indent(b.row)
                b.changed(r1)
            if op == 'c':
                self.insert_mode()
            return
        if op in ('gu', 'gU', 'g~'):
            fn = {'gu': str.lower, 'gU': str.upper, 'g~': str.swapcase}[op]
            for r in range(r1, r2 + 1):
                line = b.lines[r]
                s = lo[1] if kind != 'line' and r == r1 else 0
                e = hi[1] if kind != 'line' and r == r2 else len(line)
                b.lines[r] = line[:s] + fn(line[s:e]) + line[e:]
            b.changed(r1)
            b.row, b.col = lo
            return
        col = b.col
        if op == '=':
            if b.lang != 'python' and (b.lang or b.syntax in ('css', 'scss')):
                for r in range(r1, r2 + 1):
                    b.reindent_line(r) if b.lines[r].strip() else b.replace_line(r, '')
        else:
            b.linewise = False
            b.anchor = (r1, 0)
            b.row, b.col = r2, len(b.lines[r2])
            if op == 'gc':
                b.toggle_comment()
            else:
                b.indent_lines(1 if op == '>' else -1)
        b.anchor = None
        b.row = r1
        b.col = self.indent(r1) if op != 'gc' else min(col, len(b.lines[r1]))

    def operate_lines(self, op, n, reg):
        b = self.b
        if n > 1 and b.row == len(b.lines) - 1:
            raise Invalid
        self.operate(op, (b.row, self.indent(b.row)), (b.row + n - 1, 0), 'line', reg)

    def whole_lines(self, op, lo, hi, kind):
        """d over several lines with only blanks before and after it deletes the lines."""
        lines = self.b.lines
        if op == 'd' and kind != 'line' and hi[0] > lo[0] and not lines[lo[0]][:lo[1]].strip() and \
                not lines[hi[0]][hi[1] + (kind == 'incl'):].strip():
            return 'line'
        return kind

    def selection(self):
        b = self.b
        a, z = sorted([self.start, (b.row, b.col)])
        if self.mode == 'visual' and not b.lines[z[0]] and z[0] < len(b.lines) - 1:
            return a, (z[0] + 1, 0), 'excl'               # an empty line is selected with its line break
        return a, z, 'line' if self.mode == 'vline' else 'incl'

    def visual_op(self, op, reg, n, lines=False):
        a, z, kind = self.selection()
        self.leave_visual()
        if lines:
            kind = 'line'
        if kind == 'line':
            a = (a[0], 0)
            self.b.row, self.b.col = a
        for _ in range(n if op in '<>' else 1):
            self.operate(op, a, z, kind, reg)

    def visual_put(self, reg):
        text, whole = self.load(reg)
        a, z, kind = self.selection()
        self.leave_visual()
        b = self.b
        if kind == 'line':
            self.store(None, '\n'.join(b.lines[a[0]:z[0] + 1]) + '\n', True)
            b.lines[a[0]:z[0] + 1] = (text[:-1] if text.endswith('\n') else text).split('\n')
            b.row, b.col = a[0], 0
            b.changed(a[0])
        else:
            self.operate('d', a, z, kind, None)
            b.insert('\n' + text if whole else text)
            b.col = max(0, b.col - 1)

    def visual_join(self):
        a, z, kind = self.selection()
        self.leave_visual()
        self.b.row = a[0]
        self.join(max(2, z[0] - a[0] + (kind != 'excl')))

    def visual_replace(self, ch):
        a, z, kind = self.selection()
        self.leave_visual()
        b = self.b
        if ch == '\n':
            return
        for r in range(a[0], z[0] + 1):
            line = b.lines[r]
            s = a[1] if kind != 'line' and r == a[0] else 0
            e = min(z[1] + (kind == 'incl'), len(line)) if kind != 'line' and r == z[0] else len(line)
            b.lines[r] = line[:s] + ch * max(0, e - s) + line[e:]
        b.changed(a[0])
        b.row, b.col = a

    def select_object(self, ia, obj, n):
        lo, hi, kind = self.text_object(ia, obj, n)
        b = self.b
        if kind == 'line':
            self.mode = 'vline'
        elif kind == 'excl':
            if hi == lo:
                raise Invalid
            hi = (hi[0], hi[1] - 1) if hi[1] else (hi[0] - 1, len(b.lines[hi[0] - 1]))
        self.start = lo
        b.row, b.col = hi

    def swap_ends(self):
        b = self.b
        self.start, (b.row, b.col) = (b.row, b.col), self.start

    def reselect(self):
        if self.last_visual:
            b = self.b
            mode, start, end = self.last_visual
            if max(start[0], end[0]) < len(b.lines):
                self.mode, self.start = mode, start
                b.row, b.col = end

    # ---------------------------------------------------------------- visual block
    def block_columns(self):
        """First and last display column of the block; the last is FAR after $."""
        b = self.b
        r, c = self.start
        x, y = vcol(b.lines[r], min(c, len(b.lines[r]))), vcol(b.lines[b.row], b.col)
        return min(x, y), FAR if self.want == FAR else max(x, y)

    def block_ranges(self):
        """[(row, start, end)] of the block; start == end on lines that do not reach it."""
        c1, c2 = self.block_columns()
        res = []
        for r in range(min(self.start[0], self.b.row), max(self.start[0], self.b.row) + 1):
            line = self.b.lines[r]
            s = col_from_vcol(line, c1)
            res.append((r, s, len(line) if c2 == FAR else max(s, min(len(line), col_from_vcol(line, c2) + 1))))
        return res

    def show_block(self):
        b = self.b
        b.linewise = False
        b.carets = []
        for r, s, e in self.block_ranges():
            if r == b.row:
                b.anchor = (r, e if b.col <= s and e > s + 1 else s)
            elif e > s:
                b.carets.append([(r, s), r, e])
        while editorx.hidden_by(b, b.row) is not None:
            editorx.expand(b, b.row)
        self.seen = (b.row, b.col, b.anchor, b.version)

    def parse_block(self, k, reg, n, q):
        if k in ('I', 'A'):
            return lambda: self.block_insert(k)
        if k == 'r':
            ch = q.next()
            return lambda: self.block_change(lambda t: ch * len(t)) if ch != '\n' else None
        case = {'~': str.swapcase, 'g~': str.swapcase, 'u': str.lower, 'gu': str.lower, 'U': str.upper, 'gU': str.upper}.get(k)
        if case:
            return lambda: self.block_change(case)
        if k in ('d', 'x', 'X', 'y', 'c', 's', 'D', 'C', 'p', 'P'):
            return lambda: self.block_cut(k, reg)
        if k in ('>', '<'):
            return lambda: self.block_shift(k == '>', n)
        if k == 'J':
            return self.visual_join
        if k in ('o', 'O'):
            return self.swap_ends if k == 'o' else self.swap_columns
        if k in ('S', 'R', 'Y', 'gc', '='):               # whole lines
            self_op = {'S': 'c', 'R': 'c', 'Y': 'y'}.get(k, k)
            return lambda: self.visual_op(self_op, reg, n, lines=True)
        if k == ':':
            return lambda: self.command_line(':', "'<,'>")
        return None

    def swap_columns(self):
        b = self.b
        r, c = self.start
        self.start = (r, min(b.col, len(b.lines[r])))
        b.col = min(c, len(b.lines[b.row]))

    def block_top_left(self, ranges):
        """End the selection with the caret at its first character."""
        self.leave_visual()
        self.b.row, self.b.col = ranges[0][0], ranges[0][1]

    def block_change(self, fn):
        b, ranges = self.b, self.block_ranges()
        self.block_top_left(ranges)
        for r, s, e in ranges:
            b.lines[r] = b.lines[r][:s] + fn(b.lines[r][s:e]) + b.lines[r][e:]
        b.changed(ranges[0][0])

    def block_cut(self, k, reg):
        b, ranges = self.b, self.block_ranges()
        if k in 'DC':
            ranges = [(r, s, len(b.lines[r])) for r, s, e in ranges]
        c1 = self.block_columns()[0]
        put = self.load(reg) if k in 'pP' else None
        text = '\n'.join(b.lines[r][s:e] for r, s, e in ranges)
        self.block_top_left(ranges)
        block = put and put[0] == self.block_text
        if text.strip('\n'):
            self.store(None if put else reg, text, False, k == 'y')
            if not put:
                self.block_text = text
        if k == 'y':
            return
        for r, s, e in ranges:
            b.lines[r] = b.lines[r][:s] + b.lines[r][e:]
        b.changed(ranges[0][0])
        if k in 'csC':
            self.block_rows = [(r, c1) for r, s, e in ranges[1:] if vcol(b.lines[r], len(b.lines[r])) >= c1]
            rows = self.block_rows
            self.insert_mode()
            self.block_rows = rows
        elif put:
            if block:
                self.put_block(put[0].split('\n'), 1, False)
            elif '\n' in put[0]:
                b.insert('\n' + put[0] if put[1] else put[0])
                b.col = max(0, b.col - 1)
            else:                                        # one line of text replaces every line of the block
                for r, s, e in ranges:
                    b.lines[r] = b.lines[r][:s] + put[0] + b.lines[r][s:]
                b.changed(ranges[0][0])
                b.col += len(put[0]) - 1

    def block_insert(self, k):
        b, ranges = self.b, self.block_ranges()
        c1, c2 = self.block_columns()
        if k == 'I':
            rows = [(r, c1) for r, s, e in ranges if vcol(b.lines[r], len(b.lines[r])) >= c1]
        elif c2 == FAR:
            rows = [(r, vcol(b.lines[r], len(b.lines[r]))) for r, s, e in ranges]
        else:
            rows = [(r, c2 + 1) for r, s, e in ranges]
        self.block_top_left(ranges)
        r, v = rows[0]
        line = b.lines[r]
        if vcol(line, len(line)) < v:
            b.replace_line(r, line + ' ' * (v - vcol(line, len(line))))
        b.col = col_from_vcol(b.lines[r], v)
        self.insert_mode()
        self.block_rows = rows[1:]
        self.block_home = ranges[0][:2]

    def block_shift(self, right, n):
        b, ranges = self.b, self.block_ranges()
        unit = b.indent
        self.block_top_left(ranges)
        for r, s, e in ranges:
            line = b.lines[r]
            if right and s < len(line):
                b.lines[r] = line[:s] + unit * n + line[s:]
            elif not right:
                blanks = len(line[s:]) - len(line[s:].lstrip(unit[0]))
                b.lines[r] = line[:s] + line[s + min(blanks, len(unit) * n):]
        b.changed(ranges[0][0])

    def put_block(self, rows, n, after):
        b = self.b
        v = vcol(b.lines[b.row], b.col + (1 if after and b.lines[b.row] else 0))
        width = max(len(x) for x in rows)
        top = b.row
        for i, text in enumerate(rows):
            if top + i == len(b.lines):
                b.lines.append('')
            line = b.lines[top + i]
            line += ' ' * (v - vcol(line, len(line)))
            c = col_from_vcol(line, v)
            text = text.ljust(width) * (n - 1) + (text.ljust(width) if line[c:] else text)
            b.lines[top + i] = line[:c] + text + line[c:]
        b.changed(top)
        b.col = col_from_vcol(b.lines[top], v)

    # ---------------------------------------------------------------- registers
    def store(self, reg, text, whole, yank=False):
        if reg == '_':
            return
        if yank and not reg:
            self.registers['0'] = (text, whole)
        if reg and reg.isalpha():
            if reg.isupper() and reg.lower() in self.registers:
                old, w = self.registers[reg.lower()]
                if (whole or w) and not old.endswith('\n'):
                    old += '\n'
                text, whole = old + text + ('\n' if w and not whole else ''), whole or w
            self.registers[reg.lower()] = (text, whole)
            return
        self.app.clipboard.set(text, whole_line=whole)

    def load(self, reg):
        if reg and (reg.isalpha() or reg == '0'):
            text, whole = self.registers.get(reg.lower(), ('', False))
        else:
            text, whole = self.app.clipboard.get()
        if not text:
            self.app.status('The register is empty')
            raise Invalid
        return text.replace('\r\n', '\n'), whole and text.endswith('\n')

    def put(self, reg, n, after):
        b = self.b
        text, whole = self.load(reg)
        if text == self.block_text and not whole:
            return self.put_block(text.split('\n'), n, after)
        if whole:
            at = b.row + (1 if after else 0)
            if after and b.row in editorx.folds(b):
                at = editorx.folds(b)[b.row] + 1
            b.lines[at:at] = text[:-1].split('\n') * n
            b.row, b.col = at, self.indent(at)
            b.changed(max(0, at - 1))
            return
        if after and b.lines[b.row]:
            b.col += 1
        start = (b.row, b.col)
        b.insert(text * n)
        if '\n' in text:
            b.row, b.col = start
        else:
            b.col = max(0, b.col - 1)

    # ---------------------------------------------------------------- small commands
    def insert_at(self, col, n=1):
        self.b.col = min(col, len(self.b.lines[self.b.row]))
        self.insert_mode(n)

    def open_line(self, below, n=1):
        b = self.b
        if below:
            row = editorx.folds(b).get(b.row, b.row)
            b.row, b.col = row, len(b.lines[row])
            b.newline()
        else:
            ind = b.lines[b.row][:self.indent(b.row)]
            b.lines.insert(b.row, ind)
            b.col = len(ind)
            b.changed(max(0, b.row - 1))
        self.insert_mode(n)

    def delete_chars(self, c1, c2, reg, op='d'):
        b = self.b
        c1, c2 = max(0, c1), min(c2, len(b.lines[b.row]))
        if c1 < c2:
            self.operate(op, (b.row, c1), (b.row, c2), 'excl', reg)
        elif op == 'c':
            self.insert_mode()

    def to_line_end(self, op, n, reg):
        b = self.b
        r = min(b.row + n - 1, len(b.lines) - 1)
        if n > 1 and r == b.row:
            raise Invalid
        lo, hi = (b.row, b.col), (r, len(b.lines[r]))
        self.operate(op, lo, hi, self.whole_lines(op, lo, hi, 'excl'), reg)

    def join(self, n):
        b = self.b
        for _ in range(max(1, n - 1)):
            if b.row >= len(b.lines) - 1:
                return
            a, z = b.lines[b.row], b.lines[b.row + 1].lstrip()
            b.col = len(a)
            b.lines[b.row:b.row + 2] = [a + (' ' if a and z and not a[-1].isspace() and z[0] != ')' else '') + z]
            b.changed(b.row)

    def toggle_case(self, n):
        b = self.b
        line = b.lines[b.row]
        e = min(len(line), b.col + n)
        if b.col < e:
            b.replace_line(b.row, line[:b.col] + line[b.col:e].swapcase() + line[e:])
            b.col = e

    def replace_char(self, ch, n):
        b = self.b
        line = b.lines[b.row]
        if b.col + n > len(line):
            raise Invalid
        if ch == '\n':                                    # one line break replaces all n characters
            b.lines[b.row:b.row + 1] = [line[:b.col], line[:self.indent(b.row)] + line[b.col + n:].lstrip()]
            b.row, b.col = b.row + 1, self.indent(b.row)
            b.changed(b.row - 1)
            return
        b.replace_line(b.row, line[:b.col] + ch * n + line[b.col + n:])
        b.col += n - 1

    def undo(self, fn, n):
        b = self.b
        old, ref = b.lines, (b.row, b.col)
        for _ in range(n):
            if not fn():
                self.app.status('Nothing more to %s' % ('undo' if fn == b.undo else 'redo'))
                break
        b.anchor, b.linewise = None, False
        if b.lines != old:                                # the caret goes to the first changed line
            r = next((i for i, (x, y) in enumerate(zip(old, b.lines)) if x != y), min(len(old), len(b.lines)))
            if fn == b.undo:
                ref = (b.row, b.col)                      # where the undone command began
            r = ref[0] if ref[0] + 1 == r else min(r, len(b.lines) - 1)
            b.row, b.col = ref if r == ref[0] else (r, self.indent(r))
        self.own_undo = True

    def scroll_to(self, where):
        b = self.b
        h = self.app.text_rect[2] or 20
        b.top = max(0, b.row - {'zt': 0, 'zz': h // 2, 'zb': h - 1}[where])

    def scroll_page(self, part, n):
        b = self.b
        h = self.app.text_rect[2] or 20
        d = int(h * part) * n
        target = max(0, min(len(b.lines) - 1, b.row + d))
        b.top = max(0, min(len(b.lines) - 1, b.top + d))
        b.row, b.col = target, self.indent(target)

    def scroll_view(self, d):
        b = self.b
        h = self.app.text_rect[2] or 20
        b.top = max(0, min(len(b.lines) - 1, b.top + d))
        b.row = max(b.top, min(b.row, b.top + h - 1, len(b.lines) - 1))

    # ---------------------------------------------------------------- macros
    def start_recording(self, name):
        self.recording = (name, [])
        self.app.status('● Recording macro %s — q stops' % name)

    def stop_recording(self):
        name, keys = self.recording
        self.recording = None
        self.macros[name] = keys[:-1]
        self.app.status('Macro %s: %d keys — @%s plays it' % (name, len(keys) - 1, name))

    def play(self, name, n):
        name = self.last_macro if name == '@' else name
        keys = self.macros.get(name)
        if not keys:
            self.app.status('No macro %s' % name, error=True)
            return
        if self.depth > 40:
            raise Invalid                                 # a macro that plays itself
        self.last_macro = name
        self.failed = False
        self.depth += 1
        rec, self.recording = self.recording, None
        try:
            for _ in range(n):
                for k in keys:
                    self.app.completion = None
                    self.app.handle_key(k)
                    if self.failed:                       # like Vim: an impossible command ends the macro
                        raise Invalid
        finally:
            self.depth -= 1
            self.recording = rec
            self.own_undo = True

    # ---------------------------------------------------------------- : and /
    def command_line(self, prompt, text=''):
        if self.mode != 'normal':
            self.leave_visual()
        self.app.popups.append(CommandLine(self, prompt, text))

    def submit(self, prompt, text):
        try:
            if prompt == ':':
                b = self.b
                base = self.undo_base()
                version = b.version
                self.ex(text)
                if self.app.buf is b and b.version != version:
                    self.one_undo_step(base)
            else:
                d = 1 if prompt == '/' else -1
                if text:
                    self.set_search(text, d)
                elif self.search:
                    self.search = (self.search[0], d)
                else:
                    return
                self.go(self.find_match(self.search[0], d, self.b.row, self.b.col))
        except Invalid:
            self.failed = True
            return
        if self.app.buf is self.b:
            self.settle()

    def line_number(self, s):
        b = self.b
        m = re.match(r"([0-9]+|\.|\$|'.)?\s*((?:[+-][0-9]+)*)$", s.strip())
        if not m:
            raise Invalid
        base = m.group(1) or '.'
        if base == '.':
            r = b.row
        elif base == '$':
            r = len(b.lines) - 1
        elif base[0] == "'":
            r = self.motion("'", None, base[1])[0][0]
        else:
            r = to_int(base) - 1
        return max(0, min(len(b.lines) - 1, r + sum(to_int(x) for x in re.findall(r'[+-][0-9]+', m.group(2)))))

    def ex(self, text):
        app, b = self.app, self.b
        text = text.strip().lstrip(':')
        m = re.match(r"""(%|(?:\d+|\.|\$|'.)?(?:[+-]\d+)*(?:,(?:\d+|\.|\$|'.)?(?:[+-]\d+)*)?)\s*(.*)$""", text, re.S)
        rng, cmd = m.group(1), m.group(2)
        if rng == '%':
            r1, r2 = 0, len(b.lines) - 1
        elif rng:
            ends = [self.line_number(x) for x in rng.split(',')]
            r1, r2 = min(ends), max(ends)
        else:
            r1 = r2 = b.row
        if not cmd:
            if rng:
                self.go((r2, self.indent(r2)))
            return
        if re.match(r's(?=[^\w\s])', cmd):
            return self.substitute(cmd, r1, r2)
        m = re.match(r'([a-zA-Z]+)(!?)\s*(.*)$', cmd)
        name, bang, arg = m.groups() if m else (cmd, '', '')
        if name in ('w', 'write'):
            if bang or b.modified or b.conflict:
                if app.save_buffer(b, overwrite=bool(bang)):
                    app.status('Saved %s' % b.name)
            else:
                app.status('%s is up-to-date' % b.name)
        elif name in ('wa', 'wall'):
            app.save_all()
        elif name in ('q', 'quit', 'close', 'bd'):
            if bang:
                app.drop_recovery([b])
            app.close_tab(app.cur, force=bool(bang))
        elif name in ('wq', 'x', 'xit'):
            if not b.modified or app.save_buffer(b, overwrite=bool(bang)):
                app.close_tab(app.cur)
        elif name in ('qa', 'qall', 'wqa', 'xa', 'wqall'):
            if name[0] in 'wx':
                app.save_all(quiet=True)
            if bang:
                app.drop_recovery(app.unsaved())
                app.quit = True
            else:
                app.action_exit()
        elif name in ('e', 'edit'):
            if arg:
                import os
                p = os.path.expanduser(arg)
                p = p if os.path.isabs(p) else os.path.join(app.project.root, p)
                if os.path.isfile(p):
                    app.open_file(p)
                else:
                    app.status('No such file: %s' % arg, error=True)
            elif bang:
                app.reload_from_disk()
        elif name in ('d', 'delete'):
            self.operate('d', (r1, 0), (r2, 0), 'line')
        elif name in ('y', 'yank'):
            self.operate('y', (r1, 0), (r2, 0), 'line')
        elif name in ('noh', 'nohlsearch'):
            app.findbar = None
        elif name in ('sp', 'split', 'vs', 'vsplit'):
            app.split_editor()
        elif name in ('bn', 'bnext', 'tabn'):
            app.switch_tab(app.cur + 1)
        elif name in ('bp', 'bprevious', 'tabp'):
            app.switch_tab(app.cur - 1)
        elif name in ('h', 'help'):
            app.popups.append(TextViewer('Vim Mode', HELP.split('\n'), width=118))
        else:
            app.status('Not a Vim command here: %s  (:help lists them)' % cmd, error=True)
            raise Invalid

    def substitute(self, cmd, r1, r2):
        b = self.b
        parts = re.split(r'(?<!\\)' + re.escape(cmd[1]), cmd[2:])
        pat, repl, flags = (parts + ['', ''])[:3]
        pat, repl = pat.replace('\\' + cmd[1], cmd[1]), repl.replace('\\' + cmd[1], cmd[1])
        if pat:
            rx_flags = re.I if 'i' in flags or not re.search(r'(?<!\\)[A-Z]', pat) and 'I' not in flags else 0
            try:
                rx = user_regex(pat.replace('\\<', r'\b').replace('\\>', r'\b'), rx_flags)
            except re.error as e:
                self.app.status('Bad pattern: %s' % e, error=True)
                raise Invalid
        elif self.search:
            rx = self.search[0]
        else:
            raise Invalid

        def new(m):
            def piece(x):
                t = x.group()
                if t == '&' or t == '\\0':
                    return m.group()
                if t[1] in DIGITS:
                    return (m.group(int(t[1])) or '') if int(t[1]) <= (m.re.groups or 0) else ''
                return {'r': '\n', 'n': '\n', 't': '\t'}.get(t[1], t[1])
            return re.sub(r'&|\\.', piece, repl, flags=re.S)
        total, out, last = 0, [], r1
        try:
            with time_limit():
                for r in range(r1, r2 + 1):
                    line, n = rx.subn(new, b.lines[r], count=0 if 'g' in flags else 1)
                    total += n
                    out += line.split('\n')
                    if n:
                        last = r1 + len(out) - 1
        except re.error as e:
            self.app.status('Bad pattern: %s' % e, error=True)
            raise Invalid
        if not total:
            self.app.status('Pattern not found: %s' % rx.pattern, error=True)
            raise Invalid
        b.lines[r1:r2 + 1] = out
        b.row, b.col = last, 0
        b.changed(r1)
        self.app.status('%d substitution%s' % (total, '' if total == 1 else 's'))


class VimMixin:
    def vim_enabled(self):
        return self.view_opt('vim', False)

    def toggle_vim(self):
        self.toggle_view_option('vim')
        b = self.buf
        if b is not None:
            b.linewise = False
        self.vim = None
        self.status('Vim mode: on — :help lists what works, View > Vim Mode turns it off' if self.vim_enabled() else 'Vim mode: off')

    def vim_key(self, k):
        if self.focus != 'editor' or not self.buf or not self.vim_enabled():
            return False
        if getattr(self, 'vim', None) is None:
            self.vim = Vim(self)
        return self.vim.key(k)

    def vim_record(self, k):
        v = getattr(self, 'vim', None)
        if v is not None and v.recording and not hasattr(k, 'bstate') and k not in ('FocusIn', 'FocusOut', 'Resize'):
            v.recording[1].append(k)

    def vim_label(self):
        """Mode for the status bar, '' when Vim mode is off."""
        if not self.buf or not self.vim_enabled():
            return ''
        v = getattr(self, 'vim', None)
        if v is None or v.b is not self.buf:
            return 'NORMAL'
        rec = '● @%s ' % v.recording[0] if v.recording else ''
        return rec + {'vline': 'V-LINE', 'vblock': 'V-BLOCK'}.get(v.mode, v.mode.upper()) + (' ' + ''.join(v.pending) if v.pending else '')

    def vim_block_cursor(self):
        return self.vim_label() not in ('', 'INSERT') and self.focus == 'editor' and not self.popups
