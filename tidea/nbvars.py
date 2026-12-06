"""The variables of the kernel of a notebook (a window at the bottom), and a viewer of tables (DataFrame of pandas or polars,
arrays of NumPy, lists of dicts): sorted by a column, filtered, scrolled a page at a time; the kernel sends only the rows shown."""
import itertools

from .i18n import trm
from .util import clip
from .widgets import InputDialog, Field, Popup, draw_box

_queries = itertools.count(1)


class TableViewer(Popup):
    """Rows come from the kernel a page at a time: ←→ choose a column, s sorts by it, / filters, Esc closes."""
    PAGE = 200

    def __init__(self, app, kernel, name):
        self.app, self.kernel, self.name = app, kernel, name
        self.columns, self.rows, self.start = [], [], 0          # rows: the page the kernel has sent
        self.top, self.col, self.left = 0, 0, 0                  # first row shown, chosen column, first column shown
        self.sort, self.desc, self.filter = None, False, ''
        self.shown = self.total = 0
        self.error = ''
        self.asked = None
        self.ask(0)

    # ---------- the kernel
    def ask(self, start):
        q = next(_queries)
        self.asked = (q, start)
        self.app.table_views[q] = self
        self.kernel.send(inspect='table', q=q, name=self.name, sort=self.sort, desc=self.desc, filter=self.filter,
                         start=max(0, start), count=self.PAGE)

    def answer(self, m):
        if not self.asked or m.get('q') != self.asked[0]:
            return
        self.asked = None
        self.error = m.get('error') or ''
        if self.error:
            return
        self.columns, self.rows, self.start = m['columns'], m['rows'], m['start']
        self.shown, self.total = m['shown'], m['total']
        self.top = min(self.top, max(0, self.shown - 1))

    def row(self, i):
        j = i - self.start
        if 0 <= j < len(self.rows):
            return self.rows[j]
        if self.asked is None:                       # outside the page: the page around it is asked for
            self.ask(max(0, i - self.PAGE // 4))
        return None

    # ---------- keys
    def key(self, app, k):
        page = max(1, app.H - 9)
        if k in ('Esc', 'q'):
            self.done = True
        elif k == 'Up':
            self.top = max(0, self.top - 1)
        elif k == 'Down':
            self.top = max(0, min(self.shown - page, self.top + 1))
        elif k in ('PgUp', 'C-Up'):
            self.top = max(0, self.top - page)
        elif k in ('PgDn', ' '):
            self.top = max(0, min(self.shown - page, self.top + page))
        elif k in ('Home', 'C-Home'):
            self.top = 0
        elif k in ('End', 'C-End'):
            self.top = max(0, self.shown - page)
        elif k == 'Left':
            self.col = max(0, self.col - 1)
        elif k == 'Right':
            self.col = min(max(0, len(self.columns) - 1), self.col + 1)
        elif k == 's' and self.columns:
            if self.sort == self.col:
                self.desc = not self.desc
            else:
                self.sort, self.desc = self.col, False
            self.top = 0
            self.ask(0)
        elif k in ('/', 'f'):
            def ok(vals):
                self.filter = vals[0].strip()
                self.top = 0
                self.ask(0)
                return None
            app.popups.append(InputDialog('Filter %s' % self.name, [Field('Rows with this text (or column=value):', self.filter)], ok, width=70))
        elif k == 'r':
            self.ask(self.top)
        return True

    # ---------- drawing
    def widths(self, w):
        """The width of each column, from what the page shows."""
        sample = self.rows[:60]
        res = [max([3] + [len(r[0]) for r in sample])]
        for c, name in enumerate(self.columns):
            res.append(min(30, max([len(name) + 2] + [len(r[c + 1]) for r in sample if c + 1 < len(r)])))
        return res

    def draw(self, app):
        t = app.theme
        w, h = app.W - 4, app.H - 4
        y, x = 2, 2
        info = '%d rows' % self.total if self.shown == self.total else '%d of %d rows' % (self.shown, self.total)
        draw_box(app, y, x, h, w, '%s — %s' % (self.name, info))
        if self.error:
            app.put(y + 2, x + 2, clip(self.error, w - 4), t.attr('red', 'popup_bg'))
            return None
        if not self.columns:
            app.put(y + 2, x + 2, trm('Asking the kernel…'), t.attr('dim', 'popup_bg', 'i'))
            return None
        self.col = min(self.col, len(self.columns) - 1)
        widths = self.widths(w)
        self.left = min(self.left, self.col)
        while True:                                  # the chosen column is in sight
            used = widths[0] + 1 + sum(widths[c + 1] + 1 for c in range(self.left, self.col + 1))
            if used <= w - 4 or self.left >= self.col:
                break
            self.left += 1
        hy = y + 1
        self.hits = []
        app.put(hy, x + 2, ' ' * (w - 4), t.attr('bright', 'popup_bg', 'b'))
        cx = x + 2 + widths[0] + 1
        for c in range(self.left, len(self.columns)):
            cw = widths[c + 1]
            if cx + cw > x + w - 2:
                break
            arrow = (' ↓' if self.desc else ' ↑') if self.sort == c else ''
            label = clip(self.columns[c], cw - len(arrow)) + arrow
            app.put(hy, cx, label.ljust(cw), t.attr('bright', 'tab_active_bg' if c == self.col else 'popup_bg', 'b'))
            self.hit(hy, cx, cx + cw, lambda c=c: self.key(app, 's') if c == self.col else setattr(self, 'col', c))   # again: sort
            cx += cw + 1
        body = h - 4
        for i in range(body):
            idx = self.top + i
            if idx >= self.shown:
                break
            r = self.row(idx)
            yy = hy + 1 + i
            if r is None:
                app.put(yy, x + 2, '…', t.attr('dim', 'popup_bg'))
                continue
            app.put(yy, x + 2, clip(r[0], widths[0]).rjust(widths[0]), t.attr('dim', 'popup_bg'))
            cx = x + 2 + widths[0] + 1
            for c in range(self.left, len(self.columns)):
                cw = widths[c + 1]
                if cx + cw > x + w - 2:
                    break
                v = r[c + 1] if c + 1 < len(r) else ''
                num = v.replace('.', '', 1).replace('-', '', 1).replace('e', '', 1).isdigit()
                text = clip(v, cw)
                app.put(yy, cx, text.rjust(cw) if num else text.ljust(cw), t.attr('number' if num else 'fg', 'popup_bg', 'b' if c == self.col else ''))
                cx += cw + 1
        hint = trm('←→ column · s sort · / filter · Esc close')
        where = ' %d–%d%s · ' % (self.top + 1, min(self.shown, self.top + body), ' · /%s' % self.filter if self.filter else '')
        app.put(y + h - 1, x + 2, clip(where + hint + ' ', w - 4), t.attr('dim', 'popup_bg'))
        return None


class NotebookVarsMixin:
    @property
    def table_views(self):
        return self.__dict__.setdefault('_table_views', {})

    def kernel_answer(self, kernel, m):
        """What the kernel says about its variables or a table."""
        if m['event'] == 'vars':
            self.nb_vars_kernel = kernel
            self.show_variables(m.get('rows') or [])
        else:
            view = self.table_views.pop(m.get('q'), None)
            if view is not None:
                view.answer(m)
        self.dirty = True

    def python_kernel(self):
        from .notebook import NotebookBuffer
        b = self.buf
        if not isinstance(b, NotebookBuffer):
            b = next((x for x in self.buffers if isinstance(x, NotebookBuffer) and x.uid in self.kernels), None)
        k = self.kernels.get(b.uid) if b is not None else None
        if k is None or k.proc.poll() is not None:
            return None
        return k

    def notebook_variables(self, show=True):
        """View → Notebook Variables: the names the cells have made."""
        k = self.python_kernel()
        if k is None:
            if show:
                self.status('Run a cell of a notebook first: its variables are those of its kernel')
            return
        from .notebook import ForeignKernel
        if isinstance(k, ForeignKernel):
            if show:
                self.status('Variables are shown for notebooks in Python', error=True)
            return
        k.send(inspect='vars', q=0)
        if show:
            self.show_bottom('Variables', focus=True)

    def show_variables(self, rows):
        items = [([(trm('Variables of the kernel'), 'bright', 'b'), ('   ' + trm('Enter: view a table · r refresh'), 'dim', 'i')], None)]
        if not rows:
            items.append(([('  ' + trm('No variables yet'), 'dim', 'i')], None))
        for name, typ, size, value, table in rows:
            items.append(([('  ▦ ' if table else '  • ', 'accent' if table else 'dim', ''), (name, 'fg', 'b'), ('  ' + typ, 'keyword', ''),
                           ('  ' + size, 'yellow', '') if size else ('', 'dim', ''), ('  ' + value, 'dim', '')],
                          {'kind': 'variable', 'name': name, 'table': table}))
        sel = self.list_sel.get('Variables', 1)
        self.lists['Variables'] = items
        self.list_sel['Variables'] = max(0, min(sel, len(items) - 1))

    def view_table(self, name):
        k = getattr(self, 'nb_vars_kernel', None) or self.python_kernel()
        if k is None:
            return
        self.popups.append(TableViewer(self, k, name))

    def variables_key(self, k):
        if k in ('r', 'F5'):
            self.notebook_variables(show=False)
            return True
        return False

    def list_open(self, tab):
        if tab == 'Variables':
            items = self.lists.get('Variables', [])
            sel = self.list_sel.get('Variables', 0)
            it = items[sel][1] if 0 <= sel < len(items) else None
            if it and it['table']:
                self.view_table(it['name'])
            elif it:
                self.status('%s is not a table' % it['name'])
            return
        super().list_open(tab)

    def cell_done(self, kernel):
        """After a cell: the variables are shown as they are now."""
        if self.bottom_visible and self.bottom_tab == 'Variables':
            kernel.send(inspect='vars', q=0)

    def add_menus(self, menus):
        for title, items in menus:
            if title == 'View':
                at = next((i for i, it in enumerate(items) if it and it[0] == 'Containers'), len(items) - 1)
                items.insert(at + 1, ('Notebook Variables', '', self.notebook_variables))
