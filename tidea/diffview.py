"""Diff viewer popup (Git changes, local history, Claude's edits) and local history storage."""
import difflib
import hashlib
import json
import os
import time

from .util import clip, swidth
from .widgets import Popup, draw_box


def diff_rows(old_lines, new_lines, context=3):
    """Unified diff as rows: (kind, old_no, new_no, text); kind in ' ', '-', '+', '@'."""
    rows = []
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for group in sm.get_grouped_opcodes(context):
        o1, n1 = group[0][1], group[0][3]
        o2, n2 = group[-1][2], group[-1][4]
        rows.append(('@', None, None, '@@ -%d,%d +%d,%d @@' % (o1 + 1, o2 - o1, n1 + 1, n2 - n1)))
        for tag, i1, i2, j1, j2 in group:
            if tag == 'equal':
                for k in range(i2 - i1):
                    rows.append((' ', i1 + k + 1, j1 + k + 1, old_lines[i1 + k]))
                continue
            for k in range(i1, i2):
                rows.append(('-', k + 1, None, old_lines[k]))
            for k in range(j1, j2):
                rows.append(('+', None, k + 1, new_lines[k]))
    return rows


def diff_stats(old_lines, new_lines):
    add = rem = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag in ('replace', 'delete'):
            rem += i2 - i1
        if tag in ('replace', 'insert'):
            add += j2 - j1
    return add, rem


class DiffPopup(Popup):
    """Full-screen diff. buttons: [(label, key, fn)] – e.g. Revert / Keep."""

    def __init__(self, title, old_text, new_text, old_label='before', new_label='after', buttons=None, on_jump=None):
        self.title = title
        self.rows = diff_rows(old_text.split('\n'), new_text.split('\n'))
        self.add, self.rem = diff_stats(old_text.split('\n'), new_text.split('\n'))
        self.old_label, self.new_label = old_label, new_label
        self.buttons = buttons or []
        self.on_jump = on_jump
        self.top = 0
        self.rect = (0, 0, 0, 0)
        self.btn_pos = []

    def key(self, app, k):
        page = max(1, self.rect[2] - 5)
        if k in ('Esc', 'q'):
            self.done = True
        elif k == 'Up':
            self.top = max(0, self.top - 1)
        elif k == 'Down':
            self.top = min(max(0, len(self.rows) - page), self.top + 1)
        elif k in ('PgUp',):
            self.top = max(0, self.top - page)
        elif k in ('PgDn', ' '):
            self.top = min(max(0, len(self.rows) - page), self.top + page)
        elif k in ('n', 'F7', 'C-M-Down'):
            for i in range(self.top + 1, len(self.rows)):
                if self.rows[i][0] == '@':
                    self.top = i
                    break
        elif k in ('p', 'S-F7', 'C-M-Up'):
            for i in range(self.top - 1, -1, -1):
                if self.rows[i][0] == '@':
                    self.top = i
                    break
        elif k == 'Enter' and self.on_jump:
            for kind, o, n, _ in self.rows[self.top:]:
                if n:
                    self.done = True
                    self.on_jump(n - 1)
                    break
        else:
            for label, key, fn in self.buttons:
                if k == key:
                    self.done = True
                    fn()
                    break
        return True

    def draw(self, app):
        t = app.theme
        w, h = app.W - 4, app.H - 2
        y, x = 1, 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, self.title)
        bg = 'popup_bg'
        stats = '+%d  −%d' % (self.add, self.rem)
        app.put(y + 1, x + 2, clip('%s  →  %s' % (self.old_label, self.new_label), w - 20), t.attr('bright', bg))
        app.put(y + 1, x + w - 2 - len(stats), stats, t.attr('green' if self.add >= self.rem else 'red', bg))
        body = h - 5
        nw = 5
        for i in range(body):
            idx = self.top + i
            if idx >= len(self.rows):
                break
            kind, o, n, text = self.rows[idx]
            yy = y + 2 + i
            if kind == '@':
                app.put(yy, x + 1, (' ' + text).ljust(w - 2), t.attr('accent', 'header_bg'))
                continue
            rbg = {'+': 'diff_add_bg', '-': 'diff_del_bg'}.get(kind, 'bg')
            app.put(yy, x + 1, ' ' * (w - 2), t.attr('fg', rbg))
            app.put(yy, x + 1, (str(o) if o else '').rjust(nw), t.attr('line_no', rbg))
            app.put(yy, x + 2 + nw, (str(n) if n else '').rjust(nw), t.attr('line_no', rbg))
            app.put(yy, x + 3 + 2 * nw, kind, t.attr('green' if kind == '+' else 'red' if kind == '-' else 'dim', rbg, 'b'))
            app.put(yy, x + 5 + 2 * nw, clip(text.replace('\t', '    '), w - 7 - 2 * nw), t.attr('fg', rbg))
        if not self.rows:
            app.put(y + 3, x + 3, 'No differences', t.attr('dim', bg, 'i'))
        foot = '↑↓ PgUp/PgDn scroll · n/p next/previous change' + (' · Enter go to line' if self.on_jump else '') + ' · Esc close'
        bx = x + 2
        self.btn_pos = []
        from .i18n import trm
        for label, key, fn in self.buttons:
            s = '[ %s ]' % trm(label)
            app.put(y + h - 2, bx, s, t.attr('white', 'tab_active_bg', 'b'))
            self.btn_pos.append((bx, bx + swidth(s), fn))
            bx += swidth(s) + 2
        app.put(y + h - 2, bx + 1, clip(foot, x + w - bx - 3), t.attr('dim', bg))
        return None

    def mouse(self, app, yy, xx, bstate):
        from . import term
        y, x, h, w = self.rect
        if bstate & term.BUTTON4_PRESSED:
            self.top = max(0, self.top - 3)
        elif bstate & term.BUTTON5_PRESSED:
            self.top = min(max(0, len(self.rows) - 5), self.top + 3)
        elif bstate & term.BUTTON1_PRESSED and yy == y + h - 2:
            for a, b, fn in self.btn_pos:
                if a <= xx < b:
                    self.done = True
                    fn()
        return True


# ====================================================================== local history
class LocalHistory:
    """Snapshots of files (on save, before Claude edits, before reload) in the cache directory."""

    def __init__(self, cache_home, keep=60):
        self.base = os.path.join(cache_home, 'history')
        self.keep = keep

    def _dir(self, path):
        return os.path.join(self.base, hashlib.sha1(os.fsencode(os.path.realpath(path))).hexdigest()[:20])

    def record(self, path, text, label='saved'):
        if text is None:
            return
        d = self._dir(path)
        os.makedirs(d, exist_ok=True)
        snaps = self.list(path)
        if snaps:
            try:
                with open(snaps[0]['file'], encoding='utf-8') as f:
                    if f.read() == text:
                        return
            except OSError:
                pass
        stamp = time.strftime('%Y%m%d-%H%M%S') + '-%03d' % int((time.time() % 1) * 1000)
        while os.path.exists(os.path.join(d, stamp + '.txt')):       # two snapshots within a millisecond
            stamp = stamp[:-3] + '%03d' % (int(stamp[-3:]) + 1)
        with open(os.path.join(d, stamp + '.txt'), 'w', encoding='utf-8', errors='replace', newline='') as f:
            f.write(text)
        meta = os.path.join(d, 'meta.json')
        try:
            with open(meta, encoding='utf-8') as f:
                data = json.load(f)
            data['labels'].get(stamp)
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            data = {'path': os.path.realpath(path), 'labels': {}}
        data['labels'][stamp] = label
        files = sorted((n for n in os.listdir(d) if n.endswith('.txt')), reverse=True)
        for old in files[self.keep:]:
            try:
                os.remove(os.path.join(d, old))
                data['labels'].pop(old[:-4], None)
            except OSError:
                pass
        with open(meta, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def list(self, path):
        d = self._dir(path)
        try:
            with open(os.path.join(d, 'meta.json'), encoding='utf-8') as f:
                labels = dict(json.load(f).get('labels', {}))
        except (OSError, ValueError, TypeError, AttributeError):
            labels = {}
        try:
            names = sorted((n for n in os.listdir(d) if n.endswith('.txt')), reverse=True)
        except OSError:
            return []
        out = []
        for n in names:
            stamp = n[:-4]
            try:
                t = time.mktime(time.strptime(stamp[:15], '%Y%m%d-%H%M%S'))
            except ValueError:
                t = 0
            out.append({'file': os.path.join(d, n), 'time': t, 'label': labels.get(stamp, 'saved')})
        return out

    def read(self, snap):
        with open(snap['file'], encoding='utf-8', newline='') as f:
            return f.read()
