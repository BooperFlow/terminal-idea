"""IDE actions (mixed into App): files, navigation, refactoring, build/run, menus."""
import os
import re
import shlex
import shutil
import subprocess
import time

import threading

from . import codegen, javaparse, updater, __version__, editorx
from .buffer import Buffer
from .codeinsight import Intel, LIVE_TEMPLATES, POSTFIX, backward_expr, class_name
from .highlight import tokenize, NORMAL, KEYWORDS
from .javatools import Analyzer, Builder, RunSession, java_bin, java_version
from .project import Project, add_recent_project, create_project, is_runnable, recent_projects
from .util import rel, shorten_home, word_bounds, is_ident_char, strip_packages
from .widgets import (ListPopup, ListItem, InputDialog, Field, ConfirmDialog, ChecklistPopup, MenuPopup,
                      TextViewer, CompletionPopup, FileBrowser)

IDENT_RE = re.compile(r'^(?!\d)[\w$]+$')  # Unicode: Java allows Cyrillic identifiers
MAX_FILE = 8 * 1024 * 1024


class ActionsMixin:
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
            self.save_workspace()
            self.stop_services()
        self.project = Project(path)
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
        langs = ['Java', 'C', 'C++', 'Python', 'Rust', 'Go', 'JavaScript', 'TypeScript', 'Kotlin']
        cur_lang = LANG_NAMES.get(cfg.get('lang', 'java'), 'Java')
        cstds, cxxstds = ['c17', 'c11', 'c99', 'c23', 'gnu17'], ['c++20', 'c++17', 'c++23', 'c++14', 'gnu++20']
        modes = ['ask', 'auto', 'off']
        st = updater.settings()
        fields = [Field('Project language:', choices=langs), Field('C standard:', choices=cstds),
                  Field('C++ standard:', choices=cxxstds),
                  Field('Python interpreter (empty = system python3):', cfg.get('python', '')),
                  Field('Extra C/C++ compiler flags:', cfg.get('cflags', '')),
                  Field('Java preview features (--enable-preview):', choices=['on', 'off']),
                  Field('Updates:', choices=['ask before installing', 'install automatically', 'do not check']),
                  Field('Theme:', choices=list(THEMES)),
                  Field('Interface language:', choices=['auto (system)', 'English', 'Русский']),
                  Field('Claude completions while typing (gray text, Tab accepts; uses your Claude plan):', choices=['off', 'on']),
                  Field('Editor tab limit (older unmodified tabs close):', choices=['20', '10', '30', 'unlimited'])]
        fields[9].choice = 1 if st.get('claude_completions') else 0
        fields[10].choice = {20: 0, 10: 1, 30: 2, 0: 3}.get(st.get('tab_limit', 20), 0)
        fields[8].choice = {'en': 1, 'ru': 2}.get(st.get('ui_lang', 'auto'), 0)
        fields[7].choice = list(THEMES).index(st.get('theme', 'Darcula')) if st.get('theme', 'Darcula') in THEMES else 0
        fields[0].choice = langs.index(cur_lang)
        fields[1].choice = cstds.index(cfg['cstd']) if cfg.get('cstd') in cstds else 0
        fields[2].choice = cxxstds.index(cfg['cxxstd']) if cfg.get('cxxstd') in cxxstds else 0
        fields[5].choice = 0 if p.preview else 1
        fields[6].choice = modes.index(st['update_mode'])

        def ok(vals):
            lang, cstd, cxxstd, py, cflags, preview, upd, theme, ui, ghost, tabs = vals
            if py.strip() and not os.path.isfile(os.path.expanduser(py.strip())):
                return 'Python interpreter not found: %s' % py
            old = (cfg.get('lang'), cfg.get('preview', True))
            cfg['lang'] = self.LANG_KEYS[lang]
            cfg['cstd'], cfg['cxxstd'] = cstd, cxxstd
            cfg['python'] = os.path.expanduser(py.strip())
            cfg['cflags'] = cflags.strip()
            cfg['preview'] = preview == 'on'
            p.save_config()
            set_python(cfg['python'])
            s2 = updater.settings()
            s2['update_mode'] = modes[['ask before installing', 'install automatically', 'do not check'].index(upd)]
            s2['theme'] = theme
            s2['claude_completions'] = ghost == 'on'
            s2['tab_limit'] = 0 if tabs == 'unlimited' else int(tabs)
            updater.save_settings(s2)
            from .i18n import set_lang
            set_lang({'English': 'en', 'Русский': 'ru'}.get(ui, 'auto'))
            self.set_theme(theme)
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
        keep_term = self.terminal
        self.terminal = None
        self.stop_services()
        self.terminal = keep_term
        self.start_services()

    def start_services(self):
        from .git import Git
        from .diffview import LocalHistory
        from .project import CACHE_HOME
        self.history = LocalHistory(CACHE_HOME)
        self.git = Git(self.project.root)
        self._vcs_cache = {}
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
        self.refresh_index(force=True)
        self.analyzer.schedule(0.3)
        if not self.java_version:
            from .languages import INSTALL
            self.status('Java not found: install a JDK (%s) or pick one in File > Project SDK…' % INSTALL['java'], error=True)

    def stop_services(self):
        if getattr(self, 'lsp', None):
            self.lsp.stop()
            self.lsp = None
        if self.debug and self.debug.active:
            try:
                self.debug.stop()
                self.debug.backend.close()
            except Exception:  # noqa: BLE001
                pass
        self.debug = None
        if self.run_session and self.run_session.alive:
            self.run_session.stop()
        if self.analyzer:
            self.analyzer.stop()
        if self.intel:
            self.intel.close()
        if self.terminal:
            self.terminal.close()
            self.terminal = None
        self.analyzer = self.intel = None

    def shutdown(self):
        if self.project:
            self.save_workspace()
        self.stop_services()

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
        except OSError:
            pass

    def restore_workspace(self):
        ws = self.project.workspace
        self.show_project = ws.get('show_project', True)
        self.project_w = ws.get('project_w', 32)
        self.bottom_visible = False
        self.bottom_tab = ws.get('bottom_tab', 'Run') if ws.get('bottom_tab') != 'Terminal' else 'Run'
        self.bottom_h = ws.get('bottom_h', 12)
        self.recent_files = [os.path.join(self.project.root, p) for p in ws.get('recent', [])]
        self.breakpoints = {}
        for bp in ws.get('breakpoints', []):
            p = os.path.realpath(os.path.join(self.project.root, bp.get('path', '')))
            if os.path.isfile(p):
                self.breakpoints.setdefault(p, {})[int(bp.get('line', 0))] = bp.get('cond', '')
        self.break_on_exceptions = ws.get('break_on_exceptions', True)
        for f in ws.get('files', []):
            p = os.path.join(self.project.root, f['path'])
            if os.path.isfile(p):
                b = self._load_buffer(p)
                if b:
                    b.row, b.col, b.top = f.get('row', 0), f.get('col', 0), f.get('top', 0)
                    b.clamp()
                    self.buffers.append(b)
        if self.buffers:
            self.cur = max(0, min(ws.get('active', 0), len(self.buffers) - 1))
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

    LANG_CHOICES = ['Auto-detect', 'Java', 'C', 'C++', 'Python', 'Rust', 'Go', 'JavaScript', 'TypeScript', 'Kotlin']
    LANG_KEYS = {'Java': 'java', 'C': 'c', 'C++': 'cpp', 'Python': 'python', 'Rust': 'rust', 'Go': 'go', 'JavaScript': 'javascript',
                 'TypeScript': 'typescript', 'Kotlin': 'kotlin'}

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
                    'TypeScript': 'typescript', 'Kotlin': 'kotlin'}.get(tmpl.split(':')[0], 'java')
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
                                        'Python: Hello World', 'Rust: Cargo project', 'Rust: single file (rustc)', 'Go: module', 'JavaScript: Node.js', 'TypeScript: Node.js', 'Kotlin: Hello World', 'Empty'])], ok, width=64,
            buttons=[('Browse location… Ctrl+O', 'C-o', pick)]))

    # ================================================================ buffers
    def _load_buffer(self, path):
        try:
            if os.path.getsize(path) > MAX_FILE:
                self.status('File is too large to open (> 8 MB)', error=True)
                return None
            with open(path, 'rb') as f:
                data = f.read()
        except OSError as e:
            self.status('Cannot open %s: %s' % (path, e), error=True)
            return None
        if b'\0' in data[:8192]:
            self.status('%s looks like a binary file' % os.path.basename(path), error=True)
            return None
        from .buffer import decode_bytes
        text, enc = decode_bytes(data)
        if enc != 'utf-8':
            self.status('%s is %s; it will be converted to UTF-8 when saved' % (os.path.basename(path), enc), error=True)
        b = Buffer(path, text, enc)
        b.line_shift_hook = lambda row, delta, b=b: (self.shift_breakpoints(b.path, row, delta), editorx.shift_folds(b, row, delta),
                                                     self.shift_bookmarks(b.path, row, delta) if hasattr(self, 'shift_bookmarks') else None)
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
                self.save_buffer(b)
                self.close_tab(i, force=True)
            self.popups.append(ConfirmDialog('Unsaved changes', '%s has unsaved changes.' % b.name,
                                             [('Save', save), ("Don't Save", lambda: self.close_tab(i, force=True)),
                                              ('Cancel', None)]))
            return
        del self.buffers[i]
        if self.cur >= len(self.buffers) or self.cur > i:
            self.cur -= 1
        self.cur = max(0, min(self.cur, len(self.buffers) - 1)) if self.buffers else -1
        self.completion = None

    def save_buffer(self, b):
        try:
            b.save()
            if getattr(self, 'history', None) and b.path:
                try:
                    self.history.record(b.path, b.text(), 'saved')
                except OSError:
                    pass
            if hasattr(self, 'plugin_event') and b.path:
                self.plugin_event('save', b.path)
            return True
        except OSError as e:
            self.status('Cannot save %s: %s' % (b.name, e), error=True)
            return False

    def save_all(self, quiet=False):
        n = 0
        for b in self.buffers:
            if b.modified and b.path:
                if self.save_buffer(b):
                    n += 1
        if n:
            self.project.invalidate_tree()
            if self.analyzer:
                self.analyzer.schedule(0.2)
        self.save_workspace()
        if not quiet:
            self.status('Saved %d file%s' % (n, '' if n == 1 else 's') if n else 'All files are up-to-date')

    def action_exit(self):
        unsaved = [b for b in self.buffers if b.modified]
        if unsaved:
            def save_quit():
                self.save_all(quiet=True)
                self.quit = True

            def discard():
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
            b.reload()
            self.status('Reloaded %s' % b.name)

    # ================================================================ focus / tool windows
    def set_focus(self, f):
        self.focus = f
        self.completion = None

    def toggle_project(self):
        if self.focus == 'project':
            self.show_project = False
            self.focus = 'editor'
        else:
            self.show_project = True
            self.focus = 'project'
            self.select_in_project(focus=True)

    def toggle_bottom(self, tab):
        if self.bottom_visible and self.bottom_tab == tab and self.focus == 'bottom':
            self.hide_bottom()
        else:
            self.show_bottom(tab, focus=True)

    def show_bottom(self, tab, focus=False):
        self.bottom_visible = True
        self.bottom_tab = tab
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
            self.show_project = False
        elif self.bottom_visible:
            self.bottom_visible = False
        self.focus = 'editor'

    def select_in_project(self, focus=False):
        b = self.buf
        self.show_project = True
        if b and b.path and b.path.startswith(self.project.root):
            self.project.reveal(b.path)
            nodes = self.project.tree()
            for i, n in enumerate(nodes):
                if n.path == b.path:
                    self.tree_sel = i
                    break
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
            self._keymap_cache = cache = (mt, load_json(path, {}) if mt else {})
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
        return [
            ('File', [('New Project…', '', self.new_project_dialog), ('New Java Class…', 'Alt+Insert', self.new_class_dialog),
                      ('New File…', '', self.new_file_dialog), ('New Package / Directory…', '', self.new_dir_dialog), None,
                      ('Open Project…', '', self.open_project_dialog), ('Recent Projects…', '', self.recent_projects_popup), None,
                      ('Settings…', 'Ctrl+Alt+S', self.settings_dialog),
                      ('Local History…', 'Alt+Shift+H', self.local_history), ('Keymap…', '', self.keymap_dialog),
                      ('Project SDK (Java version)…', '', self.project_sdk_popup), None,
                      ('Save All', 'Ctrl+S', self.save_all), ('Reload from Disk', '', self.reload_from_disk),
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
                      ('Claude', 'Alt+A', lambda: self.toggle_bottom('Claude')), None,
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

    def open_menu(self, i):
        if not self.project:
            return
        self.completion = None
        self.popups = [p for p in self.popups if not isinstance(p, MenuPopup)]
        self.popups.append(MenuPopup(self.menus(), i, getattr(self, 'menu_positions', [1] * 8)))

    def recent_projects_popup(self):
        items = [ListItem(os.path.basename(p), shorten_home(p), p, 'dir') for p in recent_projects()]
        self.popups.append(ListPopup('Recent Projects', items, lambda it: self.open_project(it.value)))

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
                self.update_completion()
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
            if self.completion and ch != '.':
                self.update_completion()
                return
            line = b.lines[b.row]
            m = re.search(r'[\w$]*$', line[:b.col])
            if ch == '.' or len(m.group()) >= 1:
                self.trigger_completion(False)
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
        start, items = res
        if explicit and len(items) == 1 and items[0].kind not in ('postfix', 'template'):
            self.completion = CompletionPopup(start, items, b.row)
            self.accept_completion(items[0])
            return
        self.completion = CompletionPopup(start, items, b.row)

    def update_completion(self):
        b = self.buf
        c = self.completion
        if not c or b.row != c.row or b.col < c.start_col:
            self.completion = None
            return
        self.trigger_completion(False)
        if self.completion and c and self.completion.items and c.items and 0 <= c.sel < len(c.items):
            # keep the selected item when still present
            label = c.items[c.sel].label
            for i, it in enumerate(self.completion.items[:50]):
                if it.label == label and i < 8:
                    self.completion.sel = i
                    break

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
        s = b.sel()
        if s:
            self.clipboard.set(b.get_range(*s))
        else:
            self.clipboard.set(b.lines[b.row] + '\n', whole_line=True)
        self.status('Copied')

    def cut(self):
        b = self.buf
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
        text = b.sel_text() if b.sel() and '\n' not in b.sel_text() else (self.findbar.find.text if self.findbar else '')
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
                rep = re.compile(fb.find.text, 0 if fb.case else re.I).sub(fb.repl.text, b.lines[r][c1:c2], count=1)
            except re.error:
                pass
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
        b.snapshot('edit')
        try:
            pat = fb.find.text if fb.regex else re.escape(fb.find.text)
            if fb.words:
                pat = r'\b' + pat + r'\b'
            rx = re.compile(pat, 0 if fb.case else re.I)
            repl = fb.repl.text if fb.regex else fb.repl.text.replace('\\', '\\\\')
            n = 0
            for i, line in enumerate(b.lines):
                new, k = rx.subn(repl, line)
                if k:
                    b.lines[i] = new
                    n += k
        except re.error as e:
            self.status('Bad regex: %s' % e, error=True)
            return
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

    def file_structure(self):
        b = self.buf
        if b and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin'):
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
        items = []
        if b.lang == 'rust':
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
            m = re.match(r'^\s*(\d+)\s*(?:[:,]\s*(\d+))?\s*$', vals[0])
            if not m:
                return 'Enter line[:column]'
            self.nav_push()
            r = int(m.group(1)) - 1
            c = int(m.group(2)) - 1 if m.group(2) else 0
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
                 ListItem('File', '', 'file', 'file'),
                 ListItem('Package / Directory', '', 'dir', 'dir')]
        first = {'java': 'class', 'python': 'py', 'c': 'c', 'cpp': 'cpp', 'rust': 'rs', 'go': 'go', 'javascript': 'js',
                 'typescript': 'ts', 'kotlin': 'kt'}.get(lang, 'class')
        items.sort(key=lambda it: it.value != first)
        acts = {'class': self.new_class_dialog, 'file': self.new_file_dialog, 'dir': self.new_dir_dialog,
                'py': lambda: self.new_file_dialog('.py'), 'c': lambda: self.new_file_dialog('.c'),
                'cpp': lambda: self.new_file_dialog('.cpp'), 'h': lambda: self.new_file_dialog('.h'),
                'rs': lambda: self.new_file_dialog('.rs'), 'go': lambda: self.new_file_dialog('.go'),
                'js': lambda: self.new_file_dialog('.js'), 'ts': lambda: self.new_file_dialog('.ts'),
                'kt': lambda: self.new_file_dialog('.kt')}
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
        if tab == 'Claude':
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

    # ================================================================ diagnostics
    def open_source_texts(self):
        """Current text of every open C/C++/Python buffer (for on-the-fly checks)."""
        return {b.path: '\n'.join(list(b.lines)) for b in list(self.buffers)
                if b.path and b.lang in ('c', 'cpp', 'python', 'go', 'javascript', 'typescript')}

    def unsaved_java_texts(self):
        return {b.path: '\n'.join(list(b.lines)) for b in list(self.buffers) if b.is_java and b.modified and b.path}

    def set_diagnostics(self, diags, ms):
        by = {}
        for d in diags:
            by.setdefault(d.path, []).append(d)
        self.diagnostics = by
        self.analysis_ms = ms
        self._analyzed = (set(self.project.java_files()) if self.project else set()) | \
            {b.path for b in self.buffers if b.lang}
        for b in self.buffers:
            b.diags = by.get(b.path, [])
        self.rebuild_problems()
        need = next((d for d in diags if re.search(r'preview feature|not supported in -source|not supported in -release|'
                                                   r'release version \d+ not supported|class file has wrong version', d.message)), None)
        if need:
            have = self.jdk['major'] if getattr(self, 'jdk', None) else 0
            how = ' or: sudo apt install openjdk-25-jdk-headless openjdk-25-jre' if shutil.which('apt') and have < 25 else ''
            self.status('This code needs a newer Java than %s: File > Project SDK…%s' % (self.java_version or '?', how), error=True)

    def lsp_diagnostics(self, lang, path, items):
        from .javatools import Diagnostic
        path = os.path.realpath(path)
        diags = []
        for d in items:
            r = d.get('range', {})
            st, en = r.get('start', {}), r.get('end', {})
            row, col = st.get('line', 0), st.get('character', 0)
            length = max(1, en.get('character', col + 1) - col) if en.get('line', row) == row else 1
            sev = 'ERROR' if d.get('severity', 1) == 1 else 'WARNING'
            code = 'unnecessary' if 1 in (d.get('tags') or []) else str(d.get('code', '') or '')
            src = d.get('source', '')
            diags.append(Diagnostic(sev, path, row, col, length, d.get('message', '') + (' [%s]' % src if src else ''), code))
        self.lsp_diags[path] = diags
        if not hasattr(self, 'lsp_raw'):
            self.lsp_raw = {}
        self.lsp_raw[path] = items
        self.diagnostics[path] = diags
        for b in self.buffers:
            if b.path == path:
                b.diags = diags
        self.rebuild_problems()

    def lsp_for(self, b, wait=0.0):
        if not b or not b.path or not b.lang or not getattr(self, 'lsp', None):
            return None
        c = self.lsp.client(b.lang, wait=wait)
        if c is not None:
            try:
                c.sync(b.path, b.text())
            except Exception:  # noqa: BLE001
                return None
        return c

    def apply_workspace_edit(self, edit):
        """Apply an LSP WorkspaceEdit to open buffers (undoable) and files on disk; returns #files."""
        from .lsp import workspace_edit_changes, apply_text_edits
        changes = workspace_edit_changes(edit)
        bufs = {b.path: b for b in self.buffers}
        for path, edits in changes.items():
            path = os.path.realpath(path)
            b = bufs.get(path)
            if b is not None:
                b.snapshot('edit')
                b.lines = apply_text_edits(list(b.lines), edits)
                b.changed(0)
                b.clamp()
            else:
                try:
                    with open(path, encoding='utf-8', newline='') as f:
                        text = f.read()
                    self.history.record(path, text, 'before rename')
                    lines = apply_text_edits(text.split('\n'), edits)
                    with open(path, 'w', encoding='utf-8', newline='') as f:
                        f.write('\n'.join(lines))
                except OSError as e:
                    self.status('Cannot edit %s: %s' % (path, e), error=True)
        return len(changes)

    def quick_doc(self):
        """Ctrl+Q: documentation of the symbol at the caret (language server, or the IDE's own index for Java)."""
        b = self.buf
        if not b or not b.lang:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        name = b.lines[b.row][s:e]
        text = ''
        c = self.lsp_for(b, wait=3)
        if c is not None:
            try:
                text = c.hover(b.path, b.row, b.col)
            except Exception as ex:  # noqa: BLE001
                text = ''
                self.status('Documentation: %s' % ex, error=True)
        if not text and b.is_java and self.intel:
            text = self.java_doc(b, name)
        if not text:
            self.status('No documentation for %s' % (name or 'this place'))
            return
        lines = []
        for para in text.replace('\r', '').split('\n'):
            while len(para) > 92:
                cut = para.rfind(' ', 0, 92)
                cut = cut if cut > 30 else 92
                lines.append(para[:cut])
                para = para[cut:].lstrip()
            lines.append(para)
        self.popups.append(TextViewer('Documentation — %s' % name, lines, width=100))

    def java_doc(self, b, name):
        """Signature + Javadoc for project symbols, signature + owner for JDK members."""
        try:
            res = self.intel.find_declaration(b, b.row, b.col)
        except Exception:  # noqa: BLE001
            res = None
        if isinstance(res, tuple):
            path, row, col = res
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    lines = f.read().split('\n')
            except OSError:
                return ''
            sig = lines[row].strip()
            doc = []
            r = row - 1
            while r >= 0 and lines[r].strip().startswith('@'):
                r -= 1
            if r >= 0 and lines[r].strip().endswith('*/'):
                while r >= 0:
                    doc.insert(0, lines[r].strip().lstrip('/*').rstrip('*/').strip())
                    if lines[r].strip().startswith('/**') or lines[r].strip().startswith('/*'):
                        break
                    r -= 1
            elif r >= 0 and lines[r].strip().startswith('///'):
                while r >= 0 and lines[r].strip().startswith('///'):
                    doc.insert(0, lines[r].strip()[3:].strip())
                    r -= 1
            return '%s\n%s:%d\n\n%s' % (sig, rel(path, self.project.root), row + 1, '\n'.join(d for d in doc if d))
        return res or ''

    def parameter_info(self):
        """Ctrl+P: signatures of the call around the caret."""
        b = self.buf
        if not b or not b.lang:
            return
        sigs, active = [], 0
        c = self.lsp_for(b, wait=3)
        if c is not None:
            try:
                res = c.signature_help(b.path, b.row, b.col)
                if res:
                    sigs = [s.get('label', '') for s in res['signatures']]
                    active = res.get('activeSignature', 0) or 0
            except Exception:  # noqa: BLE001
                sigs = []
        if not sigs and b.is_java and self.intel:
            line = b.lines[b.row][:b.col]
            depth, i = 0, len(line) - 1
            while i >= 0:
                if line[i] == ')':
                    depth += 1
                elif line[i] == '(':
                    if depth == 0:
                        break
                    depth -= 1
                i -= 1
            if i > 0:
                m = re.search(r'([\w$]+)\s*$', line[:i])
                if m:
                    name = m.group(1)
                    info = self.intel.file_context(b)
                    cleaned = info.cleaned
                    off = info.offset(b.row, i)
                    start = backward_expr(cleaned, info.offset(b.row, m.start(1)) - 1) if m.start(1) > 0 and line[m.start(1) - 1] == '.' else None
                    try:
                        if start is not None:
                            t = self.intel.expr_type(cleaned[start:info.offset(b.row, m.start(1)) - 1], cleaned, off, info)
                        else:
                            cls = info.type_at(off)
                            t = self.intel._type_ref(cls, info) if cls else None
                        if t is not None:
                            sigs = ['%s(%s)' % (mm.name, mm.params) for mm in self.intel.members(t)
                                    if mm.kind == 'method' and mm.name == name]
                            if name[:1].isupper():
                                sigs += ['new %s(…)' % name]
                    except Exception:  # noqa: BLE001
                        sigs = []
        if not sigs:
            self.status('No parameter information here')
            return
        items = [ListItem(s, '', None, 'method' if i != active else 'run') for i, s in enumerate(sigs[:30])]
        self.popups.append(ListPopup('Parameter info', items, lambda it: None, filterable=False,
                                     anchor=self.caret_anchor(), width=min(100, max(40, max(len(s) for s in sigs) + 8))))

    def rebuild_problems(self):
        items = []
        root = self.project.root if self.project else ''
        for path in sorted(self.diagnostics, key=lambda p: (not any(d.is_error for d in self.diagnostics[p]), p)):
            ds = sorted(self.diagnostics[path], key=lambda d: (not d.is_error, d.row, d.col))
            ne = sum(1 for d in ds if d.is_error)
            items.append(([(os.path.basename(path), 'bright', 'b'), ('  %s' % os.path.dirname(rel(path, root)), 'dim', ''),
                           ('  %d problem%s' % (len(ds), '' if len(ds) == 1 else 's'), 'red' if ne else 'warning', '')],
                          (path, ds[0].row, ds[0].col) if ds else None))
            for d in ds:
                items.append(([('  %s ' % ('●' if d.is_error else '▲'), 'red' if d.is_error else 'warning', ''),
                               (d.first_line(), 'fg', ''), ('  :%d' % (d.row + 1), 'dim', '')], (path, d.row, d.col)))
        self.lists['Problems'] = items

    def scan_todos(self):
        items = []
        if not self.project:
            return
        bufs = {b.path: b for b in self.buffers}
        rx = re.compile(r'//.*?\b(TODO|FIXME)\b(.*)|/?\*.*?\b(TODO|FIXME)\b(.*)')
        for f in self.project.java_files():
            lines = bufs[f].lines if f in bufs else (open(f, encoding='utf-8', errors='replace').read().split('\n'))
            for i, l in enumerate(lines):
                m = rx.search(l)
                if m:
                    tag = m.group(1) or m.group(3)
                    text = (m.group(2) or m.group(4) or '').strip(' :*/')
                    items.append(([(tag + ' ', 'todo', 'b'), (text, 'fg', ''), ('  %s:%d' % (rel(f, self.project.root), i + 1), 'dim', '')],
                                  (f, i, l.find(tag))))
        self.lists['TODO'] = items

    # ================================================================ build & run
    def action_build(self, then=None):
        if not self.project or self.build_running:
            return
        from . import buildsys
        bs = buildsys.detect(self.project.root)
        b = self.buf
        if not then and ((b and b.lang == 'rust') or (not b and self.project.config.get('lang') == 'rust')):
            self.build_rust_project()
            return
        if bs and not (then and b and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin')):
            self.tool_build(bs, then)
            return
        self.save_all(quiet=True)
        self.build_running = True
        self.status('Building…')
        t0 = time.time()

        def done(ok, diags, ms, err):
            self.build_running = False
            items = []
            root = self.project.root
            nerr = sum(1 for d in diags if d.is_error)
            nwarn = len(diags) - nerr
            if ok:
                items.append(([('✓ ', 'green', 'b'), ('Build completed successfully in %.1f s' % (ms / 1000.0), 'fg', ''),
                               ('  (%d warning%s)' % (nwarn, '' if nwarn == 1 else 's') if nwarn else '', 'warning', '')], None))
            else:
                items.append(([('✖ ', 'red', 'b'), ('Build failed: ' + (err or '%d error%s' % (nerr, '' if nerr == 1 else 's')), 'red', '')], None))
            for d in sorted(diags, key=lambda d: (not d.is_error, d.path, d.row)):
                items.append(([('  %s ' % ('●' if d.is_error else '▲'), 'red' if d.is_error else 'warning', ''),
                               ('%s:%d:%d  ' % (rel(d.path, root), d.row + 1, d.col + 1), 'link', 'u'),
                               (d.first_line(), 'fg', '')], (d.path, d.row, d.col)))
                for extra in d.message.split('\n')[1:]:
                    items.append(([('      ' + extra.strip(), 'dim', '')], (d.path, d.row, d.col)))
            self.lists['Build'] = items
            self.list_sel['Build'] = 1 if len(items) > 1 and not ok else 0
            if ok:
                self.status('Build completed successfully in %.1f s' % (ms / 1000.0))
                if then:
                    then()
            else:
                self.status('Build failed: %s' % (err or '%d error(s)' % nerr), error=True)
                self.show_bottom('Build', focus=False)
                if diags:
                    by = {}
                    for d in diags:
                        by.setdefault(d.path, []).append(d)
                    for p, ds in by.items():
                        self.diagnostics[p] = ds
                    for b in self.buffers:
                        if b.path in by:
                            b.diags = by[b.path]
                    self.rebuild_problems()
            self.project.invalidate_tree()
        self.builder.build(done)

    # ---------------------------------------------------------------- build tools & tests
    def stream_commands(self, title, commands, cwd, on_done, console_attr='build_console'):
        """Run commands one after another in the background, streaming output into a console."""
        import threading as _th
        from .javatools import Console
        console = Console()
        setattr(self, console_attr, console)
        console.write('%s\n' % title, 'sys')

        def work():
            import time as _t
            t0 = _t.time()
            rc, output = 0, []
            for cmd in commands:
                console.write('$ %s\n' % ' '.join(shlex.quote(c) for c in cmd), 'sys')
                try:
                    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                except OSError as e:
                    console.write('%s\n' % e, 'err')
                    rc = 127
                    break
                for raw in p.stdout:
                    line = raw.decode('utf-8', 'replace')
                    output.append(line)
                    console.write(line, 'err' if re.search(r'\b(ERROR|error|FAILED|FAILURE)\b', line) else 'out')
                    self.wake()
                rc = p.wait()
                if rc != 0:
                    break
            ms = int((_t.time() - t0) * 1000)
            console.write('\n%s in %.1f s (exit code %d)\n' % ('Finished' if rc == 0 else 'Failed', ms / 1000.0, rc),
                          'sys' if rc == 0 else 'err')
            self.post(lambda: on_done(rc, ''.join(output), ms))
        _th.Thread(target=work, daemon=True).start()

    def build_rust_project(self):
        """Ctrl+F9 in Rust: cargo build (all targets) inside a Cargo package, else compile the current file."""
        from .languages import cargo, cargo_root, has_main, INSTALL
        b = self.buf
        cr = cargo_root(b.path if b and b.path else self.project.root, self.project.root)
        if cr:
            cg = cargo()
            if not cg:
                self.status('cargo not found: %s' % INSTALL['rust'], error=True)
                return
            self.build_tool_view = False
            rc = {'name': 'cargo build', 'lang': 'rust', 'file': os.path.relpath(os.path.join(cr, 'src', 'main.rs'), self.project.root)}
            self.build_rust(rc) if os.path.exists(os.path.join(cr, 'src', 'main.rs')) else self.tool_cargo(['build', '--all-targets'], cr)
            return
        if b and b.lang == 'rust' and has_main(b.text(), 'rust'):
            self.build_rust(self.project.ensure_file_config(b.path, 'rust'))
        else:
            self.status('Nothing to build: open a Rust file with fn main() or a Cargo package')

    def tool_cargo(self, args, cwd):
        from .languages import cargo
        self.build_tool_view = True
        self.show_bottom('Build', focus=False)
        self.stream_commands('cargo ' + ' '.join(args), [[cargo()] + args + ['--color=never']], cwd,
                             lambda rc, out, ms: self.status('cargo %s: %s' % (args[0], 'ok' if rc == 0 else 'failed'), error=rc != 0))

    def tool_build(self, bs, then=None):
        from . import buildsys
        from .languages import parse_gcc_output
        from .javatools import Diagnostic
        cmds = buildsys.build_commands(bs, self.project.root)
        if not cmds:
            self.status('%s is not installed: %s' % (bs, buildsys.INSTALL.get(bs, '')), error=True)
            return
        self.save_all(quiet=True)
        self.build_running = True
        self.build_tool_view = True
        self.status('Building with %s…' % bs)
        self.show_bottom('Build', focus=False)

        def done(rc, output, ms):
            self.build_running = False
            diags = []
            for m in re.finditer(r'\[(?:ERROR|WARNING)\]\s+(/[^:\s]+\.java|[A-Za-z]:\\[^:]+\.java):\[(\d+),(\d+)\]\s*(.*)', output):
                diags.append(Diagnostic('ERROR' if 'ERROR' in m.group(0)[:9] else 'WARNING', os.path.realpath(m.group(1)),
                                        int(m.group(2)) - 1, int(m.group(3)) - 1, 1, m.group(4)))
            for m in re.finditer(r'^(.+\.java):(\d+): (error|warning): (.*)$', output, re.M):
                diags.append(Diagnostic('ERROR' if m.group(3) == 'error' else 'WARNING', os.path.realpath(m.group(1)),
                                        int(m.group(2)) - 1, 0, 1, m.group(4)))
            diags += [Diagnostic(sev, p, r, c, 1, msg) for p, r, c, sev, msg in parse_gcc_output(output)]
            if diags:
                by = {}
                for d in diags:
                    by.setdefault(d.path, []).append(d)
                self.diagnostics.update(by)
                for b in self.buffers:
                    if b.path in by:
                        b.diags = by[b.path]
                self.rebuild_problems()
            self.project.invalidate_tree()
            if rc != 0:
                self.status('%s build failed (exit code %d)' % (bs, rc), error=True)
                return
            self.status('%s build finished in %.1f s' % (bs, ms / 1000.0))
            if bs in ('maven', 'gradle'):
                self.load_tool_classpath(bs, then)
            elif then:
                then()
        self.stream_commands('Build: %s' % bs, cmds, self.project.root, done)

    def load_tool_classpath(self, bs, then=None):
        from . import buildsys
        cmd = buildsys.classpath_commands(bs, self.project.root)
        if not cmd:
            if then:
                then()
            return

        def done(rc, output, ms):
            cp = buildsys.parse_classpath(bs, self.project.root, output)
            if cp:
                self.project.extra_cp = cp
                if bs == 'maven':
                    self.project.out_dir_override = os.path.join(self.project.root, 'target', 'classes')
                if self.analyzer:
                    self.analyzer.schedule(0.2)
            if then:
                then()
        self.stream_commands('Classpath: %s' % bs, [cmd], self.project.root, done, console_attr='cp_console')

    def run_tests(self, selector=None, lang=None):
        from . import buildsys
        from .languages import python_exe
        p = self.project
        b = self.buf
        fw = buildsys.detect_tests(p, lang or (b.lang if b else None))
        sels = selector if isinstance(selector, list) else ([selector] if selector else [])
        test_cov = getattr(self, '_tests_coverage', False)
        self._tests_coverage = False
        if not fw:
            self.status('No tests found (JUnit tests in src/test/java, test_*.py for pytest, or a CMake project)')
            return
        self.save_all(quiet=True)
        root = p.root
        reports = []
        cmds = None
        if fw == 'maven':
            exe = buildsys.tool('maven', root)
            cmds = [[exe, '-B', 'test'] + (['-Dtest=' + ','.join(sels), '-DfailIfNoTests=false', '-Dsurefire.failIfNoSpecifiedTests=false'] if sels else [])] if exe else None
            reports = lambda: glob_reports(os.path.join(root, 'target', 'surefire-reports', 'TEST-*.xml'))
        elif fw == 'gradle':
            exe = buildsys.tool('gradle', root)
            cmds = [[exe, '--console=plain', 'test'] + [a for s_ in sels for a in ('--tests', s_.replace('#', '.'))]] if exe else None
            reports = lambda: glob_reports(os.path.join(root, 'build', 'test-results', '**', '*.xml'))
        elif fw == 'pytest':
            py = python_exe()
            out = os.path.join(root, 'out', 'pytest.xml')
            os.makedirs(os.path.dirname(out), exist_ok=True)
            sel_args = sels if all(os.sep in s_ or '::' in s_ for s_ in sels) else (['-k', ' or '.join(sels)] if sels else [])
            cov_out = os.path.join(root, 'out', 'coverage', 'pytest.json')
            if test_cov:
                from .coverage import PY_HELPER
                os.makedirs(os.path.dirname(cov_out), exist_ok=True)
                if os.path.exists(cov_out):
                    os.remove(cov_out)
                self._pending_test_cov = cov_out
            pre = [py, '-u', PY_HELPER, cov_out, root] if test_cov else [py]
            cmds = [pre + ['-m', 'pytest', '-q', '--junitxml=' + out] + sel_args] if py else None
            reports = lambda: [out] if os.path.exists(out) else []
        elif fw == 'ctest':
            ctest = shutil.which('ctest')
            out = os.path.join(root, 'out', 'ctest.xml')
            build = buildsys.build_commands('cmake', root) or []
            cmds = build + [[ctest, '--test-dir', os.path.join(root, 'out', 'cmake'), '--output-junit', out,
                             '--output-on-failure'] + (['-R', '|'.join(re.escape(s_) for s_ in sels)] if sels else [])] if ctest else None
            reports = lambda: [out] if os.path.exists(out) else []
        elif fw == 'cargo':
            from .languages import cargo, cargo_root
            cg = cargo()
            cr = cargo_root(b.path if b and b.path and b.lang == 'rust' else root, root) or root
            cmds = [[cg, 'test', '--color=never'] + (['--'] + sels if sels else [])] if cg else None
            reports = lambda: None
            root = cr
        elif fw == 'gotest':
            from .languages import go_exe
            go = go_exe()
            cmds = [[go, 'test', '-json', '-count=1'] + (['-run', '^(%s)$' % '|'.join(sels)] if sels else []) + ['./...']] if go else None
            reports = lambda: 'go'
        elif fw == 'nodetest':
            from .languages import node_exe
            from .langx import ts_runner
            node = node_exe()
            tsf = ts_runner(node)[1] if node and ts_runner(node) and ts_runner(node)[0] == 'node' else []
            cmds = [[node] + tsf + ['--test', '--test-reporter=tap'] + (['--test-name-pattern', '^(%s)$' % '|'.join(re.escape(s_) for s_ in sels)] if sels else [])] if node else None
            reports = lambda: 'node'
        elif fw == 'junit':
            jar = buildsys.junit_console_jar(p)
            if not jar:
                self.status('JUnit 5 console launcher not found: put junit-platform-console-standalone.jar into lib/ '
                            '(or: sudo apt install junit5)', error=True)
                return
            test_files = [f for f in p.walk_files(None, ('.java',)) if os.sep + 'test' + os.sep in f or f.endswith('Test.java')]
            out_test = os.path.join(root, 'out', 'test')
            rep = os.path.join(root, 'out', 'test-reports')
            cp = os.pathsep.join([p.out_dir, out_test, jar] + p.libs() + ([p.extra_cp] if p.extra_cp else []))
            from .javatools import javac_cmd, java_bin
            cmds = [javac_cmd() + ['-encoding', 'UTF-8', '-g', '-d', out_test, '-cp', cp] + p.processor_flags() + test_files,
                    [java_bin(), '-jar', jar, '--class-path', cp, '--reports-dir', rep, '--disable-banner',
                     '--details=tree'] + ([a for s_ in sels for a in ('--select-method', s_)] if sels else ['--scan-class-path'])]
            reports = lambda: glob_reports(os.path.join(rep, '*.xml'))
            for f in glob_reports(os.path.join(rep, '*.xml')):
                os.remove(f)
        if not cmds:
            self.status('Test tool for %s is not installed' % fw, error=True)
            return
        self.test_framework = fw
        self.status('Running tests (%s)…' % fw)
        self.show_bottom('Tests', focus=False)
        self.lists['Tests'] = [([('⠿ running %s…' % fw, 'accent', '')], None)]

        def start():
            self.stream_commands('Tests: %s' % fw, cmds, root, lambda rc, out, ms: self.tests_done(rc, out, ms, reports()),
                                 console_attr='test_console')
        if fw == 'junit':
            self.action_build(then=start)
        else:
            start()

    def tests_done(self, rc, output, ms, report_paths):
        from . import buildsys
        if report_paths == 'go':
            from .languages import parse_go_test_json
            results = parse_go_test_json(output)
        elif report_paths == 'node':
            from .languages import parse_node_tap
            results = parse_node_tap(output)
        elif report_paths is None:
            from .languages import parse_cargo_test
            results = parse_cargo_test(output)
        else:
            results = buildsys.parse_junit_xml(report_paths)
        self.test_results = results
        passed = sum(1 for r in results if r[2] == 'passed')
        failed = sum(1 for r in results if r[2] == 'failed')
        skipped = sum(1 for r in results if r[2] == 'skipped')
        rows = []
        if not results:
            rows.append(([('No test results (exit code %d) — see the output with o' % rc, 'red' if rc else 'dim', '')], None))
        else:
            ok = failed == 0
            rows.append(([('✓ ' if ok else '✗ ', 'green' if ok else 'red', 'b'),
                          ('%d passed' % passed, 'green', ''), (', %d failed' % failed if failed else '', 'red', 'b'),
                          (', %d skipped' % skipped if skipped else '', 'dim', ''), ('   %.1f s   Enter: go to test · Space: details · o: output · R: rerun' % (ms / 1000.0), 'dim', '')], None))
        cov_out = getattr(self, '_pending_test_cov', None)
        if cov_out:
            self._pending_test_cov = None
            from . import coverage as _cov
            data = _cov.python_results(cov_out, [f for f in self.project.walk_files(None, ('.py',), limit=2000)
                                                  if not os.path.basename(f).startswith('test_') and '/tests/' not in f.replace(os.sep, '/')])
            if data:
                self.post(lambda: self.set_coverage(data, 'tests'))
        suite = None
        for i, (cls, name, status, t, msg, details, file) in enumerate(sorted(results, key=lambda r: (r[0], r[2] != 'failed'))):
            if cls != suite:
                suite = cls
                rows.append(([('▾ ', 'dim', ''), (cls or '(tests)', 'bright', 'b')], None))
            icon, col = {'passed': ('✓', 'green'), 'failed': ('✗', 'red'), 'skipped': ('○', 'dim')}[status]
            rows.append(([('   %s ' % icon, col, 'b'), (name, 'fg' if status != 'failed' else 'red', ''),
                          ('  %.0f ms' % (t * 1000), 'dim', ''), ('  ' + msg.split('\n')[0][:120] if msg else '', 'dim', 'i')],
                         ('test', cls, name, status, msg, details)))
        self.lists['Tests'] = rows
        self.list_sel['Tests'] = next((i for i, r in enumerate(rows) if r[1] and r[1][3] == 'failed'), 0)
        self.status('Tests: %d passed, %d failed%s' % (passed, failed, ', %d skipped' % skipped if skipped else ''),
                    error=failed > 0 or (rc != 0 and not results))
        self.show_bottom('Tests', focus=False)

    def test_open(self, target, details=False):
        _, cls, name, status, msg, det = target
        if details or (status == 'failed' and details is None):
            lines = [cls + '.' + name, ''] + (msg or '').split('\n') + [''] + (det or '').split('\n')
            self.popups.append(TextViewer('Test %s — %s' % (status, name), lines, width=110))
            return
        simple = cls.rsplit('.', 1)[-1] if cls else ''
        pats = [re.compile(r'\b(?:void|def)\s+%s\s*\(' % re.escape(name.split('(')[0].split('[')[0]))]
        cands = [f for f in self.project.walk_files(None, ('.java', '.py', '.cpp', '.c', '.rs'), limit=5000)
                 if not simple or os.path.splitext(os.path.basename(f))[0] in (simple, simple.split('$')[0]) or f.endswith(('.py', '.rs'))]
        if any(f.endswith('.rs') for f in cands):
            pats.insert(0, re.compile(r'\bfn\s+%s\s*\(' % re.escape(name)))
        for f in cands:
            for i, l in enumerate(read_lines(f)):
                if any(p.search(l) for p in pats):
                    self.open_file(f, i, l.find(name.split('(')[0]))
                    return
        self.status('Cannot find the source of %s' % name)

    def tests_key(self, k):
        items = self.lists.get('Tests', [])
        sel = self.list_sel.get('Tests', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'R':
            self.run_tests()
        elif k == 'o':
            self.show_test_output = not getattr(self, 'show_test_output', False)
        elif target and target[0] == 'test' and k in ('Enter', ' '):
            self.test_open(target, details=(k == ' '))
        else:
            return False
        return True

    def run_test_at(self, b, row):
        """Gutter ▶ on a test: run just that test."""
        from . import buildsys
        line = b.lines[row]
        if b.lang == 'go':
            m = re.match(r'\s*func\s+(Test\w*)', line)
            if m:
                self.run_tests(selector=m.group(1), lang='go')
            return
        if b.lang in ('javascript', 'typescript'):
            m = re.match(r"\s*(?:test|it)\s*\(\s*(['\"`])(.*?)\1", line)
            if m:
                self.run_tests(selector=m.group(2), lang=b.lang)
            return
        if b.lang == 'rust':
            for r in range(row, min(row + 6, len(b.lines))):
                m = re.search(r'\bfn\s+(\w+)', b.lines[r])
                if m:
                    self.run_tests(selector=m.group(1), lang='rust')
                    return
            return
        if b.lang == 'python':
            m = re.match(r'\s*def\s+(test\w*)', line)
            if m:
                cls = None
                for r in range(row - 1, -1, -1):
                    cm = re.match(r'class\s+(\w+)', b.lines[r])
                    if cm:
                        cls = cm.group(1)
                        break
                    if b.lines[r] and not b.lines[r][0].isspace():
                        break
                sel = b.path + ('::' + cls if cls else '') + '::' + m.group(1)
                self.run_tests(selector=sel, lang='python')
            return
        m = None
        for r in range(row, min(row + 4, len(b.lines))):
            m = re.search(r'\bvoid\s+(\w+)\s*\(', b.lines[r])
            if m:
                break
        if m:
            info = javaparse.parse(b.text(), class_name(b.path))
            cls = (info.package + '.' if info.package else '') + class_name(b.path)
            fw = buildsys.detect_tests(self.project, 'java')
            self.run_tests(selector=('%s#%s' % (cls, m.group(1))) if fw != 'gradle' else '%s.%s' % (cls, m.group(1)), lang='java')

    def action_clean(self):
        out = os.path.join(self.project.root, 'out')
        if os.path.isdir(out):
            shutil.rmtree(out, ignore_errors=True)
        self.project.invalidate_tree()
        self.status('Removed out/')

    def current_file_main(self):
        b = self.buf
        if not b or not b.is_java:
            return None
        info = javaparse.parse(b.text(), class_name(b.path))
        off = info.offset(b.row, b.col)
        t = info.type_at(off)
        cands = []
        while t is not None:
            if is_runnable(t):
                cands.append(t)
            t = t.outer
        if not cands:
            cands = [t for t in info.all_types() if is_runnable(t)]
        if not cands:
            return None
        t = cands[0]
        return (info.package + '.' if info.package else '') + t.binary

    def action_run(self, debug=False):
        if not self.project:
            return
        from .languages import has_main
        b = self.buf
        if b and b.path and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin') and (b.lang in ('python', 'javascript', 'typescript') or has_main(b.text(), b.lang)):
            self.run_config_now(self.project.ensure_file_config(b.path, b.lang), debug=debug)
            return
        if b and b.path and b.lang == 'rust':
            from .languages import cargo_root
            cr = cargo_root(b.path, self.project.root)
            main_rs = os.path.join(cr, 'src', 'main.rs') if cr else None
            if main_rs and os.path.exists(main_rs):
                self.run_config_now(self.project.ensure_file_config(main_rs, 'rust'), debug=debug)
                return
        self.refresh_index(force=True)
        main = self.current_file_main()
        rc = None
        if main:
            rc = self.project.ensure_run_config(main)
        else:
            rc = self.project.run_config()
            if rc is None:
                mains = self.project.main_classes()
                if len(mains) == 1:
                    rc = self.project.ensure_run_config(mains[0][0])
                elif mains or self.project.runnable_files(limit=1):
                    self.choose_run_config(debug=debug)
                    return
                else:
                    self.status('Nothing to run: open a file with main() (Java/C/C++) or a Python script', error=True)
                    return
        self.run_config_now(rc, debug=debug)

    def run_type_from_gutter(self, tp):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        main = (info.package + '.' if info.package else '') + tp.binary
        self.run_config_now(self.project.ensure_run_config(main))

    def choose_run_config(self, debug=False):
        from .languages import LANG_NAMES
        self.refresh_index(force=True)
        items = []
        names = set()
        for rc in self.project.config['run_configs']:
            target = rc.get('main') or rc.get('file', '')
            names.add(target)
            items.append(ListItem(rc['name'], '%s · %s' % (LANG_NAMES.get(rc.get('lang', 'java')), target), ('rc', rc['name']), 'run'))
        for binary, f, t in self.project.main_classes():
            if binary not in names:
                items.append(ListItem(binary.rsplit('.', 1)[-1], 'Java · ' + binary, ('main', binary), 'run'))
        for f, lang in self.project.runnable_files():
            if rel(f, self.project.root) not in names:
                items.append(ListItem(os.path.basename(f), '%s · %s' % (LANG_NAMES[lang], rel(f, self.project.root)), ('file', (f, lang)), 'run'))
        items.append(ListItem('Edit Configurations…', '', ('edit', None), 'action'))

        def pick(it):
            kind, v = it.value
            if kind == 'edit':
                self.edit_configurations()
                return
            if kind == 'rc':
                rc = self.project.run_config(v)
            elif kind == 'file':
                rc = self.project.ensure_file_config(*v)
            else:
                rc = self.project.ensure_run_config(v)
            self.project.config['selected'] = rc['name']
            self.project.save_config()
            self.run_config_now(rc, debug=debug)
        self.popups.append(ListPopup('Debug' if debug else 'Run', items, pick, width=80))

    def edit_configurations(self):
        rc = self.project.run_config()
        if rc is None:
            mains = self.project.main_classes()
            if not mains:
                self.status('No runnable classes yet')
                return
            rc = self.project.ensure_run_config(mains[0][0])

        def ok(vals):
            name, main, args, vm = [v.strip() for v in vals]
            try:
                shlex.split(args)
                shlex.split(vm)
            except ValueError as e:
                return 'Bad quoting: %s' % e
            if not name or not main:
                return 'Name and main class are required'
            rc.update(name=name, main=main, args=args, vm=vm)
            self.project.config['selected'] = name
            self.project.save_config()
            self.status('Saved run configuration "%s"' % name)
        self.popups.append(InputDialog('Run/Debug Configuration', [
            Field('Name:', rc['name']), Field('Main class:', rc['main']),
            Field('Program arguments:', rc.get('args', '')), Field('VM options:', rc.get('vm', ''))], ok, width=70,
            hint='Working directory: project root. Classpath: out/production, resources, *.jar in project root and lib/'))

    def run_config_now(self, rc, debug=False):
        if self.run_session and self.run_session.alive:
            self.run_session.stop()
        if getattr(self, 'debug', None) and self.debug.active:
            self.debug.stop()
        self.last_run_config = rc['name']
        lang = rc.get('lang', 'java')
        then = (lambda: self.start_debug(rc)) if debug else (lambda: self.start_run(rc))
        if lang == 'java':
            self.action_build(then=then)
        elif lang in ('c', 'cpp'):
            self.build_c(rc, then)
        elif lang == 'rust':
            self.build_rust(rc, then)
        else:
            self.save_all(quiet=True)
            then()

    def rc_file(self, rc):
        return os.path.join(self.project.root, rc['file'])

    def c_exe_path(self, rc):
        from .osdep import EXE
        stem = os.path.splitext(os.path.basename(rc['file']))[0]
        return os.path.join(self.project.root, 'out', 'build', stem + EXE)

    def build_c(self, rc, then=None):
        """Compile a C/C++ program (main file + helper sources from its folder) with debug info."""
        from .languages import c_build_command, parse_gcc_output, INSTALL, LANG_NAMES
        import threading
        lang = rc['lang']
        src = self.rc_file(rc)
        exe = self.c_exe_path(rc)
        cmd = c_build_command(src, lang, exe, self.project.config)
        if cmd is None:
            self.status('No %s compiler found. Install it: %s' % (LANG_NAMES[lang], INSTALL[lang]), error=True)
            return
        if self.build_running:
            return
        self.save_all(quiet=True)
        self.build_running = True
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        self.status('Compiling %s…' % os.path.basename(src))
        project = self.project

        def work():
            import time as _t
            t0 = _t.time()
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, cwd=os.path.dirname(src), timeout=300)
                out, ok = r.stderr + r.stdout, r.returncode == 0
            except (OSError, subprocess.TimeoutExpired) as e:
                out, ok = str(e), False
            ms = int((_t.time() - t0) * 1000)
            self.post(lambda: project is self.project and self.c_build_done(ok, out, ms, cmd, then))
        threading.Thread(target=work, daemon=True).start()

    def c_build_done(self, ok, output, ms, cmd, then, diags=None):
        from .languages import parse_gcc_output
        from .javatools import Diagnostic
        self.build_running = False
        root = self.project.root
        if diags is None:
            diags = [Diagnostic(sev, p, row, col, 1, msg) for p, row, col, sev, msg in parse_gcc_output(output)]
        nerr = sum(1 for d in diags if d.is_error)
        items = [([('$ ', 'dim', ''), (' '.join(shlex.quote(c) for c in cmd), 'dim', '')], None)]
        if ok:
            items.append(([('✓ ', 'green', 'b'), ('Compiled in %.1f s' % (ms / 1000.0), 'fg', ''),
                           ('  (%d warning%s)' % (len(diags), '' if len(diags) == 1 else 's') if diags else '', 'warning', '')], None))
        else:
            items.append(([('✖ ', 'red', 'b'), ('Compilation failed: %d error%s' % (nerr, '' if nerr == 1 else 's'), 'red', '')], None))
        for d in diags:
            items.append(([('  %s ' % ('●' if d.is_error else '▲'), 'red' if d.is_error else 'warning', ''),
                           ('%s:%d:%d  ' % (rel(d.path, root), d.row + 1, d.col + 1), 'link', 'u'), (d.message, 'fg', '')],
                          (d.path, d.row, d.col)))
        if not ok and not diags:
            for line in output.strip().splitlines()[-12:]:
                items.append(([('  ' + line, 'red', '')], None))
        self.lists['Build'] = items
        self.project.invalidate_tree()
        if ok:
            self.status('Compiled in %.1f s' % (ms / 1000.0))
            if then:
                then()
        else:
            self.status('Compilation failed: %d error(s)' % nerr, error=True)
            self.list_sel['Build'] = 2 if len(items) > 2 else 0
            self.show_bottom('Build', focus=False)

    def rust_exe_path(self, rc):
        from .osdep import EXE
        from .languages import cargo_root, cargo_bin_for
        src = self.rc_file(rc)
        known = getattr(self, 'rust_exes', {}).get(rc['file'])
        if known and os.path.exists(known):
            return known
        cr = cargo_root(src, self.project.root)
        if cr:
            name = cargo_bin_for(cr, src) or 'main'
            return os.path.join(cr, 'target', 'debug', name + EXE)
        return os.path.join(self.project.root, 'out', 'build', os.path.splitext(os.path.basename(src))[0] + EXE)

    def rust_build_cmd(self, rc):
        """(argv, cwd, kind) for building a Rust configuration: cargo inside a Cargo package, rustc otherwise."""
        from .languages import cargo, cargo_root, cargo_bin_for, rustc_build_command
        src = self.rc_file(rc)
        cr = cargo_root(src, self.project.root)
        if cr:
            cg = cargo()
            if not cg:
                return None, None, None
            name = cargo_bin_for(cr, src)
            rel_src = os.path.relpath(src, cr).replace(os.sep, '/')
            target = ['--example', os.path.splitext(os.path.basename(src))[0]] if rel_src.startswith('examples/') else \
                (['--bin', name] if name else [])
            return [cg, 'build', '--message-format=json'] + target, cr, 'cargo'
        exe = self.rust_exe_path(rc)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        return rustc_build_command(src, exe, self.project.config), os.path.dirname(src), 'rustc'

    def build_rust(self, rc, then=None):
        from .languages import parse_rust_short, parse_cargo_json, INSTALL
        from .javatools import Diagnostic
        import threading
        cmd, cwd, kind = self.rust_build_cmd(rc)
        if cmd is None:
            self.status('Rust toolchain not found. Install it: %s (or rustup.rs)' % INSTALL['rust'], error=True)
            return
        if self.build_running:
            return
        self.save_all(quiet=True)
        self.build_running = True
        self.status('Compiling %s with %s…' % (rc['file'], kind))
        project = self.project
        env = dict(os.environ, CARGO_TERM_COLOR='never')

        def work():
            import time as _t
            t0 = _t.time()
            try:
                r = subprocess.run(cmd, capture_output=True, cwd=cwd, timeout=1800, env=env)
                out = r.stdout.decode('utf-8', 'replace')
                err = r.stderr.decode('utf-8', 'replace')
                ok = r.returncode == 0
            except (OSError, subprocess.TimeoutExpired) as e:
                out, err, ok = '', str(e), False
            if kind == 'cargo':
                raw, exes = parse_cargo_json(out, cwd)
                diags = [Diagnostic(sev, p, row, col, ln, msg) for p, row, col, ln, sev, msg, _ in raw]
                if exes:
                    self.rust_exes = getattr(self, 'rust_exes', {})
                    self.rust_exes[rc['file']] = exes[-1][1]
                shown = err if not ok and not diags else ''
                shown = '\n'.join(l for l in shown.splitlines() if not l.strip().startswith(('Compiling', 'Finished', 'Blocking')))
            else:
                diags = [Diagnostic(sev, p, row, col, 1, msg) for p, row, col, sev, msg in parse_rust_short(err, cwd)]
                shown = err
            ms = int((_t.time() - t0) * 1000)
            self.post(lambda: project is self.project and self.c_build_done(ok, shown, ms, cmd, then, diags=diags))
        threading.Thread(target=work, daemon=True).start()

    def program_command(self, rc):
        """(argv, cwd, env) to run a C/C++/Python configuration."""
        from .languages import python_exe, INSTALL
        args = shlex.split(rc.get('args', ''))
        vm = shlex.split(rc.get('vm', ''))
        src = self.rc_file(rc)
        env = dict(os.environ)
        if rc['lang'] == 'python':
            py = python_exe()
            if not py:
                raise RuntimeError('python3 not found: ' + INSTALL['python'])
            env['PYTHONUNBUFFERED'] = '1'
            env['PYTHONIOENCODING'] = 'utf-8'
            paths = [self.project.root] + [r for r in self.project.source_roots() if r != self.project.root]
            env['PYTHONPATH'] = os.pathsep.join(paths + ([env['PYTHONPATH']] if env.get('PYTHONPATH') else []))
            return [py, '-u'] + vm + [src] + args, self.rc_cwd(rc, os.path.dirname(src)), self.rc_env(rc, env)
        if rc['lang'] == 'rust':
            from .languages import cargo_root
            cr = cargo_root(src, self.project.root)
            env.setdefault('RUST_BACKTRACE', '1')
            return [self.rust_exe_path(rc)] + args, self.rc_cwd(rc, cr or os.path.dirname(src)), self.rc_env(rc, env)
        other = self.other_program_command(rc, src, args, vm, env) if hasattr(self, 'other_program_command') else None
        if other:
            return other
        return [self.c_exe_path(rc)] + args, self.rc_cwd(rc, os.path.dirname(src)), self.rc_env(rc, env)

    def start_run(self, rc):
        if self.debug and not self.debug.active:
            self.debug = None
        if rc.get('lang', 'java') != 'java':
            try:
                cmd, cwd, env = self.program_command(rc)
                vm = []
            except (RuntimeError, ValueError) as e:
                self.status(str(e), error=True)
                return
            from .javatools import Console
            self.run_console = Console()
            self.run_console.write(' '.join(shlex.quote(c) for c in cmd) + '\n', 'sys')
            self.run_input = ''
            self.run_scroll = 0

            def exited_other(sess):
                if sess is self.run_session:
                    self.status('Process finished with exit code %d' % sess.exit_code, error=sess.exit_code != 0)
            self.run_session = RunSession(self, cmd, cwd, self.run_console, exited_other, env=env)
            try:
                self.run_session.remote_ok = True
                self.run_session.start()
            except OSError as e:
                self.run_console.write('Cannot start: %s\n' % e, 'err')
                return
            self.show_bottom('Run', focus=True)
            self.status('Running %s' % rc['name'])
            return
        jb = java_bin()
        if not jb:
            self.status('java executable not found', error=True)
            return
        try:
            vm = shlex.split(rc.get('vm', ''))
            args = shlex.split(rc.get('args', ''))
        except ValueError as e:
            self.status('Bad run configuration: %s' % e, error=True)
            return
        cp = self.project.run_classpath()
        cmd = [jb] + vm + (['--enable-preview'] if self.project.preview else []) + \
            ['-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-Dstderr.encoding=UTF-8', '-cp', cp, rc['main']] + args
        from .javatools import Console
        self.run_console = Console()
        shown = ' '.join(shlex.quote(c) for c in cmd)
        self.run_console.write(shown + '\n', 'sys')
        self.run_input = ''
        self.run_scroll = 0

        def exited(sess):
            if sess is self.run_session:
                self.status('Process finished with exit code %d' % sess.exit_code, error=sess.exit_code != 0)
        self.run_session = RunSession(self, cmd, self.rc_cwd(rc, self.project.root), self.run_console, exited,
                                      env=self.rc_env(rc) if rc.get('env') else None)
        try:
            self.run_session.remote_ok = True
            self.run_session.start()
        except OSError as e:
            self.run_console.write('Cannot start: %s\n' % e, 'err')
            return
        self.show_bottom('Run', focus=True)
        self.status('Running %s' % rc['name'])

    def java_command(self, rc, debug=False):
        jb = java_bin()
        if not jb:
            raise RuntimeError('java executable not found')
        vm = shlex.split(rc.get('vm', ''))
        args = shlex.split(rc.get('args', ''))
        agent = ['-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0'] if debug else []
        cmd = [jb] + agent + vm + (['--enable-preview'] if self.project.preview else []) + \
            ['-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-Dstderr.encoding=UTF-8',
             '-cp', self.project.run_classpath(), rc['main']] + args
        return cmd, self.rc_cwd(rc, self.project.root), (self.rc_env(rc) if rc.get('env') else None)

    def action_stop(self):
        if self.debug and self.debug.active:
            self.debug.stop()
            self.status('Stopping the debugged program…')
        elif self.run_session and self.run_session.alive:
            self.run_session.stop()
            self.status('Stopping…')
        else:
            self.status('Nothing is running')

    # ================================================================ debugger
    def action_debug(self):
        self.karel_trace = False
        self.action_run(debug=True)

    def start_debug(self, rc):
        from .debugger import DebugSession, JavaBackend, PythonBackend, GdbBackend, DebugError
        from .languages import INSTALL
        lang = rc.get('lang', 'java')
        try:
            if lang == 'java':
                cmd, cwd, env = self.java_command(rc, debug=True)
                backend = JavaBackend(self, rc)
            elif lang == 'python':
                cmd, cwd, env = self.program_command(rc)
                backend = PythonBackend(self, rc)
            else:
                if not shutil.which('gdb'):
                    self.status('%s debugging needs gdb: %s' % ('Rust' if lang == 'rust' else 'C/C++', INSTALL['gdb']), error=True)
                    return
                cmd, cwd, env = self.program_command(rc)
                backend = GdbBackend(self, rc)
        except (RuntimeError, ValueError) as e:
            self.status(str(e), error=True)
            return
        from .javatools import Console
        console = Console()
        self.run_console = console
        self.run_input = ''
        self.run_scroll = 0
        console.write('Debugging: ' + ' '.join(shlex.quote(c) for c in cmd) + '\n', 'sys')
        session = DebugSession(self, backend)
        self.debug = session
        session.pane = 'console'

        def exited(prog):
            if self.debug is session:
                session.on_terminated(prog.exit_code)
        try:
            self.run_session = backend.launch(cmd, cwd, console, env, exited)
        except (DebugError, OSError) as e:
            self.debug = None
            self.status('Cannot start the debugger: %s' % e, error=True)
            return
        self.show_bottom('Debug', focus=False)
        self.status('Debugging %s — F8 step over, F7 step into, F9 resume, Ctrl+F2 stop' % rc['name'])

    def debug_suspended(self, s):
        if s is not self.debug:
            return
        if s.pane == 'console':
            s.pane = 'vars'
        loc = s.location
        if loc and os.path.isfile(loc[0]):
            keep = self.focus
            b = self.open_file(loc[0], focus=False, push=False)
            self.focus = keep
            if b:
                th = self.text_rect[2] or 20
                if not (b.top <= loc[1] < b.top + th):
                    b.top = max(0, loc[1] - th // 3)
                if self.focus != 'bottom':
                    b.move_to(loc[1], len(b.lines[loc[1]]) - len(b.lines[loc[1]].lstrip()) if loc[1] < len(b.lines) else 0)
                self.follow_caret = False
        where = '%s:%d' % (os.path.basename(loc[0]), loc[1] + 1) if loc else 'a location without sources'
        what = {'breakpoint': 'Breakpoint hit', 'step': 'Stepped', 'exception': 'Exception',
                'pause': 'Paused'}.get(s.reason, 'Paused')
        self.status('⏸ %s at %s%s' % (what, where, (' — ' + s.desc) if s.desc else ''), error=s.reason == 'exception')
        self.show_bottom('Debug', focus=self.focus == 'bottom')

    def debug_terminated(self, s, code):
        if code is not None:
            self.status('Debugger: process finished with exit code %s' % code, error=bool(code))
        self.dirty = True

    def debug_command(self, cmd):
        s = self.debug
        if not s or not s.active:
            self.status('No debug session — start one with Shift+F9')
            return
        if cmd == 'resume':
            s.resume()
        elif cmd in ('over', 'into', 'out'):
            if not s.suspended:
                self.status('The program is running — pause it or wait for a breakpoint')
                return
            s.step(cmd)
        elif cmd == 'pause':
            s.pause()
        elif cmd == 'cursor':
            b = self.buf
            if b and b.path:
                s.run_to(b.path, b.row)

    def key_f9(self):
        if self.debug and self.debug.active:
            self.debug_command('resume')
        else:
            self.action_build()

    # ---------------------------------------------------------------- breakpoints
    def all_breakpoints(self, langs):
        from .languages import lang_of
        if isinstance(langs, str):
            langs = (langs,)
        res = []
        for path, rows in self.breakpoints.items():
            if lang_of(path, self.project.config.get('lang') if self.project else None) in langs:
                res += [((path, row), cond) for row, cond in sorted(rows.items())]
        return res

    def toggle_breakpoint(self, row=None, b=None):
        b = b or self.buf
        if not b or not b.path or not b.lang:
            self.status('Breakpoints can be set in Java, C, C++ and Python files')
            return
        row = b.row if row is None else row
        bps = self.breakpoints.setdefault(b.path, {})
        live = self.debug and self.debug.active
        if row in bps:
            del bps[row]
            if live:
                self.debug.remove_breakpoint(b.path, row)
        else:
            bps[row] = ''
            if live:
                self.debug.set_breakpoint(b.path, row, '')
        if not bps:
            self.breakpoints.pop(b.path, None)

    def edit_breakpoint_condition(self):
        b = self.buf
        if not b or not b.path or not b.lang:
            return
        row = b.row
        cur = self.breakpoints.get(b.path, {}).get(row, '')

        def ok(vals):
            cond = vals[0].strip()
            self.breakpoints.setdefault(b.path, {})[row] = cond
            if self.debug and self.debug.active:
                self.debug.set_breakpoint(b.path, row, cond)
            self.status('Breakpoint at line %d%s' % (row + 1, (' when ' + cond) if cond else ''))
        self.popups.append(InputDialog('Breakpoint condition — %s:%d' % (b.name, row + 1),
                                       [Field('Suspend only when this expression is true (empty = always):', cur)], ok, width=70,
                                       hint='Examples: i == 5   ·   name.equals("Bob")   ·   x > 10 && y < 0'))

    def view_breakpoints(self):
        items = []
        root = self.project.root if self.project else ''
        for (path, row), cond in self.all_breakpoints(('java', 'c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin')):
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    text = f.read().split('\n')[row].strip()
            except (OSError, IndexError):
                text = ''
            items.append(ListItem('%s:%d' % (rel(path, root), row + 1), (('if ' + cond + '  ') if cond else '') + text[:60],
                                  ('go', path, row), 'error'))
        if not items:
            self.status('No breakpoints. Toggle one with Ctrl+F8 or by clicking the gutter left of the line number.')
            return
        items.append(ListItem('Remove all breakpoints', '', ('clear', None, None), 'action'))
        items.append(ListItem('Break on uncaught exceptions: %s' % ('ON' if self.break_on_exceptions else 'off'), '',
                              ('exc', None, None), 'action'))

        def pick(it):
            kind, path, row = it.value
            if kind == 'go':
                self.open_file(path, row, 0)
            elif kind == 'clear':
                if self.debug and self.debug.active:
                    for (p, r), _ in self.all_breakpoints(('java', 'c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin')):
                        self.debug.remove_breakpoint(p, r)
                self.breakpoints.clear()
            else:
                self.break_on_exceptions = not self.break_on_exceptions
        self.popups.append(ListPopup('Breakpoints', items, pick, width=90))

    def shift_breakpoints(self, path, row, delta):
        bps = self.breakpoints.get(path)
        if not bps or not delta:
            return
        new = {}
        for r, cond in bps.items():
            if r > row:
                nr = r + delta
                if nr <= row:
                    nr = row
                new[nr] = cond
            else:
                new[r] = cond
        self.breakpoints[path] = new

    def resolve_source(self, src):
        """Debugger source path (e.g. com/example/Main.java) -> absolute file in the project."""
        if not src:
            return None
        if os.path.isabs(src) and os.path.isfile(src):
            return os.path.realpath(src)
        if self.project:
            for r in self.project.source_roots():
                p = os.path.join(r, src)
                if os.path.isfile(p):
                    return os.path.realpath(p)
            base = os.path.basename(src)
            for f in self.project.java_files():
                if f.endswith(os.sep + src) or os.path.basename(f) == base:
                    return f
        return None

    def evaluate_dialog(self):
        s = self.debug
        if not s or not s.suspended:
            self.status('Evaluate Expression works while the program is paused (breakpoint or step)')
            return
        b = self.buf
        init = b.sel_text() if b and b.sel() and '\n' not in b.sel_text() else ''
        if not init and b:
            ws, we = word_bounds(b.lines[b.row], b.col)
            init = b.lines[b.row][ws:we]

        def ok(vals):
            expr = vals[0].strip()
            if not expr:
                return 'Enter an expression'
            v = s.evaluate(expr)

            def watch():
                s.watches.append(expr)
                s.eval_watches()
                s.pane = 'vars'
                self.show_bottom('Debug')
            msg = ('%s\n= %s' % (expr, v.value)) + (('   (%s)' % v.type) if v.type and not v.error else '')
            self.popups.append(ConfirmDialog('Evaluate' if not v.error else 'Cannot evaluate', msg,
                                             [('Add to Watches', watch), ('Close', None)], default=1 if v.error else 0))
        self.popups.append(InputDialog('Evaluate Expression', [Field('Expression (in the selected frame):', init)], ok, width=70,
                                       hint='Variables, fields, method calls, arithmetic, comparisons: list.size() > 2 && x != 0'))

    def debug_key(self, k):
        s = self.debug
        if s is None:
            if k == 'Enter':
                self.action_debug()
            return
        if k == 'Tab':
            s.pane = {'frames': 'vars', 'vars': 'console', 'console': 'frames'}[s.pane]
            return
        if s.pane == 'console':
            self.console_key(k)
            return
        if s.pane == 'frames':
            n = len(s.frames)
            if k == 'Up':
                s.sel['frames'] = max(0, s.sel['frames'] - 1)
            elif k == 'Down':
                s.sel['frames'] = min(n - 1, s.sel['frames'] + 1)
            elif k in ('Enter', 'Right', ' '):
                s.select_frame(s.sel['frames'])
                f = s.current_frame()
                if f and f.path and os.path.isfile(f.path):
                    keep = self.focus
                    self.open_file(f.path, max(0, f.line - 1), 0, focus=False, push=False)
                    self.focus = keep
            return
        rows = s.flat_vars()
        i = s.sel['vars']
        if k == 'Up':
            s.sel['vars'] = max(0, i - 1)
        elif k == 'Down':
            s.sel['vars'] = min(len(rows) - 1, i + 1)
        elif k == 'PgUp':
            s.sel['vars'] = max(0, i - 10)
        elif k == 'PgDn':
            s.sel['vars'] = min(len(rows) - 1, i + 10)
        elif rows and 0 <= i < len(rows):
            v = rows[i]
            if k in ('Enter', 'Right', ' '):
                if v.has_children and not v.expanded or k == 'Enter':
                    s.toggle(v)
            elif k == 'Left':
                if v.expanded:
                    v.expanded = False
                else:
                    for j in range(i - 1, -1, -1):
                        if rows[j].depth < v.depth:
                            s.sel['vars'] = j
                            break
            elif k == 'Del' and v in s.watch_vals:
                idx = s.watch_vals.index(v)
                del s.watches[idx]
                del s.watch_vals[idx]
            elif k == 'C-c':
                self.clipboard.set(v.value)
                self.status('Copied value of %s' % v.name)

    def action_rerun(self):
        rc = self.project.run_config(self.last_run_config) if self.last_run_config else None
        if rc:
            self.run_config_now(rc)
        else:
            self.action_run()

    # ================================================================ code actions
    def quick_fix(self):
        b = self.buf
        if b and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin'):
            acts = []
            here = sorted([d for d in b.diags if d.row == b.row], key=lambda d: (not d.is_error, abs(d.col - b.col)))
            if here:
                d0 = here[0]
                acts.append(ListItem('✦ Ask Claude: explain this %s and how to fix it' % ('error' if d0.is_error else 'warning'), '',
                                     lambda: self.ask_claude('Explain this %s and how to fix it: %s' % (
                                         'error' if d0.is_error else 'warning', d0.message)), 'bulb'))
                acts.append(ListItem('✦ Ask Claude to fix it in the code', '',
                                     lambda: self.ask_claude('Fix this problem in the file: %s' % d0.message), 'bulb'))
            if b.sel():
                acts.append(ListItem('✦ Ask Claude about the selected code', '', lambda: self.ask_claude(), 'bulb'))
            if not acts:
                self.status('No intentions available here')
                return
            self.popups.append(ListPopup('Intention actions', acts, lambda it: it.value(), anchor=self.caret_anchor(), width=60))
            return
        if not b or not b.is_java:
            return
        self.refresh_index(force=True)
        info = javaparse.parse(b.text(), class_name(b.path))
        acts = []
        seen = set()

        def add(label, fn, icon='bulb'):
            if label not in seen:
                seen.add(label)
                acts.append(ListItem(label, '', fn, icon))
        here = sorted([d for d in b.diags if d.row == b.row], key=lambda d: (not d.is_error, abs(d.col - b.col)))
        for d in here:
            msg = d.message
            m = re.search(r'symbol:\s+(class|variable)\s+([\w$]+)', msg)
            if m and m.group(2)[:1].isupper():
                name = m.group(2)
                for fq in (self.intel.import_candidates(name) if self.intel else [])[:12]:
                    add("Import class '%s'" % fq, lambda fq=fq: self._fix_import(fq))
                add("Create class '%s'" % name, lambda n=name: self._fix_create_class(n))
            m = re.search(r'symbol:\s+method\s+([\w$]+)\((.*?)\)', msg)
            if m and 'location: class' in msg:
                add("Create method '%s'" % m.group(1), lambda n=m.group(1), a=m.group(2): self._fix_create_method(n, a))
            if "';' expected" in msg:
                add("Insert ';'", lambda d=d: self._fix_insert(d.row, d.col, ';'))
            if "')' expected" in msg:
                add("Insert ')'", lambda d=d: self._fix_insert(d.row, d.col, ')'))
            m = re.search(r'unreported exception ([\w.$]+); must be caught', msg)
            if m:
                exc = m.group(1)
                add("Add exception to method signature", lambda e=exc: self._fix_throws(e))
                add("Surround with try/catch", lambda e=exc: self._fix_try(e))
            m = re.search(r'non-static (method|variable) ([\w$]+)', msg)
            if m:
                add("Make '%s' static" % m.group(2), lambda n=m.group(2): self._fix_make_static(n))
            m = re.search(r'class ([\w$]+) is public, should be declared in a file named ([\w$]+)\.java', msg)
            if m:
                add("Rename file to %s.java" % m.group(1), lambda n=m.group(1): self._fix_rename_file(n))
                base = os.path.basename(b.path)[:-5]
                add("Rename class to '%s'" % base, lambda o=m.group(1), n=base: self._rename_in_buffer(b, o, n))
            m = re.search(r'([\w$]+) is not abstract and does not override abstract method ([\w$]+)\((.*?)\) in ([\w$.]+)', msg)
            if m:
                add("Implement methods", lambda m=m: self._fix_implement(m.group(2), m.group(3), m.group(4)))
            m = re.search(r'possible lossy conversion from (\w+) to (\w+)', msg)
            if m:
                add("Cast to '%s'" % m.group(2), lambda d=d, t=m.group(2): self._fix_insert(d.row, d.col, '(%s) ' % t))
            if 'missing return statement' in msg:
                add("Add 'return' statement", lambda d=d: self._fix_insert_line(d.row, 'return null;'))
            if 'might not have been initialized' in msg:
                vm = re.search(r'variable ([\w$]+)', msg)
                if vm:
                    add("Initialize variable '%s'" % vm.group(1), lambda n=vm.group(1): self._fix_init_var(n))
        # intention without diagnostics: unresolved capitalized identifier
        s, e = word_bounds(b.lines[b.row], b.col)
        word = b.lines[b.row][s:e]
        if word[:1].isupper() and self.intel and self.intel.loaded:
            if self.intel.resolve_class(word, info) is None:
                for fq in self.intel.import_candidates(word)[:12]:
                    add("Import class '%s'" % fq, lambda fq=fq: self._fix_import(fq))
        if here:
            d0 = here[0]
            add('✦ Ask Claude: explain this %s and how to fix it' % ('error' if d0.is_error else 'warning'),
                lambda d0=d0: self.ask_claude('Explain this compiler %s and how to fix it: %s' % (
                    'error' if d0.is_error else 'warning', d0.message.replace('\n', ' '))), 'bulb')
        if b.sel():
            add('✦ Ask Claude about the selected code', lambda: self.ask_claude(), 'bulb')
        if info.imports:
            add('Optimize imports', self.optimize_imports, 'action')
        if not acts:
            self.status('No intentions available here')
            return
        self.popups.append(ListPopup('Intention actions', acts, lambda it: it.value(), filterable=True,
                                     anchor=self.caret_anchor(), width=60))

    def _fix_import(self, fq):
        if codegen.add_import(self.buf, fq):
            self.status('Imported %s' % fq)

    def _fix_insert(self, row, col, text):
        b = self.buf
        b.snapshot('edit')
        line = b.lines[row]
        col = min(col, len(line))
        b.lines[row] = line[:col] + text + line[col:]
        b.changed(row)
        b.move_to(row, col + len(text))

    def _fix_insert_line(self, row, text):
        b = self.buf
        b.snapshot('edit')
        from .buffer import indent_of, INDENT
        ind = indent_of(b.lines[row]) + INDENT
        b.lines.insert(row, ind + text)
        b.changed(row)
        b.move_to(row, len(ind + text))

    def _fix_init_var(self, name):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        off = info.offset(b.row, b.col)
        pat = re.compile(r'\b([\w$<>\[\]]+)\s+(' + re.escape(name) + r')\s*;')
        best = None
        for m in pat.finditer(info.cleaned, 0, off):
            best = m
        if not best:
            return
        r, c = info.pos(best.end(2))
        typ = best.group(1)
        val = '0' if typ in ('int', 'long', 'short', 'byte', 'double', 'float') else 'false' if typ == 'boolean' else "'\\0'" if typ == 'char' else 'null'
        self._fix_insert(r, c, ' = ' + val)

    def _fix_create_class(self, name):
        d = os.path.dirname(self.buf.path)
        pkg = self.project.package_of_dir(d)
        path = os.path.join(d, name + '.java')
        if not os.path.exists(path):
            with open(path, 'w', encoding='utf-8') as f:
                f.write(codegen.new_class_source(pkg, name, 'Class'))
        self.project.invalidate_tree()
        self.open_file(path)
        self.refresh_index(force=True)

    def _fix_create_method(self, name, args):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        off = info.offset(b.row, b.col)
        t = info.type_at(off)
        m = info.member_at(off)
        if not t:
            return
        params = []
        for i, a in enumerate([x.strip() for x in split_args(args)]):
            simple = strip_packages(a) or 'Object'
            params.append('%s arg%d' % (simple, i))
        static = 'static ' if m is not None and m.static else ''
        text = 'private %svoid %s(%s) {\n}' % (static, name, ', '.join(params))
        row = codegen.finfo_row_after(info, m) if m is not None and m.close is not None else None
        codegen.insert_member(b, info, t, text, row=row)
        b.move_to(b.row + 1, 0) if b.row + 1 < len(b.lines) else None
        self.status("Created method %s — fix the return type if needed" % name)

    def _fix_throws(self, exc):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        m = info.member_at(info.offset(b.row, b.col))
        simple = exc.rsplit('.', 1)[-1]
        if codegen.add_throws(b, info, m, simple):
            if '.' in exc and not exc.startswith('java.lang.'):
                codegen.add_import(b, exc)

    def _fix_try(self, exc):
        b = self.buf
        codegen.surround_try_catch(b, b.row, exc)
        if '.' in exc and not exc.startswith('java.lang.'):
            codegen.add_import(b, exc)

    def _fix_make_static(self, name):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        while t is not None:
            for mem in t.members:
                if mem.name == name and not mem.static:
                    line = b.lines[mem.line]
                    m = re.match(r'^(\s*(?:@\w+\s+)*(?:(?:public|private|protected)\s+)?)', line)
                    pos = m.end() if m else len(line) - len(line.lstrip())
                    b.snapshot('edit')
                    b.lines[mem.line] = line[:pos] + 'static ' + line[pos:]
                    if b.row == mem.line and b.col >= pos:
                        b.col += 7
                    b.changed(mem.line)
                    self.status("Made '%s' static" % name)
                    return
            t = t.outer
        self.status("Cannot find declaration of '%s'" % name)

    def _fix_rename_file(self, cls):
        b = self.buf
        new = os.path.join(os.path.dirname(b.path), cls + '.java')
        if os.path.exists(new):
            self.status('%s already exists' % os.path.basename(new), error=True)
            return
        self.save_buffer(b)
        os.rename(b.path, new)
        b.path = new
        b.mtime = os.path.getmtime(new)
        self.project.invalidate_tree()
        self.refresh_index(force=True)

    def _fix_implement(self, method, params, iface):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        if t is None:
            return
        ret = 'void'
        ptypes = [x.strip() for x in split_args(params)]
        if self.intel:
            ref = self.intel.resolve_class(iface.rsplit('.', 1)[-1], info) or self.intel.resolve_class(iface, info)
            if ref:
                for mem in self.intel.members(ref):
                    if mem.kind == 'method' and mem.name == method and mem.count == len(ptypes):
                        ret = mem.ret
                        break
        if len(ret) == 1 and ret.isupper():
            ret = 'Object'
        names = []
        for i, p in enumerate(ptypes):
            base = re.sub(r'<.*', '', p.split('.')[-1]).replace('[]', '')
            n = codegen.lower_camel(base) if base and base[0].isupper() else 'arg%d' % i
            if n in names:
                n += str(i)
            names.append(n)
        simple_params = ', '.join('%s %s' % (strip_packages(p), n) for p, n in zip(ptypes, names))
        default = {'void': '', 'boolean': 'return false;', 'int': 'return 0;', 'long': 'return 0;', 'double': 'return 0;',
                   'float': 'return 0;', 'char': "return '\\0';", 'short': 'return 0;', 'byte': 'return 0;'}.get(ret, 'return null;')
        body = '\n    ' + default if default else '\n    '
        text = '@Override\npublic %s %s(%s) {%s\n}' % (ret, method, simple_params, body)
        codegen.insert_member(b, info, t, text, row=codegen.finfo_row_close(info, t))
        self.status('Implemented %s()' % method)

    def generate(self):
        b = self.buf
        if not b or not b.is_java:
            if self.focus == 'project' or not b:
                self.new_popup()
            return
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        if t is None:
            self.new_class_dialog()
            return
        fields = t.fields(include_static=False)
        if t.kind == 'record':
            fields = []
        labels = ['%s: %s' % (f.name, f.type) for f in fields]

        def run_gen(kind):
            def with_fields(idxs):
                sel = [fields[i] for i in idxs]
                if kind == 'Constructor':
                    text = codegen.gen_constructor(t, sel)
                elif kind == 'Getter':
                    text = '\n\n'.join(codegen.gen_getter(f) for f in sel)
                elif kind == 'Setter':
                    text = '\n\n'.join(codegen.gen_setter(f) for f in sel if 'final' not in f.mods)
                elif kind == 'Getter and Setter':
                    text = '\n\n'.join(codegen.gen_getter(f) + '\n\n' + codegen.gen_setter(f) for f in sel)
                elif kind == 'toString()':
                    text = codegen.gen_tostring(t, sel)
                else:
                    text = codegen.gen_equals_hashcode(t, sel)
                if not text.strip():
                    return
                info2 = javaparse.parse(b.text(), class_name(b.path))
                t2 = next((x for x in info2.all_types() if x.qualified == t.qualified), None)
                if t2 is None:
                    return
                codegen.insert_member(b, info2, t2, text)
                if kind == 'equals() and hashCode()':
                    codegen.add_import(b, 'java.util.Objects')
                self.follow_caret = True
            if kind in ('toString()', 'equals() and hashCode()', 'Constructor', 'Getter', 'Setter', 'Getter and Setter') and fields:
                self.popups.append(ChecklistPopup('Select fields — %s' % kind, labels, with_fields, checked=kind != 'Constructor' or True))
            else:
                with_fields([])
        kinds = ['Constructor', 'Getter', 'Setter', 'Getter and Setter', 'equals() and hashCode()', 'toString()']
        if t.kind in ('interface',):
            kinds = []
        items = [ListItem(k, '', k, 'method') for k in kinds]
        items += [ListItem('main() method', '', 'main', 'run')]
        if not items:
            return

        def pick(it):
            if it.value == 'main':
                info2 = javaparse.parse(b.text(), class_name(b.path))
                t2 = next((x for x in info2.all_types() if x.qualified == t.qualified), None)
                codegen.insert_member(b, info2, t2, 'public static void main(String[] args) {\n    \n}')
                b.move_to(b.row + 1, len(b.lines[b.row + 1]) if b.row + 1 < len(b.lines) else 0)
            else:
                run_gen(it.value)
        self.popups.append(ListPopup('Generate', items, pick, filterable=False, anchor=self.caret_anchor(), width=36))

    def surround_with(self):
        b = self.buf
        if not b:
            return
        items = [ListItem(label, '', (h, f), 'template') for label, h, f in codegen.SURROUND]
        self.popups.append(ListPopup('Surround With', items, lambda it: codegen.surround(b, *it.value),
                                     anchor=self.caret_anchor(), width=36))

    def reformat_code(self):
        b = self.buf
        if b and b.lang == 'rust':
            from .languages import rust_edition
            fmt = shutil.which('rustfmt') or (os.path.expanduser('~/.cargo/bin/rustfmt') if os.path.exists(os.path.expanduser('~/.cargo/bin/rustfmt')) else None)
            if not fmt:
                self.status('Reformat for Rust uses rustfmt: rustup component add rustfmt (or sudo apt install rustfmt)', error=True)
                return
            try:
                r = subprocess.run([fmt, '--emit', 'stdout', '--edition', rust_edition(self.project.config)], input=b.text().encode('utf-8'),
                                   capture_output=True, timeout=30, cwd=os.path.dirname(b.path) if b.path else None)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.status('rustfmt: %s' % e, error=True)
                return
            if r.returncode != 0:
                self.status('rustfmt: %s' % (r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['failed'])[0], error=True)
                return
            new = r.stdout.decode('utf-8')
            if new.endswith('\n') and not b.text().endswith('\n'):
                new = new[:-1]
            if new == b.text():
                self.status('Code is already formatted')
            else:
                row = b.row
                b.set_text(new)
                b.move_to(min(row, len(b.lines) - 1), 0)
                self.status('Reformatted with rustfmt')
            return
        if b and b.lang in ('go', 'javascript', 'typescript', 'kotlin'):
            from .langx import format_command
            cmd = format_command(b.lang, b.path or 'file')
            if not cmd:
                tool = {'go': 'gofmt (comes with Go)', 'kotlin': 'ktlint'}.get(b.lang, 'prettier (sudo apt install node-prettier)')
                self.status('Reformat for this language uses %s — not found' % tool, error=True)
                return
            try:
                r = subprocess.run(cmd, input=b.text().encode('utf-8'), capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.status('%s: %s' % (os.path.basename(cmd[0]), e), error=True)
                return
            new = r.stdout.decode('utf-8')
            if r.returncode != 0 or not new:
                self.status('%s: %s' % (os.path.basename(cmd[0]), (r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['failed'])[0]), error=True)
                return
            if new.endswith('\n') and not b.text().endswith('\n'):
                new = new[:-1]
            if new == b.text():
                self.status('Code is already formatted')
            else:
                row = b.row
                b.set_text(new)
                b.move_to(min(row, len(b.lines) - 1), 0)
                self.status('Reformatted with %s' % os.path.basename(cmd[0]))
            return
        if b and b.lang == 'python':
            self.status('Reformat is not available for Python (indentation is the syntax); use Tab / Shift+Tab')
            return
        if not b or b.lang not in ('java', 'c', 'cpp'):
            return
        s = b.sel()
        if s:
            r1, r2 = b.sel_rows()
            ch = codegen.reformat(b, r1, r2)
        else:
            ch = codegen.reformat(b)
        self.status('Code reformatted' if ch else 'Code is already formatted')

    def optimize_imports(self):
        b = self.buf
        if not b or not b.is_java:
            return
        n = codegen.optimize_imports(b)
        self.status('Imports are already optimized' if n < 0 else 'Removed %d unused import%s' % (n, '' if n == 1 else 's') if n else 'Imports sorted')

    # ---------------------------------------------------------------- rename
    def rename(self):
        b = self.buf
        if not b:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        if s == e:
            self.status('Place the caret on an identifier to rename it')
            return
        old = b.lines[b.row][s:e]
        if old in KEYWORDS:
            self.status('Cannot rename a keyword')
            return
        self.refresh_index(force=True)
        is_class = b.is_java and old[:1].isupper() and old in self.project.index

        def ok(vals):
            new = vals[0].strip()
            if not IDENT_RE.match(new) or new in KEYWORDS:
                return 'Not a valid identifier'
            if new == old:
                return None
            c = self.lsp_for(b, wait=3)
            if c is not None:
                try:
                    edit = c.rename(b.path, b.row, s, new)
                except Exception as ex:  # noqa: BLE001
                    edit = None
                    self.status('Rename via %s failed: %s — renaming in this file' % (c.name, ex), error=True)
                if edit:
                    n = self.apply_workspace_edit(edit)
                    self.status('Renamed %s → %s in %d file%s (%s)' % (old, new, n, '' if n == 1 else 's', c.name))
                    return None
            if is_class:
                self.rename_class(old, new)
            else:
                n = self._rename_in_buffer(b, old, new)
                self.status('Renamed %d occurrence%s in %s' % (n, '' if n == 1 else 's', b.name))
        title = 'Rename class' if is_class else 'Rename'
        self.popups.append(InputDialog(title, [Field("Rename '%s' and its usages to:" % old, old)], ok, width=56,
                                       hint='Classes are renamed in the whole project; other symbols in this file.'))

    def _rename_in_buffer(self, b, old, new):
        new_lines, n = rename_tokens(b.lines, old, new, b.lang or 'java')
        if n:
            b.snapshot('edit')
            line_before = b.lines[b.row]
            b.lines = new_lines
            b.changed(0)
            b.col = max(0, b.col + (len(b.lines[b.row]) - len(line_before)) if b.col > 0 else 0)
            b.clamp()
        return n

    def rename_class(self, old, new):
        total = 0
        files = 0
        bufs = {b.path: b for b in self.buffers}
        for f in self.project.java_files():
            if f in bufs:
                n = self._rename_in_buffer(bufs[f], old, new)
            else:
                try:
                    with open(f, encoding='utf-8', errors='replace') as fh:
                        lines = fh.read().split('\n')
                except OSError:
                    continue
                new_lines, n = rename_tokens(lines, old, new)
                if n:
                    with open(f, 'w', encoding='utf-8') as fh:
                        fh.write('\n'.join(new_lines))
            if n:
                total += n
                files += 1
        for f in self.project.java_files():
            if os.path.basename(f) == old + '.java':
                dst = os.path.join(os.path.dirname(f), new + '.java')
                if not os.path.exists(dst):
                    b = bufs.get(f)
                    if b:
                        self.save_buffer(b)
                    os.rename(f, dst)
                    if b:
                        b.path = dst
                        b.mtime = os.path.getmtime(dst)
        self.save_all(quiet=True)
        self.project.invalidate_tree()
        self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.2)
        self.status('Renamed class %s → %s: %d usage%s in %d file%s' % (old, new, total, '' if total == 1 else 's', files, '' if files == 1 else 's'))

    # ---------------------------------------------------------------- search
    def find_usages(self):
        b = self.buf
        if not b:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        if s == e:
            self.status('Place the caret on an identifier')
            return
        word = b.lines[b.row][s:e]
        if self.find_usages_lsp(b, s, word):
            return
        bufs = {x.path: x for x in self.buffers}
        items = []
        root = self.project.root
        lang = b.lang or 'java'
        if lang == 'java':
            files = self.project.java_files()
        else:
            from .languages import EXTS
            exts = EXTS['c'] + EXTS['cpp'] if lang in ('c', 'cpp') else EXTS[lang]
            files = self.project.walk_files(None, exts, limit=2000)
        if b.path and b.path not in files:
            files.append(b.path)
        from .languages import lang_of
        for f in files:
            lines = bufs[f].lines if f in bufs else read_lines(f)
            state = NORMAL
            flang = lang_of(f) or lang
            for i, line in enumerate(lines):
                toks, st2 = tokenize(line, state, flang)
                state = st2
                for ts, te, k in toks:
                    if k in ('ident', 'call', 'method_decl', 'constant', 'field', 'self', 'builtin') and line[ts:te] == word:
                        items.append(([('%s:%d  ' % (rel(f, root), i + 1), 'link', ''), (line[:ts].lstrip(), 'fg', ''),
                                       (word, 'match', 'b'), (line[te:].rstrip()[:200], 'fg', '')], (f, i, ts)))
        self.lists['Find'] = items
        self.list_sel['Find'] = 0
        self.find_title = "Usages of '%s' — %d found" % (word, len(items))
        self.show_bottom('Find', focus=True)

    def find_usages_lsp(self, b, s, word):
        c = self.lsp_for(b, wait=2)
        if c is None:
            return False
        try:
            locs = c.references(b.path, b.row, s)
        except Exception:  # noqa: BLE001
            return False
        if not locs:
            return False
        items = []
        root = self.project.root
        bufs = {x.path: x for x in self.buffers}
        for path, r, col in sorted(set(locs)):
            path = os.path.realpath(path)
            lines = bufs[path].lines if path in bufs else read_lines(path)
            text = lines[r] if r < len(lines) else ''
            items.append(([('%s:%d  ' % (rel(path, root), r + 1), 'link', ''), (text[:col].lstrip(), 'fg', ''),
                           (text[col:col + len(word)], 'match', 'b'), (text[col + len(word):].rstrip()[:200], 'fg', '')],
                          (path, r, col)))
        self.lists['Find'] = items
        self.list_sel['Find'] = 0
        self.find_title = "Usages of '%s' — %d found (%s)" % (word, len(items), c.name)
        self.show_bottom('Find', focus=True)
        return True

    def find_in_files(self):
        b = self.buf
        init = b.sel_text() if b and b.sel() and '\n' not in b.sel_text() else ''

        def ok(vals):
            q, mask = vals[0], vals[1].strip()
            if not q:
                return 'Enter text to find'
            ql = q.lower()
            items = []
            bufs = {x.path: x for x in self.buffers}
            root = self.project.root
            pats = [m.strip() for m in mask.split(',') if m.strip()]
            import fnmatch
            for f in self.project.all_files():
                base = os.path.basename(f)
                if pats and not any(fnmatch.fnmatch(base, p) for p in pats):
                    continue
                if f in bufs:
                    lines = bufs[f].lines
                else:
                    try:
                        if os.path.getsize(f) > 2 * 1024 * 1024:
                            continue
                        with open(f, 'rb') as fh:
                            data = fh.read()
                        if b'\0' in data[:4096]:
                            continue
                        lines = data.decode('utf-8', 'replace').split('\n')
                    except OSError:
                        continue
                for i, line in enumerate(lines):
                    j = line.lower().find(ql)
                    if j >= 0:
                        items.append(([('%s:%d  ' % (rel(f, root), i + 1), 'link', ''), (line[:j].lstrip()[-60:], 'fg', ''),
                                       (line[j:j + len(q)], 'match', 'b'), (line[j + len(q):][:200], 'fg', '')], (f, i, j)))
                        if len(items) > 5000:
                            break
            self.lists['Find'] = items
            self.list_sel['Find'] = 0
            self.find_title = "'%s' in %s — %d match%s" % (q, mask or 'all files', len(items), '' if len(items) == 1 else 'es')
            self.show_bottom('Find', focus=True)
        self.popups.append(InputDialog('Find in Files', [Field('Text to find (case-insensitive):', init),
                                                         Field('File mask (e.g. *.java, empty = all):', '')], ok, width=64))

    # ================================================================ Claude
    def claude_chat(self):
        if self.claude is None:
            from .claude import ClaudeChat
            self.claude = ClaudeChat(self)
        return self.claude

    def claude_context_label(self):
        b = self.buf
        if not b or not b.path:
            return ''
        s = b.sel()
        where = '%s:%d' % (b.name, b.row + 1)
        if s:
            where += ', %d lines selected' % (s[1][0] - s[0][0] + 1)
        return where

    def claude_context(self):
        """Text block describing what the user is looking at in the editor."""
        b = self.buf
        if not b or not b.path:
            return ''
        root = self.project.root if self.project else os.path.dirname(b.path)
        parts = ['<ide_context>', 'Project: %s' % root, 'Open file: %s (caret at line %d, column %d)' % (rel(b.path, root), b.row + 1, b.col + 1)]
        if self.java_version:
            parts.append('Java: %s%s' % (self.java_version, ' (preview features on)' if self.project and self.project.preview else ''))
        s = b.sel()
        lang = 'java' if b.is_java else ''
        if s:
            text = b.get_range(*s)
            if len(text) > 12000:
                text = text[:12000] + '\n… (truncated)'
            parts.append('Selected code (lines %d-%d):\n```%s\n%s\n```' % (s[0][0] + 1, s[1][0] + 1, lang, text))
        else:
            lo, hi = max(0, b.row - 15), min(len(b.lines), b.row + 16)
            parts.append('Code around the caret (lines %d-%d):\n```%s\n%s\n```' % (lo + 1, hi, lang, '\n'.join(b.lines[lo:hi])))
        here = [d for d in b.diags if abs(d.row - b.row) <= 3] or [d for d in b.diags if d.is_error][:5]
        if here:
            parts.append('Compiler messages:\n' + '\n'.join('- line %d: %s: %s' % (d.row + 1, d.severity.lower(), d.message.replace('\n', ' ')) for d in here[:8]))
        if b.modified:
            parts.append('(The file has unsaved changes; the code above is the current editor content.)')
        if self.project and b.lang == 'rust':
            from .languages import cargo_root, has_main
            cr = cargo_root(b.path, self.project.root) if b.path else None
            if cr:
                parts.append('Rust Cargo package at %s: build with `cargo build`, run with `cargo run`, test with `cargo test`.'
                             % (rel(cr, self.project.root) or '.'))
            elif has_main(b.text(), 'rust'):
                parts.append('Standalone Rust file: build with `rustc --edition 2021 -g -o out/build/%s %s`.'
                             % (os.path.splitext(b.name)[0], rel(b.path, self.project.root)))
        if self.project and b.lang in ('c', 'cpp', 'python'):
            from .languages import c_build_command, python_exe, has_main
            p = self.project
            if b.lang == 'python':
                parts.append('Run: %s -u %s   (working directory: the script folder)' % (python_exe() or 'python3', rel(b.path, p.root)))
            elif has_main(b.text(), b.lang):
                exe = os.path.join(p.root, 'out', 'build', os.path.splitext(b.name)[0])
                cmd = c_build_command(b.path, b.lang, exe, p.config)
                if cmd:
                    parts.append('Build: ' + ' '.join(shlex.quote(rel(c, p.root) if c.startswith(p.root) else c) for c in cmd))
                    parts.append('Run: ' + rel(exe, p.root))
        elif self.project:
            p = self.project
            cp = p.compile_classpath()
            if getattr(self, 'jdk', None):
                parts.append('JDK: Java %s at %s (its bin/ is first on PATH: plain `javac` and `java` use it)' % (
                    self.jdk['version'], self.jdk['home']))
            javac, jb = 'javac', 'java'
            flags = ' '.join(shlex.quote(f) for f in p.compile_flags().split())
            parts.append('Source roots: %s' % ', '.join(rel(r, p.root) for r in p.main_source_roots()))
            target = rel(b.path, p.root) if b.is_java else ' '.join(
                rel(f, p.root) for f in [x for _, x, _ in p.main_classes()][:1])
            parts.append('Build (javac finds the other sources via -sourcepath): %s -encoding UTF-8 %s-d %s -sourcepath %s%s %s' % (
                javac, flags + ' ' if flags else '', rel(p.out_dir, p.root),
                os.pathsep.join(rel(r, p.root) for r in p.main_source_roots()), ' -cp ' + cp if cp else '', target))
            main = self.current_file_main() or (p.run_config() or {}).get('main')
            if main:
                parts.append('Run: %s %s-cp %s %s   (GUI programs such as Karel open a window; add -Dkarel.headless=true to run them without one)' % (
                    jb, '--enable-preview ' if p.preview else '', p.run_classpath().replace(p.root + os.sep, ''), main))
        parts.append('</ide_context>')
        return '\n'.join(parts)

    def ask_claude(self, prompt=None):
        ch = self.claude_chat()
        self.show_bottom('Claude', focus=True)
        if prompt:
            self.claude_send(prompt)

    def claude_send(self, prompt):
        ch = self.claude_chat()
        if ch.mode != 'ask':
            self.save_all(quiet=True)      # Claude edits the files on disk

        def done():
            if ch.mode != 'ask':
                self.claude_project_changed()
                if ch.preimages:
                    self.claude_review_offer(dict(ch.preimages))
        cwd = self.project.root if self.project else os.path.expanduser('~')
        jdk = self.jdk['home'] if getattr(self, 'jdk', None) else None
        ch.send(prompt, self.claude_context(), cwd, on_done=done, jdk_home=jdk)

    def claude_key(self, k):
        ch = self.claude_chat()
        page = max(1, self.r_bottom[2] - 3)
        if k == 'PgUp':
            ch.scroll += page
        elif k == 'PgDn':
            ch.scroll = max(0, ch.scroll - page)
        elif k in ('C-Up', 'M-Up', 'S-Up'):
            ch.scroll += 1
        elif k in ('C-Down', 'M-Down', 'S-Down'):
            ch.scroll = max(0, ch.scroll - 1)
        elif k == 'C-Home':
            ch.scroll = 10 ** 9
        elif k == 'C-End':
            ch.scroll = 0
        elif k == 'C-c' and ch.busy:
            ch.stop()
        elif k == 'Tab':
            self.cycle_claude_mode()
        elif ch.busy:
            return
        elif k == 'Enter':
            text = ch.input.strip()
            if text:
                ch.input = ''
                ch.input_pos = 0
                self.claude_send(text)
        elif k == 'Up' and not ch.input:
            last = [e[1] for e in ch.snapshot() if e[0] == 'user']
            if last:
                ch.input = last[-1]
                ch.input_pos = len(ch.input)
        else:
            from .util import edit_line
            r = edit_line(ch.input, getattr(ch, 'input_pos', len(ch.input)), k)
            if r is not None:
                ch.input, ch.input_pos = r

    def cycle_claude_mode(self):
        ch = self.claude_chat()
        nxt = ch.next_mode()
        desc = {'ask': 'Ask — Claude only reads the project',
                'code': 'Code — Claude edits project files and may run javac/java, ls, mkdir, git status/diff…',
                'full': 'Full — Claude may run ANY shell command and use the web'}

        def apply():
            ch.mode = nxt
            self.status('Claude mode: ' + desc[nxt])
        if nxt == 'full':
            self.popups.append(ConfirmDialog('Full access for Claude',
                                             'In Full mode Claude may run any shell command (install packages, delete files, '
                                             'use the network) without asking, in %s and beyond.\nEnable it?' % (
                                                 self.project.root if self.project else '~'),
                                             [('Enable Full', apply), ('Cancel', lambda: setattr(ch, 'mode', 'ask') or
                                                                       self.status('Claude mode: ' + desc['ask']))],
                                             default=1, danger=True))
            return
        apply()

    def claude_file_changed(self, path):
        """Claude edited/created a file: show it live in the editor and mark the changed lines."""
        import difflib
        path = os.path.realpath(path)
        if not os.path.isfile(path):
            self.claude_project_changed()
            return
        b = next((x for x in self.buffers if x.path == path), None)
        old = list(b.lines) if b else []
        if b is not None and not b.modified:
            b.reload()
        keep_focus = self.focus
        b = self.open_file(path, focus=False, push=False) or b
        self.focus = keep_focus
        if b is not None:
            marks = set()
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, b.lines, autojunk=False).get_opcodes():
                if op != 'equal':
                    marks.update(range(j1, max(j2, j1 + 1)))
            b.claude_marks, b.claude_marks_version = marks, b.version
            if marks:
                first = min(marks)
                th = self.text_rect[2] or 20
                if not (b.top <= first < b.top + th):
                    b.top = max(0, first - th // 3)
        self.status('✦ Claude edited %s' % rel(path, self.project.root if self.project else '/'))
        self.claude_project_changed()

    def claude_project_changed(self):
        self.check_external_changes()
        if self.project:
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.3)

    def claude_sessions_popup(self):
        from .claude import project_sessions, ago
        cwd = self.project.root if self.project else os.path.expanduser('~')
        sessions = project_sessions(cwd)
        if not sessions:
            self.status('No Claude Code conversations in this project yet (start one with `claude` here, or just ask in the Claude window)')
            return
        items = [ListItem(s['title'], '', s, 'bulb', right=ago(s['mtime'])) for s in sessions]
        ch = self.claude_chat()

        def pick(it):
            ch.attach(it.value)
            self.show_bottom('Claude', focus=True)
        self.popups.append(ListPopup('Continue a Claude Code conversation', items, pick, width=96))

    def claude_fullscreen(self, resume=None):
        """Hand the terminal over to the interactive Claude Code UI, then come back."""
        from .claude import find_claude, INSTALL_HINT
        exe = find_claude()
        if not exe:
            self.status(INSTALL_HINT, error=True)
            return
        if self.project:
            self.save_all(quiet=True)
        cwd = self.project.root if self.project else os.path.expanduser('~')
        self.term.suspend()
        print('\nClaude Code in %s — exit it (Ctrl+D or /exit) to return to Terminal IDEA.\n' % cwd, flush=True)
        env = dict(os.environ)
        env.pop('ANTHROPIC_API_KEY', None)
        try:
            subprocess.call([exe] + (['--resume', resume] if resume else []), cwd=cwd, env=env)
        except OSError as e:
            print('Cannot start Claude Code: %s' % e)
        finally:
            self.term.resume()
            self.resync_terminal()
            self.check_external_changes()
            if self.project:
                self.project.invalidate_tree()
                self.refresh_index(force=True)
            if self.analyzer:
                self.analyzer.schedule(0.2)

    # ================================================================ Karel
    def run_karel(self):
        """Run the current Karel program inside the IDE: no window, every command recorded for the Karel view."""
        b = self.buf
        if not b or not b.is_java:
            self.status('Open the Karel program (a Java file using karel.Karel) first')
            return
        self.karel_trace = True
        self.karel_frames, self.karel_pos, self.karel_goal, self.karel_world_name = [], 0, '', ''
        self.karel_playing, self.karel_follow = False, True
        main = self.current_file_main()
        if not main:
            self.status('No main() / run() in this file', error=True)
            return
        rc = dict(self.project.ensure_run_config(main))
        if '-Dkarel.headless' not in rc.get('vm', ''):
            rc['vm'] = (rc.get('vm', '') + ' -Dkarel.headless=true').strip()
        self.run_config_now(rc, debug=True)
        self.show_bottom('Karel', focus=False)

    def karel_frame(self, cmd, text):
        frames = getattr(self, 'karel_frames', None)
        if frames is None:
            self.karel_frames = frames = []
            self.karel_pos, self.karel_follow, self.karel_playing = 0, True, False
        frames.append((cmd, text))
        if self.karel_follow:
            self.karel_pos = len(frames) - 1
        if self.bottom_tab != 'Karel' and len(frames) == 1:
            self.show_bottom('Karel', focus=False)

    def karel_world(self, name, goal):
        self.karel_world_name, self.karel_goal = name, goal

    def karel_key(self, k):
        frames = getattr(self, 'karel_frames', [])
        n = len(frames)
        if not n:
            if k == 'Enter':
                self.run_karel()
            return
        if k in ('Right', 'l'):
            self.karel_pos = min(n - 1, self.karel_pos + 1)
        elif k in ('Left', 'h'):
            self.karel_pos = max(0, self.karel_pos - 1)
        elif k == 'Home':
            self.karel_pos = 0
        elif k == 'End':
            self.karel_pos = n - 1
        elif k == 'PgUp':
            self.karel_pos = max(0, self.karel_pos - 10)
        elif k == 'PgDn':
            self.karel_pos = min(n - 1, self.karel_pos + 10)
        elif k == ' ':
            self.karel_playing = not getattr(self, 'karel_playing', False)
            if self.karel_playing and self.karel_pos >= n - 1:
                self.karel_pos = 0
        elif k in ('+', '='):
            self.karel_speed = max(0.02, getattr(self, 'karel_speed', 0.25) / 1.5)
        elif k == '-':
            self.karel_speed = min(2.0, getattr(self, 'karel_speed', 0.25) * 1.5)
        elif k == 'g':
            self.karel_show_goal = not getattr(self, 'karel_show_goal', False)
        self.karel_follow = self.karel_pos == n - 1

    # ================================================================ local history
    def local_history(self):
        from .diffview import DiffPopup, diff_stats
        import time as _t
        b = self.buf
        if not b or not b.path:
            self.status('Local history is kept for saved files')
            return
        snaps = self.history.list(b.path)
        if not snaps:
            self.status('No local history for %s yet (snapshots are taken on every save)' % b.name)
            return
        cur = b.lines
        items = []
        for sn in snaps[:60]:
            try:
                old = self.history.read(sn).split('\n')
            except OSError:
                continue
            add, rem = diff_stats(old, cur)
            items.append(ListItem(_t.strftime('%Y-%m-%d %H:%M:%S', _t.localtime(sn['time'])), sn['label'], sn, 'file',
                                  right='+%d −%d vs now' % (rem, add)))

        def pick(it):
            text = self.history.read(it.value)

            def revert():
                b.set_text(text)
                self.status('%s reverted to %s (Ctrl+Z undoes)' % (b.name, it.label))
            self.popups.append(DiffPopup('Local history — %s' % b.name, text, b.text(), it.label + ' (' + it.detail + ')',
                                         'current', buttons=[('Revert to this version', 'r', revert)],
                                         on_jump=lambda r: b.move_to(r, 0)))
        self.popups.append(ListPopup('Local History — %s' % b.name, items, pick, width=80))

    # ================================================================ git
    def git_ok(self, quiet=False):
        g = getattr(self, 'git', None)
        if g is None or not g.exe:
            if not quiet:
                self.status('git is not installed', error=True)
            return None
        if not g.available:
            if not quiet:
                def init():
                    rc, out, err = g.init(self.project.root)
                    self.status('Initialized a git repository' if rc == 0 else err.strip(), error=rc != 0)
                self.popups.append(ConfirmDialog('Git', 'This project is not a git repository. Create one?',
                                                 [('git init', init), ('Cancel', None)]))
            return None
        return g

    def vcs_marks(self, b):
        g = getattr(self, 'git', None)
        if not g or not g.available or not b.path or not b.path.startswith(g.root):
            return {}, set()
        key = (b.version, g.head)
        hit = self._vcs_cache.get(id(b))
        if hit and hit[0] == key:
            return hit[1]
        try:
            res = g.line_changes(b.path, b.lines)
        except Exception:  # noqa: BLE001
            res = ({}, set())
        self._vcs_cache[id(b)] = (key, res)
        return res

    def git_refresh(self):
        g = self.git_ok(quiet=True)
        if not g:
            self.lists['Git'] = [([('Not a git repository — Git > Init Repository, or run "git init".', 'dim', 'i')], None)]
            return
        g.refresh_head()
        header, items = g.status()
        self._vcs_cache = {}
        sel = getattr(self, 'git_checked', None)
        if sel is None:
            sel = self.git_checked = set()
        paths = [p for _, p in items]
        self.git_items = items
        if not sel or not sel & set(paths):
            sel.clear()
            sel.update(paths)
        rows = [([('⎇ ', 'accent', 'b'), (header or g.branch(), 'bright', 'b'),
                  ('   Space select · Enter diff · Ctrl+K commit · r rollback · P push · U pull · B branches · L log', 'dim', '')], None)]
        names = {'M': 'modified', 'A': 'added', 'D': 'deleted', 'R': 'renamed', '?': 'new', 'U': 'conflict'}
        for xy, path in items:
            code = (xy[1] if xy[1] != ' ' else xy[0])
            col = {'M': 'blue', 'A': 'green', '?': 'green', 'D': 'dim', 'U': 'red', 'R': 'blue'}.get(code, 'fg')
            rows.append(([('[x] ' if path in sel else '[ ] ', 'fg', ''), (xy.replace(' ', '·') + ' ', col, 'b'),
                          (rel(path, self.project.root), col, ''), ('  ' + names.get(code, ''), 'dim', '')], ('git', path, xy)))
        if not items:
            rows.append(([('  Nothing to commit, working tree clean', 'dim', 'i')], None))
        self.lists['Git'] = rows
        self.git_branch = g.branch()

    def git_key(self, k):
        items = self.lists.get('Git', [])
        sel = self.list_sel.get('Git', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k in ('C-k', 'c'):
            self.git_commit_dialog()
        elif k in ('P', 'M-S-k'):
            self.git_push()
        elif k in ('U', 'C-t'):
            self.git_pull()
        elif k in ('B', 'b'):
            self.git_branches()
        elif k in ('F5', 'R'):
            self.git_refresh()
        elif target and target[0] == 'git':
            path, xy = target[1], target[2]
            if k == ' ':
                if path in self.git_checked:
                    self.git_checked.discard(path)
                else:
                    self.git_checked.add(path)
                self.git_refresh()
            elif k == 'Enter':
                self.git_diff(path)
            elif k == 'r':
                self.git_rollback(path, xy)
            elif k in ('l', 'L'):
                self.git_log(path)
            else:
                return False
        else:
            return False
        return True

    def git_diff(self, path=None):
        from .diffview import DiffPopup
        g = self.git_ok()
        if not g:
            return
        b = self.buf
        path = path or (b.path if b else None)
        if not path:
            return
        base = g.head_text(path) or ''
        cur_buf = next((x for x in self.buffers if x.path == path), None)
        try:
            cur = cur_buf.text() if cur_buf else open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            cur = ''
        self.popups.append(DiffPopup('Changes — %s' % rel(path, self.project.root), base, cur, 'HEAD', 'working tree',
                                     buttons=[('Rollback', 'r', lambda: self.git_rollback(path, ' M'))],
                                     on_jump=lambda r: self.open_file(path, r, 0)))

    def git_rollback(self, path, xy=' M'):
        g = self.git_ok()
        if not g:
            return

        def do():
            cur_buf = next((x for x in self.buffers if x.path == path), None)
            try:
                self.history.record(path, open(path, encoding='utf-8', errors='replace').read(), 'before rollback')
            except OSError:
                pass
            rc, out, err = g.rollback(path, untracked=xy.strip() == '??')
            if rc == 0 and cur_buf and os.path.exists(path):
                cur_buf.reload()
            self.status('Rolled back %s' % rel(path, self.project.root) if rc == 0 else err.strip(), error=rc != 0)
            self.git_refresh()
        self.popups.append(ConfirmDialog('Rollback', 'Discard your changes in %s? (they stay in Local History)' % rel(path, self.project.root),
                                         [('Rollback', do), ('Cancel', None)], default=1, danger=True))

    def git_commit_dialog(self):
        g = self.git_ok()
        if not g:
            return
        self.save_all(quiet=True)
        self.git_refresh()
        paths = [p for _, p in getattr(self, 'git_items', []) if p in self.git_checked]
        if not paths:
            self.status('Nothing to commit')
            return

        def ok(vals):
            msg, how = vals[0].strip(), vals[1]
            if not msg:
                return 'Enter a commit message'
            rc, out, err = g.commit(paths, msg, amend=how == 'Amend last commit')
            if rc != 0:
                return (err or out).strip().splitlines()[-1][:200] if (err or out).strip() else 'git commit failed'
            self.status('Committed %d file%s' % (len(paths), '' if len(paths) == 1 else 's'))
            self.git_refresh()
            if how == 'Commit and Push':
                self.git_push()
        names = ', '.join(rel(p, self.project.root) for p in paths[:4]) + ('…' if len(paths) > 4 else '')
        self.popups.append(InputDialog('Commit %d file%s: %s' % (len(paths), '' if len(paths) == 1 else 's', names),
                                       [Field('Commit message:', ''), Field('Action:', choices=['Commit', 'Commit and Push', 'Amend last commit'])],
                                       ok, width=80))

    def _git_bg(self, label, fn):
        import threading as _th
        self.status('%s…' % label)

        def work():
            rc, out, err = fn()
            text = (err or out).strip().splitlines()
            self.post(lambda: (self.status('%s: %s' % (label, 'done' if rc == 0 else (text[-1] if text else 'failed')), error=rc != 0),
                               self.git_refresh(), self.check_external_changes()))
        _th.Thread(target=work, daemon=True).start()

    def git_push(self):
        g = self.git_ok()
        if g:
            self._git_bg('Push', g.push)

    def git_pull(self):
        g = self.git_ok()
        if g:
            self.save_all(quiet=True)
            self._git_bg('Update project (pull)', g.pull)

    def git_branches(self):
        g = self.git_ok()
        if not g:
            return
        items = [ListItem(name, 'current' if cur else ('remote' if name.startswith('origin/') else 'local'), name,
                          'run' if cur else 'action') for cur, name in g.branches()]
        items.insert(0, ListItem('+ New Branch…', '', None, 'action'))

        def pick(it):
            if it.value is None:
                def ok(vals):
                    rc, out, err = g.checkout(vals[0].strip(), create=True)
                    if rc != 0:
                        return err.strip()[:200]
                    self.git_refresh()
                self.popups.append(InputDialog('New Branch', [Field('Branch name:', '')], ok, width=50))
                return
            self.save_all(quiet=True)
            rc, out, err = g.checkout(it.value)
            self.status('Checked out %s' % it.value if rc == 0 else err.strip(), error=rc != 0)
            self.check_external_changes()
            self.git_refresh()
        self.popups.append(ListPopup('Branches', items, pick, width=60))

    def git_log(self, path=None):
        from .diffview import DiffPopup
        g = self.git_ok()
        if not g:
            return
        b = self.buf
        path = path or (b.path if b else None)
        entries = g.log(path)
        if not entries:
            self.status('No history')
            return
        items = [ListItem('%s  %s' % (sha, subj), '%s %s' % (date, author), sha, 'file') for sha, date, author, subj in entries]

        def pick(it):
            if not path:
                return
            new = g.show_file(it.value, path)
            old = g.show_file(it.value + '~1', path)
            self.popups.append(DiffPopup('%s — %s' % (it.value, rel(path, self.project.root)), old, new, it.value + '~1', it.value))
        self.popups.append(ListPopup('History — %s' % (rel(path, self.project.root) if path else 'project'), items, pick, width=96))

    def git_log_project(self):
        g = self.git_ok()
        if not g:
            return
        entries = g.log(None)
        items = [ListItem('%s  %s' % (sha, subj), '%s %s' % (date, author), sha, 'file') for sha, date, author, subj in entries]

        def pick(it):
            rc, out, _ = g.run(['show', '--stat', '--format=%h %an %ad%n%n%s%n%n%b', '--date=short', it.value])
            self.popups.append(TextViewer('Commit %s' % it.value, out.split('\n'), width=100))
        self.popups.append(ListPopup('Project History', items, pick, width=100))

    def git_blame(self):
        g = self.git_ok()
        b = self.buf
        if not g or not b or not b.path:
            return
        if getattr(b, 'blame', None):
            b.blame = None
            return
        res = g.blame(b.path)
        if res is None:
            self.status('No blame information (file not committed?)')
            return
        b.blame = res
        b.blame_version = b.version

    # ================================================================ Claude review
    def claude_review_offer(self, preimages):
        changed = {}
        for path, old in preimages.items():
            try:
                new = open(path, encoding='utf-8', newline='').read() if os.path.exists(path) else None
            except OSError:
                continue
            if new != old:
                changed[path] = (old, new)
                if old is not None:
                    self.history.record(path, old, 'before Claude')
        if not changed:
            return
        self.claude_changes = changed

        def revert_all():
            for p in list(changed):
                self.claude_revert(p)
        self.popups.append(ConfirmDialog('Claude changed %d file%s' % (len(changed), '' if len(changed) == 1 else 's'),
                                         '\n'.join(rel(p, self.project.root) for p in list(changed)[:8]),
                                         [('Review', self.claude_review), ('Keep All', None), ('Revert All', revert_all)]))

    def claude_review(self):
        from .diffview import DiffPopup, diff_stats
        changed = getattr(self, 'claude_changes', {})
        if not changed:
            self.status('No pending Claude changes')
            return
        items = []
        for p, (old, new) in changed.items():
            add, rem = diff_stats((old or '').split('\n'), (new or '').split('\n'))
            items.append(ListItem(rel(p, self.project.root), 'new file' if old is None else 'deleted' if new is None else '',
                                  p, 'file', right='+%d −%d' % (add, rem)))

        def pick(it):
            old, new = changed[it.value]

            def keep():
                changed.pop(it.value, None)
                self.claude_review()
            self.popups.append(DiffPopup('Claude\'s change — %s' % it.label, old or '', new or '', 'before Claude', 'after',
                                         buttons=[('Keep', 'k', keep), ('Revert', 'r', lambda: (self.claude_revert(it.value), self.claude_review()))],
                                         on_jump=lambda r: self.open_file(it.value, r, 0)))
        self.popups.append(ListPopup('Review Claude\'s changes', items, pick, width=80))

    def claude_revert(self, path):
        old, new = self.claude_changes.pop(path, (None, None))
        try:
            if old is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                with open(path, 'w', encoding='utf-8', newline='') as f:
                    f.write(old)
        except OSError as e:
            self.status('Cannot revert %s: %s' % (path, e), error=True)
            return
        b = next((x for x in self.buffers if x.path == path), None)
        if b is not None:
            if os.path.exists(path):
                b.reload()
            else:
                self.close_tab(self.buffers.index(b), force=True)
        self.claude_project_changed()
        self.status('Reverted Claude\'s change in %s' % rel(path, self.project.root))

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
            'Alt+I\tEdit the selection with Claude (diff to review)',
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
            'Alt+A\tClaude (Tab: Ask / Code / Full mode)',
            'Alt+Shift+A\tClaude Code full screen in the project',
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


# ---------------------------------------------------------------- helpers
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


def glob_reports(pattern):
    import glob as _g
    return sorted(_g.glob(pattern, recursive=True))


def split_args(s):
    return javaparse.split_top(s, ',') if s.strip() else []


def read_lines(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read().split('\n')
    except OSError:
        return []


def rename_tokens(lines, old, new, lang='java'):
    out = []
    n = 0
    state = NORMAL
    for line in lines:
        toks, st2 = tokenize(line, state, lang)
        state = st2
        hits = [(s, e) for s, e, k in toks if k in ('ident', 'call', 'method_decl', 'constant', 'field', 'self') and line[s:e] == old]
        if hits:
            parts = []
            last = 0
            for s, e in hits:
                parts.append(line[last:s])
                parts.append(new)
                last = e
            parts.append(line[last:])
            line = ''.join(parts)
            n += len(hits)
        out.append(line)
    return out, n
