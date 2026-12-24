"""JDK integration: helper process (javax.tools + reflection), background analysis, build, run, console."""
import codecs
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from . import textfile
from .languages import INSTALL
from .osdep import WINDOWS, BackgroundWriter, bin_path, jdk_search_globs, kill_tree, popen_group_kwargs
from .project import CACHE_HOME
from . import errlog

HELPER_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'java', 'IdeaHelper.java')
DEBUGGER_SRC = os.path.join(os.path.dirname(HELPER_SRC), 'IdeaDebugger.java')
HELPER_DIR = os.path.join(CACHE_HOME, 'helper-r17')
# Read-only, prebuilt copy shipped inside the AppImage (compiled with --release 17).
PREBUILT_DIR = os.path.join(os.path.dirname(HELPER_SRC), 'classes')
SHADOW_DIR = os.path.join(CACHE_HOME, 'shadow')


_project_home = None


def set_java_home(home):
    """Select the JDK used for analysis, build and run (the project SDK)."""
    global _project_home, _javac
    _project_home = home
    _javac = None


def jdk_info(home):
    """{'home', 'version', 'major', 'compiler'} for a JDK/JRE directory, or None."""
    if not home or not os.path.isfile(bin_path(home, 'java')):
        return None
    version, mods = '', ''
    try:
        with open(os.path.join(home, 'release'), encoding='utf-8', errors='replace') as f:
            data = f.read()
        m = re.search(r'^JAVA_VERSION="([^"]+)"', data, re.M)
        version = m.group(1) if m else ''
        m = re.search(r'^MODULES="([^"]*)"', data, re.M)
        mods = m.group(1) if m else ''
    except OSError:
        pass
    if not version:
        return None
    parts = version.split('.')
    try:
        major = int(parts[1]) if parts[0] == '1' else int(re.match(r'\d+', parts[0]).group())
    except (ValueError, AttributeError, IndexError):
        return None
    compiler = os.path.isfile(bin_path(home, 'javac')) or 'jdk.compiler' in mods.split()
    return {'home': os.path.realpath(home), 'version': version, 'major': major, 'compiler': compiler}


def find_jdks():
    """All JDKs on this machine (IntelliJ downloads in ~/.jdks, /usr/lib/jvm, SDKMAN, bundled …), newest first."""
    import glob
    home = os.path.expanduser('~')
    cands = [os.environ.get(v) for v in ('TIDEA_JAVA_HOME', 'TIDEA_BUNDLED_JAVA', 'JAVA_HOME')]
    for pat in jdk_search_globs():
        cands += sorted(glob.glob(os.path.expanduser(pat)))
    j = shutil.which('java')
    if j:
        cands.append(os.path.dirname(os.path.dirname(os.path.realpath(j))))
    seen, out = set(), []
    for c in cands:
        info = jdk_info(c) if c else None
        if info and info['home'] not in seen:
            seen.add(info['home'])
            bundled = os.environ.get('TIDEA_BUNDLED_JAVA')
            info['bundled'] = bool(bundled) and os.path.realpath(bundled) == info['home']
            # installed by the system package manager (updated with `apt upgrade`)
            info['system'] = info['home'].startswith(('/usr/lib/jvm/', '/usr/java/', '/usr/local/lib/jvm/')) or (
                WINDOWS and 'program files' in info['home'].lower())
            info['label'] = info['home'].replace(home, '~', 1) if info['home'].startswith(home) else info['home']
            out.append(info)
    out.sort(key=lambda i: (-i['major'], not i['compiler'], i['home']))
    return out


def intellij_project_jdk(root):
    """(home or None, major language level or None, preview) from .idea/misc.xml + IntelliJ's jdk.table.xml."""
    import glob
    import xml.etree.ElementTree as ET
    try:
        with open(os.path.join(root, '.idea', 'misc.xml'), encoding='utf-8') as f:
            misc = f.read()
    except OSError:
        return None, None, False
    m = re.search(r'languageLevel="JDK_(\d+)(_PREVIEW)?"', misc)
    level = int(m.group(1)) if m else None
    preview = bool(m and m.group(2))
    m = re.search(r'project-jdk-name="([^"]+)"', misc)
    if not m:
        return None, level, preview
    name = m.group(1)
    tables = glob.glob(os.path.expanduser('~/.config/JetBrains/*/options/jdk.table.xml'))
    for table in sorted(tables, key=os.path.getmtime, reverse=True):
        try:
            for jdk in ET.parse(table).getroot().iter('jdk'):
                n = jdk.find('name')
                h = jdk.find('homePath')
                if n is not None and h is not None and n.get('value') == name:
                    home = h.get('value', '').replace('$USER_HOME$', os.path.expanduser('~'))
                    if jdk_info(home):
                        return os.path.realpath(home), level, preview
        except (ET.ParseError, OSError):
            continue
    return None, level, preview


def java_home_candidates():
    """Project SDK > TIDEA_JAVA_HOME > runtime bundled in the AppImage > JAVA_HOME."""
    if _project_home and os.path.isfile(bin_path(_project_home, 'java')):
        yield _project_home
    for var in ('TIDEA_JAVA_HOME', 'TIDEA_BUNDLED_JAVA', 'JAVA_HOME'):
        jh = os.environ.get(var)
        if jh and os.path.isfile(bin_path(jh, 'java')):
            yield jh


def java_bin():
    for jh in java_home_candidates():
        return bin_path(jh, 'java')
    j = shutil.which('java')
    return os.path.realpath(j) if j else None


_javac = None


def javac_cmd():
    """Command prefix that runs javac: real javac, or the jdk.compiler module of the runtime."""
    global _javac
    if _javac is None:
        jh = next(java_home_candidates(), None)
        if jh:
            j = bin_path(jh, 'javac') if os.path.isfile(bin_path(jh, 'javac')) else None
        else:
            j = shutil.which('javac')
        if j:
            _javac = [j]
        else:
            jb = java_bin()
            ok = False
            if jb:
                try:
                    r = subprocess.run([jb, '--list-modules'], capture_output=True, text=True, timeout=20)
                    ok = 'jdk.compiler@' in r.stdout
                except (OSError, subprocess.TimeoutExpired):
                    ok = False
            _javac = [jb, '-m', 'jdk.compiler/com.sun.tools.javac.Main'] if ok else []
    return _javac


def java_version():
    jb = java_bin()
    if not jb:
        return None
    try:
        r = subprocess.run([jb, '-version'], capture_output=True, text=True, timeout=20)
        m = re.search(r'version "([^"]+)"', r.stderr)
        return m.group(1) if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


_helper_lock = threading.Lock()


def helper_dir():
    if os.path.exists(os.path.join(PREBUILT_DIR, 'IdeaHelper.class')) and \
            os.path.exists(os.path.join(PREBUILT_DIR, 'IdeaDebugger.class')):
        return PREBUILT_DIR
    ensure_helper()
    return HELPER_DIR


def ensure_helper():
    with _helper_lock:
        newest = max(os.path.getmtime(HELPER_SRC), os.path.getmtime(DEBUGGER_SRC))
        if all(os.path.exists(os.path.join(HELPER_DIR, c)) and os.path.getmtime(os.path.join(HELPER_DIR, c)) >= newest
               for c in ('IdeaHelper.class', 'IdeaDebugger.class')):
            return
        cmd = javac_cmd()
        if not cmd:
            raise RuntimeError('No Java compiler found. Install a JDK: ' + INSTALL['java'])
        os.makedirs(CACHE_HOME, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix='helper-', dir=CACHE_HOME)
        try:
            r = subprocess.run(cmd + ['--release', '17', '-nowarn', '-d', tmp, HELPER_SRC, DEBUGGER_SRC],
                               capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise RuntimeError('Cannot compile helper: ' + (r.stderr or r.stdout).strip()[:300])
            os.makedirs(HELPER_DIR, exist_ok=True)
            for fn in os.listdir(tmp):
                os.replace(os.path.join(tmp, fn), os.path.join(HELPER_DIR, fn))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _esc(s):
    return str(s).replace('\\', '\\\\').replace('\t', '\\t').replace('\n', '\\n')


def _unesc(s):
    if '\\' not in s:
        return s
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == '\\' and i + 1 < len(s):
            n = s[i + 1]
            out.append('\t' if n == 't' else '\n' if n == 'n' else n)
            i += 2
        else:
            out.append(c)
            i += 1
    return ''.join(out)


class Helper:
    """The Java process of the IDE (IdeaHelper): checks, builds, the classes and members of the JDK. One process serves the
    analysis and the completion at once: each request has a number and its answer comes back with it, so a question asked
    while typing does not wait for the check of a big project."""

    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()            # starting the process and writing requests
        self.error = None
        self.waiting = {}                       # number -> {'rows': [...], 'done': Event, 'failed': bool} of the running process
        self.next_id = 0
        self.closed = False                     # closed by the IDE: no request starts it again

    def _start(self):
        hdir = helper_dir()
        jb = java_bin()
        if not jb:
            raise RuntimeError('java not found in PATH')
        self.proc = subprocess.Popen(
            [jb, '-XX:+UseSerialGC', '-Xss8m', '-Xshare:auto', '-cp', hdir, 'IdeaHelper'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace', bufsize=1, **popen_group_kwargs())
        self.waiting = {}
        threading.Thread(target=self._read, args=(self.proc, self.waiting), daemon=True).start()

    def _read(self, proc, waiting):
        """The answers of one process, to the requests that wait for them; when it ends, the waiting ones fail."""
        try:
            for l in proc.stdout:
                l = l.rstrip('\r\n')
                rid, _, rest = l.partition('\t')
                slot = waiting.get(rid[1:]) if rid.startswith('#') else None
                if slot is None:
                    continue
                if rest == 'END':
                    waiting.pop(rid[1:], None)
                    slot['done'].set()
                else:
                    slot['rows'].append([_unesc(x) for x in rest.split('\t')])
        except (OSError, ValueError):
            pass
        for slot in list(waiting.values()):
            slot['failed'] = True
            slot['done'].set()
        waiting.clear()

    def request(self, *fields):
        line = '\t'.join(_esc(f) for f in fields)
        last = None
        for _ in range(2):
            slot = {'rows': [], 'done': threading.Event(), 'failed': False}
            try:
                with self.lock:
                    if self.closed:
                        raise RuntimeError('the Java helper is closed')
                    if self.proc is None or self.proc.poll() is not None:
                        self._start()
                    self.next_id += 1
                    rid = str(self.next_id)
                    self.waiting[rid] = slot
                    self.proc.stdin.write('#%s\t%s\n' % (rid, line))
                    self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                last = e
                self.proc = None
                continue
            slot['done'].wait()
            if not slot['failed']:
                self.error = None
                return slot['rows']
            last = BrokenPipeError('helper process exited')
            with self.lock:
                if self.proc is not None and self.proc.poll() is not None:
                    self.proc = None
        self.error = str(last)
        raise RuntimeError(self.error)

    def close(self):
        with self.lock:
            self.closed = True
            p = self.proc
        if p and p.poll() is None:
            try:
                with self.lock:
                    p.stdin.write('QUIT\n')
                    p.stdin.flush()
                p.wait(timeout=1)
            except Exception:
                try:
                    p.kill()
                except OSError:
                    pass


class Diagnostic:
    __slots__ = ('severity', 'path', 'row', 'col', 'length', 'message', 'code')

    def __init__(self, severity, path, row, col, length, message, code=''):
        self.severity, self.path, self.row, self.col = severity, path, row, col
        self.length, self.message, self.code = length, message, code

    @property
    def is_error(self):
        return self.severity == 'ERROR'

    def first_line(self):
        return self.message.split('\n')[0]


def javac_col_to_index(line, col):
    """javac columns are 1-based with tabs expanded to 8."""
    v = 0
    for i, ch in enumerate(line):
        if v + 1 >= col:
            return i
        v = (v // 8 + 1) * 8 if ch == '\t' else v + 1
    return len(line)


def parse_diag_rows(rows, text_of):
    diags = []
    ok, ms, err = True, 0, None
    lines_cache = {}
    for r in rows:
        if r[0] == 'D' and len(r) >= 7:
            sev, path, line, col, length, msg = r[1], r[2], int(r[3]), int(r[4]), int(r[5]), r[6]
            code = r[7] if len(r) > 7 else ''
            if path not in lines_cache:
                t = text_of(path)
                lines_cache[path] = t.split('\n') if t is not None else []
            lines = lines_cache[path]
            row = line - 1
            cidx = javac_col_to_index(lines[row], col) if 0 <= row < len(lines) else max(0, col - 1)
            if 0 <= row < len(lines) and lines[row][cidx:cidx + 1] == '.' and \
                    (lines[row][cidx + 1:cidx + 2].isalpha() or lines[row][cidx + 1:cidx + 2] in '_$'):
                m = re.match(r'[\w$]+', lines[row][cidx + 1:])
                cidx += 1
                length = len(m.group()) if m else 1
            if 0 <= row < len(lines):
                length = max(1, min(length, len(lines[row]) - cidx)) if cidx < len(lines[row]) else 1
            sev = 'ERROR' if sev == 'ERROR' else 'WARNING'
            diags.append(Diagnostic(sev, path, row, cidx, length, msg, code))
        elif r[0] == 'OK':
            ok = r[1] == 'true'
            ms = int(r[2]) if len(r) > 2 and r[2].isdigit() else 0
        elif r[0] == 'X':
            err = r[1] if len(r) > 1 else 'helper error'
            ok = False
    return diags, ok, ms, err


def parse_javac_output(out):
    """Fallback parser for plain `javac` text output."""
    diags = []
    lines = out.splitlines()
    i = 0
    pat = re.compile(r'^(.+\.java):(\d+): (error|warning): (.*)$')
    while i < len(lines):
        m = pat.match(lines[i])
        if not m:
            i += 1
            continue
        path, row, sev, msg = m.group(1), int(m.group(2)) - 1, m.group(3), m.group(4)
        col = 0
        extra = []
        j = i + 1
        while j < len(lines) and not pat.match(lines[j]) and not re.match(r'^\d+ (errors?|warnings?)$', lines[j]):
            if lines[j].strip() == '^':
                col = lines[j].index('^')
            elif j > i + 2 or (j == i + 2 and '^' not in lines[j]):
                extra.append(lines[j])
            j += 1
        if extra and extra[0].strip().startswith('symbol'):
            msg += '\n' + '\n'.join(extra)
        diags.append(Diagnostic('ERROR' if sev == 'error' else 'WARNING', os.path.realpath(path), row, col, 1, msg))
        i = j
    return diags


def shadow_path(path):
    os.makedirs(SHADOW_DIR, exist_ok=True)
    return os.path.join(SHADOW_DIR, hashlib.sha1(os.fsencode(path)).hexdigest()[:16] + '.java')


def read_text(path):
    try:
        with open(path, 'rb') as f:
            return textfile.decode_bytes(f.read())[0]
    except OSError:
        return None


_not_utf8 = {}       # path -> (mtime, size, does the compiler need a copy)


def utf8_copy(path):
    """'' for a plain UTF-8 source; otherwise a UTF-8 copy of it for the compiler (javac also rejects a BOM)."""
    try:
        st = os.stat(path)
        hit = _not_utf8.get(path)
        if hit is None or hit[:2] != (st.st_mtime_ns, st.st_size):
            with open(path, 'rb') as f:
                data = f.read()
            hit = _not_utf8[path] = (st.st_mtime_ns, st.st_size, data.startswith(textfile.BOM) or textfile.decode_bytes(data)[1] != 'utf-8')
        if not hit[2]:
            return ''
        copy = shadow_path(path + '\0disk')
        with open(copy, 'w', encoding='utf-8', newline='') as f:
            f.write(read_text(path))
        return copy
    except (OSError, TypeError):
        return ''


class Analyzer(threading.Thread):
    """Debounced background compile (no output) that produces on-the-fly error highlighting."""

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        intel = getattr(app, 'intel', None)
        self.helper = intel.helper if intel is not None else Helper()        # one Java process for the analysis and completion
        self.cv = threading.Condition()
        self.due = 0.0
        self.stopped = False
        self.running = False
        self.last_ms = 0
        self.error = None

    def schedule(self, delay=0.7):
        with self.cv:
            self.due = time.time() + delay
            self.cv.notify()

    def stop(self):
        with self.cv:
            self.stopped = True
            self.cv.notify()
        self.helper.close()

    def run(self):
        while True:
            with self.cv:
                while not self.due and not self.stopped:
                    self.cv.wait()
                if self.stopped:
                    return
                wait = self.due - time.time()
                if wait > 0:
                    self.cv.wait(wait)
                    continue
                self.due = 0.0
            self.running = True
            self.app.wake()
            try:
                self.analyze()
                self.error = None
            except Exception as e:  # noqa: BLE001 - surface any failure in the status bar
                self.error = str(e)
                self.app.post(lambda e=e: self.app.status('Code analysis unavailable: %s' % e, error=True))
            self.running = False
            self.app.wake()

    def _post_usages(self, project):
        try:
            from .usages import project_counts
            texts = {b.path: '\n'.join(list(b.lines)) for b in list(self.app.buffers) if b.path and b.lang}
            counts = project_counts(project, texts)
        except Exception:  # noqa: BLE001 - usage info is optional
            errlog.note()
            return
        if not self.stopped:
            self.app.post(lambda: self.app.project is project and setattr(self.app, 'usage_counts', counts))

    def analyze(self):
        project = self.app.project
        if project is None:
            return
        texts = self.app.unsaved_java_texts()
        files = project.java_files()
        for p in texts:
            if p not in files:
                files.append(p)
        others = []
        try:
            from .lint import lint_project
            lsp = getattr(self.app, 'lsp', None)
            skip = {l for l in ('c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm') if lsp and lsp.active(l)}
            others = lint_project(project, self.app.open_source_texts(), skip)
        except Exception as e:  # noqa: BLE001 - a missing compiler must not break Java analysis
            self.error = str(e)
        self._post_usages(project)
        if not files:
            if not self.stopped:
                self.app.post(lambda: self.app.project is project and self.app.set_diagnostics(others, 0))
            return
        args = ['CHECK', project.compile_classpath(), '', project.compile_flags()]
        for f in files:
            if f in texts:
                sp = shadow_path(f)
                with open(sp, 'w', encoding='utf-8') as fh:
                    fh.write(texts[f])
                args += [f, sp]
            else:
                args += [f, utf8_copy(f)]
        rows = self.helper.request(*args)
        diags, ok, ms, err = parse_diag_rows(rows, lambda p: texts.get(p) if p in texts else read_text(p))
        if err:
            raise RuntimeError(err)
        self.last_ms = ms
        diags += others
        if not self.stopped:
            self.app.post(lambda: self.app.project is project and self.app.set_diagnostics(diags, ms))


class Builder:
    def __init__(self, app):
        self.app = app
        self.helper = None
        self.busy = False

    def build(self, on_done, out=None):
        if self.busy:
            self.app.status('Build is already running')
            return
        self.busy = True
        project = self.app.project
        threading.Thread(target=self._run, args=(project, on_done, out or project.out_dir), daemon=True).start()

    def _run(self, project, on_done, out):
        t0 = time.time()
        diags, ok, err = [], False, None
        try:
            project.java_there = self.app.java_there()
            files = project.java_files(main_only=True)
            if os.path.isdir(out):
                shutil.rmtree(out, ignore_errors=True)
            os.makedirs(out, exist_ok=True)
            if not files:
                ok, err = False, 'No Java source files found in ' + ', '.join(project.main_source_roots())
            else:
                try:
                    if self.helper is None:
                        self.helper = self.app.analyzer.helper if self.app.analyzer else Helper()
                    args = ['BUILD', project.compile_classpath(), out, project.compile_flags()]
                    for f in files:
                        args += [f, utf8_copy(f)]
                    rows = self.helper.request(*args)
                    diags, ok, _, herr = parse_diag_rows(rows, read_text)
                    if herr:
                        raise RuntimeError(herr)
                except RuntimeError as e:
                    cmd = javac_cmd()
                    if not cmd:
                        raise RuntimeError('No Java compiler found. Install a JDK: ' + INSTALL['java'])
                    cp = project.compile_classpath()
                    full = cmd + ['-encoding', textfile.common_encoding(files), '-g', '-d', out] + project.compile_flags().split() + (['-cp', cp] if cp else []) + files
                    r = subprocess.run(full, capture_output=True, text=True, cwd=project.root)
                    diags = parse_javac_output(r.stderr + r.stdout)
                    ok = r.returncode == 0
                    if not ok and not diags:   # javac crashed too: say why
                        err = str(e)
                if ok:
                    for root in project.main_source_roots():
                        for dp, dns, fns in os.walk(root):
                            dns[:] = [d for d in dns if not d.startswith('.')]
                            for fn in fns:
                                if fn.endswith('.java') or fn.startswith('.'):
                                    continue
                                src = os.path.join(dp, fn)
                                if os.path.realpath(src).startswith(os.path.realpath(out)):
                                    continue
                                dst = os.path.join(out, os.path.relpath(src, root))
                                os.makedirs(os.path.dirname(dst), exist_ok=True)
                                shutil.copy2(src, dst)
        except Exception as e:  # noqa: BLE001
            ok, err = False, str(e)
        ms = int((time.time() - t0) * 1000)
        self.busy = False
        self.app.post(lambda: self.app.project is project and on_done(ok, diags, ms, err))


class Console:
    """Run-window text: list of lines, each a list of (kind, text) segments."""

    def __init__(self, max_lines=20000):
        self.lines = []
        self.partial = []
        self.lock = threading.Lock()
        self.max_lines = max_lines
        self.version = 0
        self.held_cr = set()         # streams whose text ended with \r: the \n may be in the next portion

    def clear(self):
        with self.lock:
            self.lines, self.partial = [], []
            self.held_cr.clear()
            self.version += 1

    def write(self, text, kind='out'):
        with self.lock:
            if kind in self.held_cr and text:
                self.held_cr.discard(kind)
                text = '\r' + text
            if text.endswith('\r'):
                self.held_cr.add(kind)
                text = text[:-1]
            text = text.replace('\r\n', '\n')
            pieces = text.split('\n')
            for i, piece in enumerate(pieces):
                if '\r' in piece:
                    self.partial = []
                    piece = piece.rsplit('\r', 1)[1]
                if piece:
                    piece = piece.replace('\t', '    ')
                    # short segments: adding to a line of megabytes must not copy it every time
                    if self.partial and self.partial[-1][0] == kind and len(self.partial[-1][1]) < 4096:
                        self.partial[-1] = (kind, self.partial[-1][1] + piece)
                    else:
                        self.partial.append((kind, piece))
                if i < len(pieces) - 1:
                    self.lines.append(self.partial or [(kind, '')])
                    self.partial = []
            if len(self.lines) > self.max_lines:
                del self.lines[:len(self.lines) - self.max_lines]
            self.version += 1

    def snapshot(self):
        with self.lock:
            return self.lines + ([self.partial] if self.partial else [])


class RunSession:
    def __init__(self, app, cmd, cwd, console, on_exit=None, env=None, on_text=None, pass_fds=()):
        self.app, self.cmd, self.cwd, self.console, self.on_exit = app, cmd, cwd, console, on_exit
        self.env = env
        self.on_text = on_text
        self.pass_fds = tuple(pass_fds)
        self.input = None                # what is typed goes to the program from a thread (BackgroundWriter)
        self.stop_command = None         # ends the program in a container or on a server
        self.proc = None
        self.exit_code = None
        self.started = time.time()

    @property
    def alive(self):
        return self.proc is not None and self.exit_code is None

    def start(self):
        extra = {'pass_fds': self.pass_fds} if self.pass_fds else {}
        if getattr(self, 'remote_ok', False):
            self.app.run_elsewhere(self)
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=self.env, **popen_group_kwargs(), **extra)
        readers = [threading.Thread(target=self._pump, args=(self.proc.stdout, 'out'), daemon=True),
                   threading.Thread(target=self._pump, args=(self.proc.stderr, 'err'), daemon=True)]
        for t in readers:
            t.start()
        threading.Thread(target=self._wait, args=(readers,), daemon=True).start()

    def _pump(self, stream, kind):
        dec = codecs.getincrementaldecoder('utf-8')('replace')
        fd = stream.fileno()
        while True:
            try:
                data = os.read(fd, 8192)
            except OSError:
                break
            if not data:
                break
            text = dec.decode(data)
            if self.on_text:
                try:
                    self.on_text(text, kind)
                except Exception:  # noqa: BLE001
                    errlog.note()
            self.console.write(text, kind)
            self.app.wake()
        tail = dec.decode(b'', final=True)
        if tail:
            self.console.write(tail, kind)

    def _wait(self, readers):
        rc = self.proc.wait()
        for t in readers:
            t.join(timeout=2)
        if rc < 0:
            rc = 128 - rc
        self.exit_code = rc
        if self.console.partial:
            self.console.write('\n', 'out')
        self.console.write('\nProcess finished with exit code %d\n' % rc, 'sys')
        self.app.post(lambda: self.on_exit and self.on_exit(self))

    def send(self, text):
        if not self.alive:
            return
        if self.input is None:
            self.input = BackgroundWriter(self._write)
        self.input.put(text.encode('utf-8', 'replace'))

    def _write(self, data):
        fd = self.proc.stdin.fileno()           # past the buffer: what an ended program did not take must not stay there
        while data:
            data = data[os.write(fd, data):]

    def close_stdin(self):
        def close():
            try:
                self.proc.stdin.close()
            except (OSError, ValueError):
                pass
        if self.input is None:
            close()
        else:
            self.input.close(close)                  # after what was typed

    def stop(self):
        if not self.alive:
            return
        if self.stop_command:
            subprocess.Popen(self.stop_command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        kill_tree(self.proc)

        def killer(p=self.proc):
            time.sleep(2)
            kill_tree(p, force=True)
        threading.Thread(target=killer, daemon=True).start()
