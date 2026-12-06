"""Popup widgets: line edit, list popup, input dialog, confirm, checklist, menu, text viewer, completion."""
from . import term as curses   # mouse constants
import os

from .util import clip, fuzzy, fuzzy_positions, pad, swidth, is_ident_char
from .i18n import tr, trm

ICONS = {
    'class': ('C', 'blue'), 'interface': ('I', 'green'), 'enum': ('E', 'yellow'), 'record': ('R', 'blue'),
    'method': ('m', 'red'), 'ctor': ('m', 'red'), 'field': ('f', 'yellow'), 'const': ('f', 'constant'),
    'var': ('v', 'fg'), 'param': ('p', 'fg'), 'keyword': ('k', 'keyword'), 'template': ('t', 'green'),
    'postfix': ('.', 'green'), 'package': ('P', 'dim'), 'file': ('≡', 'dim'), 'dir': ('▸', 'dim'),
    'error': ('✖', 'red'), 'warning': ('▲', 'warning'), 'action': ('›', 'accent'), 'run': ('▶', 'green'),
    'bulb': ('●', 'yellow'), 'java': ('C', 'blue'),
}


class ListItem:
    __slots__ = ('label', 'detail', 'value', 'icon', 'sep', 'score', 'right')

    def __init__(self, label, detail='', value=None, icon=None, sep=False, right=''):
        self.label, self.detail, self.value, self.icon, self.sep, self.right = label, detail, value, icon, sep, right
        self.score = 0


class LineEdit:
    def __init__(self, text='', select_all=False):
        self.text = text
        self.pos = len(text)
        self.scroll = 0
        self.selected = select_all and bool(text)

    def set(self, text):
        self.text, self.pos, self.selected = text, len(text), False

    def key(self, k):
        if isinstance(k, tuple) and k[0] == 'Paste':
            s = k[1].replace('\n', ' ')
            self._ins(s)
            return True
        if k is None:
            return False
        if len(k) == 1 and (k.isprintable()):
            self._ins(k)
            return True
        if k == 'Backspace':
            if self.selected:
                self.text, self.pos, self.selected = '', 0, False
            elif self.pos > 0:
                self.text = self.text[:self.pos - 1] + self.text[self.pos:]
                self.pos -= 1
            return True
        if k == 'C-Backspace' or k == 'C-w':
            p = self.pos
            while p > 0 and not is_ident_char(self.text[p - 1]):
                p -= 1
            while p > 0 and is_ident_char(self.text[p - 1]):
                p -= 1
            self.text = self.text[:p] + self.text[self.pos:]
            self.pos, self.selected = p, False
            return True
        if k == 'Del':
            if self.selected:
                self.text, self.pos, self.selected = '', 0, False
            else:
                self.text = self.text[:self.pos] + self.text[self.pos + 1:]
            return True
        if k in ('Left', 'Right', 'Home', 'End', 'C-a', 'C-e', 'C-Left', 'C-Right'):
            self.selected = False
            if k == 'Left':
                self.pos = max(0, self.pos - 1)
            elif k == 'Right':
                self.pos = min(len(self.text), self.pos + 1)
            elif k in ('Home', 'C-a'):
                self.pos = 0
            elif k in ('End', 'C-e'):
                self.pos = len(self.text)
            elif k == 'C-Left':
                p = self.pos
                while p > 0 and not is_ident_char(self.text[p - 1]):
                    p -= 1
                while p > 0 and is_ident_char(self.text[p - 1]):
                    p -= 1
                self.pos = p
            else:
                p = self.pos
                while p < len(self.text) and not is_ident_char(self.text[p]):
                    p += 1
                while p < len(self.text) and is_ident_char(self.text[p]):
                    p += 1
                self.pos = p
            return True
        if k == 'C-u':
            self.text, self.pos, self.selected = '', 0, False
            return True
        return False

    def _ins(self, s):
        if self.selected:
            self.text, self.pos, self.selected = '', 0, False
        self.text = self.text[:self.pos] + s + self.text[self.pos:]
        self.pos += len(s)

    def draw(self, app, y, x, w, attr, sel_attr=None):
        if w <= 0:
            return x
        cur = swidth(self.text[:self.pos])
        if cur - self.scroll >= w:
            self.scroll = cur - w + 1
        if cur < self.scroll:
            self.scroll = cur
        # find char index of scroll
        acc, start = 0, 0
        while start < len(self.text) and acc < self.scroll:
            acc += swidth(self.text[start])
            start += 1
        vis = clip(self.text[start:], w)
        app.put(y, x, pad(vis, w), attr)
        if self.selected and vis:
            app.put(y, x, vis, sel_attr or app.theme.attr('white', 'selection'))
        return x + cur - self.scroll


class Popup:
    modal = True
    done = False

    def draw(self, app):
        return None

    def key(self, app, k):
        return False

    def mouse(self, app, y, x, bstate):
        """The wheel moves as ↑ and ↓ do; a click does what the popup put in self.hits for that place when it drew itself."""
        for button, k in ((getattr(curses, 'BUTTON4_PRESSED', 0), 'Up'), (getattr(curses, 'BUTTON5_PRESSED', 1 << 21), 'Down')):
            if bstate & button:
                for _ in range(3):
                    self.key(app, k)
                return True
        if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            for ry, x1, x2, fn in getattr(self, 'hits', None) or ():
                if ry == y and x1 <= x < x2:
                    fn()
                    return True
            for ry, x1, x2, fn in getattr(self, 'btn_pos', None) or ():
                if ry == y and x1 <= x < x2:
                    fn(self)                        # buttons of a popup get the popup
                    return True
        return False

    def hit(self, y, x1, x2, fn):
        """While drawing: a click at row y between x1 and x2 calls fn(); the place is lit when the mouse is over it."""
        self.hits.append((y, x1, x2, fn))

    def hover_region(self, y, x):
        """(row, x1, x2) of what the mouse is over and could be clicked, or None."""
        for pos in list(getattr(self, 'btn_pos', None) or ()) + list(getattr(self, 'hits', None) or ()):
            if len(pos) == 4 and pos[0] == y and pos[1] <= x < pos[2]:
                return pos[:3]
        return None

    def close(self, app):
        self.done = True


def draw_box(app, y, x, h, w, title='', focused=True):
    t = app.theme
    bg = t.attr('fg', 'popup_bg')
    border = t.attr('popup_border', 'popup_bg')
    for r in range(h):
        app.put(y + r, x, ' ' * w, bg)
    app.put(y, x, '┌' + '─' * (w - 2) + '┐', border)
    for r in range(1, h - 1):
        app.put(y + r, x, '│', border)
        app.put(y + r, x + w - 1, '│', border)
    app.put(y + h - 1, x, '└' + '─' * (w - 2) + '┘', border)
    if title:
        title = trm(title)
        app.put(y, x + 2, ' ' + clip(title, w - 6) + ' ', t.attr('bright', 'popup_bg', 'b'))


class ListPopup(Popup):
    def __init__(self, title, items, on_select, filterable=True, provider=None, width=None, height=None,
                 anchor=None, placeholder='', on_cancel=None, initial=0, query=''):
        self.title, self.items, self.on_select = title, items, on_select
        self.filterable, self.provider = filterable, provider
        self.width, self.height, self.anchor = width, height, anchor
        self.placeholder = placeholder
        self.on_cancel = on_cancel
        self.edit = LineEdit(query)
        self.sel = initial
        self.top = 0
        self.view = []
        self.rect = (0, 0, 0, 0)
        self.refilter()
        if initial:
            self.sel = min(initial, len(self.view) - 1) if self.view else 0

    def refilter(self):
        q = self.edit.text
        if self.provider is not None:
            self.view = self.provider(q)
        elif not q or not self.filterable:
            self.view = [it for it in self.items]
        else:
            res = []
            for it in self.items:
                if it.sep:
                    continue
                s = fuzzy(q, it.label)
                if s is None and it.detail:
                    s2 = fuzzy(q, it.detail)
                    s = s2 - 3000 if s2 is not None else None
                if s is not None:
                    it.score = s
                    res.append(it)
            res.sort(key=lambda it: -it.score)
            self.view = res
        self.sel = 0
        while self.sel < len(self.view) and self.view[self.sel].sep:
            self.sel += 1
        self.top = 0

    def _move(self, d):
        n = len(self.view)
        if not n:
            return
        s = self.sel
        for _ in range(n):
            s = (s + d) % n
            if not self.view[s].sep:
                break
        self.sel = s

    def key(self, app, k):
        if k == 'Esc':
            self.done = True
            if self.on_cancel:
                self.on_cancel()
            return True
        if k in ('Up', 'C-p'):
            self._move(-1)
        elif k in ('Down', 'C-n'):
            self._move(1)
        elif k == 'PgUp':
            self.sel = max(0, self.sel - 10)
        elif k == 'PgDn':
            self.sel = max(0, min(len(self.view) - 1, self.sel + 10))
        elif k == 'Enter' or k == 'Tab':
            if self.view and 0 <= self.sel < len(self.view) and not self.view[self.sel].sep:
                self.done = True
                self.on_select(self.view[self.sel])
            elif not self.view and self.provider is None:
                pass
        elif self.filterable and self.edit.key(k):
            self.refilter()
        else:
            return True
        return True

    def draw(self, app):
        H, W = app.H, app.W
        maxw = max([swidth(it.label) + swidth(it.detail or '') + 8 for it in self.view[:200]] + [len(self.title) + 8, 40])
        w = min(W - 4, self.width or max(50, min(maxw, 100)))
        rows = len(self.view)
        h = min(H - 4, self.height or max(6, min(rows + (4 if self.filterable else 2), H * 2 // 3)))
        if self.anchor:
            y, x = self.anchor
            y = min(y, H - h - 1)
            x = max(0, min(x, W - w))
        else:
            y, x = max(1, (H - h) // 3), (W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        t = app.theme
        ly = y + 1
        cursor = None
        if self.filterable:
            app.put(ly, x + 2, '⌕ ', t.attr('dim', 'popup_bg'))
            if not self.edit.text and self.placeholder:
                app.put(ly, x + 4, clip(tr(self.placeholder), w - 6), t.attr('dim', 'popup_bg', 'i'))
                cursor = (ly, x + 4)
            else:
                cx = self.edit.draw(app, ly, x + 4, w - 6, t.attr('bright', 'popup_bg'))
                cursor = (ly, cx)
            app.put(ly + 1, x + 1, '─' * (w - 2), t.attr('popup_border', 'popup_bg'))
            ly += 2
        list_h = y + h - 1 - ly
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + list_h:
            self.top = self.sel - list_h + 1
        self.top = max(0, self.top)
        if not self.view:
            app.put(ly, x + 2, tr('Nothing found'), t.attr('dim', 'popup_bg', 'i'))
        q = self.edit.text if self.filterable else ''
        for i in range(list_h):
            idx = self.top + i
            if idx >= len(self.view):
                break
            it = self.view[idx]
            yy = ly + i
            if it.sep:
                app.put(yy, x + 1, '─' * (w - 2), t.attr('popup_border', 'popup_bg'))
                if it.label:
                    app.put(yy, x + 3, ' ' + tr(it.label) + ' ', t.attr('dim', 'popup_bg'))
                continue
            selected = idx == self.sel
            rbg = 'popup_sel' if selected else 'popup_bg'
            app.put(yy, x + 1, ' ' * (w - 2), t.attr('fg', rbg))
            cx = x + 2
            if it.icon:
                ch, col = ICONS.get(it.icon, (it.icon[:1], 'fg'))
                app.put(yy, cx, ch, t.attr(col if not selected else 'white', rbg, 'b'))
                cx += 2
            right = it.right or ''
            rw = min(swidth(right), w // 3)
            avail = w - 4 - (cx - x - 2) - (rw + 1 if rw else 0)
            shown = tr(it.label) if it.icon in ('action', 'bulb', 'run', None) else it.label
            label = clip(shown, avail)
            pos = fuzzy_positions(q, shown) if q else set()
            for j, chh in enumerate(label):
                a = t.attr('match' if j in pos else ('white' if selected else 'fg'), rbg, 'b' if j in pos else '')
                app.put(yy, cx, chh, a)
                cx += swidth(chh)
            if it.detail and avail - swidth(label) > 3:
                app.put(yy, cx + 1, clip(it.detail, avail - swidth(label) - 2), t.attr('bright' if selected else 'dim', rbg))
            if rw:
                app.put(yy, x + w - 2 - rw, clip(right, rw), t.attr('bright' if selected else 'dim', rbg))
        if len(self.view) > list_h > 0:
            frac = self.top / max(1, len(self.view) - list_h)
            sy = ly + int(frac * (list_h - 1))
            app.put(sy, x + w - 1, '┃', t.attr('dim', 'popup_bg'))
        return cursor

    def hover_region(self, y, x):
        py, px, h, w = self.rect
        ly = py + (3 if self.filterable else 1)
        idx = self.top + (y - ly)
        if ly <= y < py + h - 1 and px < x < px + w - 1 and 0 <= idx < len(self.view) and not self.view[idx].sep:
            return y, px + 1, px + w - 1
        return None

    def mouse(self, app, y, x, bstate):
        py, px, h, w = self.rect
        if not (py <= y < py + h and px <= x < px + w):
            if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                self.done = True
                if self.on_cancel:
                    self.on_cancel()
            return True
        if bstate & getattr(curses, 'BUTTON4_PRESSED', 0):
            self._move(-1)
            return True
        if bstate & getattr(curses, 'BUTTON5_PRESSED', 1 << 21):
            self._move(1)
            return True
        ly = py + (3 if self.filterable else 1)
        idx = self.top + (y - ly)
        if 0 <= idx < len(self.view) and y >= ly and not self.view[idx].sep:
            if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED):
                if self.sel == idx or bstate & curses.BUTTON1_DOUBLE_CLICKED or True:
                    self.sel = idx
                    self.done = True
                    self.on_select(self.view[idx])
        return True


class Field:
    def __init__(self, label, value='', choices=None, path=False, secret=False, key=None, chosen=None):
        self.label = label
        self.edit = LineEdit(value, select_all=True)
        self.choices = choices
        self.choice = choices.index(chosen) if choices and chosen in choices else 0
        self.path = path
        self.key = key              # the name of the value in a dialog of named fields (see named())

    @property
    def value(self):
        return self.choices[self.choice] if self.choices else self.edit.text


def named(fields, vals):
    """{key: value} of the fields of a dialog, from the values its on_ok gets: no field is found by its place."""
    keys = [f.key for f in fields]
    if None in keys or len(set(keys)) != len(keys):
        raise ValueError('every field needs a key of its own')
    return dict(zip(keys, vals))


class InputDialog(Popup):
    def __init__(self, title, fields, on_ok, width=60, hint='', buttons=None):
        self.title, self.fields, self.on_ok, self.width = title, fields, on_ok, width
        self.focus = 0
        self.error = ''
        self.hint = hint
        self.buttons = buttons or []   # [(label, key, fn(dialog))]
        self.btn_pos = []
        self.rect = (0, 0, 0, 0)
        self.top, self.max_top, self.page = 0, 0, 1   # scrolling, when the fields do not fit on the screen
        self.follow = True   # keep the focused field visible (off while scrolling by hand)

    def _scroll(self, d):
        self.top = max(0, min(self.max_top, self.top + d))
        self.follow = False

    def key(self, app, k):
        if k in ('PgUp', 'PgDn'):
            self._scroll(self.page if k == 'PgDn' else -self.page)
            return True
        self.follow = True
        f = self.fields[self.focus]
        if k == 'Esc':
            self.done = True
            return True
        for label, key, fn in self.buttons:
            if k == key:
                fn(self)
                return True
        if k in ('Enter', ' ') and f.choices and self.focus < len(self.fields) - 1:
            self.focus += 1                         # a choice is made with the arrows: Enter keeps it and goes on
            return True
        if k in ('Enter', 'C-s'):
            self.ok()
            return True
        if k == 'Tab' and f.path:
            self._complete_path(f)
            return True
        if k in ('Tab', 'Down') and not (f.choices and k == 'Down'):
            self.focus = (self.focus + 1) % len(self.fields)
            return True
        if k in ('S-Tab', 'Up') and not (f.choices and k == 'Up'):
            self.focus = (self.focus - 1) % len(self.fields)
            return True
        if f.choices:
            if k in ('Up', 'Left'):
                f.choice = (f.choice - 1) % len(f.choices)
            elif k in ('Down', 'Right'):
                f.choice = (f.choice + 1) % len(f.choices)
            elif isinstance(k, str) and len(k) == 1:
                for i, c in enumerate(f.choices):
                    if c.lower().startswith(k.lower()):
                        f.choice = i
                        break
            return True
        if f.edit.key(k):
            self.error = ''
        return True

    def hover_region(self, y, x):
        """A choice, a field, OK or Cancel under the mouse."""
        for ry, x1, x2, _ in list(getattr(self, 'ok_pos', [])) + list(self.btn_pos):
            if ry == y and x1 <= x < x2:
                return ry, x1, x2
        py, px, h, w = self.rect
        if px < x < px + w - 1:
            for ry, i, j in getattr(self, 'row_pos', []):
                if ry == y and j is not None:
                    return ry, px + 2, px + w - 2
        return None

    def ok(self):
        err = self.on_ok([fl.value for fl in self.fields])
        if err:
            self.error = err
        else:
            self.done = True

    def _complete_path(self, f):
        text = os.path.expanduser(f.edit.text)
        d, base = os.path.split(text)
        d = d or '.'
        try:
            names = sorted(n for n in os.listdir(d) if n.startswith(base) and os.path.isdir(os.path.join(d, n))
                           and (not n.startswith('.') or base.startswith('.')))
        except OSError:
            return
        if not names:
            return
        common = os.path.commonprefix(names)
        new = os.path.join(os.path.split(f.edit.text)[0], common)
        if len(names) == 1:
            new += '/'
        f.edit.set(new)

    def draw(self, app):
        t = app.theme
        rows = []   # (field index, None = label / -1 = text / choice index)
        for i, f in enumerate(self.fields):
            rows.append((i, None))
            rows += [(i, j) for j in range(len(f.choices))] if f.choices else [(i, -1)]
        footer = 1 + (1 if self.error or self.hint else 0) + (2 if self.buttons else 0)
        h = max(3 + footer, min(app.H - 2, 2 + len(rows) + footer))
        self.page = view = h - 2 - footer
        self.max_top = max(0, len(rows) - view)
        if self.follow:
            f = self.fields[self.focus]
            first = rows.index((self.focus, None))
            last = first + (len(f.choices) if f.choices else 1)
            current = first + 1 + (f.choice if f.choices else 0)
            # the whole field if it fits, otherwise at least its current value
            for row in (last, first, current):
                self.top = min(max(self.top, row - view + 1), row)
        self.top = max(0, min(self.max_top, self.top))
        w = min(app.W - 4, self.width)
        y, x = max(1, (app.H - h) // 3), (app.W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        bg = t.attr('fg', 'popup_bg')
        cy = y + 1
        cursor = None
        self.row_pos = []                           # (screen row, field, choice or None or -1) for the mouse
        for i, j in rows[self.top:self.top + view]:
            f, focused = self.fields[i], i == self.focus
            self.row_pos.append((cy, i, j))
            if j is None:
                app.put(cy, x + 2, trm(f.label), t.attr('bright' if focused else 'fg', 'popup_bg', 'b' if focused else ''))
            elif f.choices:
                sel = j == f.choice
                a = t.attr('white', 'popup_sel' if focused else 'tab_active_bg') if sel else bg
                app.put(cy, x + 2, pad(('● ' if sel else '○ ') + trm(f.choices[j]), w - 4), a)
            else:
                cx = f.edit.draw(app, cy, x + 2, w - 4, t.attr('bright', 'bg'), t.attr('white', 'selection'))
                if focused:
                    cursor = (cy, cx)
            cy += 1
        if self.max_top:
            app.put(y + 1 + self.top * (view - 1) // self.max_top, x + w - 1, '┃', t.attr('bright', 'popup_bg'))
        if self.buttons:
            bx = x + 2
            self.btn_pos = []
            for label, key, fn in self.buttons:
                s = '[ %s ]' % trm(label)
                if bx + swidth(s) > x + w - 2:
                    break
                app.put(cy, bx, s, t.attr('white', 'tab_active_bg'))
                self.btn_pos.append((cy, bx, bx + swidth(s), fn))
                bx += swidth(s) + 2
            cy += 2
        if self.error:
            app.put(cy, x + 2, clip(trm(self.error), w - 4), t.attr('red', 'popup_bg'))
        elif self.hint:
            app.put(cy, x + 2, clip(trm(self.hint), w - 4), t.attr('dim', 'popup_bg', 'i'))
        choosing = self.fields[self.focus].choices and self.focus < len(self.fields) - 1
        foot = ' %s ' % tr('Enter: next  Ctrl+S: OK  Esc: Cancel' if choosing else 'Enter: OK  Esc: Cancel')
        app.put(y + h - 1, x + w - swidth(foot) - 2, foot, t.attr('dim', 'popup_bg'))
        bx = x + 2                                  # OK and Cancel for the mouse, in the bottom line
        self.ok_pos = []
        for label, fn in (('OK', self.ok), ('Cancel', lambda: setattr(self, 'done', True))):
            s = '[ %s ]' % trm(label)
            if bx + swidth(s) < x + w - swidth(foot) - 3:
                app.put(y + h - 1, bx, s, t.attr('white', 'tab_active_bg'))
                self.ok_pos.append((y + h - 1, bx, bx + swidth(s), fn))
                bx += swidth(s) + 1
        return cursor

    def mouse(self, app, y, x, bstate):
        py, px, h, w = self.rect
        if bstate & getattr(curses, 'BUTTON4_PRESSED', 0):
            self._scroll(-3)
            return True
        if bstate & getattr(curses, 'BUTTON5_PRESSED', 1 << 21):
            self._scroll(3)
            return True
        if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            for by, x1, x2, fn in self.btn_pos:
                if y == by and x1 <= x < x2:
                    fn(self)
                    return True
            for by, x1, x2, fn in getattr(self, 'ok_pos', []):
                if y == by and x1 <= x < x2:
                    fn()
                    return True
            if py <= y < py + h and px <= x < px + w:
                for ry, i, j in getattr(self, 'row_pos', []):
                    if ry == y:                     # a field or one of its choices: chosen, and the field has the focus
                        self.focus, self.follow = i, False
                        f = self.fields[i]
                        if f.choices and j is not None and j >= 0:
                            f.choice = j
                        elif j == -1 and x >= px + 2:       # the caret where it was clicked
                            f.edit.pos = max(0, min(len(f.edit.text), x - px - 2 + getattr(f.edit, 'scroll', 0)))
                            f.edit.selected = False
                        return True
        if not (py <= y < py + h and px <= x < px + w) and bstate & curses.BUTTON1_PRESSED:
            self.done = True
        return True


def project_marker(path):
    for m, label in (('.idea', 'IntelliJ project'), ('pom.xml', 'Maven project'), ('build.gradle', 'Gradle project'),
                     ('build.gradle.kts', 'Gradle project'), ('.tidea', 'Terminal IDEA project'), ('src', 'has src/')):
        if os.path.exists(os.path.join(path, m)):
            return label
    return ''


class FileBrowser(Popup):
    """Built-in file browser: pick a folder or a file (works without a graphical session)."""

    def __init__(self, title, start, on_pick, files=True, hint_keys=''):
        self.title, self.on_pick, self.files = title, on_pick, files
        start = os.path.expanduser(start or '~')
        while start and not os.path.isdir(start):
            start = os.path.dirname(start)
        self.dir = os.path.realpath(start or os.path.expanduser('~'))
        self.hidden = False
        self.filter = LineEdit('')
        self.sel = 0
        self.top = 0
        self.entries = []
        self.rect = (0, 0, 0, 0)
        self.list_y = 0
        self.hint_keys = hint_keys
        self.load()

    def load(self, keep=None):
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        q = self.filter.text.lower()
        dirs, files = [], []
        for n in names:
            if n.startswith('.') and not self.hidden:
                continue
            if q and q not in n.lower():
                continue
            p = os.path.join(self.dir, n)
            if os.path.isdir(p):
                dirs.append((n, p, True))
            elif self.files:
                files.append((n, p, False))
        dirs.sort(key=lambda e: e[0].lower())
        files.sort(key=lambda e: (not e[0].endswith('.java'), e[0].lower()))
        self.entries = [('[ Open this folder ]', self.dir, 'here')]
        if os.path.dirname(self.dir) != self.dir:
            self.entries.append(('..', os.path.dirname(self.dir), True))
        self.entries += dirs + files
        self.sel = 0
        if keep:
            for i, e in enumerate(self.entries):
                if e[1] == keep:
                    self.sel = i
        elif q and len(self.entries) > 2:
            self.sel = 2 if self.entries[1][0] == '..' else 1
        self.top = 0

    def go(self, path, keep=None):
        self.dir = os.path.realpath(path)
        self.filter.set('')
        self.load(keep)

    def activate(self, e):
        name, path, kind = e
        if kind == 'here':
            self.done = True
            self.on_pick(self.dir)
        elif kind is True:
            self.go(path, keep=self.dir if name == '..' else None)
        else:
            self.done = True
            self.on_pick(path)

    def key(self, app, k):
        if k == 'Esc':
            if self.filter.text:
                self.filter.set('')
                self.load()
            else:
                self.done = True
            return True
        n = len(self.entries)
        page = max(1, self.rect[2] - 6)
        if k == 'Up':
            self.sel = max(0, self.sel - 1)
        elif k == 'Down':
            self.sel = min(n - 1, self.sel + 1)
        elif k == 'PgUp':
            self.sel = max(0, self.sel - page)
        elif k == 'PgDn':
            self.sel = min(n - 1, self.sel + page)
        elif k == 'Home':
            self.sel = 0
        elif k == 'End':
            self.sel = n - 1
        elif k in ('Enter', 'Right') and n:
            e = self.entries[self.sel]
            if k == 'Right' and e[2] is not True:
                return True
            self.activate(e)
        elif k == 'Left' or (k == 'Backspace' and not self.filter.text):
            if os.path.dirname(self.dir) != self.dir:
                self.go(os.path.dirname(self.dir), keep=self.dir)
        elif k == 'C-h':
            self.hidden = not self.hidden
            self.load()
        elif k == '~' and not self.filter.text:
            self.go(os.path.expanduser('~'))
        elif k == '/' and not self.filter.text:
            self.go('/')
        elif self.filter.key(k):
            self.load()
        return True

    def draw(self, app):
        t = app.theme
        w = min(app.W - 4, 90)
        h = min(app.H - 2, 30)
        y, x = max(1, (app.H - h) // 2), (app.W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        from .util import shorten_home
        app.put(y + 1, x + 2, clip(shorten_home(self.dir) + '/', w - 4), t.attr('bright', 'popup_bg', 'b'))
        app.put(y + 2, x + 2, '⌕ ', t.attr('dim', 'popup_bg'))
        cursor = None
        if self.filter.text:
            cx = self.filter.draw(app, y + 2, x + 4, w - 6, t.attr('bright', 'popup_bg'))
            cursor = (y + 2, cx)
        else:
            app.put(y + 2, x + 4, 'type to filter', t.attr('dim', 'popup_bg', 'i'))
        app.put(y + 3, x + 1, '─' * (w - 2), t.attr('popup_border', 'popup_bg'))
        ly = y + 4
        lh = h - 6
        self.list_y = ly
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + lh:
            self.top = self.sel - lh + 1
        for i in range(lh):
            idx = self.top + i
            if idx >= len(self.entries):
                break
            name, path, kind = self.entries[idx]
            sel = idx == self.sel
            bg = 'popup_sel' if sel else 'popup_bg'
            app.put(ly + i, x + 1, ' ' * (w - 2), t.attr('fg', bg))
            if kind == 'here':
                app.put(ly + i, x + 2, name, t.attr('white' if sel else 'green', bg, 'b'))
                mark = project_marker(path)
                if mark:
                    app.put(ly + i, x + 4 + len(name), mark, t.attr('bright' if sel else 'dim', bg))
                continue
            if kind is True:
                icon, col = ('▲', 'dim') if name == '..' else ('■', 'yellow')
                label = name if name == '..' else name + '/'
                mark = '' if name == '..' else project_marker(path)
            else:
                icon, col = ('C', 'blue') if name.endswith('.java') else ('≡', 'dim')
                label, mark = name, ''
            app.put(ly + i, x + 2, icon, t.attr('white' if sel else col, bg, 'b'))
            app.put(ly + i, x + 4, clip(label, w - 30), t.attr('white' if sel else 'fg', bg))
            if mark:
                app.put(ly + i, x + w - 2 - len(mark), mark, t.attr('bright' if sel else 'dim', bg))
        foot = 'Enter open · ← up · ~ home · Ctrl+H hidden · Esc cancel' + self.hint_keys
        app.put(y + h - 2, x + 2, clip(foot, w - 4), t.attr('dim', 'popup_bg'))
        return cursor

    def mouse(self, app, y, x, bstate):
        py, px, h, w = self.rect
        if not (py <= y < py + h and px <= x < px + w):
            if bstate & curses.BUTTON1_PRESSED:
                self.done = True
            return True
        if bstate & getattr(curses, 'BUTTON4_PRESSED', 0):
            self.sel = max(0, self.sel - 3)
        elif bstate & getattr(curses, 'BUTTON5_PRESSED', 1 << 21):
            self.sel = min(len(self.entries) - 1, self.sel + 3)
        elif bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED):
            idx = self.top + (y - self.list_y)
            if 0 <= idx < len(self.entries) and y >= self.list_y:
                if idx == self.sel:
                    self.activate(self.entries[idx])
                else:
                    self.sel = idx
        return True


class ConfirmDialog(Popup):
    def __init__(self, title, message, buttons, default=0, danger=False):
        self.title, self.message, self.buttons, self.sel = title, message, buttons, default
        self.danger = danger
        self.rect = (0, 0, 0, 0)
        self.btn_pos = []

    def _press(self, i):
        self.done = True
        cb = self.buttons[i][1]
        if cb:
            cb()

    def key(self, app, k):
        if k == 'Esc':
            self.done = True
            return True
        if k in ('Left', 'S-Tab'):
            self.sel = (self.sel - 1) % len(self.buttons)
        elif k in ('Right', 'Tab'):
            self.sel = (self.sel + 1) % len(self.buttons)
        elif k in ('Enter', ' '):
            self._press(self.sel)
        elif isinstance(k, str) and len(k) == 1:
            for i, (label, _) in enumerate(self.buttons):
                if k.lower() in (label[:1].lower(), tr(label)[:1].lower()):
                    self._press(i)
                    break
        return True

    def draw(self, app):
        t = app.theme
        lines = []
        for para in self.message.split('\n'):
            para = trm(para)
            while swidth(para) > 66:
                cut = para.rfind(' ', 0, 66)
                cut = cut if cut > 20 else 66
                lines.append(para[:cut])
                para = para[cut:].lstrip()
            lines.append(para)
        btns = '   '.join('[ %s ]' % trm(b) for b, _ in self.buttons)
        w = min(app.W - 4, max(40, max(swidth(l) for l in lines) + 6, len(btns) + 6, len(self.title) + 8))
        h = len(lines) + 5
        y, x = max(1, (app.H - h) // 3), (app.W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        for i, l in enumerate(lines):
            app.put(y + 2 + i, x + 3, clip(l, w - 6), t.attr('fg', 'popup_bg'))
        bx = x + w - 3 - len(btns)
        self.btn_pos = []
        for i, (b, _) in enumerate(self.buttons):
            s = '[ %s ]' % trm(b)
            sel = i == self.sel
            a = t.attr('white', ('red' if self.danger else 'popup_sel') if sel else 'tab_active_bg', 'b' if sel else '')
            app.put(y + h - 2, bx, s, a)
            self.btn_pos.append((bx, bx + len(s)))
            bx += len(s) + 3
        return None

    def hover_region(self, y, x):
        py, px, h, w = self.rect
        if y == py + h - 2:
            for a, b in self.btn_pos:
                if a <= x < b:
                    return y, a, b
        return None

    def mouse(self, app, y, x, bstate):
        py, px, h, w = self.rect
        if y == py + h - 2 and bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            for i, (a, b) in enumerate(self.btn_pos):
                if a <= x < b:
                    self._press(i)
        return True


class ChecklistPopup(Popup):
    def hover_region(self, y, x):
        py, px, h, w = getattr(self, 'rect', (0, 0, 0, 0))
        if py < y < py + h - 3 and px < x < px + w - 1 and y - py - 1 < len(self.items):
            return y, px + 1, px + w - 1
        return None

    def __init__(self, title, items, on_ok, checked=True):
        self.title, self.items, self.on_ok = title, items, on_ok
        self.checked = [checked] * len(items)
        self.sel = 0

    def key(self, app, k):
        if k == 'Esc':
            self.done = True
        elif k == 'Up':
            self.sel = max(0, self.sel - 1)
        elif k == 'Down':
            self.sel = min(len(self.items) - 1, self.sel + 1)
        elif k == ' ' and self.items:
            self.checked[self.sel] = not self.checked[self.sel]
        elif k == 'C-a':
            v = not all(self.checked)
            self.checked = [v] * len(self.items)
        elif k == 'Enter':
            self.done = True
            self.on_ok([i for i, c in enumerate(self.checked) if c])
        return True

    def draw(self, app):
        t = app.theme
        w = min(app.W - 4, max(56, max([swidth(s) for s in self.items] + [0]) + 12))
        h = min(app.H - 2, len(self.items) + 4)
        y, x = max(1, (app.H - h) // 3), (app.W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        top = max(0, self.sel - (h - 5))
        self.hits = []
        for i in range(h - 4):
            idx = top + i
            if idx >= len(self.items):
                break
            sel = idx == self.sel
            a = t.attr('white', 'popup_sel') if sel else t.attr('fg', 'popup_bg')
            box = '[x] ' if self.checked[idx] else '[ ] '
            app.put(y + 1 + i, x + 1, pad(' ' + box + self.items[idx], w - 2), a)
            self.hit(y + 1 + i, x + 1, x + w - 1, lambda idx=idx: (setattr(self, 'sel', idx), self.checked.__setitem__(idx, not self.checked[idx])))
        if not self.items:
            app.put(y + 1, x + 2, 'No fields — press Enter', t.attr('dim', 'popup_bg', 'i'))
        app.put(y + h - 2, x + 2, clip(tr('Space: toggle  Ctrl+A: all  Enter: OK  Esc: cancel'), w - 4), t.attr('dim', 'popup_bg'))
        return None


class MenuPopup(Popup):
    def __init__(self, menus, index, positions):
        self.menus, self.index, self.positions = menus, index, positions
        self.sel = self.top = 0
        self._skip_sep(1)
        self.rect = (0, 0, 0, 0)

    @property
    def items(self):
        return self.menus[self.index][1]

    def _skip_sep(self, d):
        items = self.items
        n = len(items)
        for _ in range(n):
            if items[self.sel] is not None:
                return
            self.sel = (self.sel + d) % n

    def key(self, app, k):
        items = self.items
        if k in ('Esc', 'F10'):
            self.done = True
        elif k == 'Up':
            self.sel = (self.sel - 1) % len(items)
            self._skip_sep(-1)
        elif k == 'Down':
            self.sel = (self.sel + 1) % len(items)
            self._skip_sep(1)
        elif k in ('Left', 'Right'):
            self.index = (self.index + (1 if k == 'Right' else -1)) % len(self.menus)
            self.sel = 0
            self._skip_sep(1)
        elif k in ('Enter', ' '):
            self._activate(app, self.sel)
        elif isinstance(k, str) and len(k) == 1 and k.isalnum():
            for i, it in enumerate(items):
                if it and it[0].lower().startswith(k.lower()):
                    self._activate(app, i)
                    break
        elif isinstance(k, str) and k in getattr(app, 'MENU_KEYS', {}):
            self.index = app.MENU_KEYS[k]
            self.sel = 0
            self._skip_sep(1)
        return True

    def _activate(self, app, i):
        it = self.items[i]
        if it is None:
            return
        self.done = True
        app.post(it[2])

    def draw(self, app):
        t = app.theme
        items = self.items
        w = max(len(it[0]) + len(it[1]) + 8 for it in items if it) if items else 20
        w = min(app.W - 2, max(w, 24))
        h = min(app.H - 2, len(items) + 2)
        x = min(self.positions[self.index], app.W - w)
        y = 1
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w)
        # the selected item is always visible on low screens
        self.top = max(0, min(max(self.sel - h + 3, min(self.top, self.sel)), len(items) - h + 2))
        for i, it in enumerate(items[self.top:self.top + h - 2], self.top):
            yy = y + 1 + i - self.top
            if it is None:
                app.put(yy, x + 1, '─' * (w - 2), t.attr('popup_border', 'popup_bg'))
                continue
            sel = i == self.sel
            a = t.attr('white', 'popup_sel') if sel else t.attr('fg', 'popup_bg')
            app.put(yy, x + 1, pad(' ' + it[0], w - 2), a)
            if it[1]:
                app.put(yy, x + w - 2 - len(it[1]), it[1], t.attr('bright' if sel else 'dim', 'popup_sel' if sel else 'popup_bg'))
        for more, yy, mark in ((self.top > 0, y, '▲'), (self.top + h - 2 < len(items), y + h - 1, '▼')):
            if more:
                app.put(yy, x + w // 2, ' %s ' % mark, t.attr('bright', 'popup_bg'))
        return None

    def hover_region(self, y, x):
        py, px, h, w = self.rect
        idx = y - py - 1 + self.top
        if py < y < py + h - 1 and px < x < px + w - 1 and 0 <= idx < len(self.items) and self.items[idx] is not None:
            self.sel = idx                                  # in a menu the mouse chooses, as the arrow keys do
            return y, px + 1, px + w - 1
        return None

    def mouse(self, app, y, x, bstate):
        py, px, h, w = self.rect
        if py <= y < py + h and px <= x < px + w:
            for button, code, k in (('BUTTON4_PRESSED', 0, 'Up'), ('BUTTON5_PRESSED', 1 << 21, 'Down')):
                if bstate & getattr(curses, button, code):
                    return self.key(app, k)
            if not py < y < py + h - 1:
                return True
            idx = y - py - 1 + self.top
            if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED | curses.BUTTON1_RELEASED) and 0 <= idx < len(self.items):
                if self.items[idx] is not None:
                    if bstate & curses.BUTTON1_RELEASED and self.sel != idx:
                        self.sel = idx
                        return True
                    self._activate(app, idx)
            return True
        if y == 0:
            for i, pos in enumerate(self.positions):
                end = pos + len(self.menus[i][0]) + 2
                if pos <= x < end:
                    if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                        if i == self.index:
                            self.done = True
                        else:
                            self.index, self.sel = i, 0
                            self._skip_sep(1)
                    return True
        if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            self.done = True
        return True


class TextViewer(Popup):
    def __init__(self, title, lines, width=90):
        self.title, self.lines, self.width = title, lines, width
        self.top = 0

    def key(self, app, k):
        page = max(1, app.H - 8)
        if k in ('Esc', 'Enter', 'q'):
            self.done = True
        elif k == 'Up':
            self.top = max(0, self.top - 1)
        elif k == 'Down':
            self.top = min(max(0, len(self.lines) - page), self.top + 1)
        elif k == 'PgUp':
            self.top = max(0, self.top - page)
        elif k in ('PgDn', ' '):
            self.top = min(max(0, len(self.lines) - page), self.top + page)
        return True

    def draw(self, app):
        t = app.theme
        w = min(app.W - 2, self.width)
        h = min(app.H - 2, len(self.lines) + 3)
        y, x = max(1, (app.H - h) // 2), (app.W - w) // 2
        draw_box(app, y, x, h, w, self.title)
        for i in range(h - 3):
            idx = self.top + i
            if idx >= len(self.lines):
                break
            line = self.lines[idx]
            if line.startswith('# '):
                app.put(y + 1 + i, x + 2, clip(line[2:], w - 4), t.attr('method_decl', 'popup_bg', 'b'))
            elif '\t' in line:
                a, b = line.split('\t', 1)
                app.put(y + 1 + i, x + 2, clip(a, 26), t.attr('keyword', 'popup_bg'))
                app.put(y + 1 + i, x + 30, clip(b, w - 32), t.attr('fg', 'popup_bg'))
            else:
                app.put(y + 1 + i, x + 2, clip(line, w - 4), t.attr('fg', 'popup_bg'))
        more = '' if len(self.lines) <= h - 3 else ' %d/%d ' % (min(len(self.lines), self.top + h - 3), len(self.lines))
        app.put(y + h - 1, x + 2, more + ' ↑↓ PgUp/PgDn scroll, Esc close ', t.attr('dim', 'popup_bg'))
        return None

    def mouse(self, app, y, x, bstate):
        if bstate & getattr(curses, 'BUTTON4_PRESSED', 0):
            self.top = max(0, self.top - 3)
        elif bstate & getattr(curses, 'BUTTON5_PRESSED', 1 << 21):
            self.top = min(max(0, len(self.lines) - 5), self.top + 3)
        return True


class CompletionPopup:
    """Non-modal lookup list anchored at the caret."""

    def __init__(self, start_col, items, row):
        self.start_col, self.items, self.row = start_col, items, row
        self.sel = 0
        self.top = 0
        self.rect = (0, 0, 0, 0)

    def move(self, d):
        if self.items:
            self.sel = (self.sel + d) % len(self.items)

    def draw(self, app, cy, cx):
        t = app.theme
        n = len(self.items)
        h = min(12, n)
        w = min(app.W - 2, max(40, min(90, max(len(it.label) + len(it.detail) + len(it.right) + 8 for it in self.items[:100]))))
        y = cy + 1
        if y + h > app.H - 1:
            y = max(0, cy - h)
        x = max(0, min(cx - 2, app.W - w))
        self.rect = (y, x, h, w)
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + h:
            self.top = self.sel - h + 1
        for i in range(h):
            idx = self.top + i
            if idx >= n:
                break
            it = self.items[idx]
            sel = idx == self.sel
            bg = 'popup_sel' if sel else 'popup_bg'
            app.put(y + i, x, ' ' * w, t.attr('fg', bg))
            ic, col = ICONS.get(it.kind, ('·', 'fg'))
            app.put(y + i, x + 1, ic, t.attr('white' if sel else col, bg, 'b'))
            label = clip(it.label, w - 6)
            app.put(y + i, x + 3, label, t.attr('white' if sel else 'bright', bg, 'b' if it.score >= 10000 else ''))
            rest = w - 5 - len(label)
            right = clip(it.right or '', max(0, min(rest - 2, w // 3)))
            det = clip(it.detail or '', max(0, rest - len(right) - 2))
            if det:
                app.put(y + i, x + 3 + len(label), det, t.attr('bright' if sel else 'dim', bg))
            if right:
                app.put(y + i, x + w - 1 - len(right), right, t.attr('bright' if sel else 'dim', bg))
        if n > h:
            app.put(y + h - 1, x + w - 8, ' %d/%d ' % (self.sel + 1, n), t.attr('dim', 'popup_bg'))
