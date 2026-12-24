"""Editor actions: keys, completion, clipboard, find and replace, navigation."""
import os
import re

from . import codegen, editorx, javaparse
from .codeinsight import LIVE_TEMPLATES, POSTFIX, backward_expr, class_name
from .languages import OTHER_LANGS
from .util import is_ident_char, rel, time_limit, to_int, user_regex, word_bounds
from .widgets import CompletionPopup, Field, InputDialog, ListItem, ListPopup, TextViewer


class EditingMixin:
    # ================================================================ editor keys
    def edit(self, op, *args):
        b = self.buf
        if b is None:
            return
        getattr(b, op)(*args)
        self.follow_caret = True

    def editor_key(self, k):
        """Multiple carets and folding around the single-caret editor."""
        b = self.buf
        if b is None:
            return self.editor_key_single(k)
        multi = editorx.carets(b)
        if k in ('M-j',):
            self.status(editorx.add_next_occurrence(b) or '%d carets' % (len(editorx.carets(b)) + 1))
            return
        if k in ('M-S-j',):
            if not editorx.remove_last(b):
                b.anchor = None
            return
        if k == 'C-M-S-j':
            self.status(editorx.select_all_occurrences(b) or '%d carets' % (len(editorx.carets(b)) + 1))
            return
        if multi:
            if k == 'Esc':
                b.carets = []
                b.anchor = None
                return
            ops = {'Backspace': lambda x: x.backspace() if (x.anchor or x.col > 0) else None,
                   'Del': lambda x: x.delete() if (x.anchor or x.col < len(x.lines[x.row])) else None,
                   'Left': lambda x: x.left(), 'Right': lambda x: x.right(), 'Home': lambda x: x.home(), 'End': lambda x: x.end(),
                   'S-Left': lambda x: x.left(True), 'S-Right': lambda x: x.right(True), 'S-Home': lambda x: x.home(True),
                   'S-End': lambda x: x.end(True), 'C-Left': lambda x: x.word_left(), 'C-Right': lambda x: x.word_right(),
                   'C-S-Left': lambda x: x.word_left(True), 'C-S-Right': lambda x: x.word_right(True),
                   'Up': lambda x: x.vertical(-1), 'Down': lambda x: x.vertical(1)}
            if isinstance(k, str) and len(k) == 1:
                editorx.apply(b, lambda x: x.type_char(k))
                self.completion = None
                return
            if isinstance(k, tuple) and k[0] == 'Paste' and '\n' not in k[1]:
                editorx.apply(b, lambda x: x.insert(k[1]))
                return
            if k in ops:
                editorx.apply(b, ops[k])
                return
            if k not in ('C-c', 'C-s', 'C-z'):
                b.carets = []
        folds = editorx.folds(b)
        if k in ('M--', 'C--', 'C-M--'):
            self.status('Folded' if editorx.collapse(b, b.row) else 'Nothing to fold here')
            return
        if k in ('M-=', 'C-=', 'C-+', 'M-+') and k not in ('M-+',):
            if not editorx.expand(b, b.row):
                self.status('Nothing folded here')
            return
        if k in ('M-_', 'C-S--', 'C-_'):
            editorx.collapse_all(b)
            return
        if k in ('M-+', 'C-S-=', 'C-S-+'):
            editorx.expand_all(b)
            return
        self.editor_key_single(k)
        if folds:
            if k in ('Down', 'S-Down', 'PgDn', 'S-PgDn', 'Up', 'S-Up', 'PgUp', 'S-PgUp'):
                s = editorx.hidden_by(b, b.row)
                if s is not None:
                    e = folds[s]
                    if k.endswith('Down') or k.endswith('PgDn'):
                        target = e + 1 if e + 1 < len(b.lines) else s
                    else:
                        target = s
                    b.move_to(target, min(b.col, len(b.lines[target])), select=k.startswith('S-'), keep_pref=True)
            editorx.validate_folds(b)
            while editorx.hidden_by(b, b.row) is not None:
                editorx.expand(b, b.row)

    def fold_toggle(self, row):
        b = self.buf
        if not b:
            return
        if row in editorx.folds(b):
            editorx.expand(b, row)
        elif editorx.foldable(b, row) is not None:
            editorx.folds(b)[row] = editorx.foldable(b, row)
            if row < b.row <= editorx.folds(b)[row]:
                b.move_to(row, min(b.col, len(b.lines[row])))

    def editor_key_single(self, k):
        b = self.buf
        if b is None:
            if k == 'M-Insert':
                self.new_class_dialog()
            return
        self.follow_caret = True
        if isinstance(k, tuple) and k[0] == 'Paste':
            b.snapshot('paste')
            b.insert(k[1])
            self.completion = None
            return
        if len(k) == 1:
            b.type_char(k)
            self.after_typing(k)
            return
        nav = {
            'Left': lambda: b.left(), 'Right': lambda: b.right(), 'Up': lambda: b.vertical(-1),
            'Down': lambda: b.vertical(1), 'S-Left': lambda: b.left(True), 'S-Right': lambda: b.right(True),
            'S-Up': lambda: b.vertical(-1, True), 'S-Down': lambda: b.vertical(1, True),
            'Home': lambda: b.home(), 'End': lambda: b.end(), 'S-Home': lambda: b.home(True), 'S-End': lambda: b.end(True),
            'C-Left': lambda: b.word_left(), 'C-Right': lambda: b.word_right(),
            'C-S-Left': lambda: b.word_left(True), 'C-S-Right': lambda: b.word_right(True),
            'PgUp': lambda: b.vertical(-self.page()), 'PgDn': lambda: b.vertical(self.page()),
            'S-PgUp': lambda: b.vertical(-self.page(), True), 'S-PgDn': lambda: b.vertical(self.page(), True),
            'C-Home': lambda: b.move_to(0, 0), 'C-End': lambda: b.move_to(len(b.lines) - 1, len(b.lines[-1])),
            'C-S-Home': lambda: b.move_to(0, 0, True),
            'C-S-End': lambda: b.move_to(len(b.lines) - 1, len(b.lines[-1]), True),
            'C-Up': lambda: self.scroll_view(-1), 'C-Down': lambda: self.scroll_view(1),
        }
        if k in nav:
            nav[k]()
            self.completion = None
            return
        edits = {
            'Enter': b.newline, 'Backspace': b.backspace, 'Del': b.delete, 'S-Tab': b.unindent,
            'C-Backspace': b.delete_word_left, 'C-Del': b.delete_word_right, 'C-z': b.undo,
            'M-S-z': b.redo, 'C-S-z': b.redo, 'C-a': b.select_all, 'C-d': b.duplicate, 'C-y': b.delete_lines,
            'C-/': b.toggle_comment, 'C-w': b.extend_selection, 'M-S-Up': lambda: b.move_lines(-1),
            'M-S-Down': lambda: b.move_lines(1), 'C-S-Up': lambda: b.move_lines(-1), 'C-S-Down': lambda: b.move_lines(1),
        }
        if k in edits:
            edits[k]()
            if k == 'Backspace' and self.completion:
                self.request_completion()
            else:
                self.completion = None
            return
        actions = {
            'Tab': self.tab_key, 'C-x': self.cut, 'C-c': self.copy, 'C-v': self.paste,
            'C-Space': lambda: self.trigger_completion(True), 'M-Enter': self.quick_fix, 'M-Insert': self.generate,
            'C-M-l': self.reformat_code, 'C-M-o': self.optimize_imports, 'C-M-t': self.surround_with,
            'C-j': self.show_templates, 'S-F6': self.rename, 'C-b': self.goto_declaration, 'C-p': self.parameter_info,
            'C-f': lambda: self.open_find(False), 'C-r': lambda: self.open_find(True), 'F3': lambda: self.find_next(1),
            'S-F3': lambda: self.find_next(-1), 'F2': lambda: self.next_error(1), 'S-F2': lambda: self.next_error(-1),
            'Esc': self.editor_escape,
        }
        fn = actions.get(k)
        if fn:
            if k not in ('C-Space',):
                self.completion = None
            fn()

    def page(self):
        return max(1, self.text_rect[2] - 1)

    def scroll_view(self, d):
        b = self.buf
        b.top = max(0, min(len(b.lines) - 1, b.top + d))
        th = self.text_rect[2]
        if b.row < b.top:
            b.vertical(b.top - b.row)
        elif th and b.row >= b.top + th:
            b.vertical(b.top + th - 1 - b.row)
        self.follow_caret = False

    def editor_escape(self):
        b = self.buf
        if self.findbar:
            self.findbar = None
        elif b.anchor is not None:
            b.anchor = None
        elif self.bottom_visible and self.bottom_tab != 'Run':
            pass

    def tab_key(self):
        b = self.buf
        if b.sel() is None and b.lang and not b.is_java:
            from .languages import LIVE_TEMPLATES as LT
            line = b.lines[b.row]
            m = re.search(r'([\w$]+)$', line[:b.col])
            if m and m.group(1) in LT.get(b.lang, {}):
                s = b.col - len(m.group(1))
                if s == 0 or not is_ident_char(line[s - 1]):
                    codegen.insert_snippet(b, b.row, s, b.col, LT[b.lang][m.group(1)][1])
                    return
        if b.sel() is None and b.is_java:
            line = b.lines[b.row]
            m = re.search(r'([\w$]+)$', line[:b.col])
            if m:
                word = m.group(1)
                s = b.col - len(word)
                if s > 0 and line[s - 1] == '.' and word in POSTFIX:
                    if self.expand_postfix(word, s):
                        return
                elif word in LIVE_TEMPLATES and (s == 0 or not is_ident_char(line[s - 1])):
                    self.expand_template(word, s)
                    return
        b.tab()

    # ================================================================ completion
    def after_typing(self, ch):
        b = self.buf
        if not b.lang or not self.intel:
            self.completion = None
            return
        if is_ident_char(ch) or ch == '.':
            line = b.lines[b.row]
            m = re.search(r'[\w$]*$', line[:b.col])
            if ch != '.' and m.group()[:1].isdigit():
                self.completion = None          # a number (1, 0x1F, 2L): no name fits, and Enter must not put one in its place
                self.completion_due = False
                return
            if self.completion and ch != '.':
                self.request_completion()
                return
            if ch == '.':
                self.completion = None
            if ch == '.' or len(m.group()) >= 1:
                self.request_completion()
        else:
            self.completion = None

    def trigger_completion(self, explicit):
        b = self.buf
        if not b or not self.intel:
            return
        self.refresh_index()
        try:
            res = self.intel.complete(b, explicit)
        except Exception:  # noqa: BLE001
            self.log_error()
            res = None
        if not res:
            self.completion = None
            if explicit:
                self.status('No suggestions')
            return
        if explicit and len(res[1]) == 1 and res[1][0].kind not in ('postfix', 'template'):
            self.completion = CompletionPopup(res[0], res[1], b.row)
            self.accept_completion(res[1][0])
            return
        self.show_completion(res)

    def show_completion(self, res):
        """Open the list, or replace the open one and keep the selected item when it is still near the top."""
        c = self.completion
        self.completion = CompletionPopup(res[0], res[1], self.buf.row) if res else None
        if res and c and 0 <= c.sel < len(c.items):
            label = c.items[c.sel].label
            for i, it in enumerate(self.completion.items[:8]):
                if it.label == label:
                    self.completion.sel = i
                    break

    def update_completion(self):
        b = self.buf
        c = self.completion
        if not c or b.row != c.row or b.col < c.start_col:
            self.completion = None
            return
        self.trigger_completion(False)

    def accept_completion(self, item, replace_word=False):
        b = self.buf
        c = self.completion
        self.completion = None
        if b is None or c is None:
            return
        row = b.row
        start = c.start_col
        end = b.col
        line = b.lines[row]
        if replace_word:
            while end < len(line) and is_ident_char(line[end]):
                end += 1
        if item.kind == 'postfix':
            self.expand_postfix(item.postfix, start, end_col=end)
            return
        if item.kind == 'template':
            b.snapshot('edit')
            b.delete_range((row, start), (row, end))
            if b.is_java:
                self.expand_template(item.label, start, snapshot=False)
            else:
                codegen.insert_snippet(b, row, start, start, item.template, snapshot=False)
            return
        text = item.insert
        after = line[end:]
        caret_back = 0
        if item.kind == 'method':
            if after.lstrip().startswith('('):
                pass
            else:
                text += '()'
                if item.params > 0:
                    caret_back = 1
        elif item.kind == 'class' and item.params > 0 and not after.startswith(('(', '<')):
            text += '()'
            caret_back = 1
        elif item.kind == 'keyword' and item.label in ('new', 'return', 'public', 'private', 'protected', 'static',
                                                         'final', 'class', 'interface', 'enum', 'extends', 'implements',
                                                         'throw', 'throws', 'import', 'package', 'instanceof', 'case',
                                                         'abstract', 'record', 'var', 'void', 'int', 'double', 'boolean',
                                                         'long', 'char', 'float', 'byte', 'short') and not after.startswith(' '):
            text += ' '
        b.snapshot('edit')
        b.anchor = None
        b.delete_range((row, start), (row, end))
        b.insert(text)
        b.col -= caret_back
        if item.kind == 'class' and item.fqcn:
            if codegen.add_import(b, item.fqcn):
                self.status('Added import %s' % item.fqcn)
        self.follow_caret = True

    def expand_template(self, name, start, snapshot=True):
        b = self.buf
        desc, body = LIVE_TEMPLATES[name]
        if '$CLASS$' in body or '$METHOD$' in body:
            info = javaparse.parse(b.text(), class_name(b.path))
            off = info.offset(b.row, b.col)
            t = info.type_at(off)
            m = info.member_at(off)
            body = body.replace('$CLASS$', t.name if t else 'Main').replace('$METHOD$', m.name if m else 'method')
        if '$VAR$' in body or '$ARR$' in body:
            before = '\n'.join(b.lines[max(0, b.row - 40):b.row])
            vars_ = [v for v in re.findall(r'\b[\w<>\[\]]+\s+((?:[^\W\d]|\$)[\w$]*)\s*[=;]', before) if not v[0].isupper()]
            arrs = re.findall(r'\b\w+\s*\[\]\s+((?:[^\W\d]|\$)[\w$]*)', before)
            body = body.replace('$VAR$', vars_[-1] if vars_ else 'value').replace('$ARR$', arrs[-1] if arrs else 'array')
        codegen.insert_snippet(b, b.row, start, b.col, body, snapshot=snapshot)
        self.follow_caret = True

    def expand_postfix(self, name, start, end_col=None):
        b = self.buf
        info = self.intel.file_context(b)
        dot_col = start - 1
        dot_off = info.offset(b.row, dot_col)
        es = backward_expr(info.cleaned, dot_off)
        if es >= dot_off:
            return False
        er, ec = info.pos(es)
        expr_text = b.get_range((er, ec), (b.row, dot_col)).strip()
        if not expr_text:
            return False
        tref = None
        try:
            tref = self.intel.expr_type(info.cleaned[es:dot_off], info.cleaned, dot_off, info)
        except Exception:  # noqa: BLE001
            self.log_error()
        coll = re.sub(r'\(.*', '', expr_text).split('.')[-1]
        coll = re.sub(r'^get', '', coll)
        coll = coll[:1].lower() + coll[1:] if coll else 'items'
        body, imp = codegen.postfix_body(name, expr_text, tref, coll)
        if body is None:
            return False
        end = end_col if end_col is not None else b.col
        b.snapshot('edit')
        if er != b.row:
            # multi-line expression: join into one replacement
            b.delete_range((er, ec), (b.row, end))
            row, c1, c2 = er, ec, ec
        else:
            row, c1, c2 = b.row, ec, end
        codegen.insert_snippet(b, row, c1, c2, body, snapshot=False)
        if imp:
            codegen.add_import(b, imp)
        self.follow_caret = True
        return True

    def show_templates(self):
        b = self.buf
        if not b:
            return
        items = [ListItem(name, desc, name, 'template') for name, (desc, _) in LIVE_TEMPLATES.items()]

        def pick(it):
            self.expand_template(it.value, b.col)
        self.popups.append(ListPopup('Insert Live Template', items, pick, anchor=self.caret_anchor(), width=60))

    def show_templates_help(self):
        lines = ['# Live templates (type the abbreviation, then Tab)']
        lines += ['%s\t%s' % (k, v[0]) for k, v in LIVE_TEMPLATES.items()]
        lines += ['', '# Postfix templates (type expr.NAME, then Tab or pick from completion)']
        lines += ['.%s\t%s' % (k, v) for k, v in POSTFIX.items()]
        self.popups.append(TextViewer('Templates', lines))

    def caret_anchor(self):
        b = self.buf
        if not b:
            return None
        ty, tx, th, tw = self.text_rect
        from .util import vcol
        return (ty + b.row - b.top + 1, tx + vcol(b.lines[b.row], b.col) - b.hscroll)

    # ================================================================ clipboard
    def copy(self):
        b = self.buf
        if b is None:
            return
        s = b.sel()
        if s:
            self.clipboard.set(b.get_range(*s))
        else:
            self.clipboard.set(b.lines[b.row] + '\n', whole_line=True)
        self.status('Copied')

    def cut(self):
        b = self.buf
        if b is None:
            return
        s = b.sel()
        b.snapshot('edit')
        if s:
            self.clipboard.set(b.get_range(*s))
            b.delete_range(*s)
        else:
            self.clipboard.set(b.lines[b.row] + '\n', whole_line=True)
            if len(b.lines) > 1:
                del b.lines[b.row]
                b.changed(b.row)
                b.clamp()
            else:
                b.lines[0] = ''
                b.col = 0
                b.changed(0)

    def paste(self):
        b = self.buf
        if b is None:
            return
        text, whole = self.clipboard.get()
        if not text:
            return
        b.snapshot('paste')
        if whole and b.sel() is None and text.endswith('\n'):
            col = b.col
            b.lines[b.row:b.row] = text[:-1].split('\n')
            b.row += text.count('\n')
            b.col = col
            b.changed(b.row - text.count('\n'))
            b.clamp()
            return
        b.insert(text)

    def select_word(self):
        b = self.buf
        if not b:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        if s != e:
            b.anchor = (b.row, s)
            b.col = e

    # ================================================================ find / replace
    def open_find(self, replace):
        b = self.buf
        if not b:
            return
        sel = b.sel()
        text = b.sel_text() if sel and sel[0][0] == sel[1][0] else (self.findbar.find.text if self.findbar else '')
        if not text:
            s, e = word_bounds(b.lines[b.row], b.col)
            text = '' if s == e else b.lines[b.row][s:e]
        from .app import FindBar
        old = self.findbar
        self.findbar = FindBar(replace or bool(old and old.replace and replace), text)
        if old:
            self.findbar.case, self.findbar.regex, self.findbar.words = old.case, old.regex, old.words
            self.findbar.repl.set(old.repl.text)
        self.findbar.field = 0
        self.focus = 'find'

    def select_match(self, r, c1, c2):
        b = self.buf
        b.anchor = (r, c1)
        b.row, b.col = r, c2
        self.follow_caret = True

    def find_next(self, d):
        b = self.buf
        if not b:
            return
        if not self.findbar:
            self.open_find(False)
            return
        matches = self.findbar.compute(b)
        if getattr(b, 'big', False):
            self.big_find(d)
            return
        if not matches:
            self.status('No matches')
            return
        s = b.sel()
        pos = s[0] if s else (b.row, b.col)
        if d > 0:
            after = [m for m in matches if (m[0], m[1]) > pos]
            m = after[0] if after else matches[0]
        else:
            before = [m for m in matches if (m[0], m[1]) < pos]
            m = before[-1] if before else matches[-1]
        self.select_match(*m)

    def replace_current(self):
        b = self.buf
        fb = self.findbar
        matches = fb.compute(b)
        idx = self.current_match_index(b, matches)
        if idx < 0:
            self.find_next(1)
            return
        r, c1, c2 = matches[idx]
        rep = fb.repl.text
        if fb.regex:
            try:
                with time_limit():
                    rep = user_regex(fb.find.text, 0 if fb.case else re.I).sub(fb.repl.text, b.lines[r][c1:c2], count=1)
            except (re.error, IndexError) as e:         # IndexError: \\g<name> of a group that is not there
                self.status('Bad regex: %s' % e, error=True)
                return
        b.snapshot('edit')
        b.lines[r] = b.lines[r][:c1] + rep + b.lines[r][c2:]
        b.anchor = None
        b.row, b.col = r, c1 + len(rep)
        b.changed(r)
        self.find_next(1)

    def replace_all(self):
        b = self.buf
        fb = self.findbar
        matches = fb.compute(b)
        if not matches:
            return
        lines = list(b.lines)
        try:
            pat = fb.find.text if fb.regex else re.escape(fb.find.text)
            if fb.words:
                pat = r'\b' + pat + r'\b'
            rx = user_regex(pat, 0 if fb.case else re.I)
            repl = fb.repl.text if fb.regex else fb.repl.text.replace('\\', '\\\\')
            n = 0
            with time_limit():
                for i, line in enumerate(lines):
                    new, k = rx.subn(repl, line)
                    if k:
                        lines[i] = new
                        n += k
        except (re.error, IndexError) as e:
            self.status('Bad regex: %s' % e, error=True)
            return
        b.snapshot('edit')
        b.lines = lines                             # all of them or, after an error, none
        b.anchor = None
        b.changed(0)
        b.clamp()
        self.status('Replaced %d occurrences' % n)

    # ================================================================ navigation
    def nav_push(self):
        b = self.buf
        if b and b.path:
            entry = (b.path, b.row, b.col)
            if not self.nav_back or self.nav_back[-1][:2] != entry[:2]:
                self.nav_back.append(entry)
                del self.nav_back[:-100]
            self.nav_fwd.clear()

    def nav_go_back(self):
        if not self.nav_back:
            return
        b = self.buf
        if b and b.path:
            self.nav_fwd.append((b.path, b.row, b.col))
        p, r, c = self.nav_back.pop()
        self.open_file(p, r, c, push=False)

    def nav_go_forward(self):
        if not self.nav_fwd:
            return
        b = self.buf
        if b and b.path:
            self.nav_back.append((b.path, b.row, b.col))
        p, r, c = self.nav_fwd.pop()
        self.open_file(p, r, c, push=False)

    def goto_class(self):
        if not self.project:
            return
        self.refresh_index(force=True)
        classes = []
        for name, q, f, t, info in self.project.classes():
            classes.append((name, q, f, t))
        files = self.project.all_files()
        root = self.project.root

        def provider(q):
            res = []
            for name, qual, f, t in classes:
                s = __import__('tidea.util', fromlist=['fuzzy']).fuzzy(q, name) if q else 0
                if s is not None:
                    it = ListItem(name, qual.rpartition('.')[0] or '', (f, t.line, t.col), t.kind if t.kind in ('interface', 'enum', 'record') else 'class',
                                  right=rel(f, root))
                    it.score = s + 100
                    res.append(it)
            from .util import fuzzy
            for f in files:
                base = os.path.basename(f)
                s = fuzzy(q, base) if q else (None if base.endswith('.java') else -1)
                if s is None and q and '/' in q:
                    s = fuzzy(q, rel(f, root))
                if s is not None:
                    if base.endswith('.java') and q and any(it.value[0] == f for it in res[:200]):
                        continue
                    it = ListItem(base, os.path.dirname(rel(f, root)), (f, None, None), 'file')
                    it.score = s
                    res.append(it)
            res.sort(key=lambda it: (-it.score, it.label))
            return res[:200]

        def pick(it):
            f, r, c = it.value
            self.open_file(f, r, c)
        self.popups.append(ListPopup('Go to Class / File', [], pick, provider=provider,
                                     placeholder='Type a class or file name (CamelHumps work: AL → ArrayList)', width=90))

    def recent_files_popup(self):
        root = self.project.root
        items = []
        for p in self.recent_files:
            if os.path.exists(p):
                icon = 'class' if p.endswith('.java') else 'file'
                items.append(ListItem(os.path.basename(p), os.path.dirname(rel(p, root)), p, icon))
        if not items:
            self.status('No recent files')
            return
        initial = 1 if len(items) > 1 and self.buf and items[0].value == self.buf.path else 0
        self.popups.append(ListPopup('Recent Files', items, lambda it: self.open_file(it.value), initial=initial))

    def file_structure(self, wait=2):
        b = self.buf
        if b and b.lang in OTHER_LANGS:
            if wait:
                self.request_outline(b, wait)
            self.file_structure_other(b)
            return
        if not b or not b.is_java:
            self.status('File structure is available for source files')
            return
        info = javaparse.parse(b.text(), class_name(b.path))
        items = []

        def walk(t, depth):
            items.append(ListItem('  ' * depth + t.name, t.kind, (t.line, t.col), t.kind if t.kind in ('interface', 'enum', 'record') else 'class'))
            for m in t.members:
                kind = {'ctor': 'method', 'const': 'const'}.get(m.kind, m.kind)
                if m.kind == 'field' and t.kind == 'record' and any(x.kind == 'method' and x.name == m.name for x in t.members):
                    continue
                items.append(ListItem('  ' * (depth + 1) + m.label(), '', (m.line, m.col), kind))
            for nt in t.types:
                walk(nt, depth + 1)
        for t in info.types:
            walk(t, 0)
        if not items:
            self.status('No declarations found')
            return

        def pick(it):
            self.nav_push()
            b.move_to(*it.value)
            b.top = max(0, b.row - 5)
        self.popups.append(ListPopup('File Structure — %s' % b.name, items, pick, width=70))

    def file_structure_other(self, b):
        items = list(self.server_outline(b))
        if items:
            pass
        elif b.lang == 'asm':
            for i, l in enumerate(b.lines):
                for s, e, k in b.hl.tokens(i):
                    if k == 'method_decl':
                        local = l[s - 1:s] == '.'
                        data = re.match(r'\s*:?\s*(equ|d[bwdqt]|res[bwdq]|\.\w+)\b', l[e:], re.I)
                        items.append(ListItem('    .' + l[s:e] if local else l[s:e], data.group(1) if data else 'label', (i, s),
                                              'field' if data else 'method'))
        elif b.lang == 'rust':
            rx = re.compile(r'^(\s*)(?:pub(?:\([^)]*\))?\s+)?(?:const\s+|async\s+|unsafe\s+|extern\s+"\w+"\s+)*'
                            r'(fn|struct|enum|trait|impl|mod|type|const|static|macro_rules!)\s*(?:<[^>]*>\s*)?([\w:<>, ]+?)\s*(\([^)]*\))?\s*(?:[{;=(]|->|where|$)')
            for i, l in enumerate(b.lines):
                m = rx.match(l)
                if m:
                    depth = len(m.group(1).expandtabs(4)) // 4
                    kw = m.group(2)
                    kind = {'fn': 'method', 'struct': 'class', 'enum': 'enum', 'trait': 'interface', 'impl': 'class',
                            'mod': 'package', 'type': 'class'}.get(kw, 'const')
                    label = m.group(3).strip() + ((m.group(4) or '') if kw == 'fn' else '')
                    items.append(ListItem('  ' * depth + label, kw, (i, l.find(m.group(3).strip()[:1] or kw, m.end(2))), kind))
        elif b.lang in ('go', 'javascript', 'typescript', 'kotlin'):
            pats = {'go': r'^(\s*)(func|type)\s+(?:\([^)]*\)\s*)?(\w+)\s*(\([^)]*\)|struct|interface)?',
                    'javascript': r'^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?(function\*?|class)\s*(\w+)\s*(\([^)]*\))?',
                    'typescript': r'^(\s*)(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?(function\*?|class|interface|type|enum)\s*(\w+)\s*(\([^)]*\))?',
                    'kotlin': r'^(\s*)(?:(?:public|private|internal|protected|open|abstract|data|sealed|enum|override|suspend|inline|operator)\s+)*(fun|class|interface|object)\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*(\([^)]*\))?'}
            rx = re.compile(pats[b.lang])
            for i, l in enumerate(b.lines):
                m = rx.match(l)
                if m:
                    depth = len(m.group(1).expandtabs(4)) // 4
                    kw = m.group(2)
                    kind = 'method' if kw.startswith(('func', 'fun')) else 'interface' if kw == 'interface' else 'enum' if kw == 'enum' else 'class'
                    label = m.group(3) + ((m.group(4) or '') if kind == 'method' else '')
                    items.append(ListItem('  ' * depth + label, kw, (i, max(0, l.find(m.group(3)))), kind))
        elif b.lang == 'python':
            rx = re.compile(r'^(\s*)(?:async\s+)?(def|class)\s+(\w+)\s*(\([^)]*\))?')
            for i, l in enumerate(b.lines):
                m = rx.match(l)
                if m:
                    depth = len(m.group(1)) // 4
                    kind = 'class' if m.group(2) == 'class' else 'method'
                    items.append(ListItem('  ' * depth + m.group(3) + (m.group(4) or '' if kind == 'method' else ''), '', (i, len(m.group(1))), kind))
        else:
            rx_fn = re.compile(r'^(?!\s*(?:return|else|if|while|for|switch)\b)([\w\s\*&:<>,~]*?)\b([\w:~]+)\s*\(([^;]*)\)\s*(?:const\s*)?(?:\{|$)')
            rx_ty = re.compile(r'^\s*(?:typedef\s+)?(struct|class|union|enum)\s+(\w+)')
            rx_def = re.compile(r'^\s*#\s*define\s+(\w+)')
            for i, l in enumerate(b.lines):
                if l.startswith((' ', '\t')) and not rx_ty.match(l):
                    continue
                m = rx_ty.match(l)
                if m:
                    items.append(ListItem(m.group(2), m.group(1), (i, l.find(m.group(2))), 'class'))
                    continue
                m = rx_def.match(l)
                if m:
                    items.append(ListItem(m.group(1), '#define', (i, l.find(m.group(1))), 'const'))
                    continue
                m = rx_fn.match(l)
                if m and m.group(1).strip():
                    items.append(ListItem('%s(%s)' % (m.group(2), ' '.join(m.group(3).split())), m.group(1).strip(), (i, l.find(m.group(2))), 'method'))
        if not items:
            self.status('No declarations found')
            return

        def pick(it):
            self.nav_push()
            b.move_to(*it.value)
            b.top = max(0, b.row - 5)
        self.popups.append(ListPopup('File Structure — %s' % b.name, items, pick, width=70))

    def goto_line(self):
        b = self.buf
        if not b:
            return

        def ok(vals):
            m = re.match(r'^\s*([0-9]+)\s*(?:[:,]\s*([0-9]+))?\s*$', vals[0])
            if not m:
                return 'Enter line[:column]'
            self.nav_push()
            r = to_int(m.group(1)) - 1
            c = to_int(m.group(2)) - 1 if m.group(2) else 0
            b.move_to(max(0, r), max(0, c))
            th = self.text_rect[2] or 20
            b.top = max(0, b.row - th // 2)
        self.popups.append(InputDialog('Go to Line:Column', [Field('[Line] [:column]:', '%d:%d' % (b.row + 1, b.col + 1))], ok, width=40))

    def goto_declaration(self):
        b = self.buf
        if not b or not b.lang or not self.intel:
            return
        c = self.lsp_for(b, wait=2)
        if c is not None:
            try:
                locs = c.definition(b.path, b.row, b.col)
            except Exception:  # noqa: BLE001
                locs = []
            if locs:
                path, r, col = locs[0]
                if os.path.realpath(path) == b.path and r == b.row:
                    self.find_usages()
                else:
                    self.open_file(path, r, col)
                return
        self.refresh_index(force=True)
        try:
            res = self.intel.find_declaration(b, b.row, b.col)
        except Exception as e:  # noqa: BLE001
            self.log_error()
            res = 'Cannot resolve: %s' % e
        if res is None:
            return
        if isinstance(res, str):
            self.status(res)
            return
        path, r, c = res
        if path == b.path and r == b.row:
            self.find_usages()
            return
        self.open_file(path, r, c)

    def next_error(self, d):
        b = self.buf
        if not b or not b.diags:
            self.status('No problems in this file')
            return
        ds = sorted(b.diags, key=lambda x: (not x.is_error, x.row, x.col))
        errs = [x for x in ds if x.is_error] or ds
        errs.sort(key=lambda x: (x.row, x.col))
        pos = (b.row, b.col)
        if d > 0:
            nxt = [x for x in errs if (x.row, x.col) > pos]
            t = nxt[0] if nxt else errs[0]
        else:
            prv = [x for x in errs if (x.row, x.col) < pos]
            t = prv[-1] if prv else errs[-1]
        b.move_to(t.row, t.col)
        self.follow_caret = True
        self.status(t.first_line(), error=t.is_error)

    def open_link(self, m):
        fname = m.group(1) or m.group(3)
        line = int(m.group(2) or m.group(4))
        cands = [f for f in self.project.java_files() if os.path.basename(f) == os.path.basename(fname)]
        if fname and '/' in fname:
            p = os.path.join(self.project.root, fname)
            if os.path.exists(p):
                cands = [p]
        if cands:
            self.open_file(cands[0], line - 1, 0)
        else:
            self.status('%s is not part of the project' % fname)

    def list_click(self, tab, idx):
        if self.list_sel.get(tab) == idx or True:
            self.list_sel[tab] = idx
            self.list_open(tab)

    def list_open(self, tab):
        items = self.lists.get(tab, [])
        idx = self.list_sel.get(tab, 0)
        if 0 <= idx < len(items):
            target = items[idx][1]
            if target and target[0] == 'git':
                self.git_diff(target[1])
            elif target and target[0] == 'test':
                self.test_open(target, details=None)
            elif target:
                p, r, c = target
                self.open_file(p, r, c)
