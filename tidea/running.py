"""Build, run, tests, the debugger and Karel."""
import os
import re
import shlex
import shutil
import subprocess
import time

from . import javaparse, languages, textfile
from .codeinsight import class_name
from .javatools import RunSession, java_bin
from .project import is_runnable
from .util import rel, word_bounds
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, TextViewer
from .actutil import read_lines


class RunningMixin:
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
        if bs and not (then and b and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm')):
            self.tool_build(bs, then)
            return
        self.save_all(quiet=True)
        self.build_running = True
        self.status('Building…')
        self.builder.build(lambda ok, diags, ms, err: self.java_built(ok, diags, ms, err, then))

    def java_built(self, ok, diags, ms, err, then=None):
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
        if 0 < self.project.java_there < self.project.jdk_major:
            items.append(([('  Compiled for Java %d: that version runs the program' % self.project.java_there, 'dim', '')], None))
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

    # ---------------------------------------------------------------- build tools & tests
    def stream_commands(self, title, commands, cwd, on_done, console_attr='build_console', here=False):
        """Run commands one after another in the background, streaming output into a console. here: on this computer, also when the project runs elsewhere."""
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
                    p = subprocess.Popen(cmd if here else self.place_command(cmd, cwd), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                except OSError as e:
                    console.write('%s\n' % e, 'err')
                    rc = 127
                    break
                for raw in p.stdout:
                    line = raw.decode('utf-8', 'replace')
                    line = line if here else self.place_output(line)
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
        self.stream_commands('Classpath: %s' % bs, [cmd], self.project.root, done, console_attr='cp_console', here=True)

    def run_tests(self, selector=None, lang=None, debug=False):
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
            ctest = shutil.which('ctest') or (languages.elsewhere and 'ctest')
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
            cmds = [javac_cmd() + ['-encoding', textfile.common_encoding(test_files), '-g', '-d', out_test, '-cp', cp] + p.processor_flags() + test_files,
                    [java_bin(), '-jar', jar, '--class-path', cp, '--reports-dir', rep, '--disable-banner',
                     '--details=tree'] + ([a for s_ in sels for a in ('--select-method' if '#' in s_ else '--select-class', s_)] if sels else ['--scan-class-path'])]
            reports = lambda: glob_reports(os.path.join(rep, '*.xml'))
            for f in glob_reports(os.path.join(rep, '*.xml')):
                os.remove(f)
        if not cmds:
            self.status('Test tool for %s is not installed' % fw, error=True)
            return
        if debug:
            if fw == 'junit':
                self.action_build(then=lambda: self.debug_tests(fw, cmds, root, sels))
            else:
                self.debug_tests(fw, cmds, root, sels)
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
                          (', %d skipped' % skipped if skipped else '', 'dim', ''), ('   %.1f s   Enter: go to test · Space: details · D: debug · o: output · R: rerun' % (ms / 1000.0), 'dim', '')], None))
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
        pats = [re.compile(r'\b(?:void|def|func)\s+%s\s*\(' % re.escape(name.split('(')[0].split('[')[0])),
                re.compile(r'''\b(?:test|it)\s*\(\s*(['"`])%s\1''' % re.escape(name))]
        cands = [f for f in self.project.walk_files(None, ('.java', '.py', '.cpp', '.c', '.rs', '.go', '.js', '.ts', '.mjs', '.mts'), limit=5000)
                 if not simple or os.path.splitext(os.path.basename(f))[0] in (simple, simple.split('$')[0]) or f.endswith(('.py', '.rs', '.go', '.js', '.ts', '.mjs', '.mts'))]
        if any(f.endswith('.rs') for f in cands):
            pats.insert(0, re.compile(r'\bfn\s+%s\s*\(' % re.escape(name)))
        for f in cands:
            for i, l in enumerate(read_lines(f)):
                if any(p.search(l) for p in pats):
                    self.open_file(f, i, l.find(name.split('(')[0]))
                    return True
        self.status('Cannot find the source of %s' % name)
        return False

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

    def run_test_at(self, b, row, debug=False):
        """Gutter ▶ on a test: run (or debug) just that test."""
        from . import buildsys
        line = b.lines[row]
        if b.lang == 'go':
            m = re.match(r'\s*func\s+(Test\w*)', line)
            if m:
                self.run_tests(selector=m.group(1), lang='go', debug=debug)
            return
        if b.lang in ('javascript', 'typescript'):
            m = re.match(r"\s*(?:test|it)\s*\(\s*(['\"`])(.*?)\1", line)
            if m:
                self.run_tests(selector=m.group(2), lang=b.lang, debug=debug)
            return
        if b.lang == 'rust':
            for r in range(row, min(row + 6, len(b.lines))):
                m = re.search(r'\bfn\s+(\w+)', b.lines[r])
                if m:
                    self.run_tests(selector=m.group(1), lang='rust', debug=debug)
                    return
            return
        if b.lang == 'python':
            m = re.match(r'\s*(?:async\s+)?def\s+(test\w*)', line)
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
                self.run_tests(selector=sel, lang='python', debug=debug)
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
            self.run_tests(selector=('%s#%s' % (cls, m.group(1))) if fw != 'gradle' else '%s.%s' % (cls, m.group(1)), lang='java', debug=debug)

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
        if b and b.path and b.lang in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm') and (b.lang in ('python', 'javascript', 'typescript') or has_main(b.text(), b.lang)):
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
                r = subprocess.run(self.place_command(cmd, os.path.dirname(src)), capture_output=True, text=True, cwd=os.path.dirname(src), timeout=300)
                out, ok = self.place_output(r.stderr + r.stdout), r.returncode == 0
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
        items = [([('$ ', 'dim', ''), (' '.join(shlex.quote(c) for c in step), 'dim', '')], None)
                 for step in (cmd if isinstance(cmd[0], list) else [cmd]) if not callable(step)]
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
            self.list_sel['Build'] = next((i for i, it in enumerate(items) if it[1]), 0)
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
                r = subprocess.run(self.place_command(cmd, cwd, env), capture_output=True, cwd=cwd, timeout=1800, env=env)
                out = self.place_output(r.stdout.decode('utf-8', 'replace'))
                err = self.place_output(r.stderr.decode('utf-8', 'replace'))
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
        if rc.get('command'):           # a test
            return rc['command']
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
        cmd = [jb] + vm + (['--enable-preview'] if self.project.preview_works else []) + \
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
        if rc.get('command'):
            return rc['command']
        jb = java_bin()
        if not jb:
            raise RuntimeError('java executable not found')
        vm = shlex.split(rc.get('vm', ''))
        args = shlex.split(rc.get('args', ''))
        agent = ['-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0'] if debug else []
        cmd = [jb] + agent + vm + (['--enable-preview'] if self.project.preview_works else []) + \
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
        from .debugger import DebugSession, JavaBackend, PythonBackend, GdbBackend, RrBackend, DebugError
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
                if not self.debug_elsewhere() and not shutil.which('gdb'):
                    self.status('%s debugging needs gdb: %s' % ({'rust': 'Rust', 'asm': 'Assembly'}.get(lang, 'C/C++'), INSTALL['gdb']), error=True)
                    return
                cmd, cwd, env = self.program_command(rc)
                backend = (RrBackend if getattr(self, 'rr_next', False) and not self.debug_elsewhere() else GdbBackend)(self, rc)
                self.rr_next = False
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
            if session.active:                          # also one of several programs that are debugged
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
        for (path, row), cond in self.all_breakpoints(('java', 'c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm')):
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
                    for (p, r), _ in self.all_breakpoints(('java', 'c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm')):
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


def glob_reports(pattern):
    import glob as _g
    return sorted(_g.glob(pattern, recursive=True))
