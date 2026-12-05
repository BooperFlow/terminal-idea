"""Tests on save: the tests that belong to the saved files and the ones that failed run by themselves."""
import os
import re
import time
from types import SimpleNamespace

from . import buildsys, javaparse
from .actutil import read_lines
from .languages import lang_of
from .testdebug import test_rows

NAMES = {'python': r'test_.+\.py|.+_test\.py', 'java': r'.+Tests?\.java|Test.+\.java', 'go': r'.+_test\.go', 'javascript': r'.+\.(?:test|spec)\.\w+', 'rust': r'.+\.rs'}
EXTS = {'python': ('.py',), 'java': ('.java',), 'go': ('.go',), 'javascript': ('.js', '.mjs', '.cjs', '.ts', '.mts'), 'rust': ('.rs',)}
FRAMEWORKS = {'python': ('pytest',), 'java': ('junit', 'maven', 'gradle'), 'go': ('gotest',), 'javascript': ('nodetest',), 'rust': ('cargo',), 'c': ('ctest',)}


def family(path):
    lang = lang_of(path)
    return {'typescript': 'javascript', 'cpp': 'c'}.get(lang, lang)


def is_test(path, lang, root):
    folders = os.path.relpath(path, root).split(os.sep)[:-1]
    return bool(re.fullmatch(NAMES[lang], os.path.basename(path)) or lang == 'javascript' and {'test', 'tests'} & set(folders))


def related(project, path):
    """Test files of a source file: by their names, otherwise the ones that mention it."""
    lang, root = family(path), project.root
    if is_test(path, lang, root):
        return [path]
    files = [f for f in project.walk_files(None, EXTS[lang], limit=5000) if is_test(f, lang, root)]
    if lang == 'go':
        return [f for f in files if os.path.dirname(f) == os.path.dirname(path)]
    stem = os.path.splitext(os.path.basename(path))[0]
    if stem in ('__init__', 'index', 'mod'):
        stem = os.path.basename(os.path.dirname(path))
    near = [f for f in files if re.sub(r'^test_?|[._]?(tests?|spec)$', '', os.path.splitext(os.path.basename(f))[0], flags=re.I).lower() == stem.lower()]
    word = re.compile(r'(?<!\w)%s(?!\w)' % re.escape(stem))
    return near or [f for f in files if any(word.search(line) for line in read_lines(f))][:30]


def selectors(fw, files):
    """What run_tests() needs to run the tests of these files; [] when there are none."""
    res = []
    for f in files:
        lines = read_lines(f)
        if fw == 'pytest':
            res.append(f)
        elif fw in ('junit', 'maven', 'gradle'):
            cls = os.path.splitext(os.path.basename(f))[0]
            package = javaparse.parse('\n'.join(lines), cls).package
            res.append('%s.%s' % (package, cls) if package else cls)
        else:
            b = SimpleNamespace(path=f, lang=lang_of(f), lines=lines)
            for r in test_rows(b):
                m = re.search(r'''\b(?:func|fn)\s+(\w+)|\b(?:test|it)\s*\(\s*(['"`])(.*?)\2''', '\n'.join(lines[r:r + 5]))
                if m:
                    res.append(m.group(1) or m.group(3))
    return list(dict.fromkeys(res))


def pytest_id(root, cls, name):
    """('tests.test_a.TestX', 'test_b[1]') -> /root/tests/test_a.py::TestX::test_b"""
    parts = cls.split('.')
    for i in range(len(parts), 0, -1):
        f = os.path.join(root, *parts[:i]) + '.py'
        if os.path.isfile(f):
            return '::'.join([f] + parts[i:] + [name.split('[')[0]])
    return None


class AutoTestMixin:
    tests_running = False
    tests_quiet = False              # started by a save: the windows open only when a test fails
    tests_due_at = 0

    def toggle_tests_on_save(self):
        cfg = self.project.config
        cfg['tests_on_save'] = not cfg.get('tests_on_save')
        self.project.save_config()
        self.tests_due = set()
        self.status('Tests run after every save: the failed ones and those of the saved file' if cfg['tests_on_save'] else 'Tests do not run by themselves')

    def save_buffer(self, b, overwrite=False, ask=True):
        edited = b.modified
        ok = super().save_buffer(b, overwrite, ask)
        if ok and edited and b.path and self.project and self.project.config.get('tests_on_save') and family(b.path) in FRAMEWORKS:
            self.tests_due = getattr(self, 'tests_due', set()) | {b.path}
            self.tests_due_at = time.time() + 0.5
        return ok

    def autosave_tick(self):
        super().autosave_tick()
        if self.tests_quiet and not self.tests_running and not self.build_running:          # it did not compile
            self.tests_quiet = False
        if getattr(self, 'tests_due', None) and time.time() > self.tests_due_at and not self.tests_running and not self.build_running:
            self.run_due_tests()

    def run_due_tests(self):
        project = self.project
        due = {f for f in self.tests_due if f.startswith(project.root + os.sep)}
        if not due or not project.trusted or (project.config.get('container') and not self.container):
            self.tests_due = set()
            return
        lang = family(sorted(due)[0])
        fw = buildsys.detect_tests(project, lang)
        if fw == 'junit' and ((self.run_session and self.run_session.alive) or (self.debug and self.debug.active)):
            return                                  # building would take the classes away from the running program
        now = {f for f in due if family(f) == lang}
        self.tests_due = due - now
        if fw not in FRAMEWORKS[lang]:
            return
        sels = []
        if fw != 'ctest':
            files = [f for path in sorted(now) for f in related(project, path)]
            sels = selectors(fw, list(dict.fromkeys(files)))
            sels += [s for s in self.failed_selectors(fw) if s not in sels]
            if not sels:
                return
        self.tests_quiet = True
        self.run_tests(selector=sels or None, lang=lang)

    def failed_selectors(self, fw):
        """The failed tests of the last run in the form run_tests() needs."""
        if fw != getattr(self, 'test_framework', None):
            return []
        res = []
        for cls, name, *_ in self.failed_tests():
            n = name.split('(')[0]
            if fw in ('maven', 'junit'):
                res.append('%s#%s' % (cls, n))
            elif fw == 'gradle':
                res.append('%s.%s' % (cls, n))
            elif fw == 'pytest':
                res.append(pytest_id(self.project.root, cls, name))
            elif fw == 'gotest':
                res.append(n.split('/')[0])
            else:
                res.append(n)
        return list(dict.fromkeys(s for s in res if s))

    def stream_commands(self, title, commands, cwd, on_done, console_attr='build_console', here=False):
        tests = console_attr == 'test_console'
        self.tests_running = self.tests_running or tests

        def done(rc, out, ms):
            self.tests_running = self.tests_running and not tests
            on_done(rc, out, ms)
        super().stream_commands(title, commands, cwd, done, console_attr, here)

    def tests_done(self, rc, output, ms, report_paths):
        super().tests_done(rc, output, ms, report_paths)
        quiet, self.tests_quiet = self.tests_quiet, False
        if quiet and (self.failed_tests() or (rc and not self.test_results)):
            self.show_bottom('Tests', focus=False)

    def show_bottom(self, tab, focus=False):
        if self.tests_quiet and not focus and tab in ('Tests', 'Build'):
            return
        super().show_bottom(tab, focus)

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'Run':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Rerun Failed Tests')
                on = self.project and self.project.config.get('tests_on_save')
                items.insert(at + 1, ('Stop Running Tests on Save' if on else 'Run Tests on Save', '', self.toggle_tests_on_save))
        return menus
