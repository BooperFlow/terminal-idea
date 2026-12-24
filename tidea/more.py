"""Commit tool window, compare/merge files, problems filters, user templates, macros, hierarchies,
implementations and super methods, scrollbar map, compound run configurations, input/output tests,
debugger extras (exception classes, field watches, set value), profiler, Claude attachments and review,
pinned tabs, imported themes, recent changes, tips and tour, terminal check."""
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time

from . import refactor
from .project import CONFIG_HOME, load_json, save_json, value_of
from .util import clip, pad, rel
from .widgets import Field, InputDialog, LineEdit, ListItem, ListPopup, Popup, TextViewer, draw_box
from .hooks import menu_add


# ====================================================================== commit tool window

def human_bytes(n):
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1000 or unit == 'GB':
            return ('%d %s' if unit == 'B' else '%.1f %s') % (n, unit)
        n /= 1000.0

class CommitPopup(Popup):
    translate = False

    def __init__(self, app, items, checked):
        self.app = app
        self.items = items            # [(xy, path)]
        self.checked = set(checked)
        self.sel = 0
        self.top = 0
        self.diff_top = 0
        self.focus = 'files'          # files | message
        self.msg = LineEdit('')
        self.full_message = ''
        self.amend = False
        self.note = ''
        self._diff_cache = {}

    def _path(self):
        return self.items[self.sel][1] if self.items else None

    def _diff(self, path):
        if path in self._diff_cache:
            return self._diff_cache[path]
        g = self.app.git
        rc, out, _ = g.run(['diff', 'HEAD', '--no-color', '--', g.rel(path)])
        if not out.strip():
            try:
                out = ''.join('+' + l + '\n' for l in open(path, encoding='utf-8', errors='replace').read().split('\n')[:400])
                out = '(new file)\n' + out
            except OSError:
                out = ''
        lines = out.split('\n')
        self._diff_cache[path] = lines
        return lines

    def key(self, app, k):
        if k == 'Esc':
            self.done = True
            return True
        if k in ('C-k', 'C-Enter', 'M-Enter') or (k == 'Enter' and self.focus == 'message'):
            self._commit(push=False)
            return True
        if k == 'M-p':
            self._commit(push=True)
            return True
        if k == 'C-g':
            self.note = app.ai('✦ Claude is writing the message…')
            app.claude_commit_message(self, [p for _, p in self.items if p in self.checked])
            return True
        if k == 'M-r':
            self._review()
            return True
        if k == 'M-m':
            self.amend = not self.amend
            return True
        if k == 'Tab':
            self.focus = 'message' if self.focus == 'files' else 'files'
            return True
        if self.focus == 'message':
            if self.msg.key(k):
                self.full_message = ''
            return True
        n = len(self.items)
        if k == 'Up':
            self.sel = max(0, self.sel - 1)
            self.diff_top = 0
        elif k == 'Down':
            self.sel = min(n - 1, self.sel + 1)
            self.diff_top = 0
        elif k == ' ' and self._path():
            self.checked ^= {self._path()}
        elif k == 'C-a':
            self.checked = set() if len(self.checked) == n else {p for _, p in self.items}
        elif k == 'PgDn':
            self.diff_top += 10
        elif k == 'PgUp':
            self.diff_top = max(0, self.diff_top - 10)
        elif k == 'h' and self._path():
            self.done = True
            app.git_select_hunks(self._path())
        elif k == 'r' and self._path():
            self.done = True
            app.git_rollback(self._path(), self.items[self.sel][0])
        elif isinstance(k, str) and len(k) == 1:
            self.focus = 'message'
            self.msg.key(k)
        return True

    # the dialog API used by claude_commit_message
    @property
    def fields(self):
        class _F:
            pass
        f = _F()
        f.edit = self.msg
        return [f]

    @property
    def error(self):
        return self.note

    @error.setter
    def error(self, v):
        self.note = v

    @property
    def hint(self):
        return ''

    @hint.setter
    def hint(self, v):
        self.note = v

    def _commit(self, push):
        msg = self.msg.text.strip()
        if self.full_message and self.full_message.split('\n')[0].strip() == msg:
            msg = self.full_message
        paths = [p for _, p in self.items if p in self.checked]
        if not paths:
            self.note = 'Select files to commit (Space)'
            return
        if not msg:
            self.note = 'Write a commit message (Tab moves to it)'
            self.focus = 'message'
            return
        def go():
            err = self.app.git_commit_with(paths, msg, self.amend, push)
            if err:
                self.note = err
            else:
                self.done = True

        def review():
            if hasattr(self.app, 'ai_review_on') and self.app.ai_review_on():
                self.app.ai_review_before_commit(self, paths, go)
            else:
                go()
        if getattr(self, 'reviewing', False) or getattr(self, 'spelling', False):
            return                                      # the spelling or the review is not done yet
        if hasattr(self.app, 'spell_before_commit'):
            self.app.spell_before_commit(self, msg, review)
        else:
            review()

    def _review(self):
        g = self.app.git
        paths = [g.rel(p) for _, p in self.items if p in self.checked]
        rc, diff, _ = g.run(['diff', 'HEAD', '--no-color', '--'] + paths)
        ai = self.app.ai_name()
        self.note = self.app.ai('✦ Claude is reviewing the changes…')
        prompt = ('Review this diff before it is committed. List real problems only (bugs, missing cases, leftovers like debug '
                  'prints, security issues), each with file and line, then a one-line verdict. Be brief.\n\n' + diff[:40000])

        def done(text, err):
            self.note = ''
            self.app.popups.append(TextViewer(self.app.ai('✦ Claude review', ai), (err or text).split('\n'), width=110))
        self.app.ai_oneshot(prompt, done, place='review')

    def draw(self, app):
        t = app.theme
        w, h = app.W - 2, app.H - 2
        y, x = 1, 1
        draw_box(app, y, x, h, w, 'Commit — %d of %d files%s' % (len(self.checked), len(self.items), ' · amend' if self.amend else ''))
        lw = max(28, min(50, w // 3))
        body = h - 6
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + body:
            self.top = self.sel - body + 1
        names = {'M': 'blue', 'A': 'green', '?': 'green', 'D': 'dim', 'U': 'red', 'R': 'blue'}
        self.hits = []

        def pick(idx, toggle):
            self.focus, self.sel = 'files', idx
            if toggle:
                self.key(app, ' ')
        for i in range(body):
            idx = self.top + i
            yy = y + 1 + i
            app.put(yy, x + 1, ' ' * lw, t.attr('fg', 'popup_bg'))
            if idx >= len(self.items):
                continue
            xy, p = self.items[idx]
            code = xy[1] if xy[1] != ' ' else xy[0]
            sel = idx == self.sel
            bg = ('popup_sel' if self.focus == 'files' else 'panel_sel_inactive') if sel else 'popup_bg'
            app.put(yy, x + 1, pad(' %s %s %s' % ('[x]' if p in self.checked else '[ ]', xy.replace(' ', '·'),
                                                  rel(p, app.project.root)), lw), t.attr(names.get(code, 'fg') if not sel else 'white', bg))
            self.hit(yy, x + 1, x + 5, lambda idx=idx: pick(idx, True))                # the box: in or out of the commit
            self.hit(yy, x + 5, x + 1 + lw, lambda idx=idx: pick(idx, False))           # the name: its diff
            if p in getattr(app, 'git_partial', {}):
                app.put(yy, x + lw - 3, ' ½', t.attr('accent', bg))
        for i in range(body):
            app.put(y + 1 + i, x + 1 + lw, '│', t.attr('popup_border', 'popup_bg'))
        dx, dw = x + 2 + lw, w - lw - 3
        path = self._path()
        lines = self._diff(path) if path else []
        for i in range(body):
            idx = self.diff_top + i
            if idx >= len(lines):
                break
            l = lines[idx]
            bg = 'diff_add_bg' if l.startswith('+') and not l.startswith('+++') else 'diff_del_bg' if l.startswith('-') and not l.startswith('---') else 'popup_bg'
            fg = 'accent' if l.startswith('@@') else 'dim' if l.startswith(('diff ', 'index ', '+++', '---')) else 'fg'
            app.put(y + 1 + i, dx, pad(clip(l.replace('\t', '    '), dw), dw), t.attr(fg, bg))
        my = y + h - 5
        app.put(my, x + 1, '─' * (w - 2), t.attr('popup_border', 'popup_bg'))
        app.put(my + 1, x + 2, 'Message:', t.attr('bright' if self.focus == 'message' else 'dim', 'popup_bg', 'b'))
        cx = self.msg.draw(app, my + 1, x + 12, w - 14, t.attr('bright', 'bg'), t.attr('white', 'selection'))
        self.hit(my + 1, x + 2, x + w - 2, lambda: setattr(self, 'focus', 'message'))
        if self.note:
            app.put(my + 2, x + 2, clip(self.note, w - 4), t.attr('yellow', 'popup_bg'))
        app.put(y + h - 2, x + 2, clip('Space select · Tab message · Ctrl+K commit · Alt+P commit & push · Ctrl+G ✦ message · Alt+R ✦ review · '
                                       'Alt+M amend · h hunks · r rollback · PgUp/PgDn diff · Esc', w - 4), t.attr('dim', 'popup_bg'))
        return (my + 1, cx) if self.focus == 'message' else None


# ====================================================================== tour
TOUR = [
    ('Alt+1 shows or hides the project tree. Press Alt+1.', 'M-1'),
    ('Ctrl+N opens any class or file by name. Press Ctrl+N, then Esc.', 'C-n'),
    ('Alt+Enter shows fixes and refactorings at the caret. Press Alt+Enter, then Esc.', 'M-Enter'),
    ('Shift+F10 (or F5) runs the current file. Press F5.', 'F5'),
    ('Alt+Shift+N searches everything: classes, files, symbols, actions. Press Alt+Shift+N, then Esc.', 'M-S-n'),
    ('Ctrl+K opens the commit window (in a git project). Press Ctrl+K, then Esc.', 'C-k'),
    ('Alt+A opens Claude. Press Alt+A.', 'M-a'),
    ('F1 lists every shortcut. Press F1 — that is the end of the tour.', 'F1'),
]
TIPS = [
    'Ctrl+W extends the selection to the word, expression, statement and block.',
    'Alt+J adds a caret at the next occurrence of the selection; Esc removes extra carets.',
    'Ctrl+Alt+V extracts the selected expression into a variable; Ctrl+Alt+M extracts a method.',
    'Alt+drag selects a column (block) of text.',
    'Ctrl+E shows recent files, Alt+Shift+E recent places, Alt+Shift+N searches everything.',
    'F11 toggles a bookmark, Shift+F11 lists bookmarks.',
    'Run > Run with Coverage colors executed lines green and missed lines red.',
    'Right-click anywhere for a context menu; hover a symbol to see its documentation.',
    'Alt+7 shows the file structure on the right; Alt+Shift+Z hides everything but the code.',
    'Ctrl+Alt+H shows who calls the method at the caret; Ctrl+H shows the class hierarchy.',
    'Run > Input/Output Tests checks your program against sample inputs and expected outputs.',
    'Alt+I asks Claude to rewrite the selected code; you review the diff before it is applied.',
    'Edit > Macros records keys and plays them back.',
]


class MoreMixin:
    # ================================================================ commit window
    def git_commit_dialog(self):
        g = self.git_ok()
        if not g:
            return
        self.save_all(quiet=True)
        self.git_refresh()
        conflicted = [p for xy, p in getattr(self, 'git_items', []) if 'U' in xy or xy in ('AA', 'DD')]
        if conflicted:
            self.status('Resolve the merge conflicts first (Git > Resolve Conflicts…)', error=True)
            self.resolve_conflicts()
            return
        items = getattr(self, 'git_items', [])
        if not items:
            self.status('Nothing to commit')
            return
        self.popups.append(CommitPopup(self, items, [p for _, p in items if p in self.git_checked]))

    def git_commit_with(self, paths, msg, amend=False, push=False):
        """Commit (with partial hunks when chosen). Returns an error message or ''."""
        g = self.git
        partial = {p: s for p, s in getattr(self, 'git_partial', {}).items() if p in paths}
        if partial:
            rc, out, err = self._commit_partial(g, paths, partial, msg, amend)
        else:
            rc, out, err = g.commit(paths, msg, amend=amend)
        if rc != 0:
            text = err or out
            if 'tell me who you are' in text.lower() or 'auto-detect email' in text.lower() or 'autodetect email' in text.lower():
                self.post(lambda: self.git_identity_dialog(then=lambda: self.git_commit_dialog()))
                return 'git does not know your name and e-mail yet — set them in the next window'
            return text.strip().splitlines()[-1][:200] if text.strip() else 'git commit failed'
        self.git_partial = {}
        self.git_checked = set()
        self.status('Committed %d file%s' % (len(paths), '' if len(paths) == 1 else 's'))
        self.git_refresh()
        if push:
            self.git_push()
        return ''

    # ================================================================ compare and merge without git
    def compare_with_file(self):
        b = self.buf
        if not b:
            return
        root = self.project.root
        items = [ListItem(os.path.basename(f), os.path.dirname(rel(f, root)), f, 'file') for f in self.project.all_files() if f != b.path]

        def pick(it):
            from .diffview import DiffPopup
            other = '\n'.join(self._file_lines(it.value))
            self.popups.append(DiffPopup('%s ↔ %s' % (b.name, it.label), b.text(), other, b.name, rel(it.value, root),
                                         buttons=[('Take theirs', 't', lambda: self._replace_text(b, other))]))
        self.popups.append(ListPopup('Compare %s with…' % b.name, items, pick, width=90))

    def compare_with_clipboard(self):
        from .diffview import DiffPopup
        b = self.buf
        if not b:
            return
        clip_text = self.clipboard.get()[0]
        s = b.sel()
        mine = b.sel_text() if s else b.text()
        what = 'selection' if s else b.name

        def take():
            if s:
                b.snapshot('edit')
                b.delete_range(*s)
                b.insert(clip_text)
            else:
                self._replace_text(b, clip_text)
        self.popups.append(DiffPopup('%s ↔ clipboard' % what, mine, clip_text, what, 'clipboard',
                                     buttons=[('Replace with clipboard', 'r', take)]))

    # ================================================================ problems window filters
    def rebuild_problems(self):
        super().rebuild_problems()
        mode = getattr(self, 'problems_mode', 'all')
        items = self.lists.get('Problems', [])
        if mode == 'errors':
            items = [it for it in items if it[0] and it[0][0][1] in ('red', 'bright')]
        elif mode == 'warnings':
            items = [it for it in items if it[0] and it[0][0][1] in ('warning', 'bright')]
        if mode == 'todo':
            self.scan_todos()
            items = list(self.lists.get('TODO', []))
        header = ([('Show: ', 'dim', '')] + [(' %s ' % n, 'accent' if m == mode else 'dim', 'b' if m == mode else '')
                                              for m, n in (('all', 'a all'), ('errors', 'e errors'), ('warnings', 'w warnings'),
                                                           ('todo', 't TODO'))] +
                  [(self.ai('   Enter go · Alt+Enter fix · c ask Claude · F fix all with Claude'), 'dim', '')], None)
        self.lists['Problems'] = [header] + items

    def problems_key(self, k):
        modes = {'a': 'all', 'e': 'errors', 'w': 'warnings', 't': 'todo'}
        if k in modes:
            self.problems_mode = modes[k]
            self.rebuild_problems()
            return True
        items = self.lists.get('Problems', [])
        sel = self.list_sel.get('Problems', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'F':
            self.claude_fix_all()
            return True
        if target and k in ('M-Enter', 'c'):
            p, r, c = target
            self.open_file(p, r, c)
            if k == 'M-Enter':
                self.quick_fix()
            else:
                d = next((d for d in self.diagnostics.get(p, []) if d.row == r), None)
                if d:
                    self.ask_claude('Explain this %s and how to fix it: %s' % ('error' if d.is_error else 'warning', d.message))
            return True
        return False

    # ================================================================ user live templates and file templates
    def _templates_file(self):
        return os.path.join(CONFIG_HOME, 'templates.json')

    def _user_templates(self):
        """{language: {abbreviation: [description, text]}}"""
        return {lang: {a: t for a, t in tpls.items() if isinstance(t, list) and len(t) == 2 and all(isinstance(x, str) for x in t)}
                for lang, tpls in load_json(self._templates_file(), {}).items() if isinstance(tpls, dict)}

    def load_user_templates(self):
        from .languages import LIVE_TEMPLATES as LT
        from .codeinsight import LIVE_TEMPLATES as JLT
        data = self._user_templates()
        for lang, tpls in data.items():
            for abbr, (desc, body) in tpls.items():
                if lang == 'java':
                    try:
                        JLT[abbr] = body if isinstance(next(iter(JLT.values()), ''), str) else (desc, body)
                    except StopIteration:
                        JLT[abbr] = body
                else:
                    LT.setdefault(lang, {})[abbr] = (desc, body)

    def templates_dialog(self):
        data = self._user_templates()
        items = [ListItem('%s  (%s)' % (abbr, lang), desc, (lang, abbr), 'template') for lang, t in sorted(data.items()) for abbr, (desc, body) in t.items()]
        items.insert(0, ListItem('+ New template…', 'type the abbreviation + Tab in the editor', None, 'action'))
        items.append(ListItem('File templates folder', os.path.join(CONFIG_HOME, 'file_templates'), 'files', 'action'))

        def pick(it):
            if it.value == 'files':
                d = os.path.join(CONFIG_HOME, 'file_templates')
                os.makedirs(d, exist_ok=True)
                ex = os.path.join(d, 'example.py.txt')
                if not os.path.exists(ex):
                    with open(ex, 'w', encoding='utf-8') as f:
                        f.write('"""${NAME} — created ${DATE}."""\n\n\ndef main():\n    pass\n\n\nif __name__ == "__main__":\n    main()\n')
                self.status('File templates: <ext>.txt in %s (e.g. py.txt); ${NAME}, ${DATE}, ${PACKAGE}' % d)
                self.open_file(ex)
                return
            lang, abbr = it.value if it.value else ((self.buf.lang if self.buf and self.buf.lang else 'java'), '')
            desc, body = data.get(lang, {}).get(abbr, ('', ''))

            def ok(vals):
                ab, lg, ds, bd = vals[0].strip(), vals[1].strip(), vals[2].strip(), vals[3]
                if not re.fullmatch(r'\w+', ab):
                    return 'The abbreviation is letters and digits'
                if abbr and (lg, ab) != (lang, abbr):
                    data.get(lang, {}).pop(abbr, None)
                data.setdefault(lg, {})[ab] = (ds or ab, bd.replace('\\n', '\n').replace('\\t', '\t'))
                os.makedirs(CONFIG_HOME, exist_ok=True)
                save_json(self._templates_file(), data)
                self.load_user_templates()
                self.status('Template %s saved — type %s and press Tab' % (ab, ab))
            self.popups.append(InputDialog('Live Template', [
                Field('Abbreviation:', abbr), Field('Language (java, python, c, cpp, rust, go, javascript, typescript, kotlin):', lang),
                Field('Description:', desc), Field('Text (\\n = new line, $END$ = caret):', body.replace('\n', '\\n'))], ok, width=96))
        self.popups.append(ListPopup('Live Templates', items, pick, width=90))

    def file_template(self, path):
        ext = os.path.splitext(path)[1].lstrip('.')
        p = os.path.join(CONFIG_HOME, 'file_templates', ext + '.txt')
        if not ext or not os.path.isfile(p):
            return None
        try:
            text = open(p, encoding='utf-8').read()
        except OSError:
            return None
        stem = os.path.splitext(os.path.basename(path))[0]
        pkg = self.project.package_of_dir(os.path.dirname(path)) if hasattr(self.project, 'package_of_dir') else ''
        return text.replace('${NAME}', stem).replace('${DATE}', time.strftime('%Y-%m-%d')).replace('${PACKAGE}', pkg or '')

    # ================================================================ macros
    def macro_toggle(self):
        if getattr(self, 'macro_recording', None) is not None:
            keys = self.macro_recording
            self.macro_recording = None
            if keys and keys[-1] in ('M-S-o',):
                keys = keys[:-1]
            self.macro_last = keys
            self.status('Macro recorded: %d keys — Alt+Shift+I plays it, Edit > Macros saves it' % len(keys))
        else:
            self.macro_recording = []
            self.status('● Recording a macro — Alt+Shift+O stops')

    def macro_record_key(self, k):
        rec = getattr(self, 'macro_recording', None)
        if rec is not None and k not in ('M-S-o', 'FocusIn', 'FocusOut') and not hasattr(k, 'bstate'):
            rec.append(k)

    macro_playing = False

    def macro_play(self, keys=None):
        keys = keys if keys is not None else getattr(self, 'macro_last', None)
        if not keys:
            self.status('No macro yet: Alt+Shift+O starts recording')
            return
        if self.macro_playing:                # the macro plays itself
            return
        self.macro_playing = True
        try:
            for k in keys:
                self.handle_key(k)
        finally:
            self.macro_playing = False

    def macros_popup(self):
        saved = {n: v for n, v in load_json(os.path.join(CONFIG_HOME, 'macros.json'), {}).items() if isinstance(v, list)}
        items = [ListItem('● Start / stop recording', 'Alt+Shift+O', 'rec', 'action'),
                 ListItem('▶ Play the last macro', 'Alt+Shift+I', 'play', 'run')]
        if getattr(self, 'macro_last', None):
            items.append(ListItem('Save the last macro…', '%d keys' % len(self.macro_last), 'save', 'action'))
        items += [ListItem('▶ ' + n, '%d keys' % len(v), ('run', n), 'run') for n, v in sorted(saved.items())]

        def pick(it):
            v = it.value
            if v == 'rec':
                self.macro_toggle()
            elif v == 'play':
                self.macro_play()
            elif v == 'save':
                def ok(vals):
                    n = vals[0].strip()
                    if not n:
                        return 'Name it'
                    saved[n] = [k if isinstance(k, str) else list(k) for k in self.macro_last]
                    os.makedirs(CONFIG_HOME, exist_ok=True)
                    save_json(os.path.join(CONFIG_HOME, 'macros.json'), saved)
                self.popups.append(InputDialog('Save Macro', [Field('Name:', '')], ok, width=50))
            else:
                self.macro_play([tuple(k) if isinstance(k, list) else k for k in saved[v[1]]])
        self.popups.append(ListPopup('Macros', items, pick, width=70))

    # ================================================================ hierarchies, implementations, super methods
    def _java_types(self):
        res = {}
        for name, q, f, t, info in self.project.classes():
            res.setdefault(name, []).append((f, t))
        return res

    def _bases(self, t):
        return [re.sub(r'<.*', '', e).strip().split('.')[-1] for e in list(t.extends) + list(t.implements)]

    def _other_types(self):
        """Classes of non-Java sources: [(name, bases, path, row)]."""
        res = []
        rxs = [re.compile(r'^\s*class\s+(\w+)\s*\(([^)]*)\)\s*:'),                                   # Python
               re.compile(r'^\s*(?:export\s+)?(?:abstract\s+)?class\s+(\w+)(?:<[^>]*>)?\s+(?:extends\s+([\w.]+))?(?:\s+implements\s+([\w., ]+))?'),
               re.compile(r'^\s*(?:(?:data|open|abstract|sealed|private|internal)\s+)*class\s+(\w+)[^:{]*:\s*([\w., ()<>]+)'),   # Kotlin
               re.compile(r'^\s*(?:class|struct)\s+(\w+)\s*(?:final\s*)?:\s*([^{]+)'),                    # C++
               re.compile(r'^\s*impl(?:<[^>]*>)?\s+([\w:]+)(?:<[^>]*>)?\s+for\s+(\w+)')]                 # Rust: trait for type
        from .languages import EXTS
        exts = tuple(e for lang, ex in EXTS.items() if lang != 'java' for e in ex)
        for f in self.project.walk_files(None, exts, limit=3000):
            for r, line in enumerate(self._file_lines(f)):
                for i, rx in enumerate(rxs):
                    m = rx.match(line)
                    if not m:
                        continue
                    if i == 4:
                        res.append((m.group(2), [m.group(1).split('::')[-1]], f, r))
                    else:
                        bases = ' '.join(g for g in m.groups()[1:] if g)
                        names = [re.sub(r'\(.*|<.*|\b(public|private|protected|virtual)\b', '', x).strip().split('.')[-1]
                                 for x in bases.split(',')]
                        res.append((m.group(1), [n for n in names if n and n != 'object'], f, r))
                    break
        return res

    def type_hierarchy(self):
        b = self.buf
        if not b:
            return
        name, _ = refactor.identifier_at(b.lines[b.row], b.col)
        rows = []          # (name, path, row, depth, direction)
        if b.is_java:
            types = self._java_types()
            if not name or name not in types:
                tp = self.intel.file_context(b).type_at(self.intel.file_context(b).offset(b.row, b.col)) if self.intel else None
                name = tp.name if tp else name
            graph = {n: [self._bases(t) for f, t in lst][0] for n, lst in types.items()}
            where = {n: (lst[0][0], lst[0][1].line) for n, lst in types.items()}
        else:
            others = self._other_types()
            graph = {n: bases for n, bases, f, r in others}
            where = {n: (f, r) for n, bases, f, r in others}
        if not name or name not in graph and not any(name in v for v in graph.values()):
            self.status('Put the caret on a class name', error=True)
            return

        def supers(n, depth, seen):
            for s in graph.get(n, []):
                if s in seen:
                    continue
                seen.add(s)
                rows.append((s, where.get(s), depth, '↑'))
                supers(s, depth + 1, seen)

        def subs(n, depth, seen):
            for c, bases in sorted(graph.items()):
                if n in bases and c not in seen:
                    seen.add(c)
                    rows.append((c, where.get(c), depth, '↓'))
                    subs(c, depth + 1, seen)
        supers(name, 1, {name})
        up = list(rows)
        rows.clear()
        subs(name, 1, {name})
        items = [ListItem('  ' * d + '↑ ' + n, rel(w[0], self.project.root) if w else 'library', w, 'class') for n, w, d, _ in reversed(up)]
        items.append(ListItem('● ' + name, rel(where[name][0], self.project.root) if name in where else '', where.get(name), 'class'))
        items += [ListItem('  ' * d + '↓ ' + n, rel(w[0], self.project.root) if w else '', w, 'class') for n, w, d, _ in rows]

        def pick(it):
            if it.value:
                self.open_file(it.value[0], it.value[1], 0)
        self.popups.append(ListPopup('Type Hierarchy — %s' % name, items, pick, filterable=False, width=90))

    def call_hierarchy(self):
        b = self.buf
        if not b or not b.lang:
            return
        name, _ = refactor.identifier_at(b.lines[b.row], b.col)
        if not name:
            d = refactor.enclosing_function(b.lines, b.row, b.lang)
            name = d[3] if d else None
        if not name:
            self.status('Put the caret on a function or method', error=True)
            return
        self.status('Looking for callers of %s…' % name)
        from .languages import EXTS
        family = EXTS['c'] + EXTS['cpp'] if b.lang in ('c', 'cpp') else EXTS.get(b.lang, ())
        files = self.project.walk_files(None, family, limit=5000)
        cache = {}

        def callers(fn_name):
            out = []
            for f in files:
                if f not in cache:
                    lines = self._file_lines(f)
                    lang = b.lang
                    cache[f] = (lines, refactor.masked_lines(lines, lang), lang)
                lines, masked, lang = cache[f]
                text_m = '\n'.join(masked)
                for start, o, c in refactor.find_calls('\n'.join(lines), text_m, fn_name):
                    if refactor.is_declaration_call(text_m, start):
                        continue
                    row = text_m.count('\n', 0, start)
                    enc = refactor.enclosing_function(lines, row, lang, masked)
                    item = (enc[3] if enc else '(top level)', f, row)
                    if item not in out:
                        out.append(item)
            return out
        rows = []
        for caller, f, r in callers(name)[:200]:
            rows.append((1, caller, f, r))
            if caller != '(top level)' and caller != name:
                for c2, f2, r2 in callers(caller)[:20]:
                    rows.append((2, c2, f2, r2))
        if not rows:
            self.status('No calls of %s found' % name)
            return
        items = [ListItem('  ' * (d - 1) + '← %s' % c, '%s:%d' % (rel(f, self.project.root), r + 1), (f, r), 'method') for d, c, f, r in rows]
        self.popups.append(ListPopup('Callers of %s (2 levels)' % name, items, lambda it: self.open_file(it.value[0], it.value[1], 0), width=100))

    def _method_at(self, b):
        if not (b and b.is_java and self.intel):
            return None, None
        info = self.intel.file_context(b)
        off = info.offset(b.row, b.col)
        t = info.type_at(off)
        m = info.member_at(off)
        return t, m

    def goto_implementation(self):
        b = self.buf
        t, m = self._method_at(b)
        if t is None:
            self.status('Go to Implementation works in Java (put the caret in a class or method)')
            return
        types = self._java_types()
        subs, todo, seen = [], [t.name], {t.name}
        while todo:
            n = todo.pop()
            for c, lst in types.items():
                for f, ct in lst:
                    if n in self._bases(ct) and c not in seen:
                        seen.add(c)
                        subs.append((f, ct))
                        todo.append(c)
        items = []
        for f, ct in subs:
            if m is not None and m.kind == 'method':
                mm = next((x for x in ct.members if x.kind == 'method' and x.name == m.name and x.param_count() == m.param_count()), None)
                if mm:
                    items.append(ListItem('%s.%s' % (ct.name, mm.name), rel(f, self.project.root), (f, mm.line, mm.col), 'method'))
            else:
                items.append(ListItem(ct.name, rel(f, self.project.root), (f, ct.line, ct.col), 'class'))
        if not items:
            self.status('No implementations found')
            return
        if len(items) == 1:
            self.open_file(*items[0].value)
            return
        self.popups.append(ListPopup('Implementations', items, lambda it: self.open_file(*it.value), width=80))

    def goto_super(self):
        b = self.buf
        t, m = self._method_at(b)
        if t is None:
            self.status('Go to Super Method works in Java')
            return
        types = self._java_types()
        todo, seen = list(self._bases(t)), set()
        while todo:
            n = todo.pop(0)
            if n in seen:
                continue
            seen.add(n)
            for f, st in types.get(n, []):
                if m is not None and m.kind == 'method':
                    mm = next((x for x in st.members if x.kind == 'method' and x.name == m.name and x.param_count() == m.param_count()), None)
                    if mm:
                        self.open_file(f, mm.line, mm.col)
                        return
                else:
                    self.open_file(f, st.line, st.col)
                    return
                todo += self._bases(st)
        self.status('No super method in the project (it may come from the JDK)')

    def override_marks(self, b):
        """{row: ('↑'|'↓', target)} for Java methods that override / are overridden (cached by version)."""
        if not (b.is_java and self.intel and self.project):
            return {}
        key = (b.version, self.project.index_version)
        c = getattr(b, '_ovr', None)
        if c and c[0] == key:
            return c[1]
        marks = {}
        try:
            types = self._java_types()
            info = self.intel.file_context_lazy(b)
            for t in info.all_types():
                bases = self._bases(t)
                subs = [ct for n, lst in types.items() for f, ct in lst if t.name in self._bases(ct)]
                for m in t.members:
                    if m.kind != 'method':
                        continue
                    up = any(x.kind == 'method' and x.name == m.name and x.param_count() == m.param_count()
                             for n in bases for f, st in types.get(n, []) for x in st.members)
                    down = any(x.kind == 'method' and x.name == m.name and x.param_count() == m.param_count()
                               for ct in subs for x in ct.members)
                    if up or m.name in ('toString', 'equals', 'hashCode') and 'Override' in str(m.mods):
                        marks[m.line] = '↑'
                    elif down:
                        marks[m.line] = '↓'
        except Exception:  # noqa: BLE001
            marks = {}
        b._ovr = (key, marks)
        return marks

    # ================================================================ compound runs and input/output tests
    def run_compound(self, rc):
        names = [n.strip() for n in rc.get('compound', '').split(',') if n.strip()]
        rcs = [self.project.run_config(n) for n in names]
        rcs = [r for r in rcs if r]
        if not rcs:
            self.status('The compound configuration has no valid members', error=True)
            return
        self._compound_queue = rcs[1:]
        self._compound_keep = True
        self.run_config_now(rcs[0])

    def run_config_now(self, rc, debug=False):
        if rc.get('compound'):
            self.run_compound(rc)
            return
        if getattr(self, '_compound_keep', False) and self.run_session and self.run_session.alive:
            keep = self.run_session
            self.run_session = None          # do not stop the other programs of a compound run
            try:
                return super().run_config_now(rc, debug)
            finally:
                if self.run_session is None:
                    self.run_session = keep
        return super().run_config_now(rc, debug)

    def start_run(self, rc):
        if getattr(self, '_io_tests', None) is not None:
            return self._run_io_tests(rc)
        super().start_run(rc)
        if self.run_session is not None:
            tabs = getattr(self, 'run_tabs', [])
            tabs = [t for t in tabs if t[1] is not self.run_session and (t[1].alive or len(tabs) < 6)][-5:]
            tabs.append((rc['name'], self.run_session, self.run_console))
            self.run_tabs = tabs
        q = getattr(self, '_compound_queue', None)
        if q:
            nxt = q.pop(0)
            self.post(lambda: self.run_config_now(nxt))
        elif q is not None:
            self._compound_queue = None
            self._compound_keep = False

    def switch_run_tab(self, i):
        tabs = getattr(self, 'run_tabs', [])
        if 0 <= i < len(tabs):
            name, sess, con = tabs[i]
            self.run_session, self.run_console = sess, con
            self.run_scroll = 0

    def _io_dir(self, rc):
        return os.path.join(self.project.cfg_dir, 'io-tests', re.sub(r'[^\w.-]', '_', rc['name']))

    def io_tests(self):
        rc = self.project.run_config() or (self.project.ensure_file_config(self.buf.path, self.buf.lang) if self.buf and self.buf.lang
                                           and self.buf.lang != 'java' else None)
        if rc is None and self.buf and self.buf.is_java:
            main = self.current_file_main()
            rc = self.project.ensure_run_config(main) if main else None
        if rc is None:
            self.status('Open the program first (a file with main)', error=True)
            return
        d = self._io_dir(rc)
        tests = sorted({os.path.splitext(n)[0] for n in os.listdir(d)} if os.path.isdir(d) else [])
        items = [ListItem('▶ Run all %d tests' % len(tests), rc['name'], 'run', 'run')] if tests else []
        items.append(ListItem('+ Add a test…', 'input and expected output', 'add', 'action'))
        items.append(ListItem('+ Add a test from the clipboard', 'the clipboard holds the input; then type the expected output', 'clip', 'action'))
        for tname in tests:
            items.append(ListItem('Test %s' % tname, 'Enter edits', ('edit', tname), 'file'))

        def pick(it):
            v = it.value
            if v == 'run':
                self._io_tests = rc
                self.run_config_now(rc)
            elif v in ('add', 'clip'):
                os.makedirs(d, exist_ok=True)
                n = '%02d' % (len(tests) + 1)
                with open(os.path.join(d, n + '.in'), 'w', encoding='utf-8') as f:
                    f.write(self.clipboard.get()[0] if v == 'clip' else '')
                with open(os.path.join(d, n + '.out'), 'w', encoding='utf-8') as f:
                    f.write('')
                self.open_file(os.path.join(d, n + '.out'))
                self.open_file(os.path.join(d, n + '.in'))
                self.status('Test %s: write the input in %s.in and the expected output in %s.out, then Run > Input/Output Tests' % (n, n, n))
            else:
                self.open_file(os.path.join(d, v[1] + '.out'))
                self.open_file(os.path.join(d, v[1] + '.in'))
        self.popups.append(ListPopup('Input/Output Tests — %s' % rc['name'], items, pick, width=90))

    def _run_io_tests(self, rc):
        self._io_tests = None
        try:
            if rc.get('lang', 'java') == 'java':
                cmd, cwd, env = self.java_command(rc)
            else:
                cmd, cwd, env = self.program_command(rc)
        except (RuntimeError, ValueError) as e:
            self.status(str(e), error=True)
            return
        d = self._io_dir(rc)
        tests = sorted({os.path.splitext(n)[0] for n in os.listdir(d)}) if os.path.isdir(d) else []
        self.lists['Tests'] = [([('⠿ running %d input/output tests…' % len(tests), 'accent', '')], None)]
        self.show_bottom('Tests', focus=False)

        def norm(s):
            return '\n'.join(l.rstrip() for l in s.replace('\r\n', '\n').strip('\n').split('\n'))

        def work():
            results = []
            for tname in tests:
                try:
                    inp = open(os.path.join(d, tname + '.in'), encoding='utf-8').read()
                    exp = open(os.path.join(d, tname + '.out'), encoding='utf-8').read() if os.path.exists(os.path.join(d, tname + '.out')) else ''
                except OSError:
                    continue
                t0 = time.time()
                try:
                    r = subprocess.run(cmd, input=inp.encode('utf-8'), capture_output=True, cwd=cwd, env=env, timeout=10)
                    out, err, code = r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace'), r.returncode
                    status = 'passed' if norm(out) == norm(exp) and code == 0 else 'failed'
                    msg = '' if status == 'passed' else ('exit code %d' % code if code else 'wrong answer')
                except subprocess.TimeoutExpired:
                    out, err, status, msg = '', '', 'failed', 'time limit (10 s)'
                results.append((tname, status, time.time() - t0, msg, inp, exp, out, err))
            self.post(lambda: self._io_done(rc, results))
        threading.Thread(target=work, daemon=True).start()

    def _io_done(self, rc, results):
        ok = sum(1 for r in results if r[1] == 'passed')
        rows = [([('✓ ' if ok == len(results) else '✗ ', 'green' if ok == len(results) else 'red', 'b'),
                  ('%d of %d input/output tests passed — %s' % (ok, len(results), rc['name']), 'fg', ''),
                  ('   Enter: compare output · e: edit the test', 'dim', '')], None)]
        for tname, status, sec, msg, inp, exp, out, err in results:
            rows.append(([('   %s ' % ('✓' if status == 'passed' else '✗'), 'green' if status == 'passed' else 'red', 'b'),
                          ('test %s' % tname, 'fg', ''), ('  %.0f ms' % (sec * 1000), 'dim', ''), ('  ' + msg, 'red', '')],
                         ('io', tname, exp, out, err, self._io_dir(rc))))
        self.lists['Tests'] = rows
        self.list_sel['Tests'] = next((i for i, r in enumerate(rows) if r[1] and r[0][0][0].strip() == '✗'), 0)
        self.show_bottom('Tests', focus=True)
        self.status('Input/output tests: %d of %d passed' % (ok, len(results)), error=ok != len(results))

    def tests_key(self, k):
        items = self.lists.get('Tests', [])
        sel = self.list_sel.get('Tests', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if target and target[0] == 'io':
            _, tname, exp, out, err, d = target
            if k == 'Enter':
                from .diffview import DiffPopup
                self.popups.append(DiffPopup('Test %s: expected ↔ your output' % tname, exp, out + (('\n--- stderr ---\n' + err) if err.strip() else ''),
                                             'expected', 'your output'))
                return True
            if k == 'e':
                self.open_file(os.path.join(d, tname + '.out'))
                self.open_file(os.path.join(d, tname + '.in'))
                return True
        return super().tests_key(k)

    # ================================================================ debugger extras
    def exception_breakpoints_dialog(self):
        def ok(vals):
            self.exception_classes = [n.strip() for n in re.split(r'[,\s]+', vals[0]) if n.strip()]
            self.status('Stop when these are thrown: %s (applies to the next debug session)' % (', '.join(self.exception_classes) or 'none'))
        self.popups.append(InputDialog('Exception Breakpoints', [Field('Exception classes (comma separated):',
                                                                       ', '.join(getattr(self, 'exception_classes', [])))], ok, width=80,
                                       hint='Java: java.lang.NullPointerException · Python: ValueError, KeyError — caught ones too'))

    def field_watch_dialog(self):
        def ok(vals):
            self.field_watches = [n.strip() for n in vals[0].split(',') if '.' in n]
            self.status('Watching %s (Java, next debug session)' % (', '.join(self.field_watches) or 'nothing'))
        self.popups.append(InputDialog('Field Watchpoints', [Field('Fields to watch (Class.field, …):', ', '.join(getattr(self, 'field_watches', [])))],
                                       ok, width=80, hint='The program stops whenever the field is assigned (Java, e.g. com.example.Account.balance)'))

    def set_value_dialog(self):
        s = self.debug
        if not s or not s.suspended:
            self.status('Set Value works while the program is paused')
            return
        rows = s.flat_vars()
        v = rows[s.sel['vars']] if rows and 0 <= s.sel['vars'] < len(rows) and s.pane == 'vars' else None
        name = v.name if v and v.depth == 0 else ''

        def ok(vals):
            n, expr = vals[0].strip(), vals[1].strip()
            if not n or not expr:
                return 'Variable and value are required'
            try:
                s.set_value(n, expr)
            except Exception as e:  # noqa: BLE001
                return str(e)
            self.status('%s = %s' % (n, expr))
        self.popups.append(InputDialog('Set Value', [Field('Variable:', name), Field('New value (expression):', v.value if v else '')], ok, width=70))

    def debug_key(self, k):
        if k in ('F2', 's') and self.debug and self.debug.pane == 'vars':
            self.set_value_dialog()
            return
        return super().debug_key(k)

    # ================================================================ profiler
    def profile_run(self):
        b = self.buf
        rc = None
        if b and b.lang == 'python' and b.path:
            rc = self.project.ensure_file_config(b.path, 'python')
        elif b and b.is_java:
            main = self.current_file_main()
            rc = self.project.ensure_run_config(main) if main else self.project.run_config()
        elif b and b.lang in ('c', 'cpp', 'rust', 'go', 'asm') and b.path:
            rc = self.project.ensure_file_config(b.path, b.lang)
        if not rc:
            self.status('Open a program to profile (Python, Java, C, C++, Rust, Go)', error=True)
            return
        self._profile = rc
        self._io_tests = None
        self.run_config_now(rc)

    def start_run(self, rc, _orig=start_run):    # noqa: F811 - profiling wraps the run above
        prof = getattr(self, '_profile', None)
        if prof is None or prof is not rc:
            return _orig(self, rc)
        self._profile = None
        out_dir = os.path.join(self.project.root, 'out', 'profile')
        os.makedirs(out_dir, exist_ok=True)
        lang = rc.get('lang', 'java')
        try:
            if lang == 'java':
                cmd, cwd, env = self.java_command(rc)
                jfr = os.path.join(out_dir, 'run.jfr')
                cmd = cmd[:1] + ['-XX:StartFlightRecording=filename=%s,settings=profile' % jfr] + cmd[1:]
                after = lambda: self._profile_jfr(jfr, cmd[0])
            elif lang == 'python':
                cmd, cwd, env = self.program_command(rc)
                prof_file = os.path.join(out_dir, 'run.prof')
                cmd = cmd[:2] + ['-m', 'cProfile', '-o', prof_file] + cmd[2:]
                after = lambda: self._profile_python(prof_file, cmd[0])
            else:
                if not shutil.which('perf'):
                    self.status('Profiling native programs uses perf: sudo apt install linux-perf', error=True)
                    return
                cmd, cwd, env = self.program_command(rc)
                data = os.path.join(out_dir, 'perf.data')
                cmd = ['perf', 'record', '-g', '-o', data, '--'] + cmd
                after = lambda: self._profile_perf(data)
        except (RuntimeError, ValueError) as e:
            self.status(str(e), error=True)
            return
        from .javatools import Console, RunSession
        self.run_console = Console()
        self.run_console.write('Profiling: ' + ' '.join(shlex.quote(c) for c in cmd) + '\n', 'sys')

        def exited(sess):
            self.status('Program finished — analyzing the profile…')
            threading.Thread(target=after, daemon=True).start()
        self.run_session = RunSession(self, cmd, cwd, self.run_console, exited, env=env)
        try:
            self.run_session.start()
        except OSError as e:
            self.status('Cannot start: %s' % e, error=True)
            return
        self.show_bottom('Run', focus=True)

    def _profile_show(self, title, rows, more=()):
        """more: other parts of the profile, [(title, rows)] (memory, for example)."""
        def show():
            items = []
            for n, (head, part) in enumerate([(title, rows)] + list(more)):
                if n:
                    items.append(([('', 'dim', '')], None))
                items.append(([(head, 'bright', 'b'), ('   Enter: go to the function' if not n else '', 'dim', '')], None))
                for pct, label, extra, target in part[:300]:
                    bar = '█' * int(pct / 5) + '░' * (20 - int(pct / 5))
                    items.append(([('%5.1f%% ' % pct, 'yellow' if pct > 10 else 'fg', 'b'), (bar + ' ', 'accent', ''), (label, 'fg', ''),
                                   ('  ' + extra, 'dim', '')], target))
            self.lists['Profiler'] = items
            self.list_sel['Profiler'] = 1 if len(items) > 1 else 0
            self.show_bottom('Profiler', focus=True)
            self.status('Profile ready: %d functions' % len(rows))
        self.post(show)

    def _profile_python(self, prof_file, py):
        script = ('import pstats,json,sys\ns=pstats.Stats(sys.argv[1])\ntot=s.total_tt or 1e-9\nout=[]\n'
                  'for (f,l,n),(cc,nc,tt,ct,callers) in s.stats.items():\n    out.append([ct,tt,nc,f,l,n])\n'
                  'out.sort(reverse=True)\nprint(json.dumps({"total":tot,"rows":out[:400]}))\n')
        try:
            r = subprocess.run([py, '-c', script, prof_file], capture_output=True, text=True, timeout=60)
            data = json.loads(r.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            self.post(lambda e=str(e): self.status('Profile: %s' % e, error=True))
            return
        tot = data['total'] or 1e-9
        root = self.project.root
        rows = []
        for ct, tt, nc, f, l, n in data['rows']:
            if not f.startswith(root):
                continue
            rows.append((100.0 * ct / tot, '%s()' % n, '%s:%d · %d calls · own %.1f ms · total %.1f ms' % (rel(f, root), l, nc, tt * 1000, ct * 1000),
                         (f, max(0, l - 1), 0)))
        self._profile_show('Python profile (cumulative time, project code)', rows)

    def _java_target(self, cls, line):
        for name, q, f, t, info in self.project.classes():
            if q == cls or (info.package + '.' + t.binary if info.package else t.binary) == cls:
                return (f, max(0, line - 1), 0)
        return None

    def _java_owner_known(self, method):
        known = self.__dict__.setdefault('_java_known', {})
        cls = method.split('(')[0].rsplit('.', 1)[0]
        if cls not in known:
            known[cls] = self._java_target(cls, 1) is not None
        return known[cls]

    def _jfr_memory(self, jfr, java):
        """The allocations a recording has sampled: [(share, class, where, target)], biggest first."""
        jfr_tool = os.path.join(os.path.dirname(java), 'jfr')
        try:
            r = subprocess.run([jfr_tool, 'print', '--events', 'jdk.ObjectAllocationSample', jfr], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return []
        units = {'bytes': 1, 'byte': 1, 'kB': 1e3, 'MB': 1e6, 'GB': 1e9}
        sizes, total = {}, 0.0
        for block in r.stdout.split('jdk.ObjectAllocationSample')[1:]:
            c = re.search(r'objectClass = ([^\s(]+)', block)
            w = re.search(r'weight = ([\d.,]+)\s*(bytes?|kB|MB|GB)', block)
            if not c or not w:
                continue
            size = float(w.group(1).replace(',', '')) * units[w.group(2)]
            stack = re.findall(r'^\s+(\S[^\n]*?\))\s+line:\s*(\d+)', block.split('stackTrace = [', 1)[-1], re.M)
            frame = next((f for f in stack if self._java_owner_known(f[0])), stack[0] if stack else None)     # the place in the project
            key = (c.group(1), frame[0].strip() if frame else '', int(frame[1]) if frame else 0)
            sizes[key] = sizes.get(key, 0) + size
            total += size
        rows = []
        for (cls, method, line), size in sorted(sizes.items(), key=lambda kv: -kv[1])[:200]:
            owner = method.rsplit('.', 1)[0] if '.' in method.split('(')[0] else ''
            rows.append((100.0 * size / max(total, 1), cls, '%s · in %s line %d' % (human_bytes(size), method or '?', line),
                         self._java_target(owner, line) if owner else None))
        return rows

    def _profile_jfr(self, jfr, java, memory=False):
        jfr_tool = os.path.join(os.path.dirname(java), 'jfr')
        try:
            r = subprocess.run([jfr_tool, 'print', '--events', 'jdk.ExecutionSample', jfr], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.post(lambda e=str(e): self.status('Profile: %s' % e, error=True))
            return
        counts, total = {}, 0
        for block in r.stdout.split('jdk.ExecutionSample')[1:]:
            m = re.search(r'stackTrace = \[\s*\n\s*([^\n]+?)\s+line:\s*(\d+)', block)
            if m:
                total += 1
                key = (m.group(1).strip(), int(m.group(2)))
                counts[key] = counts.get(key, 0) + 1
        self.__dict__.pop('_java_known', None)
        mem = self._jfr_memory(jfr, java) if memory else []
        if not total and not mem:
            self.post(lambda: self.status('No samples (the program ran too briefly for the profiler)', error=True))
            return
        rows = []
        for (method, line), n in sorted(counts.items(), key=lambda kv: -kv[1]):
            cls = method.rsplit('.', 1)[0] if '.' in method.split('(')[0] else ''
            rows.append((100.0 * n / total, method, '%d samples · line %d' % (n, line), self._java_target(cls, line)))
        self._profile_show('Java profile (CPU samples, top frame)', rows,
                           [('Memory allocated (sampled), by class and place', mem)] if memory else ())

    def _profile_perf(self, data):
        try:
            r = subprocess.run(['perf', 'report', '-i', data, '--stdio', '--no-children', '--sort', 'symbol'], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.post(lambda e=str(e): self.status('Profile: %s' % e, error=True))
            return
        rows = []
        for line in r.stdout.splitlines():
            m = re.match(r'^\s*([\d.]+)%\s+\[[.k]\]\s+(.+)$', line)
            if m:
                rows.append((float(m.group(1)), m.group(2).strip(), '', None))
        self._profile_show('Native profile (perf, self time)', rows)

    # ================================================================ Claude attachments and @files
    def claude_attach_selection(self):
        b = self.buf
        if not b or not b.path:
            return
        s = b.sel()
        r1, r2 = (s[0][0], s[1][0]) if s else (0, len(b.lines) - 1)
        ch = self.claude_chat()
        att = getattr(ch, 'attachments', [])
        att.append((b.path, r1, r2))
        ch.attachments = att
        self.show_bottom(ch.name, focus=True)
        self.status(self.ai('Attached %s:%d-%d to the next Claude message') % (b.name, r1 + 1, r2 + 1))

    def claude_context(self):
        ctx = super().claude_context()
        ch = self.claude_chat()
        parts = []
        for path, r1, r2 in getattr(ch, 'attachments', []):
            lines = self._file_lines(path)[r1:r2 + 1]
            parts.append('<attachment file="%s" lines="%d-%d">\n%s\n</attachment>' % (rel(path, self.project.root), r1 + 1, r2 + 1,
                                                                                    '\n'.join(lines)[:40000]))
        for m in re.finditer(r'@([\w./-]+\.\w+)', ch.input or getattr(ch, '_last_input', '') or ''):
            p = os.path.join(self.project.root, m.group(1))
            if os.path.isfile(p):
                parts.append('<attachment file="%s">\n%s\n</attachment>' % (m.group(1), '\n'.join(self._file_lines(p))[:40000]))
        ch.attachments = []
        return ctx + ('\n' + '\n'.join(parts) if parts else '')

    def claude_send(self, prompt):
        self.claude_chat()._last_input = prompt
        return super().claude_send(prompt)

    def claude_key(self, k):
        ch = self.claude_chat()
        if k == '@' and not ch.busy:
            root = self.project.root
            items = [ListItem(os.path.basename(f), os.path.dirname(rel(f, root)), rel(f, root), 'file') for f in self.project.all_files()]

            def pick(it):
                pos = getattr(ch, 'input_pos', len(ch.input))
                ch.input = ch.input[:pos] + '@' + it.value + ' ' + ch.input[pos:]
                ch.input_pos = pos + len(it.value) + 2
            self.popups.append(ListPopup('Attach a file (@)', items, pick, width=80,
                                         on_cancel=lambda: (setattr(ch, 'input', ch.input[:getattr(ch, 'input_pos', len(ch.input))] + '@' +
                                                                    ch.input[getattr(ch, 'input_pos', len(ch.input)):]),
                                                            setattr(ch, 'input_pos', getattr(ch, 'input_pos', len(ch.input)) + 1))))
            return
        return super().claude_key(k)

    # ================================================================ pinned tabs and the tab limit
    def toggle_pin(self):
        b = self.buf
        if not b:
            return
        b.pinned = not getattr(b, 'pinned', False)
        if b.pinned:
            i = self.buffers.index(b)
            n = sum(1 for x in self.buffers if getattr(x, 'pinned', False) and x is not b)
            self.buffers.insert(n, self.buffers.pop(i))
            self.cur = n
        self.status('%s %s' % (b.name, 'pinned' if b.pinned else 'unpinned'))

    def open_file(self, path, row=None, col=None, focus=True, push=True):
        b = super().open_file(path, row, col, focus, push)
        from . import updater
        limit = updater.settings().get('tab_limit', 20)
        if b is not None and limit and len(self.buffers) > limit:
            used = getattr(self, '_tab_used', {})
            used[b.uid] = time.time()
            self._tab_used = used
            cands = [x for x in self.buffers if x is not b and not x.modified and not getattr(x, 'pinned', False)]
            if cands:
                victim = min(cands, key=lambda x: used.get(x.uid, 0))
                self.close_tab(self.buffers.index(victim))
                self.cur = self.buffers.index(b)
        if b is not None:
            self._tab_used = getattr(self, '_tab_used', {})
            self._tab_used[b.uid] = time.time()
        return b

    def close_other_tabs(self):
        keep = self.buf
        for i in range(len(self.buffers) - 1, -1, -1):
            x = self.buffers[i]
            if x is not keep and not x.modified and not getattr(x, 'pinned', False):
                self.close_tab(i)

    def close_all_tabs(self):
        for i in range(len(self.buffers) - 1, -1, -1):
            x = self.buffers[i]
            if not x.modified and not getattr(x, 'pinned', False):
                self.close_tab(i)

    # ================================================================ themes from IntelliJ / VS Code
    def import_theme(self):
        def ok(vals):
            p = os.path.expanduser(vals[0].strip())
            if not os.path.isfile(p):
                return 'File not found'
            try:
                name, pal = convert_theme(p)
            except (ValueError, OSError) as e:
                return 'Cannot read the theme: %s' % e
            d = os.path.join(CONFIG_HOME, 'themes')
            os.makedirs(d, exist_ok=True)
            save_json(os.path.join(d, re.sub(r'[^\w .-]', '_', name) + '.json'), {'name': name, 'colors': pal})
            load_user_themes()
            from . import updater
            st = updater.settings()
            st['theme'] = name
            updater.save_settings(st)
            self.set_theme(name)
            self.status('Theme "%s" imported and applied' % name)
        self.popups.append(InputDialog('Import Theme', [Field('IntelliJ .icls/.xml or VS Code .json theme file:', '~/', path=True)], ok, width=80,
                                       hint='Saved to ~/.config/terminal-idea/themes; choose it later in Settings > Theme'))

    # ================================================================ recent changes
    def recent_changes(self):
        hist = getattr(self, 'history', None)
        if not hist or not os.path.isdir(hist.base):
            self.status('No local history yet')
            return
        root = self.project.root
        since = time.time() - 3 * 86400
        entries = []
        for d in os.listdir(hist.base):
            meta = load_json(os.path.join(hist.base, d, 'meta.json'), {})
            path = value_of(meta, 'path', '')
            if not path.startswith(root + os.sep):
                continue
            for snap in hist.list(path)[:20]:
                if snap['time'] >= since:
                    entries.append((snap['time'], path, snap))
        entries.sort(key=lambda e: -e[0])
        if not entries:
            self.status('No changes in the last 3 days')
            return
        items = [ListItem('%s  %s' % (time.strftime('%a %H:%M', time.localtime(t)), rel(p, root)), s['label'], (p, s), 'file')
                 for t, p, s in entries[:300]]

        def pick(it):
            from .diffview import DiffPopup
            p, snap = it.value
            old = hist.read(snap)
            cur = '\n'.join(self._file_lines(p))

            def revert():
                b = self.open_file(p)
                if b is not None:
                    self._replace_text(b, old)
            self.popups.append(DiffPopup('%s — %s' % (rel(p, root), it.label.split('  ')[0]), old, cur, 'then', 'now',
                                         buttons=[('Revert to then', 'r', revert)], on_jump=lambda r: self.open_file(p, r, 0)))
        self.popups.append(ListPopup('Recent Changes (3 days)', items, pick, width=100))

    # ================================================================ tips, tour, terminal check
    def tip_of_the_day(self, force=False):
        from . import updater
        st = updater.settings()
        today = time.strftime('%Y-%m-%d')
        if not force:            # once a day, quietly in the status bar
            if not st.get('tips', True) or st.get('tip_day') == today:
                return
            i = st.get('tip_index', 0) % len(TIPS)
            st['tip_index'] = i + 1
            st['tip_day'] = today
            updater.save_settings(st)
            self.status('💡 ' + self.ai(TIPS[i]))
            return
        items = [ListItem(self.ai(tip), '', None, 'bulb') for tip in TIPS]
        items.append(ListItem('Show a tip in the status bar once a day: %s' % ('on' if st.get('tips', True) else 'off'), '', 'toggle', 'action'))

        def pick(it):
            if it.value == 'toggle':
                s2 = updater.settings()
                s2['tips'] = not s2.get('tips', True)
                updater.save_settings(s2)
        self.popups.append(ListPopup('Tips', items, pick, width=110))

    def start_tour(self):
        self.tour_step = 0
        self.status('Tour: ' + TOUR[0][0])

    def tour_key(self, k):
        step = getattr(self, 'tour_step', None)
        if step is None:
            return
        if k == TOUR[step][1]:
            step += 1
            if step >= len(TOUR):
                self.tour_step = None
                self.post(lambda: self.status('Tour finished — Help > Tip of the Day shows more tricks'))
                return
            self.tour_step = step
            self.post(lambda: self.status('Tour %d/%d: %s' % (step + 1, len(TOUR), self.ai(TOUR[step][0]))))

    def terminal_check(self):
        env = os.environ
        lines = ['# Your terminal', '']
        term = env.get('TERM', '?')
        lines.append('TERM\t%s' % term)
        lines.append('Colors\t%s' % ('true color (16 million)' if env.get('COLORTERM') in ('truecolor', '24bit') else
                                     '256 colors' if '256' in term else 'basic — set COLORTERM=truecolor or use a modern terminal'))
        from .extras import graphics_protocol
        lines.append('Images\t%s' % (graphics_protocol() or 'not supported (kitty, Ghostty, WezTerm, iTerm2 show them)'))
        lines.append('Program\t%s' % (env.get('TERM_PROGRAM') or ('kitty' if env.get('KITTY_WINDOW_ID') else '') or
                                       ('GNOME Terminal / VTE' if env.get('VTE_VERSION') else '?')))
        lines.append('Size\t%d × %d (at least 100 × 30 is comfortable)' % (self.W, self.H))
        lines.append('Wide characters\t漢字 should take exactly 4 cells: |漢字|')
        lines += ['', '# Tips']
        if env.get('VTE_VERSION'):
            lines.append('GNOME Terminal takes F10 and Shift+F10: Preferences > Shortcuts > turn off "Enable the menu accelerator key".')
        if 'screen' in term or env.get('TMUX'):
            lines.append('tmux/screen: add  set -g extended-keys on  and  set -as terminal-features ",*:RGB"  to ~/.tmux.conf.')
        lines.append('Ctrl+Shift+letter shortcuts need a terminal with modifyOtherKeys or the kitty keyboard protocol;')
        lines.append('every such shortcut also has an Alt variant or a menu entry.')
        lines.append('Hold Shift while selecting with the mouse to use the terminal\'s own selection.')
        self.popups.append(TextViewer('Terminal Check', lines, width=110))


# ---------------------------------------------------------------------- themes
ICLS_MAP = {'DEFAULT_KEYWORD': 'keyword', 'DEFAULT_STRING': 'string', 'DEFAULT_NUMBER': 'number', 'DEFAULT_LINE_COMMENT': 'comment',
            'DEFAULT_BLOCK_COMMENT': 'comment', 'DEFAULT_DOC_COMMENT': 'doc', 'DEFAULT_FUNCTION_DECLARATION': 'method_decl',
            'DEFAULT_INSTANCE_FIELD': 'constant', 'DEFAULT_CONSTANT': 'constant', 'DEFAULT_METADATA': 'annotation',
            'DEFAULT_VALID_STRING_ESCAPE': 'escape', 'TODO_DEFAULT_ATTRIBUTES': 'todo'}
ICLS_COLORS = {'CARET_ROW_COLOR': 'cur_line', 'SELECTION_BACKGROUND': 'selection', 'LINE_NUMBERS_COLOR': 'line_no',
               'GUTTER_BACKGROUND': 'gutter_bg', 'LINE_NUMBER_ON_CARET_ROW_COLOR': 'line_no_cur'}
VSCODE_SCOPES = [('comment', 'comment'), ('string', 'string'), ('constant.numeric', 'number'), ('keyword', 'keyword'),
                 ('storage', 'keyword'), ('entity.name.function', 'method_decl'), ('variable.other.member', 'constant'),
                 ('variable.other.constant', 'constant'), ('entity.name.tag', 'annotation'), ('constant.character.escape', 'escape'),
                 ('support.function', 'builtin')]


def convert_theme(path):
    from .theme import DARCULA, LIGHT
    text = open(path, encoding='utf-8', errors='replace').read()
    pal = {}
    if path.lower().endswith(('.icls', '.xml')):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(text)
        name = root.get('name') or os.path.splitext(os.path.basename(path))[0]
        for opt in root.iter('option'):
            n = opt.get('name')
            if n in ICLS_COLORS and opt.get('value'):
                pal[ICLS_COLORS[n]] = '#' + opt.get('value').zfill(6)[-6:]
            if n == 'TEXT' or n in ICLS_MAP:
                val = opt.find('value')
                if val is None:
                    continue
                attrs = {o.get('name'): o.get('value') for o in val.findall('option')}
                if n == 'TEXT':
                    if attrs.get('FOREGROUND'):
                        pal['fg'] = '#' + attrs['FOREGROUND'].zfill(6)[-6:]
                    if attrs.get('BACKGROUND'):
                        pal['bg'] = '#' + attrs['BACKGROUND'].zfill(6)[-6:]
                elif attrs.get('FOREGROUND'):
                    pal[ICLS_MAP[n]] = '#' + attrs['FOREGROUND'].zfill(6)[-6:]
    else:
        text_nc = re.sub(r'^\s*//.*$', '', text, flags=re.M)
        text_nc = re.sub(r',(\s*[}\]])', r'\1', text_nc)
        data = json.loads(text_nc)
        name = data.get('name') or os.path.splitext(os.path.basename(path))[0]
        c = data.get('colors', {})
        for k, v in (('editor.background', 'bg'), ('editor.foreground', 'fg'), ('editor.selectionBackground', 'selection'),
                     ('editor.lineHighlightBackground', 'cur_line'), ('editorLineNumber.foreground', 'line_no'),
                     ('editorLineNumber.activeForeground', 'line_no_cur'), ('editorGutter.background', 'gutter_bg'),
                     ('sideBar.background', 'panel_bg'), ('sideBar.foreground', 'panel_fg'), ('statusBar.background', 'status_bg'),
                     ('tab.activeBackground', 'tab_active_bg'), ('editorGroupHeader.tabsBackground', 'tab_bg'),
                     ('list.activeSelectionBackground', 'panel_sel'), ('editorWidget.background', 'popup_bg')):
            if isinstance(c.get(k), str) and c[k].startswith('#') and len(c[k]) >= 7:
                pal[v] = c[k][:7]
        for tc in data.get('tokenColors', []):
            scopes = tc.get('scope', [])
            scopes = [scopes] if isinstance(scopes, str) else scopes
            fgc = (tc.get('settings') or {}).get('foreground')
            if not fgc or not fgc.startswith('#'):
                continue
            for sc in scopes:
                for prefix, key in VSCODE_SCOPES:
                    if sc.strip().startswith(prefix) and key not in pal:
                        pal[key] = fgc[:7]
    if not pal.get('bg'):
        raise ValueError('no editor colors found')
    light = sum(int(pal['bg'][i:i + 2], 16) for i in (1, 3, 5)) > 384
    base = dict(LIGHT if light else DARCULA)
    base.update(pal)
    for k in ('panel_bg', 'popup_bg', 'tab_bg', 'status_bg', 'header_bg', 'gutter_bg'):
        base.setdefault(k, pal['bg'])
    return name, base


def load_user_themes():
    from .theme import THEMES
    d = os.path.join(CONFIG_HOME, 'themes')
    if not os.path.isdir(d):
        return
    for n in os.listdir(d):
        if n.endswith('.json'):
            data = load_json(os.path.join(d, n), {})
            if value_of(data, 'name', '') and isinstance(data.get('colors'), dict):
                THEMES[data['name']] = data['colors']


class MoreWiringMixin:
    def add_menus(self, menus):

        def add(menu, after, entries):
            menu_add(menus, menu, after, entries)
        add('File', 'Local History…', [('Recent Changes…', '', self.recent_changes)])
        add('File', 'Keymap…', [('Live Templates…', '', self.templates_dialog), ('Import Theme…', '', self.import_theme)])
        add('File', 'Close Tab', [('Pin Tab', '', self.toggle_pin)])
        add('Edit', 'Extend Selection', [None, ('Compare with File…', '', self.compare_with_file),
                                         ('Compare with Clipboard', '', self.compare_with_clipboard),
                                         ('Macros…', 'Alt+Shift+O record · Alt+Shift+I play', self.macros_popup)])
        add('Navigate', 'Declaration', [('Implementation(s)', 'Ctrl+Alt+B', self.goto_implementation),
                                        ('Super Method', 'Ctrl+U', self.goto_super),
                                        ('Type Hierarchy', 'Ctrl+H / Alt+Shift+T', self.type_hierarchy),
                                        ('Call Hierarchy', 'Ctrl+Alt+H / Alt+Shift+C', self.call_hierarchy)])
        add('Run', 'Run Tests', [('Input/Output Tests…', 'Ctrl+Alt+F10', self.io_tests), ('Profile', '', self.profile_run)])
        add('Run', 'Mute Breakpoints', [('Exception Breakpoints…', '', self.exception_breakpoints_dialog),
                                        ('Field Watchpoints (Java)…', '', self.field_watch_dialog),
                                        ('Set Value…', 'F2 in Debug', self.set_value_dialog)])
        add('Code', 'Ask Claude…', [('✦ Attach Selection to Claude Chat', '', self.claude_attach_selection)])
        add('Git', 'Branches…', [('Remotes…', '', self.git_remote_dialog)])
        add('Help', 'Live Templates', [('Tips…', '', lambda: self.tip_of_the_day(force=True)),
                                       ('Interactive Tour', '', self.start_tour), ('Terminal Check', '', self.terminal_check)])

    def edit_configurations(self):
        super().edit_configurations()
        top = self.popups[-1] if self.popups else None
        if isinstance(top, ListPopup):
            top.items.append(ListItem('+ Add Compound (run several at once)…', '', ('compound', None), 'action'))
            top.refilter()
            orig = top.on_select

            def pick(it):
                if it.value and it.value[0] == 'compound':
                    self.compound_dialog()
                else:
                    orig(it)
            top.on_select = pick

    def compound_dialog(self, rc=None):
        p = self.project
        names = [r['name'] for r in p.config['run_configs'] if not r.get('compound')]

        def ok(vals):
            name, members = vals[0].strip(), vals[1].strip()
            if not name or not members:
                return 'Name and members are required'
            bad = [m.strip() for m in members.split(',') if m.strip() and m.strip() not in names]
            if bad:
                return 'Unknown configurations: %s' % ', '.join(bad)
            cfg = rc or {}
            cfg.update(name=name, compound=members, lang=cfg.get('lang', 'java'), main=cfg.get('main', ''))
            if cfg not in p.config['run_configs']:
                p.config['run_configs'].append(cfg)
            p.config['selected'] = name
            p.save_config()
            self.status('Compound configuration "%s": %s' % (name, members))
        self.popups.append(InputDialog('Compound Configuration', [Field('Name:', (rc or {}).get('name', 'All')),
                                                                  Field('Run these together (comma separated):', (rc or {}).get('compound', ', '.join(names[:2])))],
                                       ok, width=80, hint='Available: ' + ', '.join(names)))

    def _settings_payload(self):
        files = super()._settings_payload()
        for n in ('templates.json', 'macros.json'):
            p = os.path.join(CONFIG_HOME, n)
            if os.path.exists(p):
                files[n] = p
        for sub in ('themes', 'file_templates'):
            d = os.path.join(CONFIG_HOME, sub)
            if os.path.isdir(d):
                for n in os.listdir(d):
                    files[sub + '/' + n] = os.path.join(d, n)
        return files

    def draw_hover(self):
        super().draw_hover()
        tip = getattr(self, 'hover_tip', None)
        if not tip or self.popups or not tip.lines or not tip.lines[0].startswith(('●', '▲')):
            return
        y = getattr(tip, 'y_draw', None)
        if y is None:
            return
        h = len(tip.lines) + 2
        x = max(0, min(tip.x, self.W - max(20, tip.w) - 1))
        label = self.ai(' ✦ Why? Ask Claude ')
        self.put(y + h - 1, x + 2, label, self.theme.attr('accent', 'popup_bg', 'b'))
        msg = tip.lines[0][2:]
        self.click.append((y + h - 1, x + 2, x + 2 + len(label),
                           lambda: (setattr(self, 'hover_tip', None), self.ask_claude('Explain this problem and how to fix it: ' + msg))))
