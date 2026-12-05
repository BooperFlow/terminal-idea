"""Run-related features: run configuration editor (arguments, environment, working directory), breakpoint
properties (pass count, logging, suspend, enable, mute), rerunning failed tests, test history and coverage."""
import json
import os
import re
import shlex
import subprocess
import threading
import time

from . import coverage as cov
from .util import clip, rel
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, TextViewer


def parse_env(text):
    """'A=1; B=two' or 'A=1 B=2' -> dict."""
    env = {}
    for part in re.split(r'[;\n]', text or ''):
        part = part.strip()
        if not part:
            continue
        try:
            tokens = shlex.split(part)
        except ValueError:
            tokens = [part]
        for tok in tokens:
            if '=' in tok:
                k, v = tok.split('=', 1)
                if k.strip():
                    env[k.strip()] = v
    return env


class _QuietSession:
    """Stands in for DebugSession when the Java helper runs in coverage mode."""

    def __init__(self, app):
        self.app = app

    def on_error(self, msg):
        self.app.post(lambda: self.app.status('Coverage: %s' % msg, error=True))

    def on_suspended(self, *a):
        pass

    def on_bp_state(self, *a):
        pass


def java_coverage_backend(app, rc, classes, on_data):
    from .debugger import JavaBackend, DebugError

    class JavaCoverage(JavaBackend):
        def __init__(self):
            super().__init__(app, rc)
            self.session = _QuietSession(app)
            self.data = {}

        def _event(self, f):
            kind = f[0]
            if kind == 'STARTED':
                def boot():
                    try:
                        self._req('EXCBP', '0')
                        self._req('COVER', ','.join(classes), timeout=60)
                        self._req('RESUME')
                    except DebugError as e:
                        self.session.on_error(str(e))
                threading.Thread(target=boot, daemon=True).start()
            elif kind == 'COV':
                lines = {int(x) - 1 for x in f[2].split(',') if x}
                hits = {int(x) - 1 for x in f[3].split(',') if x} if len(f) > 3 else set()
                self.data[f[1]] = (lines, hits)
            elif kind == 'COVDONE':
                data = dict(self.data)
                app.post(lambda: on_data(data))
            elif kind == 'ERR':
                self.session.on_error(f[1])
    return JavaCoverage()


class RunMixin:
    # ================================================================ run configurations
    def edit_configurations(self):
        from .languages import LANG_NAMES
        p = self.project
        items = []
        for rc in p.config['run_configs']:
            target = rc.get('main') or rc.get('file', '')
            extra = []
            if rc.get('args'):
                extra.append('args')
            if rc.get('env'):
                extra.append('env')
            if rc.get('cwd'):
                extra.append('cwd')
            items.append(ListItem(rc['name'], '%s · %s' % (LANG_NAMES.get(rc.get('lang', 'java'), '?'), target), ('edit', rc),
                                  'run', right=', '.join(extra)))
        items.append(ListItem('', sep=True))
        items.append(ListItem('+ Add Java Application…', '', ('new', 'java'), 'action'))
        items.append(ListItem('+ Add Program File (C, C++, Python, Rust, Go, JavaScript, TypeScript, Kotlin)…', '', ('new', 'file'), 'action'))
        self.popups.append(ListPopup('Run/Debug Configurations', items, lambda it: self.edit_run_config(*it.value[::-1]) if it.value[0] == 'edit'
                                     else self.new_run_config(it.value[1]), width=100))

    def new_run_config(self, kind):
        from .languages import lang_of
        b = self.buf
        if kind == 'java':
            main = self.current_file_main() or (self.project.main_classes()[0][0] if self.project.main_classes() else '')
            rc = {'name': 'New Application', 'main': main, 'args': '', 'vm': ''}
        else:
            f = b.path if b and b.path and b.lang and b.lang != 'java' else ''
            rc = {'name': os.path.basename(f) or 'New Program', 'lang': lang_of(f) if f else 'python',
                  'file': os.path.relpath(f, self.project.root) if f else '', 'args': '', 'vm': ''}
        self.edit_run_config(rc, new=True)

    def edit_run_config(self, rc, new=False):
        from .languages import lang_of
        p = self.project
        java = rc.get('lang', 'java') == 'java'
        fields = [Field('Name:', rc['name']),
                  Field('Main class:' if java else 'File (relative to the project):', rc.get('main', '') if java else rc.get('file', '')),
                  Field('Program arguments:', rc.get('args', '')),
                  Field('VM options:' if java else 'Interpreter / runtime options:', rc.get('vm', '')),
                  Field('Environment variables (NAME=value; …):', rc.get('env', '')),
                  Field('Working directory (empty = default):', rc.get('cwd', ''), path=True),
                  Field('Before launch:', choices=['Build', 'Nothing'])]
        fields[6].choice = 1 if rc.get('build') == 'no' else 0

        def ok(vals):
            name, target, args, vm, env, cwd, before = [v.strip() if isinstance(v, str) else v for v in vals]
            if not name or not target:
                return 'Name and %s are required' % ('main class' if java else 'file')
            try:
                shlex.split(args)
                shlex.split(vm)
            except ValueError as e:
                return 'Bad quoting: %s' % e
            names = {r['name'] for r in p.config['run_configs'] if r is not rc}
            if name in names:
                return 'A configuration named "%s" already exists' % name
            if cwd and not os.path.isdir(os.path.join(p.root, os.path.expanduser(cwd))):
                return 'Working directory does not exist: %s' % cwd
            rc.update(name=name, args=args, vm=vm, env=env, cwd=cwd, build='no' if before == 'Nothing' else 'yes')
            if java:
                rc['main'] = target
            else:
                if not os.path.isfile(os.path.join(p.root, target)):
                    return 'File not found: %s' % target
                rc['file'] = target
                rc['lang'] = lang_of(target, p.config.get('lang')) or rc.get('lang', 'python')
            if new and rc not in p.config['run_configs']:
                p.config['run_configs'].append(rc)
            p.config['selected'] = name
            p.save_config()
            self.status('Saved run configuration "%s"' % name)

        def copy(d):
            d.done = True
            c = dict(rc, name=rc['name'] + ' (copy)')
            self.edit_run_config(c, new=True)

        def delete(d):
            d.done = True
            if rc in p.config['run_configs']:
                p.config['run_configs'].remove(rc)
                if p.config.get('selected') == rc['name']:
                    p.config.pop('selected', None)
                p.save_config()
                self.status('Deleted run configuration "%s"' % rc['name'])
        btns = [] if new else [('Copy Ctrl+D', 'C-d', copy), ('Delete Ctrl+Y', 'C-y', delete)]
        self.popups.append(InputDialog('%s Configuration' % ('New' if new else 'Run/Debug'), fields, ok, width=84, buttons=btns,
                                       hint='Environment example: DEBUG=1; DATA_DIR=./data · Working directory is relative to the project'))

    def rc_env(self, rc, env=None):
        env = dict(env if env is not None else os.environ)
        env.update(parse_env(rc.get('env', '')))
        return env

    def rc_cwd(self, rc, default):
        c = (rc.get('cwd') or '').strip()
        if not c:
            return default
        return os.path.normpath(os.path.join(self.project.root, os.path.expanduser(c)))

    # ================================================================ breakpoints
    def _bp_props(self):
        bp = getattr(self, 'bp_props', None)
        if bp is None:
            bp = self.bp_props = {}
        return bp

    def all_breakpoints(self, langs):
        if getattr(self, 'bp_muted', False):
            return []
        props = self._bp_props()
        return [x for x in super().all_breakpoints(langs) if props.get(x[0], {}).get('enabled', True)]

    def toggle_breakpoint(self, row=None, b=None):
        b = b or self.buf
        r = b.row if b and row is None else row
        had = b is not None and b.path and r in self.breakpoints.get(b.path, {})
        super().toggle_breakpoint(row, b)
        if had and b is not None:
            self._bp_props().pop((b.path, r), None)

    def edit_breakpoint_condition(self):
        self.breakpoint_properties()

    def breakpoint_properties(self, path=None, row=None):
        b = self.buf
        if path is None:
            if not b or not b.path or not b.lang:
                return
            path, row = b.path, b.row
        cur = self.breakpoints.get(path, {}).get(row, '')
        props = self._bp_props().get((path, row), {})
        fields = [Field('Condition (suspend only when true; empty = always):', cur),
                  Field('Pass count (suspend on the N-th hit; empty = every hit):', str(props.get('pass', '') or '')),
                  Field('Log expression (evaluated and printed on every hit):', props.get('log', '')),
                  Field('Suspend the program:', choices=['yes', 'no (only log)']),
                  Field('Enabled:', choices=['yes', 'no'])]
        fields[3].choice = 0 if props.get('suspend', True) else 1
        fields[4].choice = 0 if props.get('enabled', True) else 1

        def ok(vals):
            cond, passc, log, susp, en = [v.strip() for v in vals]
            if passc and not passc.isdigit():
                return 'Pass count must be a number'
            existed = row in self.breakpoints.get(path, {})
            self.breakpoints.setdefault(path, {})[row] = cond
            pr = {'pass': int(passc) if passc else 0, 'log': log, 'suspend': susp == 'yes', 'enabled': en == 'yes'}
            if pr == {'pass': 0, 'log': '', 'suspend': True, 'enabled': True}:
                self._bp_props().pop((path, row), None)
            else:
                self._bp_props()[(path, row)] = pr
            if self.debug and self.debug.active:
                if pr['enabled'] and not getattr(self, 'bp_muted', False):
                    self.debug.set_breakpoint(path, row, cond)
                elif existed:
                    self.debug.remove_breakpoint(path, row)
            what = []
            if cond:
                what.append('when ' + cond)
            if pr['pass']:
                what.append('on hit #%d' % pr['pass'])
            if log:
                what.append('logs ' + log)
            if not pr['suspend']:
                what.append('no suspend')
            if not pr['enabled']:
                what.append('disabled')
            self.status('Breakpoint at line %d%s' % (row + 1, (': ' + ', '.join(what)) if what else ''))
        self.popups.append(InputDialog('Breakpoint — %s:%d' % (os.path.basename(path), row + 1), fields, ok, width=78,
                                       hint='Examples: i == 5 · name.equals("Bob") · x > 10 && y < 0'))

    def toggle_mute_breakpoints(self):
        self.bp_muted = not getattr(self, 'bp_muted', False)
        s = self.debug
        if s and s.active:
            for path, rows in self.breakpoints.items():
                for r, cond in rows.items():
                    if self.bp_muted:
                        s.remove_breakpoint(path, r)
                    elif self._bp_props().get((path, r), {}).get('enabled', True):
                        s.set_breakpoint(path, r, cond)
        self.status('Breakpoints %s' % ('muted' if self.bp_muted else 'active'))

    def shift_breakpoints(self, path, row, delta):
        super().shift_breakpoints(path, row, delta)
        props = self._bp_props()
        mine = {k: v for k, v in props.items() if k[0] == path}
        if not mine or not delta:
            return
        for k in mine:
            props.pop(k)
        for (p, r), v in mine.items():
            nr = max(row, r + delta) if r > row else r
            props[(p, nr)] = v

    def logpoint(self, path, row):
        """The expression of a breakpoint that only logs (the debugger prints it and goes on), or None."""
        pr = self._bp_props().get((path, row)) or {}
        if pr.get('log') and not pr.get('suspend', True) and pr.get('enabled', True) and not pr.get('pass'):
            return pr['log']
        return None

    def logpoint_line(self, path, line, text):
        """What a logpoint has printed, in the console of the program."""
        def show():
            if self.run_console:
                self.run_console.write('⚑ %s:%d  %s\n' % (os.path.basename(path or '?'), line, text), 'sys')
            self.dirty = True
        self.post(show)

    def start_debug(self, rc):
        self.bp_hits = {}
        return super().start_debug(rc)

    def debug_suspended(self, s):
        if s.active and s.reason == 'breakpoint' and s.location:
            key = s.location
            pr = self._bp_props().get(key)
            if pr:
                hits = getattr(self, 'bp_hits', {})
                self.bp_hits = hits
                hits[key] = hits.get(key, 0) + 1
                if pr.get('log'):
                    v = s.evaluate(pr['log'])
                    self.run_console.write('⚑ %s:%d  %s = %s\n' % (os.path.basename(key[0]), key[1] + 1, pr['log'], v.value), 'sys')
                if (pr.get('pass') and hits[key] < pr['pass']) or not pr.get('suspend', True):
                    s.resume()
                    return
        super().debug_suspended(s)

    # ================================================================ tests: rerun failed, history, Claude
    def failed_tests(self):
        return [r for r in getattr(self, 'test_results', []) if r[2] == 'failed']

    def rerun_failed_tests(self):
        failed = self.failed_tests()
        fw = getattr(self, 'test_framework', None)
        if not failed or not fw:
            self.status('No failed tests to rerun')
            return
        sel = self.failed_selectors(fw)
        self.run_tests(selector=sel)

    def tests_done(self, rc, output, ms, report_paths):
        super().tests_done(rc, output, ms, report_paths)
        res = getattr(self, 'test_results', [])
        entry = {'time': time.time(), 'fw': getattr(self, 'test_framework', ''), 'ms': ms, 'rc': rc,
                 'passed': sum(1 for r in res if r[2] == 'passed'), 'failed': sum(1 for r in res if r[2] == 'failed'),
                 'skipped': sum(1 for r in res if r[2] == 'skipped'),
                 'failures': [('%s.%s' % (r[0], r[1]) if r[0] else r[1], (r[4] or '').split('\n')[0][:200]) for r in res if r[2] == 'failed'][:50]}
        path = os.path.join(self.project.cfg_dir, 'test-history.json')
        try:
            with open(path, encoding='utf-8') as f:
                hist = json.load(f)
        except (OSError, ValueError):
            hist = []
        hist.append(entry)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(hist[-40:], f, indent=1)
        except OSError:
            pass
        if self.lists.get('Tests'):
            segs = self.lists['Tests'][0][0]
            if segs and segs[-1][1] == 'dim':
                segs[-1] = (segs[-1][0] + self.ai(' · F: rerun failed · H: history · c: ask Claude'), 'dim', '')

    def test_history_popup(self):
        path = os.path.join(self.project.cfg_dir, 'test-history.json')
        try:
            with open(path, encoding='utf-8') as f:
                hist = json.load(f)
        except (OSError, ValueError):
            hist = []
        if not hist:
            self.status('No test runs yet (Ctrl+Alt+R runs the tests)')
            return
        items = []
        for e in reversed(hist):
            ok = not e.get('failed')
            items.append(ListItem('%s  %s' % ('✓' if ok else '✗', time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['time']))),
                                  '%d passed, %d failed%s · %s · %.1f s' % (e['passed'], e['failed'],
                                                                         ', %d skipped' % e['skipped'] if e.get('skipped') else '',
                                                                         e.get('fw', ''), e.get('ms', 0) / 1000.0),
                                  e, 'run' if ok else 'error'))

        def pick(it):
            e = it.value
            lines = ['# %s — %d passed, %d failed' % (time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['time'])), e['passed'], e['failed']), '']
            for name, msg in e.get('failures', []):
                lines += ['✗ ' + name, '    ' + msg, '']
            if not e.get('failures'):
                lines.append('All tests passed.')
            self.popups.append(TextViewer('Test run', lines, width=110))
        self.popups.append(ListPopup('Test History', items, pick, width=90))

    def tests_key(self, k):
        items = self.lists.get('Tests', [])
        sel = self.list_sel.get('Tests', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'F':
            self.rerun_failed_tests()
        elif k == 'H':
            self.test_history_popup()
        elif k == 'C':
            self.run_tests_with_coverage()
        elif k == 'c' and target and target[0] == 'test':
            self.explain_test_failure(target)
        else:
            return super().tests_key(k)
        return True

    # ================================================================ coverage
    def run_with_coverage(self):
        self._coverage_run = True
        try:
            self.action_run()
        finally:
            self._coverage_run = False

    def run_config_now(self, rc, debug=False):
        if getattr(self, '_coverage_run', False) and not debug:
            if self.run_session and self.run_session.alive:
                self.run_session.stop()
            self.last_run_config = rc['name']
            lang = rc.get('lang', 'java')
            if lang == 'java':
                self.action_build(then=lambda: self.start_coverage(rc))
            else:
                self.save_all(quiet=True)
                self.start_coverage(rc)
            return
        if rc.get('build') == 'no' and rc.get('lang', 'java') == 'java' and not debug:
            if self.run_session and self.run_session.alive:
                self.run_session.stop()
            self.last_run_config = rc['name']
            self.start_run(rc)
            return
        return super().run_config_now(rc, debug)

    def _cov_console(self, cmd):
        from .javatools import Console
        self.run_console = Console()
        self.run_console.write('Coverage run: ' + ' '.join(shlex.quote(c) for c in cmd) + '\n', 'sys')
        self.run_input = ''
        self.run_scroll = 0
        return self.run_console

    def _cov_run(self, cmd, cwd, env, on_exit, label):
        from .javatools import RunSession
        console = self._cov_console(cmd)

        def exited(sess):
            if sess is self.run_session:
                self.status('Process finished with exit code %d — collecting coverage…' % sess.exit_code)
                on_exit(sess)
        self.run_session = RunSession(self, cmd, cwd, console, exited, env=env)
        try:
            self.run_session.start()
        except OSError as e:
            console.write('Cannot start: %s\n' % e, 'err')
            return
        self.show_bottom('Run', focus=True)
        self.status('Running %s with coverage' % label)

    def start_coverage(self, rc):
        lang = rc.get('lang', 'java')
        root = self.project.root
        cov_dir = os.path.join(root, 'out', 'coverage')
        os.makedirs(cov_dir, exist_ok=True)
        if lang == 'python':
            try:
                cmd, cwd, env = self.program_command(rc)
            except (RuntimeError, ValueError) as e:
                self.status(str(e), error=True)
                return
            out = os.path.join(cov_dir, 'python.json')
            if os.path.exists(out):
                os.remove(out)
            src = self.rc_file(rc)
            i = cmd.index(src)
            cmd = cmd[:2] + [cov.PY_HELPER, out, root] + cmd[2:i] + [src] + cmd[i + 1:]
            files = [f for f in self.project.walk_files(None, ('.py',), limit=2000) if '/test' not in f.replace(os.sep, '/')]

            def done(sess):
                data = cov.python_results(out, files)
                self.set_coverage(data, rc['name']) if data else self.status('No coverage data', error=True)
            self._cov_run(cmd, cwd, env, done, rc['name'])
        elif lang in ('c', 'cpp'):
            self._coverage_c(rc, cov_dir)
        elif lang == 'rust':
            self._coverage_rust(rc, cov_dir)
        elif lang == 'java':
            self._coverage_java(rc)
        else:
            self.status('Coverage is supported for Java, Python, C, C++ and Rust', error=True)

    def _coverage_c(self, rc, cov_dir):
        from .languages import c_build_command
        from .osdep import EXE
        src = self.rc_file(rc)
        stem = os.path.splitext(os.path.basename(src))[0]
        exe = os.path.join(cov_dir, stem + EXE)
        for f in os.listdir(cov_dir):
            if f.endswith(('.gcda', '.gcno')):
                try:
                    os.remove(os.path.join(cov_dir, f))
                except OSError:
                    pass
        cmd = c_build_command(src, rc['lang'], exe, self.project.config)
        if not cmd:
            self.status('No C/C++ compiler found', error=True)
            return
        cmd = cmd[:1] + ['--coverage', '-fprofile-update=atomic'] + cmd[1:]
        self.status('Compiling %s with coverage…' % os.path.basename(src))
        cwd = os.path.dirname(src)

        def work():
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=300)
                ok, out = r.returncode == 0, r.stderr + r.stdout
            except (OSError, subprocess.TimeoutExpired) as e:
                ok, out = False, str(e)

            def go():
                if not ok:
                    self.c_build_done(False, out, 0, cmd, None)
                    return
                run_cmd, run_cwd, env = self.program_command(rc)
                run_cmd = [exe] + run_cmd[1:]

                def done(sess):
                    data, err = cov.gcov_results(cov_dir, cwd)
                    self.set_coverage(data, rc['name']) if data else self.status('Coverage: %s' % err, error=True)
                self._cov_run(run_cmd, run_cwd, env, done, rc['name'])
            self.post(go)
        threading.Thread(target=work, daemon=True).start()

    def _coverage_rust(self, rc, cov_dir):
        from .languages import cargo, cargo_root, cargo_bin_for, rustc_build_command, parse_cargo_json
        from .osdep import EXE
        src = self.rc_file(rc)
        cr = cargo_root(src, self.project.root)
        for f in os.listdir(cov_dir):
            if f.endswith(('.profraw', '.profdata')):
                try:
                    os.remove(os.path.join(cov_dir, f))
                except OSError:
                    pass
        env = dict(os.environ, RUSTFLAGS=(os.environ.get('RUSTFLAGS', '') + ' -C instrument-coverage').strip(), CARGO_TERM_COLOR='never')
        if cr:
            cg = cargo()
            if not cg:
                self.status('cargo not found', error=True)
                return
            env['CARGO_TARGET_DIR'] = os.path.join(cr, 'target', 'coverage')
            name = cargo_bin_for(cr, src)
            cmd, cwd = [cg, 'build', '--message-format=json'] + (['--bin', name] if name else []), cr
        else:
            exe = os.path.join(cov_dir, os.path.splitext(os.path.basename(src))[0] + EXE)
            cmd, cwd = rustc_build_command(src, exe, self.project.config) + ['-C', 'instrument-coverage'], os.path.dirname(src)
        self.status('Compiling %s with coverage instrumentation…' % os.path.basename(src))

        def work():
            try:
                r = subprocess.run(cmd, capture_output=True, cwd=cwd, timeout=1800, env=env)
                ok = r.returncode == 0
                out, err = r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')
            except (OSError, subprocess.TimeoutExpired) as e:
                ok, out, err = False, '', str(e)
            binary = None
            if ok:
                if cr:
                    _, exes = parse_cargo_json(out, cwd)
                    binary = exes[-1][1] if exes else None
                else:
                    binary = exe

            def go():
                if not ok or not binary:
                    self.c_build_done(False, err, 0, cmd, None)
                    return
                run_cmd, run_cwd, renv = self.program_command(rc)
                renv = dict(renv, LLVM_PROFILE_FILE=os.path.join(cov_dir, 'rust-%p-%m.profraw'))

                def done(sess):
                    data, e2 = cov.rust_results(cov_dir, [binary], cwd)
                    self.set_coverage(data, rc['name']) if data else self.status('Coverage: %s' % e2, error=True)
                self._cov_run([binary] + run_cmd[1:], run_cwd, renv, done, rc['name'])
            self.post(go)
        threading.Thread(target=work, daemon=True).start()

    def _coverage_java(self, rc):
        try:
            cmd, cwd, env = self.java_command(rc, debug=True)
        except (RuntimeError, ValueError) as e:
            self.status(str(e), error=True)
            return
        classes = sorted({(info.package + '.' if info.package else '') + t.binary
                          for name, q, f, t, info in self.project.classes() if t.outer is None})
        if not classes:
            self.status('No Java classes found', error=True)
            return
        state = {}

        def on_data(raw):
            data = {}
            for src, (lines, hits) in raw.items():
                p = self.resolve_source(src)
                if p:
                    data[p] = (lines, hits & lines)
            state['done'] = True
            self.set_coverage(data, rc['name']) if data else self.status('No coverage data (was the program compiled with -g?)', error=True)
            backend.close()
        backend = java_coverage_backend(self, rc, classes, on_data)
        console = self._cov_console(cmd)

        def exited(prog):
            if prog is self.run_session:
                self.status('Process finished with exit code %d — collecting coverage…' % prog.exit_code)

                def late():
                    if not state.get('done'):
                        self.status('No coverage data arrived (the program may have been killed)', error=True)
                threading.Timer(8, lambda: self.post(late)).start()
        try:
            self.run_session = backend.launch(cmd, cwd, console, env, exited)
        except OSError as e:
            self.status('Cannot start: %s' % e, error=True)
            return
        self.show_bottom('Run', focus=True)
        self.status('Running %s with coverage' % rc['name'])

    def run_tests_with_coverage(self):
        from . import buildsys
        fw = buildsys.detect_tests(self.project, self.buf.lang if self.buf else None)
        if fw != 'pytest':
            self.status('Test coverage works for pytest; for Java/C/C++/Rust programs use Run > Run with Coverage', error=True)
            return
        self._tests_coverage = True
        self.run_tests()

    def set_coverage(self, data, label=''):
        self.coverage = {os.path.realpath(p): v for p, v in (data or {}).items()}
        self.coverage_label = label
        self.coverage_rows()
        self.show_bottom('Coverage', focus=False)
        hit, total = cov.summary(self.coverage)
        self.status('Coverage of %s: %d%% (%d of %d lines)' % (label, (100 * hit // total) if total else 0, hit, total))

    def coverage_rows(self):
        root = self.project.root
        data = getattr(self, 'coverage', {}) or {}
        hit, total = cov.summary(data)
        pct = (100 * hit // total) if total else 0
        rows = [([('Coverage: ', 'bright', 'b'), ('%d%%' % pct, 'green' if pct >= 80 else 'yellow' if pct >= 50 else 'red', 'b'),
                  ('  %d/%d lines — %s' % (hit, total, getattr(self, 'coverage_label', '')), 'fg', ''),
                  ('   Enter: open · x: hide marks · R: rerun with coverage', 'dim', '')], None)]
        for p in sorted(data, key=lambda p: rel(p, root)):
            lines, hits = data[p]
            if not lines:
                continue
            fp = 100 * len(hits) // len(lines)
            bar = '█' * (fp // 10) + '░' * (10 - fp // 10)
            first_miss = min(lines - hits) if lines - hits else min(lines)
            rows.append(([('%4d%% ' % fp, 'green' if fp >= 80 else 'yellow' if fp >= 50 else 'red', 'b'), (bar + ' ', 'green' if fp >= 80 else 'yellow' if fp >= 50 else 'red', ''),
                          ('%4d/%-4d ' % (len(hits), len(lines)), 'dim', ''), (rel(p, root), 'link', '')], (p, first_miss, 0)))
        self.lists['Coverage'] = rows

    def coverage_key(self, k):
        if k == 'x':
            self.coverage = {}
            self.lists['Coverage'] = []
            self.status('Coverage marks hidden')
            return True
        if k == 'R':
            self.run_with_coverage()
            return True
        return False

    def coverage_mark(self, b, li):
        data = getattr(self, 'coverage', None)
        if not data or not b.path:
            return None
        ent = data.get(b.path)
        if not ent or getattr(b, '_cov_version', None) not in (None, b.version) and b.modified:
            return None
        lines, hits = ent
        if li in hits:
            return 'hit'
        if li in lines:
            return 'miss'
        return None
