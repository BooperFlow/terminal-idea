"""IDE actions (mixed into App): projects, files, menus, updates and help. The other modules below add the rest."""
import os
import re
import shutil
import subprocess
import threading
import time

from . import __version__, codegen, editorx, notebook, textfile, updater
from .buffer import Buffer, FileChanged
from .codeinsight import Intel
from .javatools import Analyzer, Builder, java_bin
from .project import Project, add_recent_project, create_project, recent_projects
from .trust import set_trust
from .util import rel, shorten_home
from .widgets import ConfirmDialog, Field, FileBrowser, InputDialog, ListItem, ListPopup, MenuPopup, TextViewer, named
from .editing import EditingMixin
from .panels import PanelsMixin
from .fixes import FixesMixin
from .running import RunningMixin
from .vcs import VcsMixin
from .assistant import AI_TABS, AssistantMixin
from . import assistants
from . import errlog
from . import hooks

MAX_FILE = 8 * 1024 * 1024


class ActionsMixin(EditingMixin, PanelsMixin, FixesMixin, RunningMixin, VcsMixin, AssistantMixin):
    # ================================================================ project
    def open_project(self, path, lang=None):
        path = os.path.realpath(os.path.expanduser(path))
        if os.path.isfile(path):
            file_to_open = path
            root = os.path.dirname(path)
            for _ in range(4):
                if os.path.isdir(os.path.join(root, '.tidea')) or os.path.isdir(os.path.join(root, '.git')) or \
                        os.path.basename(root) == 'src':
                    break
                if os.path.dirname(root) == root:
                    break
                root = os.path.dirname(root)
            if os.path.basename(root) == 'src':
                root = os.path.dirname(root)
            if os.path.isdir(os.path.join(root, 'src')) or os.path.isdir(os.path.join(root, '.tidea')):
                path = root
            else:
                path = os.path.dirname(file_to_open)
        else:
            file_to_open = None
        if not os.path.isdir(path):
            self.status('Not a directory: %s' % path, error=True)
            return
        if self.project:
            self.save_all(quiet=True)
            if self.unsaved():
                return               # the reason is in the status bar or in a dialog
            self.save_workspace()
            self.stop_services()
        self.project = Project(path)
        self.trust.check_trust()
        if lang:
            self.project.config['lang'] = lang
            self.project.save_config()
        elif not self.project.config.get('lang'):
            from .languages import detect_project_language
            self.project.config['lang'] = detect_project_language(path)[0] or 'java'
            self.project.save_config()
        self.buffers, self.cur = [], -1
        self.diagnostics = {}
        self.focus = 'editor'
        self.run_console.clear()
        add_recent_project(self.project.root)
        self.restore_workspace()
        self.start_services()
        if file_to_open:
            self.open_file(file_to_open)
        elif not self.buffers:
            if self.project.config.get('lang', 'java') == 'java':
                files = self.project.java_files()
                self.project.wait_index({}, 0.4)
                mains = [f for f in files if os.path.basename(f) == 'Main.java'] or \
                    [f for _, f, _ in self.project.main_classes()] or files
            else:
                mains = [f for f, lang in self.project.runnable_files(limit=5) if lang == self.project.config['lang']]
            if mains:
                self.open_file(mains[0])
        self.status('Opened project %s' % shorten_home(self.project.root))
        if hasattr(self, 'check_recovery'):
            self.check_recovery()

    def select_jdk(self):
        """Pick the project SDK. Own setting > TIDEA_JAVA_HOME > system JDK (apt, /usr/lib/jvm) satisfying the
        project's language level > IntelliJ project SDK > other installed JDKs (~/.jdks, SDKMAN) > bundled."""
        from . import javatools
        p = self.project
        jdks = javatools.find_jdks()
        idea_home, level, preview = javatools.intellij_project_jdk(p.root)
        p.preview_default = preview
        chosen, why = None, ''
        cfg = p.config.get('jdk')
        if cfg and javatools.jdk_info(cfg):
            chosen, why = javatools.jdk_info(cfg), 'project setting'
        elif os.environ.get('TIDEA_JAVA_HOME') and javatools.jdk_info(os.environ['TIDEA_JAVA_HOME']):
            chosen, why = javatools.jdk_info(os.environ['TIDEA_JAVA_HOME']), 'TIDEA_JAVA_HOME'
        if chosen is None:
            idea_info = javatools.jdk_info(idea_home) if idea_home else None
            need = level or (idea_info['major'] if idea_info else 0)
            usable = [j for j in jdks if j['compiler'] and j['major'] >= need]
            system = [j for j in usable if j.get('system')]
            other = [j for j in usable if not j.get('system') and not j.get('bundled')]
            bundled = [j for j in usable if j.get('bundled')]
            # lowest version that satisfies the project; newest when the project states nothing
            pick = (lambda lst: min(lst, key=lambda j: j['major'])) if need else (lambda lst: lst[0])
            if system:
                chosen, why = pick(system), 'system JDK' + (' for Java %d' % need if need else '')
            elif idea_info and idea_info['compiler']:
                chosen, why = idea_info, 'IntelliJ project SDK'
            elif other:
                chosen, why = pick(other), 'installed JDK'
            elif bundled:
                chosen, why = bundled[0], 'bundled'
            elif jdks:
                chosen, why = jdks[0], 'only Java found'
        javatools.set_java_home(chosen['home'] if chosen else None)
        self.jdk = chosen
        self.jdk_reason = why
        p.jdk_major = chosen['major'] if chosen else 0
        self.java_version = chosen['version'] if chosen else ''
        if chosen and not chosen['compiler']:
            self.status('Java %s at %s has no compiler (JRE). Choose a JDK: File > Project SDK…' % (chosen['version'], chosen['label'] if 'label' in chosen else chosen['home']), error=True)
        if level and chosen and chosen['major'] < level:
            how = ' Install it: sudo apt install openjdk-%d-jdk-headless openjdk-%d-jre' % (level, level) if shutil.which('apt') else ''
            self.status('Project needs Java %d but only Java %d was found.%s' % (level, chosen['major'], how), error=True)

    def set_theme(self, name):
        from .theme import THEMES, Theme
        self.theme = Theme(THEMES.get(name, THEMES['Darcula']))
        self.screen.theme = self.theme
        self.screen.invalidate()
        self.resync_terminal()

    def settings_dialog(self):
        from .theme import THEMES
        from .languages import LANG_NAMES, set_python, python_exe
        p = self.project
        if not p:
            return
        cfg = p.config
        langs = ['Java', 'C', 'C++', 'Python', 'Rust', 'Go', 'JavaScript', 'TypeScript', 'Kotlin', 'Assembly']
        cur_lang = LANG_NAMES.get(cfg.get('lang', 'java'), 'Java')
        cstds, cxxstds = ['c17', 'c11', 'c99', 'c23', 'gnu17'], ['c++20', 'c++17', 'c++23', 'c++14', 'gnu++20']
        modes = ['ask', 'auto', 'off']
        st = updater.settings()
        values = [v for _, v in assistants.choices()]
        labels = [label for label, _ in assistants.choices()]
        cur_ai = st.get('assistant')
        ai_label = labels[values.index(cur_ai)] if cur_ai in values else (labels[-1] if cur_ai == 'all' else labels[0])
        updates = ['ask before installing', 'install automatically', 'do not check']
        tabs_label = {20: '20', 10: '10', 30: '30', 0: 'unlimited'}.get(st.get('tab_limit', 20), '20')
        fields = [Field('Project language:', choices=langs, key='lang', chosen=cur_lang),
                  Field('C standard:', choices=cstds, key='cstd', chosen=cfg.get('cstd')),
                  Field('C++ standard:', choices=cxxstds, key='cxxstd', chosen=cfg.get('cxxstd')),
                  Field('Python interpreter (empty = system python3):', cfg.get('python', ''), key='python'),
                  Field('Extra C/C++ compiler flags:', cfg.get('cflags', ''), key='cflags'),
                  Field('Java preview features (--enable-preview):', choices=['on', 'off'], key='preview', chosen='on' if p.preview else 'off'),
                  Field('Updates:', choices=updates, key='updates', chosen=updates[modes.index(st['update_mode'])]),
                  Field('Theme:', choices=list(THEMES), key='theme', chosen=st.get('theme', 'Darcula')),
                  Field('Interface language:', choices=['auto (system)', 'English', 'Русский'], key='ui',
                        chosen={'en': 'English', 'ru': 'Русский'}.get(st.get('ui_lang', 'auto'))),
                  Field(self.ai('Claude completions while typing (gray text, Tab accepts; uses your Claude plan):'), choices=['off', 'on'],
                        key='ghost', chosen='on' if st.get('claude_completions') else 'off'),
                  Field('Editor tab limit (older unmodified tabs close):', choices=['20', '10', '30', 'unlimited'], key='tabs', chosen=tabs_label),
                  Field('AI assistant:', choices=labels, key='assistant', chosen=ai_label),
                  Field('The project tree follows the editor:', choices=['on', 'off'], key='follow',
                        chosen='on' if st.get('tree_follow', True) else 'off'),
                  Field(self.ai('Claude reviews the changes before a commit (marks possible bugs):'), choices=['off', 'on'], key='review',
                        chosen='on' if st.get('ai_review_commit') else 'off')]

        def ok(vals):
            v = named(fields, vals)
            lang, py, theme, ui, tabs = v['lang'], v['python'], v['theme'], v['ui'], v['tabs']
            if py.strip() and not os.path.isfile(os.path.expanduser(py.strip())):
                return 'Python interpreter not found: %s' % py
            old = (cfg.get('lang'), cfg.get('preview', True))
            cfg['lang'] = self.LANG_KEYS[lang]
            cfg['cstd'], cfg['cxxstd'] = v['cstd'], v['cxxstd']
            cfg['python'] = os.path.expanduser(py.strip())
            cfg['cflags'] = v['cflags'].strip()
            cfg['preview'] = v['preview'] == 'on'
            p.save_config()
            set_python(cfg['python'])
            s2 = updater.settings()
            s2['update_mode'] = modes[updates.index(v['updates'])]
            s2['theme'] = theme
            s2['claude_completions'] = v['ghost'] == 'on'
            s2['assistant'] = dict(assistants.choices())[v['assistant']]
            s2['tree_follow'] = v['follow'] == 'on'
            s2['ai_review_commit'] = v['review'] == 'on'
            s2['tab_limit'] = 0 if tabs == 'unlimited' else int(tabs)
            updater.save_settings(s2)
            from .i18n import set_lang
            set_lang({'English': 'en', 'Русский': 'ru'}.get(ui, 'auto'))
            self.set_theme(theme)
            self.ai_tab_check()
            if old != (cfg['lang'], cfg['preview']):
                self.restart_services()
            elif self.analyzer:
                self.analyzer.schedule(0.2)
            self.status('Settings saved: %s project%s' % (lang, ', Python: ' + (python_exe() or '?') if cfg['lang'] == 'python' else ''))
        self.popups.append(InputDialog('Settings — %s' % p.name, fields, ok, width=72,
                                       buttons=[('Java SDK… Ctrl+J', 'C-j', lambda d: self.project_sdk_popup()),
                                                ('Keymap… Ctrl+K', 'C-k', lambda d: self.keymap_dialog())],
                                       hint='Language decides templates, build and the default run target; files keep their own syntax.'))

    def project_sdk_popup(self):
        from . import javatools
        jdks = javatools.find_jdks()
        cur = self.jdk['home'] if getattr(self, 'jdk', None) else None
        items = []
        for j in jdks:
            tags = []
            if j.get('bundled'):
                tags.append('bundled')
            if j.get('system'):
                tags.append('system')
            if not j['compiler']:
                tags.append('JRE, no compiler')
            if j['home'] == cur:
                tags.append('current')
            items.append(ListItem('Java %s' % j['version'], j.get('label', j['home']), ('jdk', j['home']), 'run' if j['home'] == cur else 'java',
                                  right=', '.join(tags)))
        items.append(ListItem('Automatic', 'system JDK (apt) for the project\'s Java level, then ~/.jdks, then bundled', ('auto', None), 'action'))
        items.append(ListItem('Preview features: %s' % ('ON' if self.project.preview else 'off'), 'javac/java --enable-preview',
                              ('preview', None), 'action'))

        def pick(it):
            kind, home = it.value
            if kind == 'jdk':
                self.project.config['jdk'] = home
            elif kind == 'auto':
                self.project.config.pop('jdk', None)
            else:
                self.project.config['preview'] = not self.project.preview
            self.project.save_config()
            self.restart_services()
            self.status('Project SDK: Java %s (%s)%s' % (self.java_version, self.jdk_reason,
                                                          ', preview features ON' if self.project.preview else ''))
        self.popups.append(ListPopup('Project SDK', items, pick, width=90))

    def restart_services(self):
        keep_term, keep_tabs = self.terminal, getattr(self, 'terminals', [])
        self.terminal, self.terminals = None, []
        self.stop_services()
        self.terminal, self.terminals = keep_term, keep_tabs
        self.start_services()

    def start_services(self):
        from .git import Git
        from .diffview import LocalHistory
        from .project import CACHE_HOME
        self.history = LocalHistory(CACHE_HOME)
        self.git = Git(self.project.root, held=not self.project.trusted)
        self.vcs_stamp = getattr(self, 'vcs_stamp', 0) + 1
        from .lsp import LspManager
        self.lsp = LspManager(self)
        self.lsp_diags = {}
        from .languages import set_python
        set_python(self.project.config.get('python'))
        self.select_jdk()
        self.intel = Intel(self)
        self.intel.start()
        self.analyzer = Analyzer(self)
        self.analyzer.start()
        self.builder = Builder(self)
        self.last_index_time = 0
        self.refresh_index()
        self.analyzer.schedule(0.3)
        if not self.java_version:
            from .languages import INSTALL
            self.status('Java not found: install a JDK (%s) or pick one in File > Project SDK…' % INSTALL['java'], error=True)

    def stop_services(self):
        hooks.call_all(self, 'on_stop_services')                 # the parts first, then the IDE's own services
        if getattr(self, 'lsp', None):
            self.lsp.stop()
            self.lsp = None
        if self.debug and self.debug.active:
            try:
                self.debug.stop()
                self.debug.backend.close()
            except Exception:  # noqa: BLE001
                errlog.note()
        self.debug = None
        if self.run_session and self.run_session.alive:
            self.run_session.stop()
        if self.analyzer:
            self.analyzer.stop()
        if self.intel:
            self.intel.close()
        self.close_all_terminals()
        self.analyzer = self.intel = None

    def shutdown(self):
        try:
            if self.project:
                self.save_workspace()
        finally:
            self.stop_services()                    # whatever happens: no server, kernel or terminal stays behind

    def save_workspace(self):
        if not self.project:
            return
        files = []
        for b in self.buffers:
            if b.path:
                files.append({'path': rel(b.path, self.project.root), 'row': b.row, 'col': b.col, 'top': b.top})
        data = {'files': files, 'active': self.cur, 'show_project': self.show_project, 'project_w': self.project_w,
                'bottom_visible': self.bottom_visible, 'bottom_tab': self.bottom_tab, 'bottom_h': self.bottom_h,
                'recent': [rel(p, self.project.root) for p in self.recent_files[:30]],
                'breakpoints': [{'path': rel(p, self.project.root), 'line': r, 'cond': c}
                                for p, rows in self.breakpoints.items() for r, c in sorted(rows.items())],
                'break_on_exceptions': self.break_on_exceptions}
        if hasattr(self, 'workspace_extra'):
            data.update(self.workspace_extra())
        try:
            self.project.save_workspace(data)
        except (OSError, ValueError):
            errlog.note()

    def restore_workspace(self):
        from .project import places, value_of
        ws = self.project.workspace
        self.show_project = ws.get('show_project', True)
        self.project_w = max(10, min(200, value_of(ws, 'project_w', 32)))
        self.bottom_visible = False
        self.bottom_tab = value_of(ws, 'bottom_tab', 'Run') if ws.get('bottom_tab') != 'Terminal' else 'Run'
        self.ai_tab_check()
        self.bottom_h = max(3, min(200, value_of(ws, 'bottom_h', 12)))
        self.recent_files = [os.path.join(self.project.root, p) for p in value_of(ws, 'recent', []) if isinstance(p, str)]
        self.breakpoints = {}
        for bp in places(ws, 'breakpoints'):
            p = os.path.realpath(os.path.join(self.project.root, bp['path']))
            if os.path.isfile(p):
                self.breakpoints.setdefault(p, {})[max(0, value_of(bp, 'line', 0))] = value_of(bp, 'cond', '')
        self.break_on_exceptions = ws.get('break_on_exceptions', True)
        for f in places(ws, 'files'):
            p = os.path.join(self.project.root, f['path'])
            if os.path.isfile(p):
                b = self._load_buffer(p)
                if b:
                    b.row, b.col, b.top = value_of(f, 'row', 0), value_of(f, 'col', 0), value_of(f, 'top', 0)
                    b.clamp()
                    b.top = max(0, min(b.top, len(b.lines) - 1))
                    self.buffers.append(b)
        if self.buffers:
            self.cur = max(0, min(value_of(ws, 'active', 0), len(self.buffers) - 1))
        if hasattr(self, 'restore_extra'):
            self.restore_extra(ws)

    # ---------------------------------------------------------------- file choosers
    def gui_picker(self):
        """Name of an available graphical file dialog tool, or None (e.g. over SSH)."""
        if os.name == 'nt':
            return 'windows' if (shutil.which('powershell') or shutil.which('pwsh')) else None
        if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            return None
        for tool in ('zenity', 'kdialog', 'yad', 'qarma'):
            if shutil.which(tool):
                return tool
        return None

    def system_pick(self, kind, start, on_pick, title='Open Project'):
        """Open the desktop's file dialog (kind: 'dir' or 'file') without blocking the IDE."""
        tool = self.gui_picker()
        if not tool:
            self.builtin_browse(start, on_pick, files=(kind == 'file'), title=title)
            return
        start = os.path.expanduser(start or '~')
        while start and not os.path.isdir(start):
            start = os.path.dirname(start)
        start = (start or os.path.expanduser('~')).rstrip('/') + '/'
        if tool == 'windows':
            from .osdep import win_pick

            def work_win():
                path = win_pick(kind, start.rstrip('/\\'), title)
                self.post(lambda: on_pick(path) if path else self.status('Selection cancelled'))
            self.status('Choose a %s in the Windows dialog…' % ('folder' if kind == 'dir' else 'file'))
            threading.Thread(target=work_win, daemon=True).start()
            return
        if tool == 'kdialog':
            cmd = ['kdialog', '--title', title]
            cmd += ['--getexistingdirectory', start] if kind == 'dir' else ['--getopenfilename', start, '*.java|Java files\n*|All files']
        else:
            cmd = [tool, '--file-selection', '--title=' + title, '--filename=' + start]
            cmd += ['--directory'] if kind == 'dir' else ['--file-filter=Java files | *.java', '--file-filter=All files | *']
        self.status('Choose a %s in the %s dialog…' % ('folder' if kind == 'dir' else 'file', tool))

        def work():
            try:
                r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            except OSError as e:
                self.post(lambda e=e: self.status('Cannot start %s: %s' % (tool, e), error=True))
                return
            path = r.stdout.strip().split('\n')[0] if r.returncode == 0 else ''
            if path:
                self.post(lambda: on_pick(path))
            else:
                self.post(lambda: self.status('Selection cancelled'))
        threading.Thread(target=work, daemon=True).start()

    def builtin_browse(self, start, on_pick, files=True, title='Open Project'):
        self.popups.append(FileBrowser(title, start, on_pick, files=files))

    LANG_CHOICES = ['Auto-detect', 'Java', 'C', 'C++', 'Python', 'Rust', 'Go', 'JavaScript', 'TypeScript', 'Kotlin', 'Assembly']
    LANG_KEYS = {'Java': 'java', 'C': 'c', 'C++': 'cpp', 'Python': 'python', 'Rust': 'rust', 'Go': 'go', 'JavaScript': 'javascript',
                 'TypeScript': 'typescript', 'Kotlin': 'kotlin', 'Assembly': 'asm'}

    def open_with_language(self, path, choice='Auto-detect'):
        """Open a folder/file; detect the language (or use the chosen one) and ask when it is ambiguous."""
        from .languages import detect_project_language, LANG_NAMES
        path = os.path.realpath(os.path.expanduser(path))
        root = path if os.path.isdir(path) else os.path.dirname(path)
        if choice != 'Auto-detect':
            self.open_project(path, lang=self.LANG_KEYS[choice])
            return
        from .project import load_json
        saved = load_json(os.path.join(root, '.tidea', 'project.json'), {}).get('lang')
        if saved:
            self.open_project(path)
            return
        best, counts = detect_project_language(root)
        present = [l for l in sorted(counts, key=lambda l: -counts[l]) if counts[l]]
        if len(present) <= 1:
            self.open_project(path, lang=best or 'java')
            if best:
                self.status('Detected a %s project (%d source files) — change it in File > Settings' % (LANG_NAMES[best], counts[best]))
            return
        items = [ListItem(LANG_NAMES[l], '%d file%s%s' % (counts[l], '' if counts[l] == 1 else 's', '  ← detected' if l == best else ''),
                          l, 'run' if l == best else 'action') for l in present]
        items += [ListItem(LANG_NAMES[l], 'no files yet', l, 'action') for l in LANG_NAMES if l not in present]
        self.popups.append(ListPopup('Open %s as…' % os.path.basename(root), items,
                                     lambda it: self.open_project(path, lang=it.value), filterable=False, width=60))

    def open_project_dialog(self):
        start = shorten_home(self.project.root if self.project else os.getcwd()) + '/'

        def ok(vals):
            p = os.path.expanduser(vals[0].strip())
            if not os.path.exists(p):
                return 'No such folder or file'
            self.post(lambda: self.open_with_language(p, vals[1]))

        def picked(dialog):
            def cb(path):
                dialog.done = True
                self.popups = [p for p in self.popups if p is not dialog]
                self.open_with_language(path, dialog.fields[1].value)
            return cb
        buttons = []
        if self.gui_picker():
            buttons += [('Folder… Ctrl+O', 'C-o', lambda d: self.system_pick('dir', d.fields[0].value, picked(d))),
                        ('File… Ctrl+F', 'C-f', lambda d: self.system_pick('file', d.fields[0].value, picked(d), 'Open File'))]
        buttons.append(('Browse here… Ctrl+B', 'C-b', lambda d: self.builtin_browse(d.fields[0].value, picked(d))))
        self.popups.append(InputDialog('Open Project', [Field('Folder or source file (Tab completes):', start, path=True),
                                                        Field('Language:', choices=self.LANG_CHOICES)], ok,
                                       width=72, buttons=buttons,
                                       hint='Any folder works; sources are taken from src/ (or src/main/java).'))

    def new_project_dialog(self):
        def ok(vals):
            name, loc, tmpl = vals[0].strip(), vals[1].strip(), vals[2]
            if not name or '/' in name:
                return 'Enter a valid project name'
            root = os.path.join(os.path.expanduser(loc), name)
            if os.path.exists(root) and os.listdir(root):
                return 'Directory %s already exists and is not empty' % shorten_home(root)
            from .languages import HELLO
            lang = {'C': 'c', 'C++': 'cpp', 'Python': 'python', 'Rust': 'rust', 'Go': 'go', 'JavaScript': 'javascript',
                    'TypeScript': 'typescript', 'Kotlin': 'kotlin', 'Assembly': 'asm'}.get(tmpl.split(':')[0], 'java')
            root = create_project(loc, name, sample=(lang == 'java' and tmpl != 'Empty'))
            if lang != 'java':
                fn, text = HELLO[lang]
                with open(os.path.join(root, 'src', fn), 'w', encoding='utf-8') as f:
                    f.write(text)
            if lang == 'rust' and tmpl.startswith('Rust: Cargo'):
                pkg = re.sub(r'[^A-Za-z0-9_-]', '_', name).lower().lstrip('_-') or 'app'
                with open(os.path.join(root, 'Cargo.toml'), 'w', encoding='utf-8') as f:
                    f.write('[package]\nname = "%s"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n' % pkg)
                with open(os.path.join(root, '.gitignore'), 'a', encoding='utf-8') as f:
                    f.write('target/\n')
            if lang == 'go':
                mod = re.sub(r'[^A-Za-z0-9_.-]', '_', name).lower() or 'app'
                with open(os.path.join(root, 'go.mod'), 'w', encoding='utf-8') as f:
                    f.write('module %s\n\ngo 1.21\n' % mod)
            if lang in ('javascript', 'typescript'):
                import json as _json
                pkg = {'name': re.sub(r'[^a-z0-9_.-]', '-', name.lower()) or 'app', 'version': '0.1.0', 'private': True,
                       'scripts': {'start': 'node src/main.%s' % ('js' if lang == 'javascript' else 'ts'), 'test': 'node --test'}}
                with open(os.path.join(root, 'package.json'), 'w', encoding='utf-8') as f:
                    f.write(_json.dumps(pkg, indent=2) + '\n')
                if lang == 'typescript':
                    with open(os.path.join(root, 'tsconfig.json'), 'w', encoding='utf-8') as f:
                        f.write('{\n  "compilerOptions": {\n    "target": "es2022",\n    "module": "nodenext",\n    "strict": true,\n'
                                '    "outDir": "out/ts",\n    "allowImportingTsExtensions": true,\n    "noEmit": true\n  },\n  "include": ["src"]\n}\n')
                with open(os.path.join(root, '.gitignore'), 'a', encoding='utf-8') as f:
                    f.write('node_modules/\n')
            from .project import load_json, save_json
            cfgp = os.path.join(root, '.tidea', 'project.json')
            cfg = load_json(cfgp, {})
            cfg['lang'] = lang
            save_json(cfgp, cfg)
            if tmpl == 'Java: Karel (Stanford)':
                os.makedirs(os.path.join(root, 'lib'), exist_ok=True)
                os.makedirs(os.path.join(root, 'worlds'), exist_ok=True)
                os.remove(os.path.join(root, 'src', 'Main.java'))
                with open(os.path.join(root, 'src', 'MyKarel.java'), 'w', encoding='utf-8') as f:
                    f.write(codegen.new_class_source('', 'MyKarel', 'Karel program').replace(
                        '    public void run() {\n        \n',
                        '    public void run() {\n        move();\n        turnLeft();\n'))
            set_trust(root, True)
            self.open_project(root)
            if tmpl == 'Java: Karel (Stanford)':
                self.status('Put karel.jar into %s/lib (and world files into worlds/)' % shorten_home(root))
        def set_location(dialog):
            def cb(path):
                if os.path.isfile(path):
                    path = os.path.dirname(path)
                dialog.fields[1].edit.set(shorten_home(path))
                dialog.focus = 1
            return cb
        pick = (lambda d: self.system_pick('dir', d.fields[1].value, set_location(d), 'Project Location')) if self.gui_picker() \
            else (lambda d: self.builtin_browse(d.fields[1].value, set_location(d), files=False, title='Project Location'))
        self.popups.append(InputDialog('New Project', [
            Field('Name:', 'untitled'), Field('Location (Tab completes):', '~/IdeaProjects', path=True),
            Field('Template:', choices=['Java: Hello World', 'Java: Karel (Stanford)', 'C: Hello World', 'C++: Hello World',
                                        'Python: Hello World', 'Rust: Cargo project', 'Rust: single file (rustc)', 'Go: module', 'JavaScript: Node.js', 'TypeScript: Node.js', 'Kotlin: Hello World', 'Assembly: Hello World', 'Empty'])], ok, width=64,
            buttons=[('Browse location… Ctrl+O', 'C-o', pick)]))

    # ================================================================ buffers
    def _load_buffer(self, path):
        try:
            with textfile.open_regular(path) as f:
                if os.fstat(f.fileno()).st_size > MAX_FILE:
                    return self.open_big(path)
                data = f.read()
        except OSError as e:
            self.status('Cannot open %s: %s' % (path, e), error=True)
            return None
        if b'\0' in data[:8192]:
            self.status('%s looks like a binary file' % os.path.basename(path), error=True)
            return None
        b = Buffer.load(path, data)
        if b.encoding != 'utf-8':
            self.status('%s is %s and stays so when saved (File > File Encoding… converts it)' % (os.path.basename(path), b.encoding))
        b.line_shift_hook = lambda row, delta, b=b: (self.shift_overlays(b, row, delta), self.shift_breakpoints(b.path, row, delta),
                                                     editorx.shift_folds(b, row, delta),
                                                     self.shift_bookmarks(b.path, row, delta) if hasattr(self, 'shift_bookmarks') else None)
        if b.lang in ('java', 'kotlin') and getattr(self, 'intel', None):
            self.intel.need()                       # Java starts with the first Java or Kotlin file, not with every project
        return b

    def open_file(self, path, row=None, col=None, focus=True, push=True):
        path = os.path.realpath(path)
        idx = next((i for i, b in enumerate(self.buffers) if b.path == path), None)
        if push and self.buf:
            self.nav_push()
        if idx is None:
            b = self._load_buffer(path)
            if b is None:
                return None
            insert_at = self.cur + 1 if self.cur >= 0 else len(self.buffers)
            self.buffers.insert(insert_at, b)
            idx = insert_at
            if self.diagnostics.get(path):
                b.diags = self.diagnostics[path]
        self.cur = idx
        b = self.buffers[idx]
        if row is not None:
            b.anchor = None
            b.row = max(0, min(row, len(b.lines) - 1))
            b.col = max(0, min(col or 0, len(b.lines[b.row])))
            th = self.text_rect[2] or 20
            if not (b.top <= b.row < b.top + th):
                b.top = max(0, b.row - th // 3)
        self.follow_caret = True
        if path in self.recent_files:
            self.recent_files.remove(path)
        self.recent_files.insert(0, path)
        if focus:
            self.focus = 'editor'
        self.completion = None
        return b

    # ---------------------------------------------------------------- split editor
    @staticmethod
    def _view(b):
        return {'top': b.top, 'row': b.row, 'col': b.col, 'hscroll': b.hscroll, 'anchor': b.anchor}

    @staticmethod
    def _apply_view(b, v):
        b.top, b.row, b.col, b.hscroll, b.anchor = v['top'], v['row'], v['col'], v['hscroll'], v['anchor']
        b.clamp()
        b.top = max(0, min(b.top, len(b.lines) - 1))

    def split_editor(self):
        """Two editor panes side by side (the other pane starts with the same file)."""
        b = self.buf
        if not b:
            return
        if getattr(self, 'split', None):
            self.split_swap()
            return
        self.split = {'buf': b, 'state': self._view(b)}
        self.status('Editor split: click a pane or press Alt+\\ to switch; View > Unsplit Editor closes it')

    def unsplit_editor(self):
        self.split = None

    def split_swap(self):
        sp = getattr(self, 'split', None)
        if not sp:
            return
        if sp['buf'] not in self.buffers:
            self.split = None
            return
        a = self.buf
        a_state = self._view(a)
        self.cur = self.buffers.index(sp['buf'])
        self._apply_view(sp['buf'], sp['state'])
        sp['buf'], sp['state'] = a, a_state
        sp['left'] = not sp.get('left', False)
        self.focus = 'editor'
        self.completion = None

    def move_tab(self, i, j):
        """Reorder editor tabs (Alt+Shift+Left/Right or drag with the mouse)."""
        if not self.buffers or not (0 <= i < len(self.buffers)) or not (0 <= j < len(self.buffers)) or i == j:
            return
        b = self.buffers.pop(i)
        self.buffers.insert(j, b)
        self.cur = j

    def switch_tab(self, i):
        if not self.buffers:
            return
        self.cur = i % len(self.buffers)
        self.focus = 'editor'
        self.completion = None
        p = self.buffers[self.cur].path
        if p in self.recent_files:
            self.recent_files.remove(p)
        if p:
            self.recent_files.insert(0, p)

    def close_tab(self, i, force=False):
        if not (0 <= i < len(self.buffers)):
            return
        b = self.buffers[i]
        if b.modified and not force:
            def save():
                if self.save_buffer(b):
                    self.close_tab(self.buffers.index(b), force=True)

            def discard():
                self.drop_recovery([b])
                self.close_tab(self.buffers.index(b), force=True)
            self.popups.append(ConfirmDialog('Unsaved changes', '%s has unsaved changes.' % b.name,
                                             [('Save', save), ("Don't Save", discard), ('Cancel', None)]))
            return
        del self.buffers[i]
        if hasattr(b, 'close'):
            b.close()
        if self.cur >= len(self.buffers) or self.cur > i:
            self.cur -= 1
        self.cur = max(0, min(self.cur, len(self.buffers) - 1)) if self.buffers else -1
        self.completion = None

    def save_buffer(self, b, overwrite=False, ask=True):
        enc = b.encoding
        try:
            b.save(overwrite)
            if b.encoding != enc:
                self.status('%s has characters that %s cannot store: saved as UTF-8' % (b.name, enc), error=True)
            if getattr(self, 'history', None) and b.path:
                try:
                    self.history.record(b.path, b.text(), 'saved')
                except (OSError, ValueError):       # the file is saved; the other files must be saved too
                    errlog.note()
            if hasattr(self, 'plugin_event') and b.path:
                self.plugin_event('save', b.path)
            return True
        except FileChanged:
            b.conflict = True
            self.status('%s was changed on disk and is not saved: choose which version to keep' % b.name, error=True)
            if ask:
                self.conflict_dialog(b)
            return False
        except OSError as e:
            self.status('Cannot save %s: %s' % (b.name, e.strerror or e), error=True)
            return False

    def conflict_dialog(self, b):
        """The file changed on disk while it has unsaved edits here."""
        if any(getattr(p, 'conflict_of', None) is b for p in self.popups):
            return

        def keep_mine():
            data = b.disk_bytes()
            if data is not None:
                self.history.record(b.path, notebook.file_text(b.path, data), 'on disk, before it was overwritten')
            if self.save_buffer(b, overwrite=True):
                self.status('Saved %s; the version from disk is in Local History' % b.name)

        def take_disk():
            try:
                self.history.record(b.path, b.text(), 'unsaved edits, before loading from disk')
                b.reload()
                self.status('Loaded %s from disk (Ctrl+Z brings your edits back)' % b.name)
            except OSError as e:
                self.status('Cannot read %s: %s' % (b.name, e.strerror or e), error=True)

        def compare():
            from .diffview import DiffPopup
            self.popups.append(DiffPopup('%s: on disk → your edits' % b.name, notebook.file_text(b.path), b.text(), 'on disk', 'your edits',
                                         buttons=[('Keep my edits', 'k', keep_mine), ('Load from disk', 'l', take_disk)]))
        d = ConfirmDialog('File changed on disk', '%s was changed by another program while it has unsaved edits here.' % b.name,
                          [('Show Difference', compare), ('Keep My Edits', keep_mine), ('Load from Disk', take_disk), ('Cancel', None)])
        d.conflict_of = b
        self.popups.append(d)

    def unsaved(self):
        return [b for b in self.buffers if b.modified and b.path]

    def save_all(self, quiet=False, ask=True):
        n = 0
        failed = False
        for b in self.unsaved():
            if self.save_buffer(b, ask=ask):
                n += 1
            else:
                failed = True
        if n:
            self.project.invalidate_tree()
            if self.analyzer:
                self.analyzer.schedule(0.2)
        self.save_workspace()
        if not quiet and not failed:
            self.status('Saved %d file%s' % (n, '' if n == 1 else 's') if n else 'All files are up-to-date')

    def action_exit(self):
        unsaved = [b for b in self.buffers if b.modified]
        if unsaved:
            def save_quit():
                self.save_all(quiet=True)
                self.quit = not self.unsaved()      # a file that could not be saved keeps the IDE open

            def discard():
                self.drop_recovery(unsaved)
                self.quit = True
            names = ', '.join(b.name for b in unsaved[:5]) + ('…' if len(unsaved) > 5 else '')
            self.popups.append(ConfirmDialog('Exit', 'Save changes before exiting?\n' + names,
                                             [('Save All', save_quit), ("Don't Save", discard), ('Cancel', None)]))
            return
        if self.run_session and self.run_session.alive:
            def stop_quit():
                self.quit = True
            self.popups.append(ConfirmDialog('Exit', 'A program is still running. Terminate it and exit?',
                                             [('Terminate', stop_quit), ('Cancel', None)], danger=True))
            return
        self.quit = True

    def reload_from_disk(self):
        b = self.buf
        if b and b.path and os.path.exists(b.path):
            try:
                b.reload()
            except OSError as e:
                self.status('Cannot read %s: %s' % (b.name, e.strerror or e), error=True)
                return
            self.status('Reloaded %s' % b.name)

    def encoding_popup(self):
        """File > File Encoding…: read the file in another encoding, or store it in another one."""
        b = self.buf
        if not b or not b.path:
            return
        f = b.format
        items = [ListItem('Read again as', sep=True)]
        items += [ListItem(e, 'when the text looks garbled', ('read', e), 'action') for e in textfile.ENCODINGS]
        items.append(ListItem('Convert to', sep=True))
        items += [ListItem(e, '', ('enc', e, False), 'run' if (e, False) == (f.encoding, f.bom) else 'action') for e in textfile.ENCODINGS]
        items.append(ListItem('utf-8 with BOM', '', ('enc', 'utf-8', True), 'run' if f.bom and f.encoding == 'utf-8' else 'action'))
        items.append(ListItem('Line endings', sep=True))
        items += [ListItem(name, '', ('eol', eol), 'run' if not f.mixed and eol == f.eol else 'action')
                  for eol, name in textfile.EOL_NAMES.items() if eol != '\r']

        def pick(it):
            kind, v = it.value[:2]
            if kind == 'read':
                if b.modified:
                    self.status('Save or undo the changes in %s first' % b.name, error=True)
                    return
                data = b.disk_bytes()
                if data is None:
                    self.status('Cannot read %s' % b.name, error=True)
                    return
                try:
                    data.decode(v)
                except UnicodeDecodeError:
                    self.status('%s is not valid %s' % (b.name, v), error=True)
                    return
                b.chosen_encoding = v
                b.reload()
                self.status('%s is read as %s' % (b.name, b.encoding))
                return
            if kind == 'enc':
                try:
                    b.text().encode(v)
                except UnicodeEncodeError as e:
                    self.status('%s cannot store “%s”' % (v, e.object[e.start]), error=True)
                    return
                f.encoding, f.bom = v, it.value[2]
                b.chosen_encoding = v
            else:
                f.eol, f.mixed = v, None
            b.touch()
            if self.save_buffer(b):
                self.status('%s: %s, %s' % (b.name, f.encoding, f.eol_name))
        self.popups.append(ListPopup('File Encoding — %s' % b.name, items, pick, width=64))

    # ================================================================ focus / tool windows
    def set_focus(self, f):
        self.focus = f
        self.completion = None

    def toggle_project(self):
        if self.focus == 'project':
            self.hide_project()
        else:
            self.show_project = True
            self.focus = 'project'
            self.select_in_project(focus=True)

    def hide_project(self):
        self.show_project = False
        self.tree_search = ''
        if self.focus == 'project':
            self.focus = 'editor'

    def hide_project_click(self):
        self.hide_project()
        self.ignore_double = True       # editor tabs take the place of the button: a double click would close one

    def toggle_bottom(self, tab):
        if self.bottom_visible and self.bottom_tab == tab and self.focus == 'bottom':
            self.hide_bottom()
        else:
            self.show_bottom(tab, focus=True)

    def show_bottom(self, tab, focus=False):
        self.bottom_visible = True
        self.bottom_tab = tab
        if tab in AI_TABS:
            self.ai_last = tab
        if tab == 'TODO':
            self.scan_todos()
        if tab == 'Problems':
            self.rebuild_problems()
        if tab == 'Git':
            self.git_refresh()
        if focus:
            self.focus = 'bottom'
            self.completion = None

    def hide_bottom(self):
        self.bottom_visible = False
        if self.focus == 'bottom':
            self.focus = 'editor'

    def hide_active_tool(self):
        if self.focus == 'project':
            self.hide_project()
        elif self.bottom_visible:
            self.bottom_visible = False
        self.focus = 'editor'

    def select_in_project(self, focus=False):
        b = self.buf
        self.show_project = True
        if b and b.path:
            self.select_path(b.path)
        self.focus = 'project'

    def toggle_dir(self, path):
        if path in self.project.expanded:
            self.project.expanded.discard(path)
        else:
            self.project.expanded.add(path)

    # ================================================================ menus
    # ---------------------------------------------------------------- keymap
    def keymap_overrides(self):
        """{'Menu > Item': 'Ctrl+Shift+X'} from keymap.json (global)."""
        from .project import CONFIG_HOME, load_json
        cache = getattr(self, '_keymap_cache', None)
        path = os.path.join(CONFIG_HOME, 'keymap.json')
        try:
            mt = os.path.getmtime(path)
        except OSError:
            mt = None
        if cache is None or cache[0] != mt:
            over = load_json(path, {}) if mt else {}
            self._keymap_cache = cache = (mt, {k: v for k, v in over.items() if isinstance(v, str)})
        return cache[1]

    def custom_key_actions(self):
        res = {}
        over = self.keymap_overrides()
        if not over:
            return res
        for title, items in self.menus_base():
            for it in items:
                if it and ('%s > %s' % (title, it[0])) in over:
                    k = human_to_key(over['%s > %s' % (title, it[0])])
                    if k:
                        res[k] = it[2]
        return res

    def keymap_dialog(self):
        from .project import CONFIG_HOME, save_json
        over = dict(self.keymap_overrides())
        items = []
        for title, entries in self.menus_base():
            for it in entries:
                if it:
                    name = '%s > %s' % (title, it[0])
                    items.append(ListItem(name, over.get(name, it[1]) + (' (custom)' if name in over else ''), name, 'action'))

        def pick(it):
            def ok(vals):
                v = vals[0].strip()
                if v and not human_to_key(v):
                    return 'Use e.g. Ctrl+Shift+K, Alt+F7, F6, Ctrl+Alt+L'
                if v:
                    over[it.value] = v
                else:
                    over.pop(it.value, None)
                save_json(os.path.join(CONFIG_HOME, 'keymap.json'), over)
                self._keymap_cache = None
                self.status('Keymap: %s → %s' % (it.value, v or 'default'))
            self.popups.append(InputDialog('Shortcut for %s' % it.value, [Field('Shortcut (empty = default):', over.get(it.value, ''))],
                                           ok, width=70, hint='Saved to %s' % shorten_home(os.path.join(CONFIG_HOME, 'keymap.json'))))
        self.popups.append(ListPopup('Keymap — Enter changes a shortcut', items, pick, width=90))

    def menus(self):
        """Menus with shortcuts from keymap.json."""
        over = self.keymap_overrides()
        if not over:
            return self.menus_base()
        res = []
        for title, items in self.menus_base():
            res.append((title, [(it[0], over.get('%s > %s' % (title, it[0]), it[1]), it[2]) + tuple(it[3:]) if it else it for it in items]))
        return res

    def menus_base(self):
        menus = [
            ('File', [('New Project…', '', self.new_project_dialog), ('New Java Class…', 'Alt+Insert', self.new_class_dialog),
                      ('New File…', '', self.new_file_dialog), ('New Package / Directory…', '', self.new_dir_dialog), None,
                      ('Open Project…', '', self.open_project_dialog), ('Clone Repository…', '', self.clone_dialog), ('Recent Projects…', '', self.recent_projects_popup), None,
                      ('Settings…', 'Ctrl+Alt+S', self.settings_dialog), ('AI Assistants…', '', self.edit_assistants), ('AI Effort…', '', self.ai_effort_dialog),
                      ('Local History…', 'Alt+Shift+H', self.local_history), ('Keymap…', '', self.keymap_dialog),
                      ('Project SDK (Java version)…', '', self.project_sdk_popup), None,
                      ('Save All', 'Ctrl+S', self.save_all), ('Reload from Disk', '', self.reload_from_disk),
                      ('File Encoding…', '', self.encoding_popup),
                      ('Move Tab Left', 'Alt+Shift+Left', lambda: self.move_tab(self.cur, self.cur - 1)),
                      ('Move Tab Right', 'Alt+Shift+Right', lambda: self.move_tab(self.cur, self.cur + 1)),
                      ('Close Tab', 'Ctrl+F4', lambda: self.close_tab(self.cur)), None, ('Exit', 'Ctrl+Q (outside code)', self.action_exit)]),
            ('Edit', [('Undo', 'Ctrl+Z', lambda: self.edit('undo')), ('Redo', 'Alt+Shift+Z', lambda: self.edit('redo')), None,
                      ('Cut', 'Ctrl+X', self.cut), ('Copy', 'Ctrl+C', self.copy), ('Paste', 'Ctrl+V', self.paste),
                      ('Select All', 'Ctrl+A', lambda: self.edit('select_all')), None,
                      ('Find…', 'Ctrl+F', lambda: self.open_find(False)), ('Replace…', 'Ctrl+R', lambda: self.open_find(True)),
                      ('Find Next', 'F3', lambda: self.find_next(1)), ('Find Previous', 'Shift+F3', lambda: self.find_next(-1)),
                      ('Find in Files…', 'Alt+Shift+F', self.find_in_files), None,
                      ('Duplicate Line', 'Ctrl+D', lambda: self.edit('duplicate')), ('Delete Line', 'Ctrl+Y', lambda: self.edit('delete_lines')),
                      ('Move Line Up', 'Alt+Shift+Up', lambda: self.edit('move_lines', -1)),
                      ('Move Line Down', 'Alt+Shift+Down', lambda: self.edit('move_lines', 1)),
                      ('Extend Selection', 'Ctrl+W', lambda: self.edit('extend_selection'))]),
            ('View', [('Split Editor Right', 'Ctrl+Alt+\\', self.split_editor), ('Unsplit Editor', '', self.unsplit_editor),
                      ('Switch Editor Pane', 'Alt+\\', self.split_swap), None,
                      ('Project', 'Alt+1', self.toggle_project), ('Run', 'Alt+4', lambda: self.toggle_bottom('Run')),
                      ('Problems', 'Alt+6', lambda: self.toggle_bottom('Problems')), ('Build', 'Alt+0', lambda: self.toggle_bottom('Build')),
                      ('Find', 'Alt+3', lambda: self.toggle_bottom('Find')), ('TODO', 'Alt+2', lambda: self.toggle_bottom('TODO')),
                      ('Terminal', 'Alt+F12 / Alt+T', lambda: self.toggle_bottom('Terminal')),
                      ('Debug', 'Alt+5', lambda: self.toggle_bottom('Debug')),
                      *[(t, 'Alt+A' if t == self.ai_name() else '', lambda t=t: self.toggle_bottom(t)) for t in self.ai_tabs()], None,
                      ('Hide Active Tool Window', 'Shift+Esc', self.hide_active_tool),
                      ('Wider Project View', '', lambda: setattr(self, 'project_w', min(self.W - 30, self.project_w + 4))),
                      ('Narrower Project View', '', lambda: setattr(self, 'project_w', max(16, self.project_w - 4))),
                      ('Taller Tool Window', '', lambda: setattr(self, 'bottom_h', min(self.H - 8, self.bottom_h + 3))),
                      ('Shorter Tool Window', '', lambda: setattr(self, 'bottom_h', max(4, self.bottom_h - 3)))]),
            ('Navigate', [('Class / File…', 'Ctrl+N', self.goto_class), ('Recent Files…', 'Ctrl+E', self.recent_files_popup),
                          ('File Structure…', 'Ctrl+F12', self.file_structure), ('Line:Column…', 'Ctrl+G', self.goto_line), None,
                          ('Declaration', 'Ctrl+B', self.goto_declaration), ('Back', 'Ctrl+Alt+Left', self.nav_go_back),
                          ('Forward', 'Ctrl+Alt+Right', self.nav_go_forward), None,
                          ('Next Error', 'F2', lambda: self.next_error(1)), ('Previous Error', 'Shift+F2', lambda: self.next_error(-1)),
                          ('Next Tab', 'Alt+Right', lambda: self.switch_tab(self.cur + 1)),
                          ('Previous Tab', 'Alt+Left', lambda: self.switch_tab(self.cur - 1)),
                          ('Select in Project View', 'Alt+F1', self.select_in_project)]),
            ('Code', [('Completion', 'Ctrl+Space', lambda: self.trigger_completion(True)),
                      ('Show Intention Actions', 'Alt+Enter', self.quick_fix), ('Generate…', 'Alt+Insert', self.generate),
                      ('Surround With…', 'Ctrl+Alt+T', self.surround_with), ('Insert Live Template…', 'Ctrl+J', self.show_templates), None,
                      ('Reformat Code', 'Ctrl+Alt+L', self.reformat_code), ('Optimize Imports', 'Ctrl+Alt+O', self.optimize_imports),
                      ('Comment with Line Comment', 'Ctrl+/', lambda: self.edit('toggle_comment')), None,
                      ('Rename…', 'Shift+F6', self.rename), ('Find Usages', 'Alt+F7', self.find_usages),
                      ('Quick Documentation', 'Ctrl+Q', self.quick_doc), ('Parameter Info', 'Ctrl+P', self.parameter_info), None,
                      ('Collapse Block', 'Alt+-', lambda: self.editor_key('M--')), ('Expand Block', 'Alt+=', lambda: self.editor_key('M-=')),
                      ('Collapse All', 'Alt+Shift+-', lambda: self.editor_key('M-_')), ('Expand All', 'Alt+Shift+=', lambda: self.editor_key('M-+')),
                      ('Add Caret at Next Occurrence', 'Alt+J', lambda: self.editor_key('M-j')),
                      ('Unselect Occurrence', 'Alt+Shift+J', lambda: self.editor_key('M-S-j')),
                      ('Select All Occurrences', 'Ctrl+Alt+Shift+J', lambda: self.editor_key('C-M-S-j')), None,
                      ('Ask Claude…', 'Alt+A', self.ask_claude),
                      ('Explain Code with Claude', '', lambda: self.ask_claude('Explain this code: what does it do, step by step?')),
                      ('Find Bugs with Claude', '', lambda: self.ask_claude('Review this code: find bugs and risky places, and suggest fixes.')),
                      ('Continue a Claude Code Conversation…', '', self.claude_sessions_popup),
                      ('Review Claude\'s Changes…', '', self.claude_review),
                      ('Claude Code (full screen)', 'Alt+Shift+A', self.claude_fullscreen)]),
            ('Build', [('Build Project', 'Ctrl+F9', self.action_build), ('Rebuild Project', '', self.action_build),
                       ('Clean (delete out/)', '', self.action_clean)]),
            ('Run', [('Run', 'Shift+F10 / F5', self.action_run), ('Run…', 'Alt+Shift+F10 / F6', self.choose_run_config),
                     ('Debug', 'Shift+F9', self.action_debug), ('Run Karel in IDE', 'Ctrl+Alt+K', self.run_karel),
                     ('Run Tests', 'Ctrl+Alt+R', lambda: self.run_tests()), ('Debug…', 'Alt+Shift+F9', lambda: self.choose_run_config(debug=True)),
                     ('Rerun', 'Ctrl+F5', self.action_rerun), ('Stop', 'Ctrl+F2', self.action_stop), None,
                     ('Resume Program', 'F9', lambda: self.debug_command('resume')),
                     ('Pause Program', '', lambda: self.debug_command('pause')),
                     ('Step Over', 'F8', lambda: self.debug_command('over')), ('Step Into', 'F7', lambda: self.debug_command('into')),
                     ('Step Out', 'Shift+F8', lambda: self.debug_command('out')),
                     ('Run to Cursor', 'Alt+F9', lambda: self.debug_command('cursor')),
                     ('Evaluate Expression…', 'Alt+F8', self.evaluate_dialog), None,
                     ('Toggle Breakpoint', 'Ctrl+F8', self.toggle_breakpoint),
                     ('Breakpoint Condition…', '', self.edit_breakpoint_condition),
                     ('View Breakpoints…', '', self.view_breakpoints), None,
                     ('Edit Configurations…', '', self.edit_configurations)]),
            ('Git', [('Commit…', 'Ctrl+K', self.git_commit_dialog), ('Push', 'Alt+Shift+K', self.git_push),
                     ('Update Project (Pull)', 'Ctrl+T', self.git_pull), ('Branches…', '', self.git_branches), None,
                     ('Show Diff of Current File', '', self.git_diff), ('Rollback Current File…', '',
                                                                       lambda: self.buf and self.git_rollback(self.buf.path)),
                     ('Show History of Current File', '', self.git_log), ('Show Project History', '', lambda: self.git_log(None) if False else self.git_log_project()),
                     ('Annotate with Git Blame', '', self.git_blame), None,
                     ('Git Window', 'Alt+9', lambda: self.toggle_bottom('Git')),
                     ('Init Repository', '', lambda: self.git_ok())]),
            ('Help', [('Keymap Reference', 'F1', self.show_keymap), ('Live Templates', '', self.show_templates_help), None,
                      ('Check for Updates…', '', lambda: self.check_updates(manual=True)),
                      ('Updates: %s' % {'ask': 'ask before installing', 'auto': 'install automatically',
                                        'off': 'do not check'}[updater.settings()['update_mode']], '', self.cycle_update_mode),
                      None, ('About', '', self.show_about)]),
        ]
        hooks.call_all(self, 'add_menus', menus, base_first=True)     # every part of the IDE adds its items
        return menus

    def open_menu(self, i):
        if not self.project:
            return
        self.completion = None
        self.popups = [p for p in self.popups if not isinstance(p, MenuPopup)]
        self.popups.append(MenuPopup(self.menus(), i, getattr(self, 'menu_positions', [1] * 8)))

    def recent_projects_popup(self):
        items = [ListItem(os.path.basename(p), shorten_home(p), p, 'dir') for p in recent_projects()]
        self.popups.append(ListPopup('Recent Projects', items, lambda it: self.open_project(it.value)))

    # ================================================================ updates
    def check_updates(self, manual=False):
        st = updater.settings()
        if not manual and (st['update_mode'] == 'off' or time.time() - st['last_update_check'] < updater.CHECK_INTERVAL):
            return
        if manual:
            self.status('Checking for updates…')

        def work():
            try:
                info = updater.fetch_latest()
            except Exception as e:  # noqa: BLE001 - network problems are not fatal
                if manual:
                    self.post(lambda e=e: self.status('Update check failed: %s' % e, error=True))
                return
            st2 = updater.settings()
            st2['last_update_check'] = time.time()
            try:
                updater.save_settings(st2)
            except OSError:
                pass
            self.post(lambda: self.on_update_info(info, manual))
        threading.Thread(target=work, daemon=True).start()

    def on_update_info(self, info, manual):
        st = updater.settings()
        if not updater.is_newer(info['tag']):
            if manual:
                self.status('Terminal IDEA %s is the latest version' % __version__)
            return
        if not manual and info['tag'] == st['skip_version']:
            return
        ok, why = updater.can_install()
        notes = '\n'.join(l for l in info['notes'].strip().splitlines()[:6] if l.strip())
        if updater.installed_by_apt():
            if not manual and info['tag'] == st['skip_version']:
                return
            self.popups.append(ConfirmDialog('Update available', 'Terminal IDEA %s is available (you have %s).\n\n%s\n\nIt is installed from the APT repository, so it updates together with the system:\n%s' % (
                info['tag'], __version__, notes, updater.APT_UPGRADE),
                [('Run in Terminal', lambda: self.run_in_terminal(updater.APT_UPGRADE)), ('Later', None)]))
            return
        if not ok:
            self.popups.append(ConfirmDialog('Update available', 'Terminal IDEA %s is available (you have %s).\n%s\n\nAutomatic install is not possible: %s.\n%s' % (
                info['tag'], __version__, notes, why, info['url']), [('OK', None)]))
            return
        if st['update_mode'] == 'auto' and not manual:
            self.install_update(info, quiet=True)
            return

        def skip():
            st3 = updater.settings()
            st3['skip_version'] = info['tag']
            updater.save_settings(st3)
        self.popups.append(ConfirmDialog('Update available', 'Terminal IDEA %s is available (you have %s).\n\n%s' % (
            info['tag'], __version__, notes or info['url']),
            [('Update', lambda: self.install_update(info)), ('Skip This Version', skip), ('Later', None)]))

    def install_update(self, info, quiet=False):
        if getattr(self, '_updating', False):
            return
        self._updating = True
        self.status('Downloading Terminal IDEA %s…' % info['tag'])

        def progress(frac):
            self.status_text = 'Downloading Terminal IDEA %s… %d%%' % (info['tag'], int(frac * 100))
            self.status_err, self.status_time = False, time.time()
            self.wake()

        def work():
            try:
                updater.download_and_install(info, progress)
            except Exception as e:  # noqa: BLE001
                self.post(lambda e=e: self.status('Update failed: %s' % e, error=True))
                self._updating = False
                return
            self._updating = False

            def done():
                self.status('Updated to %s — it starts with the next launch' % info['tag'])
                if not quiet:
                    self.popups.append(ConfirmDialog('Update installed', 'Terminal IDEA %s is installed.\nRestart now? Open files are saved first.' % info['tag'],
                                                     [('Restart Now', self.restart_app), ('Later', None)]))
            self.post(done)
        threading.Thread(target=work, daemon=True).start()

    def run_in_terminal(self, command):
        """Open the Terminal tool window and run a command in the user's shell (e.g. sudo apt upgrade)."""
        from .terminal import TerminalSession
        self.show_bottom('Terminal', focus=True)
        if self.terminal is None or not self.terminal.alive:
            y0, x0, h, w = self.r_bottom
            self.terminal = TerminalSession(self, self.project.root if self.project else os.path.expanduser('~'))
            self.terminal.start(max(10, (w or self.W) - 2), max(3, (h or 12) - 1))
        self.terminal.write(command + '\r')

    def restart_app(self):
        if self.project:
            self.save_all(quiet=True)
        if self.run_session and self.run_session.alive:
            self.run_session.stop()
        self.restart = True
        self.quit = True

    def cycle_update_mode(self):
        st = updater.settings()
        st['update_mode'] = updater.MODES[(updater.MODES.index(st['update_mode']) + 1) % len(updater.MODES)]
        updater.save_settings(st)
        self.status('Updates: %s' % {'ask': 'ask before installing', 'auto': 'install automatically',
                                     'off': 'automatic checks disabled'}[st['update_mode']])

    # ================================================================ help
    def show_keymap(self):
        lines = [
            '# Refactoring and navigation',
            'Ctrl+Alt+Shift+T\tRefactor This (all refactorings, including the language server\'s)',
            'Ctrl+Alt+V / Ctrl+Alt+M\tExtract Variable / Extract Method',
            'Ctrl+Alt+N / Ctrl+F6\tInline Variable / Change Signature',
            'Alt+Shift+N\tSearch Everywhere (Tab: classes, files, symbols, actions)',
            'Ctrl+Shift+A\tFind Action',
            'Alt+Shift+E\tRecent Locations',
            'F11 / Ctrl+F11 / Shift+F11\tToggle bookmark / with mnemonic / show bookmarks',
            'Alt+Shift+F / Alt+Shift+R\tFind / Replace in Path',
            'Alt+Shift+W / Alt+Shift+M\tSoft wrap / Markdown preview',
            'Alt+drag\tColumn (block) selection',
            'Right click\tContext menu · mouse hover shows documentation',
            self.ai('Alt+I\tEdit the selection with Claude (diff to review)'),
            'Ctrl+Shift+F8\tBreakpoint properties (condition, pass count, logging)',
            '',
            '# Editing',
            'Ctrl+Space\tBasic completion (auto-popup on typing and after ".")',
            'Alt+Enter\tShow intention actions / quick fixes',
            'Alt+Insert\tGenerate (constructor, getters/setters, toString, equals/hashCode, main)',
            'Tab\tExpand live template (psvm, sout, fori, iter, …) or postfix (expr.var, .sout, .for …)',
            'Ctrl+J\tInsert live template',
            'Ctrl+Alt+T\tSurround with (if, for, try/catch …)',
            'Ctrl+Alt+L\tReformat code',
            'Ctrl+Alt+O\tOptimize imports',
            'Ctrl+/\tComment / uncomment line',
            'Ctrl+D\tDuplicate line or selection',
            'Ctrl+Y\tDelete line',
            'Ctrl+W\tExtend selection',
            'Alt+Shift+Up/Down\tMove line up / down',
            'Ctrl+Z / Alt+Shift+Z\tUndo / Redo',
            'Ctrl+X / C / V\tCut / Copy / Paste (whole line when nothing is selected)',
            'Shift+F6\tRename (class: whole project + file)',
            'Ctrl+Backspace/Del\tDelete word',
            '',
            '# Search & navigation',
            'Ctrl+F / Ctrl+R\tFind / Replace in file (F3, Shift+F3 next/previous)',
            'Alt+Shift+F\tFind in files',
            'Alt+F7\tFind usages',
            'Ctrl+N\tGo to class / file (CamelHumps)',
            'Ctrl+E\tRecent files',
            'Ctrl+F12\tFile structure',
            'Ctrl+B, Ctrl+Click\tGo to declaration',
            'Ctrl+Alt+Left/Right\tNavigate back / forward',
            'Ctrl+G\tGo to line:column',
            'F2 / Shift+F2\tNext / previous error',
            'Alt+Left/Right\tPrevious / next editor tab',
            'Ctrl+F4\tClose tab',
            '',
            '# Debugger (Java, C, C++, Python)',
            'Shift+F9\tDebug current file / configuration',
            'Ctrl+F8, gutter click\tToggle breakpoint (Run > Breakpoint Condition… for conditions)',
            'F8 / F7 / Shift+F8\tStep over / into / out',
            'F9\tResume (builds when not debugging)',
            'Alt+F9\tRun to cursor',
            'Alt+F8\tEvaluate expression (add to watches)',
            'Alt+5\tDebug window: Tab switches Frames / Variables / Console',
            '',
            '# Build & run',
            'Shift+F10 or F5\tRun current file (main or Karel program)',
            'Alt+Shift+F10 or F6\tChoose what to run',
            'Ctrl+F9\tBuild project',
            'Ctrl+F5\tRerun',
            'Ctrl+F2\tStop',
            '',
            '# Tool windows',
            'Alt+1\tProject view (Alt+Insert new, Del delete, Shift+F6 rename, type to search)',
            'Alt+4 / Alt+0\tRun / Build',
            'Alt+6\tProblems',
            'Alt+3 / Alt+2\tFind / TODO',
            'Alt+F12 or Alt+T\tTerminal',
            self.ai('Alt+A\tClaude (Tab: Ask / Code / Full mode)'),
            self.ai('Alt+Shift+A\tClaude Code full screen in the project'),
            'Alt+5 / Alt+8 / Alt+9\tDebug / Tests / Git',
            'Esc\tBack to the editor;  Shift+Esc hides the tool window',
            '',
            '# Editor extras',
            'Ctrl+Q / Ctrl+P\tQuick documentation / parameter info',
            'Alt+J / Alt+Shift+J\tAdd caret at next occurrence / remove it;  Ctrl+Alt+Shift+J all occurrences',
            'Alt+Shift+click\tAdd a caret;  Esc removes extra carets',
            'Alt+- / Alt+=\tCollapse / expand block (or click ▾ ▸ in the gutter)',
            'Alt+Shift+- / Alt+Shift+=\tCollapse all / expand all',
            'Ctrl+Alt+\\ / Alt+\\\tSplit the editor / switch pane (View > Unsplit Editor)',
            'Alt+Shift+Left/Right\tMove the editor tab (or drag it with the mouse)',
            'Alt+Shift+H\tLocal history of the file (diff, revert)',
            '',
            '# Git, tests, Karel',
            'Ctrl+K / Alt+Shift+K / Ctrl+T\tCommit / push / update (pull)',
            'Git window\tSpace select · Enter diff · r rollback · B branches · L log',
            'Ctrl+Alt+R\tRun tests (JUnit, pytest, CTest, cargo test); ▶ in the gutter runs one test',
            'Ctrl+Alt+K\tRun a Karel program in the IDE: ←/→ steps, Space plays',
            'F10, Alt+F/E/V/N/C/B/U/G/H\tMain menu (File > Keymap… changes shortcuts)',
            'Ctrl+S\tSave all;  Ctrl+Q exit',
            '',
            '# Run console',
            'type + Enter\tSend input to the program (System.in)',
            'Ctrl+D\tClose program input (EOF)',
            'PgUp/PgDn\tScroll output;  click a stack-trace line to jump to source',
        ]
        self.popups.append(TextViewer('Keymap Reference', lines, width=96))

    def show_about(self):
        lines = ['Terminal IDEA %s — an IntelliJ-style Java IDE for the terminal.' % __version__, '',
                 'Java (project SDK): %s — %s' % (self.java_version or 'none', getattr(self, 'jdk_reason', '')),
                 'Java runtime: %s' % (java_bin() or 'not found'),
                 'Code analysis: javax.tools (javac) in a background helper process.',
                 'Project: %s' % shorten_home(self.project.root) if self.project else '',
                 'Source roots: %s' % ', '.join(rel(r, self.project.root) for r in self.project.source_roots()) if self.project else '',
                 'Libraries: %s' % (', '.join(os.path.basename(j) for j in self.project.libs()) or 'none (put *.jar into lib/)') if self.project else '',
                 '', 'Logs: ~/.cache/terminal-idea/error.log']
        self.popups.append(TextViewer('About', lines, width=80))


def human_to_key(s):
    """'Ctrl+Shift+F' -> 'C-S-f', 'Alt+F7' -> 'M-F7'."""
    parts = [p.strip() for p in s.replace(' ', '').split('+') if p.strip()]
    if not parts:
        return None
    mods, key = parts[:-1], parts[-1]
    m = {'ctrl': 'C-', 'control': 'C-', 'alt': 'M-', 'option': 'M-', 'meta': 'M-', 'shift': 'S-'}
    pre = ''
    for want in ('C-', 'M-', 'S-'):
        if any(m.get(x.lower()) == want for x in mods):
            pre += want
    if any(x.lower() not in m for x in mods):
        return None
    names = {'enter': 'Enter', 'tab': 'Tab', 'esc': 'Esc', 'escape': 'Esc', 'space': ' ', 'up': 'Up', 'down': 'Down',
             'left': 'Left', 'right': 'Right', 'home': 'Home', 'end': 'End', 'pgup': 'PgUp', 'pageup': 'PgUp',
             'pgdn': 'PgDn', 'pagedown': 'PgDn', 'insert': 'Insert', 'ins': 'Insert', 'delete': 'Del', 'del': 'Del',
             'backspace': 'Backspace'}
    low = key.lower()
    if low in names:
        key = names[low]
    elif len(low) > 1 and low[0] == 'f' and low[1:].isdigit() and 1 <= int(low[1:]) <= 12:
        key = 'F' + low[1:]
    elif len(key) == 1:
        key = key.lower() if pre else key
    else:
        return None
    return pre + key
