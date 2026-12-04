"""Go, JavaScript, TypeScript and Kotlin: building, running, checking and formatting with the system toolchains."""
import os
import shlex
import subprocess
import threading

from . import asm, languages
from .languages import (INSTALL, go_exe, go_module_root, kotlin_main_class, kotlinc_exe, node_exe, node_version,
                        parse_tool_output, tsc_exe, SOURCE_EXTS, has_main)

NEW_LANGS = ('go', 'javascript', 'typescript', 'kotlin', 'asm')


_node_ts = {}


def node_runs_ts(node):
    """Some distributions (Ubuntu 26.04) build Node.js without its TypeScript support."""
    if node not in _node_ts:
        ok = node_version(node) >= (22, 6)
        if ok:
            try:
                r = subprocess.run([node, '-p', 'process.config.variables.node_use_amaro'], capture_output=True, text=True, timeout=20)
                ok = r.stdout.strip() != 'false'
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        _node_ts[node] = ok
    return _node_ts[node]


def ts_runner(node):
    """How to run TypeScript: ('node', flags) when Node strips types itself, else ('tsc', None) / ('tsx', path) / None."""
    if languages.elsewhere:          # its version is not known; newer ones accept the option too
        return 'node', ['--experimental-strip-types', '--no-warnings']
    if node and node_runs_ts(node):
        major, minor = node_version(node)
        if (major, minor) >= (23, 6):
            return 'node', []
        if (major, minor) >= (22, 6):
            return 'node', ['--experimental-strip-types', '--no-warnings=ExperimentalWarning']
    import shutil
    for tool in ('tsx', 'ts-node'):
        p = shutil.which(tool)
        if p:
            return tool, p
    if tsc_exe() and node:
        return 'tsc', None
    return None


def out_paths(root, lang, src):
    stem = os.path.splitext(os.path.basename(src))[0]
    d = os.path.join(root, 'out', lang)
    return d, stem


def build_command(lang, src, root):
    """(argv, cwd, artifact) to compile a Go / Kotlin / TypeScript / assembly program (for assembly a list of commands),
    or (None, None, None) if no build is needed.
    Raises RuntimeError when the toolchain is missing."""
    from .osdep import EXE
    d, stem = out_paths(root, lang, src)
    if lang == 'asm':
        exe = os.path.join(d, stem + EXE)
        return asm.build_steps(src, exe), os.path.dirname(src), exe
    if lang == 'go':
        go = go_exe()
        if not go:
            raise RuntimeError('Go is not installed: %s' % INSTALL['go'])
        exe = os.path.join(d, stem + EXE)
        mod = go_module_root(src, root)
        if mod:
            return [go, 'build', '-gcflags=all=-N -l', '-o', exe, '.'], os.path.dirname(src), exe
        return [go, 'build', '-gcflags=all=-N -l', '-o', exe, os.path.basename(src)], os.path.dirname(src), exe
    if lang == 'kotlin':
        kc = kotlinc_exe()
        if not kc:
            raise RuntimeError('Kotlin compiler (kotlinc) not found: %s' % INSTALL['kotlin'])
        jar = os.path.join(d, stem + '.jar')
        if src.endswith('.kts'):
            return None, None, None
        srcs = [src] + [os.path.join(os.path.dirname(src), f) for f in sorted(os.listdir(os.path.dirname(src)))
                        if f.endswith('.kt') and os.path.join(os.path.dirname(src), f) != src
                        and not has_main(open(os.path.join(os.path.dirname(src), f), encoding='utf-8', errors='replace').read(), 'kotlin')]
        return [kc] + srcs + ['-include-runtime', '-d', jar], os.path.dirname(src), jar
    if lang == 'typescript':
        node = node_exe()
        r = ts_runner(node)
        if r is None:
            raise RuntimeError('TypeScript needs Node.js 22.6+ (runs .ts directly) or tsc: %s' % INSTALL['typescript'])
        if r[0] == 'tsc':
            return [tsc_exe(), '--outDir', d, '--target', 'es2022', '--module', 'commonjs', '--sourceMap', '--pretty', 'false',
                    '--skipLibCheck', src], os.path.dirname(src), os.path.join(d, stem + '.js')
        return None, None, None
    return None, None, None


def run_steps(cmd, cwd, wrap=None):
    """Run a build command or a list of steps (see asm.build_steps) -> (succeeded, output)."""
    out = ''
    for step in cmd if isinstance(cmd[0], list) else [cmd]:
        if callable(step):
            step()
            continue
        r = subprocess.run(wrap(step, cwd) if wrap else step, capture_output=True, cwd=cwd, timeout=900)
        out += (r.stderr + r.stdout).decode('utf-8', 'replace')
        if r.returncode != 0:
            return False, out
    return True, out


def run_command(lang, src, root, args, vm):
    """(argv, cwd) to run the program (after build_command, if any)."""
    from .osdep import EXE
    from .javatools import java_bin
    d, stem = out_paths(root, lang, src)
    cwd = os.path.dirname(src)
    if lang == 'go':
        return [os.path.join(d, stem + EXE)] + args, go_module_root(src, root) or cwd
    if lang == 'asm':
        return [os.path.join(d, stem + EXE)] + args, cwd
    if lang == 'javascript':
        node = node_exe()
        if not node:
            raise RuntimeError('Node.js is not installed: %s' % INSTALL['javascript'])
        return [node] + vm + [src] + args, cwd
    if lang == 'typescript':
        node = node_exe()
        r = ts_runner(node)
        if r is None:
            raise RuntimeError('TypeScript needs Node.js 22.6+ or tsc: %s' % INSTALL['typescript'])
        if r[0] == 'node':
            return [node] + r[1] + vm + [src] + args, cwd
        if r[0] in ('tsx', 'ts-node'):
            return [r[1]] + vm + [src] + args, cwd
        return [node, '--enable-source-maps'] + vm + [os.path.join(d, stem + '.js')] + args, cwd
    if lang == 'kotlin':
        if src.endswith('.kts'):
            kc = kotlinc_exe()
            if not kc:
                raise RuntimeError('kotlinc not found: %s' % INSTALL['kotlin'])
            return [kc, '-script', src] + args, cwd
        jb = java_bin()
        if not jb:
            raise RuntimeError('Kotlin programs run on Java: install a JDK')
        return [jb] + vm + ['-Dfile.encoding=UTF-8', '-Dstdout.encoding=UTF-8', '-cp', os.path.join(d, stem + '.jar'),
                            kotlin_main_class(src)] + args, cwd
    raise RuntimeError('cannot run %s' % lang)


def check_files(lang, texts, root):
    """Quick on-the-fly diagnostics without a language server: [(path, row, col, severity, message)]."""
    import tempfile
    res = []
    if lang == 'asm':
        return [d for path, text in texts.items() for d in asm.check(path, text)]
    if lang == 'go':
        import shutil
        gofmt = shutil.which('gofmt') or (os.path.join(os.path.dirname(go_exe()), 'gofmt') if go_exe() else None)
        if not gofmt or not os.path.exists(gofmt):
            return res
        for path, text in texts.items():
            try:
                r = subprocess.run([gofmt, '-e', '-l'], input=text.encode('utf-8'), capture_output=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired):
                continue
            for p, row, col, sev, msg in parse_tool_output('go', r.stderr.decode('utf-8', 'replace').replace('<standard input>', path), root):
                res.append((path, row, col, sev, msg))
    elif lang in ('javascript', 'typescript'):
        node = node_exe()
        if not node:
            return res
        strip = ts_runner(node)
        for path, text in texts.items():
            if lang == 'typescript' and not (strip and strip[0] == 'node'):
                continue
            ext = os.path.splitext(path)[1] or '.js'
            with tempfile.TemporaryDirectory(prefix='tidea-js-') as tmp:
                f = os.path.join(tmp, 'check' + ext)
                with open(f, 'w', encoding='utf-8') as fh:
                    fh.write(text)
                flags = strip[1] if lang == 'typescript' else []
                try:
                    r = subprocess.run([node] + flags + ['--check', f], capture_output=True, timeout=20)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                out = r.stderr.decode('utf-8', 'replace').replace(f, path)
                res += [(path, row, col, sev, msg) for p, row, col, sev, msg in parse_tool_output('javascript', out, root)]
    return res


def format_command(lang, path):
    import shutil
    if lang == 'go':
        g = shutil.which('gofmt') or (os.path.join(os.path.dirname(go_exe()), 'gofmt') if go_exe() else None)
        return [g] if g and os.path.exists(g) else None
    if lang in ('javascript', 'typescript'):
        p = shutil.which('prettier')
        return [p, '--stdin-filepath', path] if p else None
    if lang == 'kotlin':
        k = shutil.which('ktlint')
        return [k, '--format', '--stdin', '--log-level=none'] if k else None
    return None


class LangMixin:
    def other_program_command(self, rc, src, args, vm, env):
        lang = rc.get('lang')
        if lang not in NEW_LANGS:
            return None
        cmd, cwd = run_command(lang, src, self.project.root, args, vm)
        if lang in ('javascript', 'typescript'):
            env = dict(env, FORCE_COLOR='0', NODE_DISABLE_COLORS='1')
        return cmd, self.rc_cwd(rc, cwd), self.rc_env(rc, env)

    def run_config_now(self, rc, debug=False):
        lang = rc.get('lang', 'java')
        if lang in NEW_LANGS and not getattr(self, '_coverage_run', False):
            if self.run_session and self.run_session.alive:
                self.run_session.stop()
            if getattr(self, 'debug', None) and self.debug.active:
                self.debug.stop()
            self.last_run_config = rc['name']
            then = (lambda: self.start_debug(rc)) if debug else (lambda: self.start_run(rc))
            self.save_all(quiet=True)
            if rc.get('build') == 'no':
                then()
                return
            self.build_other(rc, then)
            return
        if lang in NEW_LANGS:
            self.status('Coverage is supported for Java, Python, C, C++ and Rust', error=True)
            return
        return super().run_config_now(rc, debug)

    def build_other(self, rc, then=None):
        lang = rc['lang']
        src = self.rc_file(rc)
        try:
            cmd, cwd, artifact = build_command(lang, src, self.project.root)
        except RuntimeError as e:
            self.status(str(e), error=True)
            return
        if cmd is None:
            if then:
                then()
            return
        if self.build_running:
            return
        os.makedirs(os.path.dirname(artifact), exist_ok=True)
        self.build_running = True
        self.status('Compiling %s…' % os.path.basename(src))
        project = self.project

        def work():
            import time as _t
            from .javatools import Diagnostic
            t0 = _t.time()
            try:
                ok, out = run_steps(cmd, cwd, self.place_command)
                out = self.place_output(out)
            except (OSError, subprocess.TimeoutExpired) as e:
                out, ok = str(e), False
            diags = [Diagnostic(sev, p, row, col, 1, msg) for p, row, col, sev, msg in parse_tool_output(lang, out, cwd)]
            ms = int((_t.time() - t0) * 1000)
            shown = out if not ok and not diags else ''
            self.post(lambda: project is self.project and self.c_build_done(ok, shown, ms, cmd, then, diags=diags))
        threading.Thread(target=work, daemon=True).start()

