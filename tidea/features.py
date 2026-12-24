"""IDE features on top of the core actions: bookmarks, Search Everywhere, Replace in Path, autosave and crash
recovery, inlay hints, language-server code actions, refactorings, context menus, hover documentation,
Markdown preview, soft wrap / sticky lines and Claude inline edits / commit messages."""
import hashlib
import heapq
import json
import os
import re
import threading
import time

from . import editorx, notebook, refactor, servers, textfile
from .lsp import from_units, line_at, to_units
from .project import CACHE_HOME, places, value_of
from .util import clip, fuzzy, rel, swidth, time_limit, user_regex, vcol, col_from_vcol, word_bounds, cw, TAB
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, draw_box
from . import errlog
from .hooks import menu_add

LITERAL_ARG = re.compile(r'''^(?:-?\d[\w.]*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|true|false|null|None|True|False|nil|nullptr|NULL|new\s.*|\[.*\]|\{.*\})$''')
MNEMONICS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'


class SearchEverywhere(ListPopup):
    TABS = ('All', 'Classes', 'Files', 'Symbols', 'Actions')

    def __init__(self, app, tab='All'):
        self.app = app
        self.tab = self.TABS.index(tab) if tab in self.TABS else 0
        self._cache = {}
        self.server_query, self.server_items = '', []        # symbols from the language servers
        self._matched = {}               # source -> (query, matching items)
        super().__init__('', [], self._pick, provider=self._provide, width=104,
                         placeholder='Type to search classes, files, symbols and actions · Tab switches the tab')

    @property
    def title(self):
        from .i18n import tr
        return tr('Search Everywhere') + ':  ' + '  '.join(('[%s]' % tr(t)) if i == self.tab else tr(t) for i, t in enumerate(self.TABS))

    @title.setter
    def title(self, v):
        pass

    def key(self, app, k):
        if k in ('Tab', 'S-Tab'):
            self.tab = (self.tab + (1 if k == 'Tab' else -1)) % len(self.TABS)
            self.refilter()
            return True
        return super().key(app, k)

    def _source(self, name):
        if name not in self._cache:
            self._cache[name] = getattr(self.app, 'se_' + name.lower())()
        return self._cache[name]

    def _provide(self, q):
        tab = self.TABS[self.tab]
        names = ['Classes', 'Files', 'Symbols', 'Actions'] if tab == 'All' else [tab]
        res = []
        for n in names:
            found = []
            source = self._source(n)
            last_q, matched = self._matched.get(n, (None, None))
            if q and last_q and q.startswith(last_q):           # one more letter: only what matched before can match
                source = matched
            for it in source:
                if not q:
                    if tab == 'All' and n in ('Symbols', 'Actions'):
                        continue
                    it.score = 0
                    found.append(it)
                    continue
                s = fuzzy(q, it.label)
                if s is None and it.detail and n == 'Actions':
                    s2 = fuzzy(q, it.detail)
                    s = s2 - 2000 if s2 is not None else None
                if s is not None:
                    it.score = s
                    found.append(it)
            self._matched[n] = (q, found)
            if q and n in ('Classes', 'Symbols'):
                self.app.search_server_symbols(self, q)
                found = found + servers.matching(self.server_items, n == 'Classes', q, {it.value[:2] for it in found})
            limit = 8 if tab == 'All' else 300
            found = heapq.nsmallest(limit, found, key=lambda it: (-it.score, it.label.lower()))
            if found:
                if tab == 'All':
                    res.append(ListItem(n, sep=True))
                res += found
        return res

    def reload(self):
        """The background search for symbols has found more."""
        self._cache, self._matched = {}, {}
        self._show_again()

    def server_found(self, items):
        self.server_items = items
        self._show_again()

    def _show_again(self):
        old = self.view[self.sel] if 0 <= self.sel < len(self.view) else None
        self.refilter()
        if old is not None:              # Enter must still open the item the user is looking at
            self.sel = next((i for i, it in enumerate(self.view) if not it.sep and (it.label, it.right, it.value) == (old.label, old.right, old.value)),
                            self.sel)

    def _pick(self, it):
        v = it.value
        if callable(v):
            self.app.post(v)
        elif isinstance(v, tuple):
            f, r, c = v
            self.app.open_file(f, r, c)


class TipPopup:
    """Non-modal tooltip (hover documentation)."""

    def __init__(self, y, x, title, lines):
        self.y, self.x, self.title, self.lines = y, x, title, lines


class FeaturesMixin:
    # ================================================================ bookmarks
    def _bm(self):
        bm = getattr(self, 'bookmarks', None)
        if bm is None:
            bm = self.bookmarks = {}
        return bm

    def toggle_bookmark(self, mnemonic=''):
        b = self.buf
        if not b or not b.path:
            return
        marks = self._bm().setdefault(b.path, {})
        if b.row in marks and not mnemonic:
            del marks[b.row]
            self.status('Bookmark removed')
        else:
            if mnemonic:
                for p, rows in self._bm().items():
                    for r in [r for r, m in rows.items() if m == mnemonic]:
                        del rows[r]
            marks[b.row] = mnemonic
            self.status('Bookmark %sat line %d' % (mnemonic + ' ' if mnemonic else '', b.row + 1))
        if not marks:
            self._bm().pop(b.path, None)

    def bookmark_mnemonic(self):
        b = self.buf
        if not b or not b.path:
            return
        cur = self._bm().get(b.path, {}).get(b.row, '')
        used = {m: (p, r) for p, rows in self._bm().items() for r, m in rows.items() if m}
        items = [ListItem(m, ('used: %s:%d' % (os.path.basename(used[m][0]), used[m][1] + 1)) if m in used else '', m,
                          'bulb' if m == cur else 'action') for m in MNEMONICS]
        self.popups.append(ListPopup('Bookmark with Mnemonic (type 0-9 or A-Z)', items, lambda it: self.toggle_bookmark(it.value),
                                     width=50))

    def show_bookmarks(self):
        items = []
        root = self.project.root
        for p, rows in sorted(self._bm().items()):
            lines = self._file_lines(p)
            for r, m in sorted(rows.items()):
                text = lines[r].strip() if r < len(lines) else ''
                items.append(ListItem(('%s  ' % m if m else '⚑  ') + '%s:%d' % (rel(p, root), r + 1), text[:70], (p, r), 'bulb'))
        if not items:
            self.status('No bookmarks: F11 toggles one, Ctrl+F11 sets one with a mnemonic')
            return

        def pick(it):
            p, r = it.value
            self.open_file(p, r, 0)
        self.popups.append(ListPopup('Bookmarks (F11 toggle · Ctrl+F11 mnemonic)', items, pick, width=96))

    def goto_bookmark(self, m):
        for p, rows in self._bm().items():
            for r, mm in rows.items():
                if mm == m:
                    self.open_file(p, r, 0)
                    return
        self.status('No bookmark %s' % m)

    def shift_bookmarks(self, path, row, delta):
        rows = self._bm().get(path)
        if not rows or not delta:
            return
        new = {}
        for r, m in rows.items():
            new[max(row, r + delta) if r > row else r] = m
        self._bm()[path] = new

    def _file_lines(self, path):
        b = next((x for x in self.buffers if x.path == path), None)
        if b:
            return b.lines
        try:
            return notebook.file_text(path).split('\n')
        except OSError:
            return []

    # ================================================================ recent locations
    def recent_locations(self):
        root = self.project.root
        seen, items = set(), []
        for p, r, c in reversed(self.nav_back[-60:]):
            if (p, r) in seen or not os.path.exists(p):
                continue
            seen.add((p, r))
            lines = self._file_lines(p)
            text = lines[r].strip() if r < len(lines) else ''
            items.append(ListItem('%s:%d' % (os.path.basename(p), r + 1), text[:80], (p, r, c), 'file',
                                  right=os.path.dirname(rel(p, root))))
        if not items:
            self.status('No recent locations yet')
            return
        self.popups.append(ListPopup('Recent Locations', items, lambda it: self.open_file(*it.value), width=110))

    # ================================================================ Search Everywhere
    def search_everywhere(self, tab='All'):
        if not self.project:
            return
        self.refresh_index(force=True)
        self.popups.append(SearchEverywhere(self, tab))

    def se_classes(self):
        res = []
        root = self.project.root
        for name, q, f, t, info in self.project.classes():
            res.append(ListItem(name, q.rpartition('.')[0], (f, t.line, t.col),
                                t.kind if t.kind in ('interface', 'enum', 'record') else 'class', right=rel(f, root)))
        for name, kind, f, r, c in self.symbol_index():
            if kind in ('class', 'struct', 'enum', 'trait', 'interface', 'type'):
                res.append(ListItem(name, kind, (f, r, c), 'class', right=rel(f, root)))
        return res

    def se_files(self):
        root = self.project.root
        return [ListItem(os.path.basename(f), os.path.dirname(rel(f, root)), (f, None, None), 'file') for f in self.project.all_files()]

    def se_symbols(self):
        res = []
        root = self.project.root
        short = {}

        def where(f):
            if f not in short:
                short[f] = rel(f, root)
            return short[f]
        for name, q, f, t, info in self.project.classes():
            for m in t.members:
                if m.kind in ('method', 'ctor', 'field'):
                    res.append(ListItem(m.label() if m.kind != 'field' else m.name, t.name, (f, m.line, m.col),
                                        'method' if m.kind != 'field' else 'field', right=where(f)))
        for name, kind, f, r, c in self.symbol_index():
            if kind not in ('class', 'struct', 'enum', 'trait', 'interface', 'type'):
                res.append(ListItem(name, kind, (f, r, c), 'method' if kind == 'function' else 'field', right=where(f)))
        return res

    def se_actions(self):
        res = []
        for title, items in self.menus():
            for it in items:
                if it:
                    res.append(ListItem(it[0], '%s menu' % title, it[2], 'action', right=it[1]))
        extra = [('Toggle Soft Wrap', self.toggle_soft_wrap), ('Toggle Inlay Hints', self.toggle_inlays),
                 ('Toggle Indent Guides', lambda: self.toggle_view_option('indent_guides')),
                 ('Toggle Rainbow Brackets', lambda: self.toggle_view_option('rainbow')),
                 ('Toggle Sticky Lines', lambda: self.toggle_view_option('sticky')),
                 ('Toggle Autosave', lambda: self.toggle_view_option('autosave'))]
        for label, fn in extra:
            res.append(ListItem(label, 'View', fn, 'action'))
        return res

    _SYM_RX = [
        ('function', re.compile(r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+|const\s+|unsafe\s+)*fn\s+(\w+)')),
        ('struct', re.compile(r'^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|union)\s+(\w+)')),
        ('function', re.compile(r'^\s*(?:async\s+)?def\s+(\w+)')),
        ('class', re.compile(r'^\s*class\s+(\w+)')),
        ('function', re.compile(r'^\s*func\s+(?:\([^)]*\)\s*)?(\w+)')),
        ('type', re.compile(r'^\s*type\s+(\w+)\s+(?:struct|interface)')),
        ('function', re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)')),
        ('function', re.compile(r'^\s*(?:[\w@]+\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)')),
        ('class', re.compile(r'^\s*(?:(?:data|sealed|abstract|open|enum|export|public|private|internal)\s+)*(?:class|interface|object)\s+(\w+)')),
        ('function', re.compile(r'^(?!\s*(?:return|else|if|for|while|switch|case|#)\b)[\w:*&<>\s]+?\b(\w+)\s*\([^;]*\)\s*(?:const\s*)?\{?\s*$')),
    ]

    def scan_symbols(self, lines, path=''):
        """[(name, kind, row, col)] of the top-level declarations in a source file."""
        res = []
        if path.lower().endswith(('.asm', '.nasm', '.s')):
            for r, line in enumerate(lines[:20000]):
                m = re.match(r'\s*([^\W\d][\w$]*)\s*:', line)
                if m:
                    res.append((m.group(1), 'function', r, m.start(1)))
            return res
        for r, line in enumerate(lines[:20000]):
            if not line or line[0] in ' \t' and not line.lstrip().startswith(('def ', 'fn ', 'pub fn', 'func ', 'fun ', 'async def', 'class ')):
                continue
            for kind, rx in self._SYM_RX:
                m = rx.match(line)
                if m:
                    name = m.group(m.lastindex)
                    if name in refactor.KEYWORDS:
                        break
                    res.append((name, m.group(1) if kind == 'struct' else kind, r, max(0, line.find(name))))
                    break
        return res

    def symbol_index(self):
        """[(name, kind, path, row, col)] of top-level declarations in non-Java sources. In big projects the files are read
        in the background; until then the result is what is known already."""
        project = self.project
        if getattr(self, '_sym_project', None) is not project:
            self._sym_project, self._sym_files, self._sym_time, self._sym_busy, self._sym_list = project, {}, 0, False, []
        if time.time() - self._sym_time < 10 or self._sym_busy:
            return self._sym_list
        from .languages import EXTS
        exts = tuple(e for lang, ex in EXTS.items() if lang != 'java' for e in ex)
        known = self._sym_files
        texts = {b.path: (('buf', b.uid, b.version), list(b.lines)) for b in self.buffers if b.path and b.path.endswith(exts)}

        def work(files):
            new = {}
            for f in files:
                try:
                    if f in texts:
                        stamp = texts[f][0]
                    else:
                        st = os.stat(f)
                        stamp = (st.st_mtime_ns, st.st_size)
                    hit = known.get(f)
                    new[f] = hit if hit and hit[0] == stamp else \
                        (stamp, self.scan_symbols(texts[f][1] if f in texts else textfile.read(f)[0].split('\n'), f))
                except OSError:
                    continue
            return new, [(name, kind, f, r, c) for f, (_, found) in new.items() for name, kind, r, c in found]

        def take(result):
            self._sym_files, self._sym_list = result
            self._sym_time, self._sym_busy = time.time(), False

        def ready(result):
            if self.project is not project:
                return
            changed = result[1] != self._sym_list
            take(result)
            for p in self.popups if changed else ():
                if isinstance(p, SearchEverywhere):
                    p.reload()
            self.dirty = True

        def background():
            try:
                result = work(files or project.searched_files(exts, limit=3000))
            except Exception:  # noqa: BLE001 - the next search tries again
                self.log_error()
                result = known, self._sym_list
            self.post(lambda: ready(result))
        files = project.searched_files(exts, limit=3000) if not known else None
        if files is not None and len(files) <= 150 or files is None and len(known) <= 150:
            take(work(files if files is not None else project.searched_files(exts, limit=3000)))
        else:
            self._sym_busy = True
            threading.Thread(target=background, daemon=True).start()
        return self._sym_list

    # ================================================================ Find / Replace in Path
    def replace_in_path(self):
        self.find_in_files(replace=True)

    def find_in_files(self, replace=False):
        b = self.buf
        init = b.sel_text() if b and b.sel() and '\n' not in b.sel_text() else ''
        last = getattr(self, '_fip_last', {})
        fields = [Field('Text to find:', init or last.get('q', ''))]
        if replace:
            fields.append(Field('Replace with:', last.get('r', '')))
        fields += [Field('File mask (e.g. *.java, *.py; empty = all files):', last.get('mask', '')),
                   Field('Options:', choices=['plain text', 'match case', 'whole words', 'regular expression'])]
        fields[-1].choice = last.get('opt', 0)

        def ok(vals):
            if replace:
                q, r, mask, opt = vals
            else:
                q, mask, opt = vals
                r = None
            if not q:
                return 'Enter text to find'
            try:
                rx = self._fip_regex(q, opt)
                if r and opt == 'regular expression':
                    rx.sub(r, '')                   # is the replacement right?
                self._fip_last = {'q': q, 'r': r or '', 'mask': mask, 'opt': fields[-1].choice}
                self._fip_search(q, rx, r, mask.strip(), opt)
            except (re.error, IndexError) as e:
                return 'Bad regular expression: %s' % e
        self.popups.append(InputDialog('Replace in Path' if replace else 'Find in Path', fields, ok, width=72,
                                       hint='Results appear in the Find tool window' + (' — A replaces all, Enter previews a file' if replace else '')))

    @staticmethod
    def _fip_regex(q, opt):
        pat = q if opt == 'regular expression' else re.escape(q)
        if opt == 'whole words':
            pat = r'\b' + pat + r'\b'
        return user_regex(pat, 0 if opt in ('match case', 'regular expression') else re.I)

    def _fip_search(self, q, rx, repl, mask, opt):
        import fnmatch
        pats = [m.strip() for m in re.split(r'[,;]', mask) if m.strip()]
        root = self.project.root
        bufs = {x.path: x for x in self.buffers}
        items, files = [], {}
        for f in self.project.all_files():
            if pats and not any(fnmatch.fnmatch(os.path.basename(f), p) for p in pats):
                continue
            if f in bufs:
                lines = bufs[f].lines
            else:
                try:
                    if os.path.getsize(f) > 2 * 1024 * 1024:
                        continue
                    with textfile.open_regular(f) as fh:
                        data = fh.read()
                    if b'\0' in data[:4096]:
                        continue
                    text = notebook.file_text(f, data)
                    if opt != 'regular expression' and not rx.search(text):
                        continue
                    lines = text.split('\n')
                except OSError:
                    continue
            with time_limit():
                found = [(i, line, [m for m in rx.finditer(line) if m.end() > m.start()]) for i, line in enumerate(lines)]
            for i, line, ms in found:
                for m in ms:
                    j, e = m.start(), m.end()
                    segs = [('%s:%d  ' % (rel(f, root), i + 1), 'link', ''), (line[:j].lstrip()[-60:], 'fg', ''),
                            (line[j:e], 'match', 'b' if repl is None else 's')]
                    if repl is not None:
                        try:
                            new = m.expand(repl) if opt == 'regular expression' else repl
                        except (re.error, IndexError):
                            new = repl
                        segs.append((new, 'green', 'b'))
                    segs.append((line[e:][:200], 'fg', ''))
                    items.append((segs, (f, i, j)))
                    files.setdefault(f, 0)
                    files[f] += 1
                    if len(items) > 5000:
                        break
        self.lists['Find'] = items
        self.list_sel['Find'] = 0
        n = len(items)
        if repl is None:
            self.find_title = "'%s' in %s — %d match%s in %d file%s" % (q, mask or 'all files', n, '' if n == 1 else 'es',
                                                                       len(files), '' if len(files) == 1 else 's')
            self.fip_replace = None
        else:
            self.find_title = "Replace '%s' → '%s' — %d match%s in %d file%s   A: Replace All · Enter: preview file · Esc" % (
                q, repl, n, '' if n == 1 else 'es', len(files), '' if len(files) == 1 else 's')
            self.fip_replace = (rx, repl, opt, sorted(files))
        self.show_bottom('Find', focus=True)

    def _fip_new_text(self, path, rx, repl, opt):
        lines = self._file_lines(path)
        out = []
        for line in lines:
            if opt == 'regular expression':
                out.append(rx.sub(repl, line))
            else:
                out.append(rx.sub(lambda m: repl, line))
        return '\n'.join(lines), '\n'.join(out)

    def fip_preview(self, path):
        from .diffview import DiffPopup
        st = getattr(self, 'fip_replace', None)
        if not st:
            return
        rx, repl, opt, files = st
        old, new = self._fip_new_text(path, rx, repl, opt)
        self.popups.append(DiffPopup('Replace preview — %s' % rel(path, self.project.root), old, new, 'current', 'after replace',
                                     buttons=[('Replace in this file', 'r', lambda: self.fip_apply([path])),
                                              ('Replace All', 'A', lambda: self.fip_apply(files))]))

    def fip_apply(self, paths=None):
        st = getattr(self, 'fip_replace', None)
        if not st:
            return
        rx, repl, opt, files = st
        paths = paths or files
        bufs = {x.path: x for x in self.buffers}
        total = 0
        for p in paths:
            old, new = self._fip_new_text(p, rx, repl, opt)
            if old == new:
                continue
            total += 1
            b = bufs.get(p)
            if b is not None:
                b.snapshot('edit')
                b.lines = new.split('\n')
                b.changed(0)
                b.clamp()
            else:
                try:
                    self.history.record(p, old, 'before Replace in Path')
                    notebook.rewrite(p, new)
                except OSError as e:
                    self.status('Cannot write %s: %s' % (p, e), error=True)
        self.fip_replace = None
        self.lists['Find'] = []
        self.find_title = 'Replaced in %d file%s (Ctrl+Z in an open file or Local History undoes it)' % (total, '' if total == 1 else 's')
        self.status(self.find_title)

    # ================================================================ autosave, crash recovery, focus
    def view_opt(self, name, default=True):
        from . import updater
        return updater.setting('view_' + name, default)

    def toggle_view_option(self, name):
        from . import updater
        st = updater.settings()
        defaults = {'autosave': True, 'indent_guides': True, 'rainbow': True, 'sticky': True, 'inlays': True, 'vim': False}
        st['view_' + name] = not st.get('view_' + name, defaults.get(name, True))
        updater.save_settings(st)
        self.status('%s: %s' % (name.replace('_', ' ').capitalize(), 'on' if st['view_' + name] else 'off'))

    def note_activity(self):
        self.last_activity = time.time()

    def autosave_tick(self):
        now = time.time()
        if now - getattr(self, '_last_autosave_check', 0) < 1:
            return
        self._last_autosave_check = now
        idle = now - getattr(self, 'last_activity', now)
        dirty = self.unsaved()
        if idle >= 15 and self.autosave(dirty):
            return
        if now - getattr(self, '_last_recovery', 0) >= 5:
            self._last_recovery = now
            self.write_recovery(dirty)
        if now - getattr(self, '_last_ws_save', 0) >= 30:
            self._last_ws_save = now
            self.save_workspace()

    def autosave(self, dirty):
        """Save edited files; True when all are saved. Never overwrites a file that another program changed, and tries
        a file that could not be saved again only after the next edit."""
        todo = [b for b in dirty if not b.conflict and getattr(b, '_autosave_failed', None) != b.version]
        if not todo or not self.view_opt('autosave'):
            return False
        for b in todo:
            if not self.save_buffer(b, ask=False):
                b._autosave_failed = b.version
        self.project.invalidate_tree()
        if self.analyzer:
            self.analyzer.schedule(0.2)
        self.save_workspace()
        return not self.unsaved()

    def focus_lost(self):
        if self.project:
            self.autosave(self.unsaved())

    def _recovery_dir(self):
        return os.path.join(CACHE_HOME, 'recovery')

    def _recovery_file(self, path):
        return os.path.join(self._recovery_dir(), hashlib.sha1(path.encode('utf-8', 'replace')).hexdigest()[:20] + '.json')

    def write_recovery(self, dirty):
        try:
            os.makedirs(self._recovery_dir(), exist_ok=True)
        except OSError:
            return
        keep = set()
        for b in dirty:
            f = self._recovery_file(b.path)
            keep.add(f)
            if getattr(b, '_recovery_version', None) == b.version:
                continue
            try:
                textfile.write_bytes(f, json.dumps({'path': b.path, 'time': time.time(), 'text': b.text()}).encode('ascii'))
                b._recovery_version = b.version
            except OSError:
                pass
        for b in self.buffers:
            if b.path and not b.modified:
                f = self._recovery_file(b.path)
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except OSError:
                        pass

    def drop_recovery(self, buffers):
        """The user chose not to save: do not offer the edits again at the next start."""
        for b in buffers:
            if b.path and os.path.exists(self._recovery_file(b.path)):
                try:
                    os.remove(self._recovery_file(b.path))
                except OSError:
                    pass

    def check_recovery(self):
        d = self._recovery_dir()
        if not os.path.isdir(d) or not self.project:
            return
        found = []
        root = self.project.root
        for n in os.listdir(d):
            p = os.path.join(d, n)
            try:
                with open(p, encoding='utf-8') as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            path = data.get('path', '') if isinstance(data, dict) else ''
            if not isinstance(path, str) or not path.startswith(root + os.sep):
                continue
            try:
                disk = notebook.file_text(path)
            except OSError:
                disk = ''
            if disk != data.get('text', ''):
                found.append((path, data.get('text', ''), p, data.get('time', 0)))
            else:
                try:
                    os.remove(p)
                except OSError:
                    pass
        if not found:
            return

        def recover():
            for path, text, rec, _ in found:
                try:
                    if not os.path.exists(path):
                        textfile.write_bytes(path, b'')
                except OSError as e:
                    self.status('Cannot create %s: %s' % (path, e.strerror or e), error=True)
                b = self.open_file(path, focus=False)
                if b is None:
                    continue                 # keep the copy: it is the only one
                b.snapshot('edit')
                b.lines = text.split('\n')
                b.changed(0)
                b.clamp()
                try:
                    os.remove(rec)
                except OSError:
                    pass
            self.status('Recovered unsaved changes in %d file%s — check and save them' % (len(found), '' if len(found) == 1 else 's'))

        def discard():
            for _, _, rec, _ in found:
                try:
                    os.remove(rec)
                except OSError:
                    pass
        names = '\n'.join('%s (%s)' % (rel(p, root), time.strftime('%Y-%m-%d %H:%M', time.localtime(t))) for p, _, _, t in found[:8])
        self.popups.append(ConfirmDialog('Unsaved changes from the last session',
                                         'Terminal IDEA was closed with unsaved changes in:\n' + names,
                                         [('Recover', recover), ('Discard', discard), ('Later', None)]))

    # ================================================================ inlay hints
    def toggle_inlays(self):
        self.toggle_view_option('inlays')
        self._inlay_cache = {}

    def inlay_hints(self, b, li):
        """[(col, text, kind)] for line li; kind 'param' sticks to the following character, 'type' to the previous."""
        if not b.lang or getattr(b, 'soft_wrap', False) or not self.view_opt('inlays') or len(b.lines) > 20000:
            return ()
        cache = getattr(self, '_inlay_cache', None)
        if cache is None:
            cache = self._inlay_cache = {}
        ent = cache.get(b.uid)
        if ent is None or ent['version'] != b.version:
            old = ent
            ent = cache[b.uid] = {'version': b.version, 'rows': {}, 'lsp': None, 'lsp_range': None, 'pending': False}
            if old and old.get('pending'):
                ent['pending'] = True
        if ent['lsp'] is not None:
            return ent['lsp'].get(li, ())
        idx = self._param_index(b)
        if ent.get('idx') is not idx:            # computed in the background: newer than these rows
            ent['idx'], ent['rows'] = idx, {}
        if li not in ent['rows']:
            try:
                ent['rows'][li] = self.builtin_param_hints(b, li)
            except Exception:  # noqa: BLE001
                ent['rows'][li] = ()
        return ent['rows'][li]

    def request_lsp_inlays(self, b, r1, r2):
        lsp = getattr(self, 'lsp', None)
        if not lsp or not b.path or not b.lang or not lsp.active(b.lang) or not self.view_opt('inlays'):
            return
        c = lsp.clients.get(b.lang)
        if not c or not c.capabilities.get('inlayHintProvider'):
            return
        ent = getattr(self, '_inlay_cache', {}).get(b.uid)
        if ent is None or ent['pending'] or (ent['lsp'] is not None and ent['lsp_range'] and ent['lsp_range'][0] <= r1 and r2 <= ent['lsp_range'][1]):
            return
        if time.time() - getattr(b, '_last_edit_time', 0) < 0.4:
            return
        ent['pending'] = True
        version, text, path = b.version, b.text(), b.path
        lo, hi = max(0, r1 - 50), min(len(b.lines), r2 + 50)

        def work():
            rows = {}
            try:
                c.sync(path, text)
                lines = text.split('\n')
                res = c.request('textDocument/inlayHint', {'textDocument': {'uri': __import__('tidea.lsp', fromlist=['x']).path_to_uri(path)},
                                                           'range': {'start': {'line': lo, 'character': 0}, 'end': {'line': hi, 'character': 0}}},
                                timeout=6) or []
                for h in res:
                    pos = h.get('position', {})
                    label = h.get('label', '')
                    if isinstance(label, list):
                        label = ''.join(p.get('value', '') for p in label)
                    label = label.strip()
                    if not label:
                        continue
                    kind = 'param' if h.get('kind') == 2 else 'type'
                    if kind == 'param':
                        label = label.rstrip(':') + ': '
                    elif not label.startswith((':', '->', '=')):
                        label = ' ' + label if h.get('paddingLeft') else label
                    row = pos.get('line', 0)
                    rows.setdefault(row, []).append((from_units(line_at(lines, row), pos.get('character', 0)), label, kind))
            except Exception:  # noqa: BLE001
                rows = None

            def done():
                e2 = getattr(self, '_inlay_cache', {}).get(b.uid)
                if e2 is None:
                    return
                e2['pending'] = False
                if e2['version'] == version and rows is not None:
                    e2['lsp'] = {k: sorted(v) for k, v in rows.items()}
                    e2['lsp_range'] = (lo, hi)
            self.post(done)
        threading.Thread(target=work, daemon=True).start()

    def _param_index(self, b):
        if b.lang == 'asm':
            return {}
        if b.lang != 'java':
            return self.overlay(b, 'params', b.version, lambda s: refactor.function_params_index(s.lines, s.lang), {})
        if not self.project:
            return {}
        index = self.project.index

        def java(s):
            counts = {}
            for q, f, t, info in (x for lst in list(index.values()) for x in lst):
                for m in t.members:
                    if m.kind in ('method', 'ctor') and m.params.strip():
                        names = [refactor.param_name(p, 'java') for p in refactor.split_params(m.params)]
                        key2 = (m.name, len(names))
                        if key2 in counts and counts[key2] != names:
                            counts[key2] = None
                        else:
                            counts[key2] = names
            return {k: v for k, v in counts.items() if v}
        return self.overlay(b, 'params', self.project.index_version, java, {}, slow=len(index) > 300)

    def builtin_param_hints(self, b, li):
        line = b.lines[li]
        if '(' not in line:
            return ()
        toks = b.hl.tokens(li)
        masked = refactor.code_mask(line, toks)
        idx = self._param_index(b)
        if not idx:
            return ()
        hints = []
        for m in re.finditer(r'(?<![\w$])([A-Za-z_][\w$]*)\s*\(', masked):
            name = m.group(1)
            if name in refactor.KEYWORDS:
                continue
            before = masked[:m.start()].rstrip()
            if re.search(r'(?:\bdef|\bfn|\bfunc|\bfun|\bfunction)$', before) or (b.lang in ('java', 'c', 'cpp') and re.search(r'[\w>\]]\s*$', masked[:m.start()]) and not re.search(r'\b(?:return|new|else|throw)\s*$', masked[:m.start()])):
                continue
            o = m.end() - 1
            cpos = refactor.matching_paren(masked, o)
            if cpos < 0:
                continue
            spans = refactor.split_top_level(line[o + 1:cpos], masked[o + 1:cpos])
            if not spans:
                continue
            params = idx.get((name, len(spans))) if b.lang == 'java' else idx.get(name)
            if not params or len(params) != len(spans):
                continue
            for (s, e), pname in zip(spans, params):
                arg = line[o + 1 + s:o + 1 + e]
                a = arg.strip()
                if not a or not LITERAL_ARG.match(a) or a == pname or (b.lang == 'python' and re.match(r'^\w+\s*=', a)):
                    continue
                col = o + 1 + s + (len(arg) - len(arg.lstrip()))
                hints.append((col, pname + ': ', 'param'))
        return tuple(sorted(hints))

    def disp_col(self, b, li, col, hints=None):
        """Screen column (before hscroll) of a character, counting inlay hints."""
        line = b.lines[li]
        v = vcol(line, min(col, len(line)))
        if hints is None:
            hints = self.inlay_hints(b, li)
        for hc, text, kind in hints:
            if hc < col or (hc == col and kind == 'param'):
                v += swidth(text)
        return v

    def col_at(self, b, li, x):
        """Inverse of disp_col: character column at screen column x (before hscroll)."""
        hints = self.inlay_hints(b, li)
        line = b.lines[li]
        if not hints:
            return col_from_vcol(line, x)
        for c in range(len(line) + 1):
            if self.disp_col(b, li, c + 1, hints) > x if c < len(line) else True:
                return c
        return len(line)

    # ================================================================ code actions and refactorings
    def lsp_code_actions(self, b, kinds=None):
        """ListItems for the language server's quick fixes / refactorings at the caret (or selection)."""
        c = self.lsp_for(b, wait=2)
        if c is None or not c.capabilities.get('codeActionProvider'):
            return []
        s = b.sel()
        (r1, c1), (r2, c2) = s if s else ((b.row, b.col), (b.row, b.col))
        raw = [d for d in getattr(self, 'lsp_raw', {}).get(os.path.realpath(b.path), [])
               if d.get('range', {}).get('start', {}).get('line', -1) <= r2 and d.get('range', {}).get('end', {}).get('line', -1) >= r1]
        from .lsp import path_to_uri
        params = {'textDocument': {'uri': path_to_uri(b.path)},
                  'range': {'start': {'line': r1, 'character': to_units(b.lines[r1], c1)},
                            'end': {'line': r2, 'character': to_units(b.lines[r2], c2)}},
                  'context': {'diagnostics': raw, 'triggerKind': 1}}
        if kinds:
            params['context']['only'] = kinds
        try:
            res = c.request('textDocument/codeAction', params, timeout=6) or []
        except Exception as e:  # noqa: BLE001
            self.status('%s: %s' % (c.name, e), error=True)
            return []
        items = []
        for a in res:
            if a.get('disabled'):
                continue
            kind = a.get('kind', '') if 'edit' in a or 'kind' in a else ''
            icon = 'bulb' if kind.startswith('quickfix') or a.get('isPreferred') else 'action'
            items.append(ListItem(a.get('title', '?'), kind or c.name, (c, a), icon))
        return items

    def apply_code_action(self, client, action):
        def work():
            a = action
            try:
                if 'command' in a and isinstance(a.get('command'), str):
                    client.request('workspace/executeCommand', {'command': a['command'], 'arguments': a.get('arguments', [])}, timeout=30)
                    return
                if 'edit' not in a and 'command' not in a and client.capabilities.get('codeActionProvider', {}) and \
                        isinstance(client.capabilities.get('codeActionProvider'), dict) and \
                        client.capabilities['codeActionProvider'].get('resolveProvider'):
                    a = client.request('codeAction/resolve', a, timeout=15) or a
                if a.get('edit'):
                    ed = a['edit']
                    self.post(lambda: (self.apply_workspace_edit(ed), self.status('Applied: %s' % a.get('title', ''))))
                cmd = a.get('command')
                if isinstance(cmd, dict):
                    client.request('workspace/executeCommand', {'command': cmd.get('command'), 'arguments': cmd.get('arguments', [])}, timeout=30)
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                self.post(lambda: self.status('%s: %s' % (client.name, msg), error=True))
        threading.Thread(target=work, daemon=True).start()

    def quick_fix(self):
        """Alt+Enter: the IDE's own intentions plus the language server's code actions and refactorings."""
        b = self.buf
        if not b:
            return
        before = len(self.popups)
        super().quick_fix()
        own = None
        if len(self.popups) > before and isinstance(self.popups[-1], ListPopup):
            own = self.popups.pop()
        items = list(own.items) if own else []
        if b.lang:
            lsp_items = self.lsp_code_actions(b)
            if lsp_items:
                if items:
                    items.append(ListItem('', sep=True))
                items += lsp_items
            ref = self.refactor_items(b)
            if ref:
                items.append(ListItem('Refactor', sep=True))
                items += ref
        if self.status_text == 'No intentions available here':
            self.status_text = ''
        if not items:
            self.status('No intentions available here')
            return

        def pick(it):
            v = it.value
            if isinstance(v, tuple) and len(v) == 2 and hasattr(v[0], 'request'):
                self.apply_code_action(*v)
            elif callable(v):
                v()
        self.popups.append(ListPopup('Intention actions', items, pick, anchor=self.caret_anchor(), width=72))

    def refactor_items(self, b):
        items = []
        if b.sel() and '\n' not in b.sel_text():
            items.append(ListItem('Extract Variable…', 'Ctrl+Alt+V', self.extract_variable_action, 'action'))
        if b.sel():
            items.append(ListItem('Extract Method…', 'Ctrl+Alt+M', self.extract_method_action, 'action'))
        else:
            name, _ = refactor.identifier_at(b.lines[b.row], b.col)
            if name and name not in refactor.KEYWORDS:
                items.append(ListItem("Inline Variable '%s'" % name, 'Ctrl+Alt+N', self.inline_action, 'action'))
        if refactor.function_name(b.lines[b.row], b.lang):
            items.append(ListItem('Change Signature…', 'Ctrl+F6', self.change_signature_action, 'action'))
        return items

    def refactor_this(self):
        b = self.buf
        if not b or not b.lang:
            return
        items = [ListItem('Rename…', 'Shift+F6', self.rename, 'action'),
                 ListItem('Extract Variable…', 'Ctrl+Alt+V', self.extract_variable_action, 'action'),
                 ListItem('Extract Method…', 'Ctrl+Alt+M', self.extract_method_action, 'action'),
                 ListItem('Inline Variable', 'Ctrl+Alt+N', self.inline_action, 'action'),
                 ListItem('Change Signature…', 'Ctrl+F6', self.change_signature_action, 'action')]
        lsp_items = self.lsp_code_actions(b, kinds=['refactor'])
        if lsp_items:
            items.append(ListItem('Language server', sep=True))
            items += lsp_items

        def pick(it):
            v = it.value
            if isinstance(v, tuple):
                self.apply_code_action(*v)
            else:
                v()
        self.popups.append(ListPopup('Refactor This', items, pick, anchor=self.caret_anchor(), width=64))

    def _apply_lines(self, b, new_lines, caret=None, label='Refactoring'):
        b.snapshot('edit')
        b.lines = list(new_lines)
        b.changed(0)
        b.anchor = None
        if caret:
            b.row, b.col = caret
        b.clamp()
        self.follow_caret = True

    def _java_expr_type(self, b, row, c1, c2):
        if not (b.is_java and self.intel):
            return ''
        try:
            info = self.intel.file_context(b)
            off = info.offset(row, c2)
            t = self.intel.expr_type(b.lines[row][c1:c2].strip(), info.cleaned, off, info)
            return t.display() if t is not None else ''
        except Exception:  # noqa: BLE001
            errlog.note()
            return ''

    def extract_variable_action(self):
        b = self.buf
        if not b or not b.lang:
            return
        if b.lang == 'asm':
            self.status('This refactoring is not available for assembly (Rename and Extract Method are)')
            return
        s = b.sel()
        if not s:
            b.extend_selection()
            s = b.sel()
        if not s or s[0][0] != s[1][0]:
            self.status('Select an expression on one line first (Ctrl+W extends the selection)', error=True)
            return
        (row, c1), (_, c2) = s
        expr = b.lines[row][c1:c2].strip()
        masked = refactor.masked_lines(b.lines, b.lang)
        fn = refactor.enclosing_function(b.lines, row, b.lang, masked)
        lo, hi = (fn[1], fn[2]) if fn else (0, len(b.lines) - 1)
        n = len(refactor.occurrences(b.lines, masked, expr, lo, hi))
        taken = set(refactor.local_declarations(b.lines, masked, fn[0] if fn else lo, hi, b.lang)) | refactor.KEYWORDS
        name0 = refactor.suggest_name(expr, taken)
        typ = ''
        if b.lang == 'java':
            jv = 0
            try:
                jv = int((self.java_version or '0').split('.')[0])
            except ValueError:
                pass
            if jv and jv < 10:
                typ = self._java_expr_type(b, row, c1, c2) or refactor.literal_type(expr, 'java') or 'Object'
        fields = [Field('Variable name:', name0)]
        if n > 1:
            fields.append(Field('Occurrences:', choices=['Replace all %d occurrences' % n, 'Replace this occurrence only']))

        def ok(vals):
            name = vals[0].strip()
            if not re.fullmatch(r'[A-Za-z_Ѐ-ӿ][\wЀ-ӿ]*', name) or name in refactor.KEYWORDS:
                return 'Not a valid name'
            res = refactor.extract_variable(b.lines, b.lang, row, c1, c2, name, replace_all=(n > 1 and vals[1].startswith('Replace all')), typ=typ)
            if isinstance(res, str):
                return res
            lines, caret, count = res
            self._apply_lines(b, lines, caret)
            self.status('Extracted variable %s (%d occurrence%s replaced)' % (name, count, '' if count == 1 else 's'))
        self.popups.append(InputDialog('Extract Variable — %s' % clip(expr, 40), fields, ok, width=64))

    def extract_procedure(self, b):
        """Assembly: the selected instructions become a procedure that is called in their place."""
        from . import asm, asmedit
        if not b.sel():
            self.status('Select the instructions to extract first', error=True)
            return
        r1, r2 = b.sel_rows()

        def ok(vals):
            res = asmedit.extract(b.lines, r1, r2, vals[0].strip(), asm.is_gas(b.path))
            if isinstance(res, str):
                return res
            b.set_text('\n'.join(res[0]))
            b.move_to(res[1], len(asmedit.INDENT))
            self.status('Extracted %s — line %d' % (vals[0].strip(), res[2] + 1))
        self.popups.append(InputDialog('Extract Procedure — lines %d-%d' % (r1 + 1, r2 + 1), [Field('Name:', 'procedure')], ok, width=70,
                                       hint='Registers keep their values: the procedure works with the same ones'))

    def extract_method_action(self):
        b = self.buf
        if not b or not b.lang:
            return
        if b.lang == 'asm':
            self.extract_procedure(b)
            return
        s = b.sel()
        if not s:
            self.status('Select the statements to extract first', error=True)
            return
        (r1, c1), (r2, c2) = s
        if c2 == 0 and r2 > r1:
            r2 -= 1
        if r1 == r2 and b.lines[r1][:c1].strip() and b.lines[r1][c2:].strip():
            self.status('Extract Method works with whole lines (statements); for an expression use Extract Variable', error=True)
            return

        def ok(vals):
            name = vals[0].strip()
            if not re.fullmatch(r'[A-Za-z_][\w]*', name) or name in refactor.KEYWORDS:
                return 'Not a valid name'
            res = refactor.extract_method(b.lines, b.lang, r1, r2, name)
            if isinstance(res, str):
                return res
            lines, caret = res
            self._apply_lines(b, lines, caret)
            self.status('Extracted method %s()' % name)
        self.popups.append(InputDialog('Extract Method', [Field('Method name:', 'extracted')], ok, width=56,
                                       hint='Parameters and the return value are detected from the selected code'))

    def inline_action(self):
        b = self.buf
        if not b or not b.lang:
            return
        if b.lang == 'asm':
            self.status('This refactoring is not available for assembly (Rename and Extract Method are)')
            return
        res = refactor.inline_variable(b.lines, b.lang, b.row, b.col)
        if isinstance(res, str):
            self.status(res, error=True)
            return
        lines, count = res
        self._apply_lines(b, lines, (min(b.row, len(lines) - 1), b.col))
        self.status('Inlined %d usage%s' % (count, '' if count == 1 else 's'))

    def change_signature_action(self):
        b = self.buf
        if not b or not b.lang:
            return
        if b.lang == 'asm':
            self.status('This refactoring is not available for assembly (Rename and Extract Method are)')
            return
        d = refactor.declaration_at(b.lines, b.row, b.lang)
        if not d:
            self.status('Put the caret on a function or method declaration', error=True)
            return
        name, off, params = d
        lang = b.lang

        def ok(vals):
            new_name, plist, dflt = vals[0].strip(), vals[1].strip(), vals[2].strip()
            if not re.fullmatch(r'[A-Za-z_]\w*', new_name):
                return 'Not a valid name'
            new_params = [plist[s:e].strip() for s, e in refactor.split_top_level(plist)] if plist else []
            defaults = {}
            for s, e in refactor.split_top_level(dflt):
                kv = dflt[s:e]
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    defaults[k.strip()] = v.strip()
            olds = [refactor.param_name(p, lang) for p in params]
            missing = [refactor.param_name(p, lang) for p in new_params if refactor.param_name(p, lang) not in olds
                       and refactor.param_name(p, lang) not in defaults and not (lang == 'python' and '=' in p)]
            if missing:
                return 'Give values for new parameters: ' + ', '.join('%s=…' % m for m in missing)
            self._change_signature_apply(b, name, off, params, new_name, new_params, defaults)
        self.popups.append(InputDialog('Change Signature — %s' % name, [
            Field('Name:', name), Field('Parameters (reorder, add, remove):', ', '.join(params)),
            Field('Values for new parameters at call sites (name=value, …):', '')], ok, width=90,
            hint='Calls in the whole project are updated (same name and number of arguments)'))

    def _change_signature_apply(self, b, name, off, params, new_name, new_params, defaults):
        from .languages import EXTS
        lang = b.lang
        family = EXTS['c'] + EXTS['cpp'] if lang in ('c', 'cpp') else EXTS.get(lang, ())
        files = [b.path] + [f for f in self.project.walk_files(None, family, limit=5000) if f != b.path]
        bufs = {os.path.realpath(x.path): x for x in self.buffers if x.path}      # a file reached by a link is the open one too
        total = 0
        changed = 0
        done = set()
        for f in files:
            real = os.path.realpath(f)
            if real in done:
                continue                                    # the same file under another name (a link)
            done.add(real)
            x = bufs.get(real)
            text = x.text() if x else '\n'.join(self._file_lines(f))
            new, n = refactor.change_signature_text(text, lang, name, new_name, params, new_params, defaults,
                                                    decl_pos=off if f == b.path else None)
            if new == text:
                continue
            changed += 1
            total += n
            if x is not None:
                x.snapshot('edit')
                x.lines = new.split('\n')
                x.changed(0)
                x.clamp()
            else:
                try:
                    self.history.record(f, text, 'before Change Signature')
                    textfile.rewrite(f, new)
                except OSError as e:
                    self.status('Cannot write %s: %s' % (f, e), error=True)
        self.status('Changed signature of %s: %d call%s updated in %d file%s' % (
            new_name, total, '' if total == 1 else 's', changed, '' if changed == 1 else 's'))

    # ================================================================ soft wrap and sticky lines
    def toggle_soft_wrap(self):
        b = self.buf
        if not b:
            return
        b.soft_wrap = not getattr(b, 'soft_wrap', False)
        b.hscroll = 0
        self.status('Soft wrap %s for %s' % ('on' if b.soft_wrap else 'off', b.name))

    @staticmethod
    def wrap_segments(line, width):
        """[(start, end)] character spans of the visual rows of a soft-wrapped line."""
        if width <= 4:
            return [(0, len(line))]
        segs, start, v, last_space = [], 0, 0, -1
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            w = TAB - v % TAB if ch == '\t' else cw(ch)
            if v + w > width and i > start:
                cut = last_space + 1 if last_space >= start and last_space + 1 > start + width // 3 else i
                segs.append((start, cut))
                start = cut
                v = vcol(line[start:i], i - start)
                last_space = -1
                continue
            if ch == ' ':
                last_space = i
            v += w
            i += 1
        segs.append((start, n))
        return segs

    def wrap_vertical(self, b, d, select=False):
        """Up/Down by visual rows in a soft-wrapped editor."""
        tw = max(10, self.text_rect[3])
        segs = self.wrap_segments(b.lines[b.row], tw)
        k = next((i for i, (s, e) in enumerate(segs) if s <= b.col < e or (i == len(segs) - 1)), 0)
        x = vcol(b.lines[b.row], b.col) - vcol(b.lines[b.row], segs[k][0])
        want = getattr(b, '_wrap_x', None)
        x = want if want is not None and getattr(b, '_wrap_last', None) == (b.row, b.col) else x
        row, k2 = b.row, k + d
        if k2 < 0:
            if row == 0:
                return
            row = editorx.prev_visible(b, row) if editorx.folds(b) else row - 1
            segs = self.wrap_segments(b.lines[row], tw)
            k2 = len(segs) - 1
        elif k2 >= len(segs):
            nxt = row + 1
            f = editorx.folds(b).get(row)
            if f is not None:
                nxt = f + 1
            if nxt >= len(b.lines):
                return
            row = nxt
            segs = self.wrap_segments(b.lines[row], tw)
            k2 = 0
        s, e = segs[k2]
        line = b.lines[row]
        col = col_from_vcol(line[s:], x) + s
        if k2 < len(segs) - 1:
            col = min(col, max(s, e - 1))
        b.move_to(row, min(col, len(line)), select=select)
        b._wrap_x = x
        b._wrap_last = (b.row, b.col)

    def sticky_rows(self, b, max_rows=3):
        """Header rows of the blocks enclosing the first visible line (shown pinned at the top)."""
        if not self.view_opt('sticky') or b.top <= 0 or not b.lang:
            return []
        first = b.top
        hit = getattr(b, '_sticky', None)
        if hit and hit[0] == first and (hit[1] == b.version or (b.row >= first and time.time() - b.edit_time < 0.2)):
            self.overlay_wait = self.overlay_wait or hit[1] != b.version
            return [r for r in hit[2] if r < len(b.lines)]
        res = self._sticky_rows(b, first, max_rows)
        b._sticky = (first, b.version, res)
        return res

    def _sticky_rows(self, b, first, max_rows):
        res = []
        r = first
        guard = 0
        while r > 0 and guard < 20:
            guard += 1
            s = editorx.enclosing_fold(b, r - 1 if r == first else r - 1)
            if s is None or s >= first:
                break
            e = editorx.foldable(b, s)
            if e is None or e < first:
                r = s
                continue
            res.insert(0, s)
            r = s
        res = [s for s in res if b.lines[s].strip() and not b.lines[s].strip().startswith(('/*', '*', '//', '#'))]
        return res[-max_rows:]

    # ================================================================ indent guides and rainbow brackets
    def indent_unit(self, b):
        unit = b.indent
        return TAB if unit == '\t' else len(unit)

    def guide_level(self, b, li):
        line = b.lines[li]
        if line.strip():
            return vcol(line, len(line) - len(line.lstrip()))
        for r in range(li + 1, min(len(b.lines), li + 50)):
            if b.lines[r].strip():
                nxt = vcol(b.lines[r], len(b.lines[r]) - len(b.lines[r].lstrip()))
                break
        else:
            nxt = 0
        for r in range(li - 1, max(-1, li - 50), -1):
            if b.lines[r].strip():
                prv = vcol(b.lines[r], len(b.lines[r]) - len(b.lines[r].lstrip()))
                break
        else:
            prv = 0
        return min(nxt, prv + self.indent_unit(b))

    def bracket_depths(self, b):
        """Nesting depth at the start of each line (incrementally updated)."""
        st = getattr(b, '_bd', None)
        lines = b.lines
        if st is None:
            st = b._bd = {'lines': [], 'depth': [0]}
        old = st['lines']
        n = min(len(old), len(lines))
        i = 0
        while i < n and old[i] is lines[i]:
            i += 1
        if i == len(lines) == len(old):
            return st['depth']
        # lines below the edit keep their depth when the nesting and the lexer state there are the same as before
        shift = len(lines) - len(old)
        z = len(lines)
        while z > i and z - 1 - shift >= i and lines[z - 1] is old[z - 1 - shift]:
            z -= 1
        depth = st['depth'][:i + 1] or [0]
        d = depth[-1]
        states = st.get('states', [])
        for r in range(i, len(lines)):
            if r >= z and r - shift < len(states) and d == st['depth'][r - shift] and b.hl.state_at(r) == states[r - shift]:
                depth += st['depth'][r - shift + 1:]
                break
            for s, e, k in b.hl.tokens(r):
                if k == 'op':
                    ch = lines[r][s]
                    if ch in '([{':
                        d += 1
                    elif ch in ')]}':
                        d = max(0, d - 1)
            depth.append(d)
        st['lines'] = list(lines)
        st['depth'] = depth
        b.hl.state_at(len(lines) - 1)
        st['states'] = list(b.hl.states)
        return depth

    # ================================================================ context menus
    def context_menu(self, y, x):
        """Right click: a menu that depends on where the click was."""
        py, px, ph, pw = self.r_project
        ey, ex, eh, ew = self.r_editor
        items = []
        if pw and py < y < py + ph and px <= x < px + pw:
            idx = self.tree_top + (y - py - 1)
            if 0 <= idx < len(self.tree_nodes):
                self.tree_sel = idx
                self.focus = 'project'
                n = self.tree_nodes[idx]
                items = [('New Java Class…', 'Alt+Insert', self.new_class_dialog), ('New File…', '', self.new_file_dialog),
                         ('New Directory…', '', self.new_dir_dialog), None,
                         ('Cut', 'Ctrl+X', lambda: self.tree_copy(n.path, cut=True)), ('Copy', 'Ctrl+C', lambda: self.tree_copy(n.path)),
                         ('Paste', 'Ctrl+V', self.tree_paste), ('Move…', '', lambda: self.move_dialog(n.path)),
                         ('Rename…', 'Shift+F6', lambda: self.rename_path(n.path)), ('Delete…', 'Del', lambda: self.delete_path(n.path)),
                         ('Copy Path', '', lambda: (self.clipboard.set(n.path), self.status('Copied %s' % n.path))),
                         ('Copy Relative Path', '', lambda: (self.clipboard.set(rel(n.path, self.project.root)), self.status('Copied'))), None,
                         ('Find in Path…', 'Alt+Shift+F', self.find_in_files), ('Replace in Path…', '', self.replace_in_path),
                         ('Open in Terminal', '', lambda: self.open_in_terminal(n.path if n.is_dir else os.path.dirname(n.path)))]
                items = self.context_items(n) + items
                if not n.is_dir:
                    items.insert(0, ('Open', 'Enter', lambda: self.open_file(n.path)))
                    items.insert(1, ('Run', 'Shift+F10', lambda: (self.open_file(n.path), self.action_run())))
                    items.insert(2, ('Local History…', '', lambda: (self.open_file(n.path), self.local_history())))
                    items.insert(3, ('Git: Show History', '', lambda: self.git_log(n.path)))
                    items.insert(4, None)
        elif ey == y and getattr(self, 'tab_spans', None):
            for ty_, x1, x2, i in self.tab_spans:
                if x1 <= x < x2:
                    self.switch_tab(i)
                    items = [('Close', 'Ctrl+F4', lambda: self.close_tab(self.cur)),
                             ('Close Others', '', self.close_other_tabs), ('Close All', '', self.close_all_tabs), None,
                             ('Split Right', 'Ctrl+Alt+\\', self.split_editor), ('Select in Project View', 'Alt+F1', self.select_in_project),
                             ('Toggle Soft Wrap', '', self.toggle_soft_wrap), ('Copy Path', '', lambda: self.buf and self.clipboard.set(self.buf.path or ''))]
                    break
        elif ey < y < ey + eh and ex <= x < ex + ew and self.buf:
            b = self.buf
            s = b.sel()
            ty, tx, th, tw = self.text_rect
            if x >= tx:
                row, col = self.screen_to_pos(y, x)
                if not (s and s[0] <= (row, col) <= s[1]):
                    b.carets = []
                    b.move_to(row, col)
            self.focus = 'editor'
            items = [('Show Context Actions', 'Alt+Enter', self.quick_fix), None,
                     ('Cut', 'Ctrl+X', self.cut), ('Copy', 'Ctrl+C', self.copy), ('Paste', 'Ctrl+V', self.paste), None,
                     ('Go to Declaration', 'Ctrl+B', self.goto_declaration), ('Find Usages', 'Alt+F7', self.find_usages),
                     ('Quick Documentation', 'Ctrl+Q', self.quick_doc), None,
                     ('Refactor…', 'Ctrl+Alt+Shift+T', self.refactor_this), ('Rename…', 'Shift+F6', self.rename),
                     ('Reformat Code', 'Ctrl+Alt+L', self.reformat_code), ('Comment Line', 'Ctrl+/', lambda: self.edit('toggle_comment')), None,
                     ('Run', 'Shift+F10', self.action_run), ('Debug', 'Shift+F9', self.action_debug),
                     ('Run with Coverage', '', self.run_with_coverage), ('Toggle Breakpoint', 'Ctrl+F8', self.toggle_breakpoint),
                     ('Toggle Bookmark', 'F11', self.toggle_bookmark), None,
                     (self.ai('✦ Edit with Claude…'), 'Alt+I', self.claude_inline_edit), (self.ai('✦ Ask Claude'), 'Alt+A', self.ask_claude), None,
                     ('Git: Annotate (Blame)', '', self.git_blame), ('Git: Show Diff', '', self.git_diff),
                     ('Local History…', 'Alt+Shift+H', self.local_history)]
        elif self.r_bottom[2] and self.r_bottom[0] <= y:
            items = [('Hide', 'Shift+Esc', self.hide_bottom), ('Clear', '', self.run_console.clear)]
        if not items:
            return
        lst = [ListItem(it[0], '', it[2], 'action', right=it[1]) if it else ListItem('', sep=True) for it in items]
        self.popups.append(ListPopup('', lst, lambda it: self.post(it.value), filterable=False, anchor=(y + 1, x), width=48))

    def screen_to_pos(self, y, x):
        b = self.buf
        rows = getattr(self, 'screen_rows', None)
        ty, tx, th, tw = self.text_rect
        r = max(0, min(y - ty, th - 1))
        if rows:
            li, c1, c2 = rows[min(r, len(rows) - 1)]
            li = min(li, len(b.lines) - 1)
            if c2 is not None:
                line = b.lines[li]
                col = col_from_vcol(line[c1:], max(0, x - tx)) + c1
                return li, min(col, c2 if c2 < len(line) else len(line))
            return li, self.col_at(b, li, max(0, x - tx) + b.hscroll)
        li = min(b.top + r, len(b.lines) - 1)
        return li, col_from_vcol(b.lines[li], max(0, x - tx) + b.hscroll)

    def column_start(self, y, x):
        b = self.buf
        ty, tx, th, tw = self.text_rect
        r, _ = self.screen_to_pos(y, x)
        self.mouse_down = ('column', r, max(0, x - tx + b.hscroll))

    def column_drag(self, y, x):
        """Alt+drag: a caret with a selection on every row of the rectangle."""
        b = self.buf
        if not b or getattr(b, 'soft_wrap', False):
            return
        _, r0, v0 = self.mouse_down
        ty, tx, th, tw = self.text_rect
        r1, _ = self.screen_to_pos(y, x)
        v1 = max(0, x - tx + b.hscroll)
        last = len(b.lines) - 1
        lo, hi = sorted((min(r0, last), min(r1, last)))
        va, vb = (v0, v1)
        carets = []
        for r in range(lo, hi + 1):
            line = b.lines[r]
            a = col_from_vcol(line, va)
            c = col_from_vcol(line, vb)
            carets.append([(r, a) if a != c else None, r, c])
        primary = carets.pop(-1 if r1 >= r0 else 0)
        b.carets = carets
        b.anchor, b.row, b.col = primary
        self.follow_caret = True

    # ================================================================ selecting text in the bottom tool windows
    def bottom_body(self):
        if getattr(self, 'zoomed', None) is not None:         # the assistant over the whole screen: all but the last line
            return (0, 0, self.H - 1, self.W)
        by, bx, bh, bw = self.r_bottom
        return (by + 1, bx, bh - 1, bw) if bh > 1 else None

    def bsel_range(self):
        s = getattr(self, 'bsel', None)
        if not s:
            return None
        a, b = sorted(s)
        return a, b

    def bsel_text(self):
        r = self.bsel_range()
        if not r:
            return ''
        (y1, x1), (y2, x2) = r
        body = self.bottom_body() or (0, 0, 0, len(self.screen.cells[0]) if self.screen.cells else 0)
        out = []
        for y in range(y1, y2 + 1):
            if not (0 <= y < len(self.screen.cells)):
                continue
            row = self.screen.cells[y]
            a = x1 if y == y1 else body[1]
            e = x2 + 1 if y == y2 else body[1] + body[3]
            out.append(''.join(c[0] for c in row[a:e]).rstrip())
        return '\n'.join(out).strip('\n')

    def bsel_copy(self):
        text = self.bsel_text()
        if text:
            self.clipboard.set(text)
            self.status('Copied %d characters' % len(text))
        return bool(text)

    def bsel_mouse(self, kind, y, x):
        """kind: press / drag / release. Returns True when the event was used for a selection."""
        body = self.bottom_body()
        if kind == 'press':
            self.bsel = None
            inside = bool(body) and body[0] <= y < body[0] + body[2] and body[1] <= x < body[1] + body[3]
            full_screen_app = (getattr(self, 'zoomed', None) is None and self.bottom_tab == 'Terminal' and self.terminal
                               and self.terminal.emu.alt is not None)
            if inside and not full_screen_app:
                self.bsel_anchor = (y, x)
            else:
                self.bsel_anchor = None
            return False
        anchor = getattr(self, 'bsel_anchor', None)
        if not anchor or not body:
            return False
        y = max(body[0], min(body[0] + body[2] - 1, y))
        x = max(body[1], min(body[1] + body[3] - 1, x))
        if (y, x) != anchor:
            self.bsel = (anchor, (y, x))
        if kind == 'release':
            self.bsel_anchor = None
            if self.bsel:
                self.bsel_copy()
                return True
        return bool(self.bsel)

    def draw_bsel(self):
        r = self.bsel_range()
        if not r:
            return
        (y1, x1), (y2, x2) = r
        body = self.bottom_body()
        if not body:
            return
        sel = self.theme.attr('white', 'selection')
        for y in range(y1, y2 + 1):
            if not (0 <= y < len(self.screen.cells)):
                continue
            row = self.screen.cells[y]
            a = x1 if y == y1 else body[1]
            e = x2 + 1 if y == y2 else body[1] + body[3]
            for x in range(max(0, a), min(len(row), e)):
                row[x] = (row[x][0], sel)

    def open_in_terminal(self, d):
        self.show_bottom('Terminal', focus=True)
        self.dirty = True

        def go():
            if self.terminal and self.terminal.alive:
                q = '"%s"' % d if os.name == 'nt' else "'" + d.replace("'", "'\\''") + "'"
                self.terminal.write('cd %s\r' % q)
        self.post(go)

    # ================================================================ hover documentation
    def on_hover(self, y, x):
        prev = getattr(self, 'hover', None)
        if prev and (prev['y'], prev['x']) == (y, x):
            return
        had_tip = getattr(self, 'hover_tip', None) is not None
        self.hover = {'y': y, 'x': x, 't': time.time(), 'done': False}
        if had_tip:
            tip = self.hover_tip
            if not (tip.y <= y < tip.y + len(tip.lines) + 2 and tip.x <= x < tip.x + tip.w):
                self.hover_tip = None
                self.dirty = True

    def hover_tick(self):
        h = getattr(self, 'hover', None)
        if not h or h['done'] or time.time() - h['t'] < 0.7 or self.popups or not self.buf or self.focus not in ('editor', 'find', 'project', 'bottom'):
            return
        h['done'] = True
        y, x = h['y'], h['x']
        ty, tx, th, tw = self.text_rect
        if not (ty <= y < ty + th and tx <= x < tx + tw):
            return
        b = self.buf
        row, col = self.screen_to_pos(y, x)
        if row >= len(b.lines) or col >= len(b.lines[row]):
            return
        diags = [d for d in b.diags if d.row == row and d.col <= col < d.col + max(1, d.length)]
        lines = []
        title = ''
        if diags:
            title = 'Problem'
            for d in diags[:3]:
                lines += [('● ' if d.is_error else '▲ ') + l for l in d.message.split('\n')[:6]]
        s, e = word_bounds(b.lines[row], col)
        name = b.lines[row][s:e]
        if not name or b.hl.kind_at(row, col + 1) in ('comment', 'doc', 'string'):
            if lines:
                self._show_tip(y, x, title, lines)
            return
        version = b.version

        def work():
            text = ''
            c = self.lsp_for(b) if getattr(self, 'lsp', None) and self.lsp.active(b.lang) else None
            if c is not None:
                try:
                    text = c.hover(b.path, row, col)
                except Exception:  # noqa: BLE001
                    text = ''
            if not text and b.is_java and self.intel:
                saved = (b.row, b.col)
                try:
                    b.row, b.col = row, col
                    text = self.java_doc(b, name)
                    if text.startswith(('Cannot ', 'No ')) or 'not found' in text.split('\n')[0]:
                        text = ''
                except Exception:  # noqa: BLE001
                    text = ''
                finally:
                    b.row, b.col = saved
            body = list(lines)
            if text:
                if body:
                    body.append('')
                body += [l for l in text.replace('\r', '').split('\n')][:18]
            cur = getattr(self, 'hover', None)
            if body and cur is h and b.version == version:
                self.post(lambda: self._show_tip(y, x, title or name, body))
        if b.is_java:
            work()        # the Java index is not thread-safe: answer on the UI thread (fast)
        else:
            threading.Thread(target=work, daemon=True).start()

    def _show_tip(self, y, x, title, lines):
        if getattr(self, 'hover', None) is None or self.popups:
            return
        out = []
        for l in lines:
            l = l.replace('\t', '    ').rstrip()
            if l.startswith('```'):
                continue
            while swidth(l) > 86:
                cut = l.rfind(' ', 0, 86)
                cut = cut if cut > 20 else 86
                out.append(l[:cut])
                l = l[cut:].lstrip()
            out.append(l)
        while out and not out[-1].strip():
            out.pop()
        if not out:
            return
        tip = TipPopup(y, x, title, out[:16])
        tip.w = min(self.W - 2, max(swidth(l) for l in tip.lines) + 4)
        self.hover_tip = tip
        self.dirty = True

    def draw_hover(self):
        tip = getattr(self, 'hover_tip', None)
        if not tip or self.popups:
            return
        t = self.theme
        h = len(tip.lines) + 2
        w = max(20, tip.w)
        y = tip.y + 1 if tip.y + 1 + h < self.H - 1 else max(1, tip.y - h)
        x = max(0, min(tip.x, self.W - w - 1))
        tip.y_draw = y
        draw_box(self, y, x, h, w, tip.title)
        for i, l in enumerate(tip.lines):
            self.put(y + 1 + i, x + 2, clip(l, w - 4), t.attr('fg' if not l.startswith(('●', '▲')) else ('red' if l.startswith('●') else 'warning'), 'popup_bg'))

    # ================================================================ Markdown preview
    def toggle_md_preview(self):
        b = self.buf
        if not b or not (b.path or '').lower().endswith(('.md', '.markdown')):
            self.status('Markdown preview works for .md files')
            return
        b.md_preview = not getattr(b, 'md_preview', False)

    def draw_md_preview(self, rect, b):
        from .claude import wrap_markdown
        t = self.theme
        y0, x0, h, w = rect
        for r in range(h):
            self.put(y0 + r, x0, ' ' * w, t.attr('fg', 'panel_bg'))
        self.put(y0, x0, ' ' * w, t.attr('fg', 'tab_bg'))
        self.put(y0, x0 + 1, '≡ Preview — %s' % b.name, t.attr('bright', 'tab_bg', 'b'))
        styles = {'accent_b': t.attr('accent', 'panel_bg', 'b'), 'bright': t.attr('bright', 'panel_bg'),
                  'dim': t.attr('dim', 'panel_bg'), 'red': t.attr('red', 'panel_bg'), 'yellow': t.attr('yellow', 'panel_bg'),
                  'code': t.attr('fg', 'bg'), 'inline_code': t.attr('method_decl', 'panel_bg'),
                  'bold': t.attr('bright', 'panel_bg', 'b'), 'heading': t.attr('method_decl', 'panel_bg', 'b'),
                  'fg': t.attr('fg', 'panel_bg')}
        key = (b.version, w)
        if getattr(b, '_md_cache', (None,))[0] != key:
            b._md_cache = (key, wrap_markdown([['assistant', b.text()]], w - 3))
        rows = b._md_cache[1]
        n = max(1, len(b.lines))
        start = min(max(0, len(rows) - (h - 1)), int(len(rows) * b.top / n))
        for i in range(h - 1):
            idx = start + i
            if idx >= len(rows):
                break
            xx = x0 + 1
            for text, st in rows[idx]:
                a = styles.get(st, styles['fg'])
                if st == 'code':
                    self.put(y0 + 1 + i, x0 + 1, ' ' * (w - 2), a)
                self.put(y0 + 1 + i, xx, text, a, w=x0 + w - 1 - xx)
                xx += swidth(text)

    # ================================================================ Claude: inline edit, commit message, failures
    def claude_inline_edit(self):
        b = self.buf
        if not b:
            return
        s = b.sel()
        if s:
            (r1, _), (r2, c2) = s
            if c2 == 0 and r2 > r1:
                r2 -= 1
        else:
            fn = refactor.enclosing_function(b.lines, b.row, b.lang) if b.lang else None
            r1, r2 = (fn[0], fn[2]) if fn else (b.row, b.row)

        def ok(vals):
            req = vals[0].strip()
            if not req:
                return 'Describe the change'
            self._claude_edit(b, r1, r2, req)
        what = 'lines %d–%d' % (r1 + 1, r2 + 1) if r2 > r1 else 'line %d' % (r1 + 1)
        self.popups.append(InputDialog(self.ai('✦ Edit with Claude — %s, %s') % (b.name, what), [Field('What should change?', '')], ok, width=80,
                                       hint=self.ai('Claude rewrites only this part; you review the diff before it is applied')))

    def _claude_edit(self, b, r1, r2, request):
        part = '\n'.join(b.lines[r1:r2 + 1])
        before = '\n'.join(b.lines[max(0, r1 - 40):r1])
        after = '\n'.join(b.lines[r2 + 1:r2 + 41])
        lang = b.lang or 'text'
        prompt = ('Rewrite the code between <part> tags according to the request. Answer with ONLY the new code for that part '
                  'in one ```%s fenced block, nothing else. Keep the indentation style.\n\nRequest: %s\n\nFile: %s\n'
                  '<before>\n%s\n</before>\n<part>\n%s\n</part>\n<after>\n%s\n</after>') % (lang, request, b.name, before, part, after)
        version = b.version
        self.claude_busy = True
        ai = self.ai_name()
        self.status(self.ai('✦ Claude is editing %s…') % b.name)

        def done(text, err):
            self.claude_busy = False
            if err:
                self.status(self.ai('Claude: %s', ai) % err, error=True)
                return
            m = re.search(r'```[\w+-]*\n(.*?)```', text, re.S)
            code = (m.group(1) if m else text).rstrip('\n')
            if b.version != version:
                self.status(self.ai('The file changed while Claude was working — try again', ai), error=True)
                return
            old_text = b.text()
            new_lines = b.lines[:r1] + code.split('\n') + b.lines[r2 + 1:]
            from .diffview import DiffPopup

            def accept():
                self._apply_lines(b, new_lines, (r1, 0))
                self.status(self.ai('Applied Claude\'s edit (Ctrl+Z undoes it)', ai))
            self.popups.append(DiffPopup(self.ai('✦ Claude\'s edit — %s', ai) % b.name, old_text, '\n'.join(new_lines), 'current', ai,
                                         buttons=[('Accept', 'a', accept), ('Reject', 'r', lambda: self.status('Rejected'))]))
        self.ai_oneshot(prompt, done, place='edit')

    def claude_commit_message(self, dialog, paths):
        g = getattr(self, 'git', None)
        if not g:
            return
        rels = [g.rel(p) for p in paths]
        rc, diff, _ = g.run(['diff', 'HEAD', '--'] + rels)
        if rc != 0 or not diff.strip():
            rc, diff, _ = g.run(['diff', '--'] + rels)
        status = '\n'.join('%s %s' % (xy, g.rel(p)) for xy, p in getattr(self, 'git_items', []) if p in paths)
        new_files = []
        for xy, p in getattr(self, 'git_items', []):
            if p in paths and xy.strip() == '??':
                new_files.append('--- new file %s ---\n%s' % (g.rel(p), '\n'.join(self._file_lines(p)[:80])))
        rc2, log, _ = g.run(['log', '-8', '--format=%s'])
        prompt = ('Write a git commit message for these changes. First line: imperative summary under 72 characters; '
                  'then, if useful, a blank line and short bullet points. Match the style of the recent messages. '
                  'Answer with the message only, no quotes, no code fences.\n\nRecent messages:\n%s\n\nFiles:\n%s\n\nDiff:\n%s\n%s') % (
            log, status, diff[:24000], '\n'.join(new_files)[:8000])
        ai = self.ai_name()
        dialog.error = self.ai('✦ Claude is writing the message…')

        def done(text, err):
            if err:
                dialog.error = self.ai('Claude: %s', ai) % err
                return
            msg = text.strip().strip('`').strip()
            dialog.fields[0].edit.set(msg.split('\n')[0])
            dialog.full_message = msg
            dialog.error = ''
            dialog.hint = self.ai('Full message from Claude is used (%d lines); edit the first line or press Enter', ai) % len(msg.split('\n'))
            self.dirty = True
        self.ai_oneshot(prompt, done, place='commit_message')

    def explain_test_failure(self, target):
        _, cls, name, status, msg, det = target
        self.ask_claude('This test fails: %s.%s\n\nFailure:\n%s\n\n%s\n\nExplain why and fix the code (or the test, if the test is wrong).' % (
            cls, name, (msg or '')[:3000], (det or '')[:6000]))

    # ================================================================ wiring: workspace, menus, keys
    def workspace_extra(self):
        root = self.project.root
        return {'bookmarks': [{'path': rel(p, root), 'line': r, 'm': m} for p, rows in self._bm().items() for r, m in sorted(rows.items())],
                'bp_props': [{'path': rel(p, root), 'line': r, **v} for (p, r), v in getattr(self, 'bp_props', {}).items()],
                'bp_muted': getattr(self, 'bp_muted', False),
                'soft_wrap': [rel(b.path, root) for b in self.buffers if b.path and getattr(b, 'soft_wrap', False)],
                'folds': {rel(b.path, root): sorted(editorx.folds(b).items()) for b in self.buffers if b.path and editorx.folds(b)}}

    def restore_extra(self, ws):
        root = self.project.root
        self.bookmarks = {}
        for e in places(ws, 'bookmarks'):
            p = os.path.realpath(os.path.join(root, e['path']))
            if os.path.isfile(p):
                self.bookmarks.setdefault(p, {})[max(0, value_of(e, 'line', 0))] = value_of(e, 'm', '')
        self.bp_props = {}
        for e in places(ws, 'bp_props'):
            p = os.path.realpath(os.path.join(root, e['path']))
            self.bp_props[(p, max(0, value_of(e, 'line', 0)))] = {k: v for k, v in e.items() if k not in ('path', 'line')}
        self.bp_muted = ws.get('bp_muted', False)
        wrap = {p for p in value_of(ws, 'soft_wrap', []) if isinstance(p, str)}
        folds = {p: [x for x in rows if isinstance(x, list) and len(x) == 2 and isinstance(x[0], int) and 0 <= x[0]]
                 for p, rows in value_of(ws, 'folds', {}).items() if isinstance(rows, list)}
        for b in self.buffers:
            if not b.path:
                continue
            r = rel(b.path, root)
            if r in wrap:
                b.soft_wrap = True
            if r in folds:
                f = editorx.folds(b)
                for s, e in folds[r]:
                    if s < len(b.lines) and editorx.foldable(b, s) == e:
                        f[s] = e

    def add_menus(self, menus):

        def add(menu, after, entries):
            menu_add(menus, menu, after, entries)
        add('File', 'Local History…', [('Autosave: %s' % ('on' if self.view_opt('autosave') else 'off'), '',
                                        lambda: self.toggle_view_option('autosave'))])
        add('Edit', 'Find in Files…', [('Replace in Path…', 'Alt+Shift+R', self.replace_in_path)])
        add('View', 'Switch Editor Pane', [None, ('Soft-Wrap Lines', 'Alt+Shift+W', self.toggle_soft_wrap),
                                           ('Inlay Hints', '', self.toggle_inlays),
                                           ('Indent Guides', '', lambda: self.toggle_view_option('indent_guides')),
                                           ('Rainbow Brackets', '', lambda: self.toggle_view_option('rainbow')),
                                           ('Sticky Lines', '', lambda: self.toggle_view_option('sticky')),
                                           ('Markdown Preview', 'Alt+Shift+M', self.toggle_md_preview),
                                           ('Vim Mode', '', self.toggle_vim)])
        add('View', self.ai_tabs()[-1], [('Tests', 'Alt+8', lambda: self.toggle_bottom('Tests')), ('Coverage', '', lambda: self.toggle_bottom('Coverage')),
                               ('Git', 'Alt+9', lambda: self.toggle_bottom('Git'))])
        add('Navigate', 'Class / File…', [('Search Everywhere…', 'Alt+Shift+N', self.search_everywhere),
                                          ('Find Action…', 'Ctrl+Shift+A', lambda: self.search_everywhere('Actions')),
                                          ('File…', 'Ctrl+Shift+N', lambda: self.search_everywhere('Files')),
                                          ('Symbol…', 'Ctrl+Alt+Shift+N', lambda: self.search_everywhere('Symbols')),
                                          ('Recent Locations…', 'Alt+Shift+E', self.recent_locations)])
        add('Navigate', 'Select in Project View', [None, ('Toggle Bookmark', 'F11', self.toggle_bookmark),
                                                   ('Bookmark with Mnemonic…', 'Ctrl+F11', self.bookmark_mnemonic),
                                                   ('Show Bookmarks…', 'Shift+F11', self.show_bookmarks)])
        add('Code', 'Parameter Info', [None, ('Refactor This…', 'Ctrl+Alt+Shift+T', self.refactor_this),
                                       ('Extract Variable…', 'Ctrl+Alt+V', self.extract_variable_action),
                                       ('Extract Method…', 'Ctrl+Alt+M', self.extract_method_action),
                                       ('Inline Variable', 'Ctrl+Alt+N', self.inline_action),
                                       ('Change Signature…', 'Ctrl+F6', self.change_signature_action)])
        add('Code', 'Ask Claude…', [('✦ Edit with Claude…', 'Alt+I', self.claude_inline_edit)])
        add('Run', 'Debug', [('Run with Coverage', '', self.run_with_coverage)])
        add('Run', 'Run Tests', [('Rerun Failed Tests', '', self.rerun_failed_tests),
                                 ('Run Tests with Coverage', '', self.run_tests_with_coverage),
                                 ('Test History…', '', self.test_history_popup)])
        add('Run', 'View Breakpoints…', [('Breakpoint Properties…', 'Ctrl+Shift+F8', self.breakpoint_properties),
                                         ('Mute Breakpoints', '', self.toggle_mute_breakpoints)])
        add('Git', 'Branches…', [('Stash Changes…', '', self.git_stash), ('Unstash Changes…', '', self.git_unstash),
                                 ('Resolve Conflicts…', '', self.resolve_conflicts),
                                 ('Interactive Rebase…', '', self.rebase.git_interactive_rebase),
                                 ('Select Changes to Commit…', '', self.git_select_hunks)])
        for title, items in menus:
            if title == 'Run':
                for i, it in enumerate(items):
                    if it and it[0] == 'Breakpoint Condition…':
                        items[i] = ('Breakpoint Condition…', '', self.breakpoint_properties)

    def menus(self):
        from .i18n import tr, lang
        res = super().menus()
        if lang() != 'ru' and self.ai_name() == 'Claude':
            return res
        return [(tr(title), [(self.ai(tr(it[0])),) + tuple(it[1:]) if it else it for it in items]) for title, items in res]

    def extra_keys(self):
        return {
            'F11': self.toggle_bookmark, 'C-F11': self.bookmark_mnemonic, 'S-F11': self.show_bookmarks,
            'M-S-n': self.search_everywhere, 'C-S-a': lambda: self.search_everywhere('Actions'),
            'C-S-n': lambda: self.search_everywhere('Files'), 'C-M-S-n': lambda: self.search_everywhere('Symbols'),
            'M-S-e': self.recent_locations, 'C-S-e': self.recent_locations,
            'M-S-r': self.replace_in_path, 'C-S-r': self.replace_in_path, 'C-S-f': self.find_in_files,
            'M-S-w': self.toggle_soft_wrap, 'M-S-m': self.toggle_md_preview, 'C-S-F8': self.breakpoint_properties,
            'FocusOut': self.focus_lost, 'FocusIn': lambda: None,
        }

    def editor_extra_keys(self):
        return {'C-M-v': self.extract_variable_action, 'C-M-m': self.extract_method_action, 'C-M-n': self.inline_action,
                'C-F6': self.change_signature_action, 'C-M-S-t': self.refactor_this, 'M-i': self.claude_inline_edit}

    def editor_key(self, k):
        b = self.buf
        if b is not None:
            b._last_edit_time = time.time()
            fn = self.editor_extra_keys().get(k) if isinstance(k, str) else None
            if fn:
                self.completion = None
                fn()
                return
            if getattr(b, 'soft_wrap', False) and k in ('Up', 'Down', 'S-Up', 'S-Down') and not editorx.carets(b) and not self.completion:
                self.follow_caret = True
                self.wrap_vertical(b, -1 if k.endswith('Up') else 1, select=k.startswith('S-'))
                return
        return super().editor_key(k)
