"""Keys and commands of the project view and the bottom tool windows."""
import os
import shutil

from . import codegen
from .assistant import AI_TABS
from .highlight import KEYWORDS
from .util import rel
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup
from .actutil import IDENT_RE


class PanelsMixin:
    # ================================================================ project view keys
    def project_key(self, k):
        nodes = self.tree_nodes or self.project.tree()
        if not nodes:
            return
        i = self.tree_sel
        n = nodes[min(i, len(nodes) - 1)]
        if isinstance(k, str) and len(k) == 1 and k.isprintable() and k != ' ':
            self.tree_search += k
            self.tree_speed_search()
            return
        if k == 'Backspace' and self.tree_search:
            self.tree_search = self.tree_search[:-1]
            self.tree_speed_search()
            return
        if k == 'Esc':
            if self.tree_search:
                self.tree_search = ''
            else:
                self.focus = 'editor'
            return
        self.tree_search = ''
        page = max(1, self.r_project[2] - 2)
        if k == 'Up':
            self.tree_sel = max(0, i - 1)
        elif k == 'Down':
            self.tree_sel = min(len(nodes) - 1, i + 1)
        elif k == 'PgUp':
            self.tree_sel = max(0, i - page)
        elif k == 'PgDn':
            self.tree_sel = min(len(nodes) - 1, i + page)
        elif k == 'Home':
            self.tree_sel = 0
        elif k == 'End':
            self.tree_sel = len(nodes) - 1
        elif k == 'Right':
            if n.is_dir:
                if n.path not in self.project.expanded:
                    self.project.expanded.add(n.path)
                else:
                    self.tree_sel = min(len(nodes) - 1, i + 1)
        elif k == 'Left':
            if n.is_dir and n.path in self.project.expanded:
                self.project.expanded.discard(n.path)
            else:
                for j in range(i - 1, -1, -1):
                    if nodes[j].depth < n.depth:
                        self.tree_sel = j
                        break
        elif k in ('Enter', 'F4', ' '):
            if n.is_dir:
                self.toggle_dir(n.path)
            else:
                self.open_file(n.path, focus=(k != ' '))
        elif k in ('M-Insert', 'C-n') and False:
            pass
        elif k == 'M-Insert':
            self.new_popup()
        elif k == 'Del':
            self.delete_path(n.path)
        elif k == 'S-F6' or k == 'F2':
            self.rename_path(n.path)
        elif k == 'C-c':
            self.clipboard.set(n.path)
            self.status('Copied path %s' % n.path)
        elif k == 'F5':
            self.project.invalidate_tree()
            self.status('Refreshed')

    def tree_speed_search(self):
        nodes = self.tree_nodes
        q = self.tree_search.lower()
        if not q:
            return
        order = list(range(self.tree_sel, len(nodes))) + list(range(0, self.tree_sel))
        for j in order:
            if q in nodes[j].name.lower():
                self.tree_sel = j
                return

    def selected_dir(self):
        nodes = self.tree_nodes
        if self.focus == 'project' and nodes and 0 <= self.tree_sel < len(nodes):
            n = nodes[self.tree_sel]
            return n.path if n.is_dir else os.path.dirname(n.path)
        b = self.buf
        if b and b.path and b.path.startswith(self.project.root):
            return os.path.dirname(b.path)
        return self.project.main_source_roots()[0]

    def new_popup(self):
        lang = self.project.config.get('lang', 'java') if self.project else 'java'
        items = [ListItem('Java Class', '', 'class', 'class'), ListItem('Python File', '.py', 'py', 'file'),
                 ListItem('C Source File', '.c', 'c', 'file'), ListItem('C++ Source File', '.cpp', 'cpp', 'file'),
                 ListItem('Header File', '.h', 'h', 'file'), ListItem('Rust File', '.rs', 'rs', 'file'),
                 ListItem('Go File', '.go', 'go', 'file'), ListItem('JavaScript File', '.js', 'js', 'file'),
                 ListItem('TypeScript File', '.ts', 'ts', 'file'), ListItem('Kotlin File', '.kt', 'kt', 'file'),
                 ListItem('Assembly File', '.asm', 'asm', 'file'),
                 ListItem('File', '', 'file', 'file'),
                 ListItem('Package / Directory', '', 'dir', 'dir')]
        first = {'java': 'class', 'python': 'py', 'c': 'c', 'cpp': 'cpp', 'rust': 'rs', 'go': 'go', 'javascript': 'js',
                 'typescript': 'ts', 'kotlin': 'kt', 'asm': 'asm'}.get(lang, 'class')
        items.sort(key=lambda it: it.value != first)
        acts = {'class': self.new_class_dialog, 'file': self.new_file_dialog, 'dir': self.new_dir_dialog,
                'py': lambda: self.new_file_dialog('.py'), 'c': lambda: self.new_file_dialog('.c'),
                'cpp': lambda: self.new_file_dialog('.cpp'), 'h': lambda: self.new_file_dialog('.h'),
                'rs': lambda: self.new_file_dialog('.rs'), 'go': lambda: self.new_file_dialog('.go'),
                'js': lambda: self.new_file_dialog('.js'), 'ts': lambda: self.new_file_dialog('.ts'),
                'kt': lambda: self.new_file_dialog('.kt'), 'asm': lambda: self.new_file_dialog('.asm')}
        self.popups.append(ListPopup('New', items, lambda it: acts[it.value](), filterable=False, width=36))

    def new_class_dialog(self):
        d = self.selected_dir()
        if not self.project.source_root_of(d):
            d = self.project.main_source_roots()[0]
        pkg = self.project.package_of_dir(d)

        def ok(vals):
            name, kind = vals[0].strip(), vals[1]
            if name.endswith('.java'):
                name = name[:-5]
            parts = name.split('.')
            if not all(IDENT_RE.match(p) for p in parts) or parts[-1] in KEYWORDS:
                return 'Not a valid Java identifier'
            cls = parts[-1]
            sub = parts[:-1]
            target = os.path.join(d, *sub)
            full_pkg = '.'.join([p for p in [pkg] + sub if p])
            path = os.path.join(target, cls + '.java')
            if os.path.exists(path):
                return '%s already exists' % rel(path, self.project.root)
            os.makedirs(target, exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(codegen.new_class_source(full_pkg, cls, kind))
            self.project.invalidate_tree()
            self.project.reveal(path)
            b = self.open_file(path)
            if b:
                for i, l in enumerate(b.lines):
                    if l.strip() == '' and i > 0 and b.lines[i - 1].rstrip().endswith('{'):
                        b.move_to(i, len(l))
                        break
                    if l.rstrip().endswith('{') and i + 1 < len(b.lines) and b.lines[i + 1].strip() == '}':
                        b.move_to(i, len(l))
                        b.newline()
                        b.saved_id = b.change_id
                        break
                if b.lines and kind == 'Karel program':
                    pass
            self.refresh_index(force=True)
            if self.analyzer:
                self.analyzer.schedule(0.3)
        kinds = ['Class', 'Interface', 'Enum', 'Record', 'Main class', 'Karel program', 'Annotation']
        where = pkg or rel(d, self.project.root)
        self.popups.append(InputDialog('New Java Class in %s' % where, [Field('Name (com.example.Foo allowed):', ''), Field('Kind:', choices=kinds)], ok, width=56))

    def new_file_dialog(self, ext=''):
        d = self.selected_dir()

        def ok(vals):
            name = vals[0].strip()
            if not name or name.startswith('/') or '..' in name.split('/'):
                return 'Enter a file name'
            if ext and not name.endswith(ext):
                name += ext
            path = os.path.join(d, name)
            if os.path.exists(path):
                return 'Already exists'
            os.makedirs(os.path.dirname(path), exist_ok=True)
            stem = os.path.splitext(os.path.basename(path))[0]
            starter = {'.py': '', '.c': '#include <stdio.h>\n\n', '.cpp': '#include <iostream>\n\n',
                       '.h': '#ifndef %s_H\n#define %s_H\n\n\n\n#endif\n' % (stem.upper(), stem.upper())}.get(
                os.path.splitext(path)[1], '')
            starter = self.file_template(path) or starter if hasattr(self, 'file_template') else starter
            with open(path, 'w', encoding='utf-8') as f:
                f.write(starter)
            self.project.invalidate_tree()
            self.project.reveal(path)
            self.open_file(path)
        title = {'.py': 'New Python File', '.c': 'New C Source File', '.cpp': 'New C++ Source File', '.h': 'New Header File'}.get(ext, 'New File')
        self.popups.append(InputDialog('%s in %s' % (title, rel(d, self.project.root)), [Field('File name:', '')], ok, width=56))

    def new_dir_dialog(self):
        d = self.selected_dir()
        in_src = self.project.source_root_of(d) is not None

        def ok(vals):
            name = vals[0].strip()
            if not name:
                return 'Enter a name'
            parts = name.split('.') if in_src and '/' not in name else name.split('/')
            if any(p in ('', '..') for p in parts):
                return 'Invalid name'
            path = os.path.join(d, *parts)
            os.makedirs(path, exist_ok=True)
            self.project.invalidate_tree()
            self.project.reveal(os.path.join(path, 'x'))
        self.popups.append(InputDialog('New %s' % ('Package' if in_src else 'Directory'),
                                       [Field('Name%s:' % (' (dots create sub-packages)' if in_src else ''), '')], ok, width=56))

    def delete_path(self, path):
        if path == self.project.root:
            self.status('Cannot delete the project root', error=True)
            return

        def do():
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError as e:
                self.status('Delete failed: %s' % e, error=True)
                return
            for i in range(len(self.buffers) - 1, -1, -1):
                bp = self.buffers[i].path or ''
                if bp == path or bp.startswith(path + os.sep):
                    self.close_tab(i, force=True)
            self.project.invalidate_tree()
            self.diagnostics.pop(path, None)
            self.refresh_index(force=True)
            if self.analyzer:
                self.analyzer.schedule(0.2)
            self.status('Deleted %s' % rel(path, self.project.root))
        kind = 'directory' if os.path.isdir(path) else 'file'
        self.popups.append(ConfirmDialog('Delete', 'Delete %s "%s"?' % (kind, rel(path, self.project.root)),
                                         [('Delete', do), ('Cancel', None)], default=1, danger=True))

    def rename_path(self, path):
        if path == self.project.root:
            return
        old = os.path.basename(path)

        def ok(vals):
            new = vals[0].strip()
            if not new or '/' in new:
                return 'Invalid name'
            if new == old:
                return None
            dst = os.path.join(os.path.dirname(path), new)
            if os.path.exists(dst):
                return 'Already exists'
            if path.endswith('.java') and new.endswith('.java') and IDENT_RE.match(old[:-5]) and IDENT_RE.match(new[:-5]):
                self.rename_class(old[:-5], new[:-5])
                return None
            if hasattr(self, 'will_rename_file'):
                self.will_rename_file(path, dst)
            try:
                os.rename(path, dst)
            except OSError as e:
                return str(e)
            for b in self.buffers:
                if b.path == path:
                    b.path = dst
                elif b.path and b.path.startswith(path + os.sep):
                    b.path = dst + b.path[len(path):]
            if path in self.project.expanded:
                self.project.expanded.add(dst)
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        self.popups.append(InputDialog('Rename', [Field('New name:', old)], ok, width=56))

    # ================================================================ bottom keys
    def bottom_key(self, k):
        tab = self.bottom_tab
        if k == 'Esc':
            self.focus = 'editor'
            return
        if k in ('C-S-Up', 'C-S-Down'):
            self.bottom_h = max(4, min(self.H - 8, self.bottom_h + (1 if k == 'C-S-Up' else -1)))
            return
        if tab == 'Run':
            self.console_key(k)
            return
        if tab in AI_TABS:
            self.claude_key(k)
            return
        if tab == 'Debug':
            self.debug_key(k)
            return
        if tab == 'Git' and self.git_key(k):
            return
        if tab == 'Karel':
            self.karel_key(k)
            return
        if tab == 'Tests' and self.tests_key(k):
            return
        if tab == 'Coverage' and hasattr(self, 'coverage_key') and self.coverage_key(k):
            return
        if tab == 'Database' and self.database_key(k):
            return
        if tab == 'Problems' and self.problems_key(k):
            return
        if tab == 'HTTP':
            if k in ('Enter', 'F5') and getattr(self, 'http_last', None):
                b_ = next((x for x in self.buffers if x.path == self.http_last[0]), None)
                if b_:
                    self.run_http_at(b_, self.http_last[1])
                return
            if k in ('PgUp', 'PgDn', 'Up', 'Down', 'Home', 'End'):
                return
        if tab == 'Find' and getattr(self, 'fip_replace', None):
            if k == 'A':
                self.fip_apply()
                return
            if k == 'Enter':
                items_ = self.lists.get(tab, [])
                sel_ = self.list_sel.get(tab, 0)
                if 0 <= sel_ < len(items_) and items_[sel_][1]:
                    self.fip_preview(items_[sel_][1][0])
                return
        items = self.lists.get(tab, [])
        page = max(1, self.r_bottom[2] - 2)
        sel = self.list_sel.get(tab, 0)
        if k == 'Up':
            self.list_sel[tab] = max(0, sel - 1)
        elif k == 'Down':
            self.list_sel[tab] = min(len(items) - 1, sel + 1)
        elif k == 'PgUp':
            self.list_sel[tab] = max(0, sel - page)
        elif k == 'PgDn':
            self.list_sel[tab] = min(len(items) - 1, sel + page)
        elif k == 'Home':
            self.list_sel[tab] = 0
        elif k == 'End':
            self.list_sel[tab] = max(0, len(items) - 1)
        elif k in ('Enter', 'F4'):
            self.list_open(tab)
        elif k == ' ':
            items_ = self.lists.get(tab, [])
            if 0 <= sel < len(items_) and items_[sel][1]:
                p, r, c = items_[sel][1]
                self.open_file(p, r, c, focus=False)

    def console_key(self, k):
        rs = self.run_session
        if k == 'PgUp':
            self.run_scroll += max(1, self.r_bottom[2] - 2)
            return
        if k == 'PgDn':
            self.run_scroll = max(0, self.run_scroll - max(1, self.r_bottom[2] - 2))
            return
        if k in ('C-Home',):
            self.run_scroll = 10 ** 9
            return
        if k in ('C-End',):
            self.run_scroll = 0
            return
        if not (rs and rs.alive):
            if k == 'Enter':
                self.focus = 'editor'
            return
        self.run_scroll = 0
        from .util import edit_line
        pos = getattr(self, 'run_input_pos', len(self.run_input))
        if isinstance(k, tuple) and k[0] == 'Paste':
            parts = k[1].split('\n')
            for p in parts[:-1]:
                self.submit_input(self.run_input[:pos] + p + self.run_input[pos:])
                self.run_input, pos = '', 0
            self.run_input = self.run_input[:pos] + parts[-1] + self.run_input[pos:]
            self.run_input_pos = pos + len(parts[-1])
            return
        if k == 'Enter':
            self.submit_input(self.run_input)
            self.run_input = ''
            self.run_input_pos = 0
        elif k not in ('C-d', 'C-c', 'Up', 'Down') and edit_line(self.run_input, pos, k) is not None:
            self.run_input, self.run_input_pos = edit_line(self.run_input, pos, k)
        elif k == 'C-d':
            if self.run_input:
                self.submit_input(self.run_input)
                self.run_input = ''
            rs.close_stdin()
        elif k == 'C-c':
            self.action_stop()
        elif k == 'Up' and self.run_history:
            self.run_input = self.run_history[-1]
            self.run_input_pos = len(self.run_input)

    def submit_input(self, text):
        self.run_console.write(text + '\n', 'in')
        self.run_session.send(text + '\n')
        if text:
            self.run_history.append(text)
