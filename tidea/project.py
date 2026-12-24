"""Project model: roots, file tree, run configurations, class index, workspace persistence."""
import glob
import json
import os
import re
import threading
import time

from . import indexcache, javaparse, lombok, textfile

SKIP_DIRS = {'.git', '.hg', '.svn', '.idea', '.tidea', 'node_modules', '__pycache__', '.gradle', '.mvn'}
EXCLUDED = {'out', 'target', 'build'}
from .osdep import config_home, cache_home

CONFIG_HOME = config_home()
CACHE_HOME = cache_home()


_unreadable = set()      # settings files that hold something else than expected: kept as ….broken when they are written


def parse_json(text, default, path=None):
    """What a settings file says, or default when it is no JSON or not the kind of thing default is (a list where an object
    belongs): files are edited by hand and come with projects of others, and none of them may keep the IDE from starting."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if data is not None and (default is None or isinstance(data, type(default))):
        return data
    if path and text.strip():
        _unreadable.add(os.path.abspath(path))
    return default


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return default
    except ValueError:                  # no UTF-8
        text = '?'
    return parse_json(text, default, path)


def value_of(data, key, default):
    """data[key] when it is of the kind of default."""
    v = data.get(key, default)
    return v if isinstance(v, type(default)) else default


def places(data, key):
    """The entries of a list of a workspace that name a file: [{'path': …}]."""
    return [e for e in value_of(data, key, []) if isinstance(e, dict) and isinstance(e.get('path'), str) and '\0' not in e['path']]


_json_texts = {}         # path -> (when checked, file stamp, text)


def load_json_often(path, default, shared=False):
    """load_json for files asked for many times per second: the disk is looked at twice a second at most.
    shared: the same object each time, parsed once, for callers that only read it (many times a frame)."""
    now = time.monotonic()
    hit = _json_texts.get(path)
    if hit is None or now - hit[0] > 0.5:
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
            if hit is None or hit[1] != stamp:
                with open(path, encoding='utf-8') as f:
                    hit = (now, stamp, f.read(), None)
        except (OSError, ValueError):
            hit = (now, None, '', None)
        hit = _json_texts[path] = (now,) + hit[1:]
    if shared:
        if hit[3] is None:
            hit = _json_texts[path] = hit[:3] + (parse_json(hit[2], default, path),)
        return hit[3]
    return parse_json(hit[2], default, path)            # a new object each time: callers change what they get


def forget_json(path=None):
    """The file was just written (without a path: any of them)."""
    _json_texts.clear() if path is None else _json_texts.pop(path, None)


def save_json(path, data):
    forget_json(path)
    full = os.path.abspath(path)
    if full in _unreadable:                 # a comma too many in settings.json: what was there is not lost
        _unreadable.discard(full)
        try:
            os.replace(full, full + '.broken')
        except OSError:
            pass
    try:
        text = json.dumps(data, indent=2, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:              # a file name that is no UTF-8
        text = json.dumps(data, indent=2).encode('ascii')
    save_private(path, text)
    forget_json(path)


def save_private(path, data):
    """A file of the IDE itself (settings, .tidea of a project): written whole and then put in place. The temporary file has a
    name nobody can guess and is made new (a link that a project put there is not followed), and a link at path is replaced,
    not written through."""
    import tempfile
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix='.' + os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def recent_projects():
    return [p for p in load_json(os.path.join(CONFIG_HOME, 'recent.json'), []) if isinstance(p, str) and os.path.isdir(p)]


def add_recent_project(path):
    lst = [p for p in recent_projects() if p != path]
    lst.insert(0, path)
    save_json(os.path.join(CONFIG_HOME, 'recent.json'), lst[:15])


HELLO = '''{pkg}// Press Shift+F10 (or F5) to run this program.
// Ctrl+Space - completion, Alt+Enter - quick fixes, Ctrl+N - go to class, F10 - menu.
public class Main {{
    public static void main(String[] args) {{
        System.out.println("Hello and welcome!");

        for (int i = 1; i <= 5; i++) {{
            System.out.println("i = " + i);
        }}
    }}
}}
'''


def create_project(location, name, sample=True):
    root = os.path.join(os.path.expanduser(location), name)
    os.makedirs(os.path.join(root, 'src'), exist_ok=True)
    if sample and not os.path.exists(os.path.join(root, 'src', 'Main.java')):
        with open(os.path.join(root, 'src', 'Main.java'), 'w', encoding='utf-8') as f:
            f.write(HELLO.format(pkg=''))
    gi = os.path.join(root, '.gitignore')
    if not os.path.exists(gi):
        with open(gi, 'w', encoding='utf-8') as f:
            f.write('out/\n.tidea/workspace.json\n')
    return root


# Stanford Karel / ACM programs have no main(): their base class supplies it.
PROGRAM_BASES = {'Karel', 'SuperKarel', 'KarelProgram', 'ConsoleProgram', 'GraphicsProgram', 'DialogProgram',
                 'Program', 'stanford.karel.Karel', 'stanford.karel.SuperKarel', 'acm.program.ConsoleProgram',
                 'acm.program.GraphicsProgram', 'acm.program.DialogProgram'}


def is_runnable(t):
    if t.has_main():
        return True
    return t.outer is None and t.kind == 'class' and 'abstract' not in t.mods and any(
        e in PROGRAM_BASES for e in t.extends)


def run_entry(t):
    """Member that gets the gutter run icon: main(), or run() of a Karel/ACM program."""
    if t.has_main():
        return t.main_method()
    if is_runnable(t):
        for m in t.members:
            if m.kind == 'method' and m.name == 'run' and not m.params.strip():
                return m
    return None


class TreeNode:
    __slots__ = ('path', 'name', 'is_dir', 'depth')

    def __init__(self, path, name, is_dir, depth):
        self.path, self.name, self.is_dir, self.depth = path, name, is_dir, depth


def project_dir(root):
    """The .tidea folder of a project; when the project made it a link or a file, a folder of the IDE in its cache instead:
    what the IDE writes there must not land outside the project."""
    d = os.path.join(root, '.tidea')
    if os.path.islink(d) or (os.path.exists(d) and not os.path.isdir(d)):
        import hashlib
        return os.path.join(CACHE_HOME, 'projects', hashlib.sha1(os.path.realpath(root).encode('utf-8', 'replace')).hexdigest()[:16])
    return d


# what the settings of a project may hold; anything else is left alone in the file and not used
CONFIG_KINDS = {'run_configs': list, 'selected': str, 'release': (str, int), 'lang': str, 'cflags': str, 'ldflags': str, 'cstd': str, 'cxxstd': str,
                'rustflags': str, 'rust_edition': (str, int), 'jdk': str, 'python': str, 'container': dict, 'remote': dict, 'preview': bool,
                'tests_on_save': bool, 'lsp': str}


def split_config(config):
    """-> (the settings of a project that can be used, those of the wrong kind)."""
    odd = {k: v for k, v in config.items() if k in CONFIG_KINDS and not isinstance(v, CONFIG_KINDS[k])}
    good = {k: v for k, v in config.items() if k not in odd}
    if 'rust_edition' in good:
        good['rust_edition'] = str(good['rust_edition'])
    configs = good.get('run_configs', [])
    fit = [{k: v for k, v in rc.items() if isinstance(v, str) or k in ('pid', 'port') and isinstance(v, int)}
           for rc in configs if isinstance(rc, dict) and rc.get('name') and isinstance(rc['name'], str)]
    if fit != configs:
        good['run_configs'] = fit
    return good, odd


class Project:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.name = os.path.basename(self.root) or self.root
        self.cfg_dir = project_dir(self.root)
        self.config, self.odd = split_config(load_json(os.path.join(self.cfg_dir, 'project.json'), {}))
        self.config.setdefault('run_configs', [])
        self.config.setdefault('selected', '')
        self.config.setdefault('release', '')
        self.workspace = load_json(os.path.join(self.cfg_dir, 'workspace.json'), {})
        self.expanded = set(os.path.join(self.root, p) if p != '.' else self.root
                            for p in value_of(self.workspace, 'expanded', ['.']) if isinstance(p, str))
        self.expanded.add(self.root)
        # more folders of this window (absolute paths)
        self.folders = [f for f in value_of(self.workspace, 'folders', []) if isinstance(f, str) and os.path.isdir(f) and f != self.root]
        for sr in self.source_roots():
            d = sr
            while d.startswith(self.root) and d != self.root:
                self.expanded.add(d)
                d = os.path.dirname(d)
        self._dir_cache = {}
        self._files_cache = (0, [])
        self.index = {}       # simple name -> [(qualified, path, TypeInfo, FileInfo)]
        self._index_stamp = {}
        self._live = set()           # sources on disk
        self._scan_thread = self._scan_result = None
        self.indexed = False         # the sources were read once
        self.big = None              # many sources: the disk is read in the background
        self.index_version = 0

    # ---------- layout ----------
    def source_roots(self):
        roots = []
        for cand in ('src/main/java', 'src/test/java'):
            p = os.path.join(self.root, cand)
            if os.path.isdir(p):
                roots.append(p)
        if not roots:
            p = os.path.join(self.root, 'src')
            roots.append(p if os.path.isdir(p) else self.root)
        return roots

    def main_source_roots(self):
        r = [s for s in self.source_roots() if not s.endswith('src/test/java')]
        return r or self.source_roots()

    def resource_roots(self):
        p = os.path.join(self.root, 'src', 'main', 'resources')
        return [p] if os.path.isdir(p) else []

    @property
    def out_dir(self):
        return os.path.join(self.root, 'out', 'production', self.name)

    def libs(self):
        jars = glob.glob(os.path.join(self.root, '*.jar'))
        for d in ('lib', 'libs'):
            jars += glob.glob(os.path.join(self.root, d, '**', '*.jar'), recursive=True)
        return sorted(set(jars))

    jdk_major = 0          # set by the app from the selected project SDK
    preview_default = False  # IntelliJ language level JDK_NN_PREVIEW

    @property
    def preview(self):
        """Preview language features (--enable-preview) are on unless the project turns them off."""
        return self.config.get('preview', True)

    java_there = 0     # version of the Java in the container or on the server that runs the program; 0: this computer

    @property
    def preview_works(self):
        """Classes with preview features run only on the Java version that compiled them."""
        return self.preview and self.java_there in (0, self.jdk_major)

    def compile_flags(self):
        """Extra javac flags: --release, --enable-preview and the Lombok processor."""
        rel = str(self.config.get('release') or '').strip()
        if not re.fullmatch('[0-9]{1,2}', rel) or int(rel) < 6:
            rel = ''                # a number only: anything else would go to javac as flags (-processor of a jar of the project)
        ver = rel or (self.jdk_major if self.preview_works else '')
        if 0 < self.java_there < self.jdk_major and not (rel.isdigit() and int(rel) < self.java_there):
            ver = self.java_there
        flags = ['--enable-preview'] if self.preview_works and ver else []
        if ver:
            flags += ['--release', str(ver)]
        return ' '.join(flags + self.processor_flags())

    def processor_flags(self):
        """Run Lombok when it is on the classpath (javac 23+ runs no processors unless asked to)."""
        return ['-processor', lombok.PROCESSOR] if self.trusted and lombok.find_jar(self.compile_classpath()) else []

    extra_cp = ''      # classpath reported by Maven / Gradle

    def compile_classpath(self):
        return os.pathsep.join(self.libs() + ([self.extra_cp] if self.extra_cp else []))

    def run_classpath(self):
        return os.pathsep.join([self.out_dir] + self.resource_roots() + self.libs() + ([self.extra_cp] if self.extra_cp else []))

    def source_root_of(self, path):
        best = None
        for r in self.source_roots():
            if path == r or path.startswith(r + os.sep):
                if best is None or len(r) > len(best):
                    best = r
        return best

    def package_of_dir(self, d):
        r = self.source_root_of(d)
        if not r or d == r:
            return ''
        return os.path.relpath(d, r).replace(os.sep, '.')

    def is_excluded(self, path):
        rel = os.path.relpath(path, self.root)
        return rel.split(os.sep)[0] in EXCLUDED

    # ---------- files ----------
    def roots(self):
        return [self.root] + self.folders

    def searched_files(self, exts=None, limit=20000):
        """Like walk_files, with the other folders of the window."""
        return self.walk_files(self.roots(), exts, limit)

    def walk_files(self, roots=None, exts=None, limit=20000):
        """Only files that can be read to an end: a pipe or a device among the sources would stop whoever reads it."""
        out, own = [], self.roots()
        waiting = list(reversed(roots or [self.root]))
        while waiting:
            dp = waiting.pop()
            dirs, files = [], []
            try:
                with os.scandir(dp) as it:
                    for e in it:
                        try:
                            if e.is_dir():
                                if e.name not in SKIP_DIRS and not (dp in own and e.name in EXCLUDED) and not e.is_symlink():
                                    dirs.append(e.name)
                            elif (not exts or e.name.endswith(exts)) and (e.is_file() or e.is_symlink() and not os.path.exists(e.path)):
                                files.append(e.name)
                        except OSError:
                            continue
            except OSError:
                continue
            for fn in sorted(files):
                out.append(os.path.join(dp, fn))
                if len(out) >= limit:
                    return out
            waiting += [os.path.join(dp, d) for d in sorted(dirs, reverse=True)]
        return out

    def all_files(self):
        t, files = self._files_cache
        if time.time() - t > 3:
            files = self.searched_files()
            self._files_cache = (time.time(), files)
        return files

    def java_files(self, main_only=False):
        roots = self.main_source_roots() if main_only else self.source_roots()
        seen, out = set(), []
        for f in self.walk_files(roots, ('.java',)):
            if f not in seen:
                seen.add(f)
                out.append(f)
        return out

    def invalidate_tree(self):
        self._dir_cache.clear()
        self._files_cache = (0, [])

    def list_dir(self, d):
        hit = self._dir_cache.get(d)
        if hit and time.time() - hit[0] < 2:
            return hit[1]
        try:
            entries = []
            with os.scandir(d) as it:
                for e in it:
                    if e.name in SKIP_DIRS:
                        continue
                    try:
                        isd = e.is_dir()
                    except OSError:
                        isd = False
                    entries.append((e.name, e.path, isd))
        except OSError:
            entries = []
        entries.sort(key=lambda x: (not x[2], x[0].lower()))
        self._dir_cache[d] = (time.time(), entries)
        return entries

    def tree(self):
        nodes = [TreeNode(self.root, self.name, True, 0)]

        def walk(d, depth):
            for name, path, isd in self.list_dir(d):
                nodes.append(TreeNode(path, name, isd, depth))
                if isd and path in self.expanded:
                    walk(path, depth + 1)
        if self.root in self.expanded:
            walk(self.root, 1)
        for f in self.folders:
            nodes.append(TreeNode(f, os.path.basename(f), True, 0))
            if f in self.expanded:
                walk(f, 1)
        return nodes

    def reveal(self, path):
        d = os.path.dirname(path)
        root = next((r for r in self.roots() if d == r or d.startswith(r + os.sep)), None)
        while root:
            self.expanded.add(d)
            if d == root:
                break
            d = os.path.dirname(d)

    # ---------- class index ----------
    def refresh_index(self, open_buffers=()):
        """Bring the index up to date now. open_buffers: {path: Buffer} to use unsaved text."""
        self._scan_result = self._scan(self._index_stamp, set(open_buffers or ()))
        self.apply_scan(open_buffers)

    def scan_in_background(self, open_buffers, done):
        """The same for big projects: done() is called in the thread; the main thread then calls apply_scan."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        known, skip = dict(self._index_stamp), set(open_buffers)

        def work():
            self._scan_result = self._scan(known, skip)
            done()
        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()

    def wait_index(self, open_buffers, timeout):
        """An action needs the classes of the project while they are read for the first time."""
        if not self.indexed and self._scan_thread is not None:
            self._scan_thread.join(timeout)
            self.apply_scan(open_buffers)

    def _scan(self, known, skip):
        """Look at the sources on disk -> (their paths, {path: new stamp and contents}). Runs in any thread."""
        files = self.java_files()
        changed, cache = {}, None
        for f in files:
            if f in skip:
                continue
            try:
                st = os.stat(f)
                stamp = ('disk', st.st_mtime_ns, st.st_size)
                old = known.get(f)
                if old and old[:-1] == stamp:
                    continue
                if cache is None:
                    cache = {} if self.indexed else indexcache.load(self.root)
                info = indexcache.get(cache, f, stamp)
                if info is None:
                    info = javaparse.parse(textfile.read(f)[0], os.path.basename(f)[:-5])
                changed[f] = stamp + (info,)
            except OSError:
                continue
        if not self.indexed and len(changed) > 100:
            indexcache.save(self.root, changed, cache)
        return files, changed

    def apply_scan(self, open_buffers=()):
        """Main thread: take over the result of a finished scan and the text of the open files."""
        res, self._scan_result = self._scan_result, None
        stamps = self._index_stamp
        dirty = False
        if res:
            files, changed = res
            self._live = set(files)
            stamps.update((f, st) for f, st in changed.items() if f not in (open_buffers or ()))
            gone = [f for f in stamps if f not in self._live]
            for f in gone:
                del stamps[f]
            dirty = bool(changed or gone)
            self.indexed = True
        for f, buf in (open_buffers or {}).items():
            stamp = ('buf', buf.version, buf.uid)
            old = stamps.get(f)
            if f in self._live and not (old and old[:-1] == stamp):
                stamps[f] = stamp + (javaparse.parse_cached(('buf', buf.uid), buf.version, buf.text, os.path.basename(f)[:-5]),)
                dirty = True
        if not dirty:
            return
        index = {}
        for f, st in stamps.items():
            info = st[-1]
            for t in info.all_types():
                q = (info.package + '.' if info.package else '') + t.qualified
                index.setdefault(t.name, []).append((q, f, t, info))
        self.index = index
        self.index_version += 1

    def file_info(self, path):
        st = self._index_stamp.get(path)
        return st[-1] if st else None

    def classes(self):
        for name, lst in self.index.items():
            for q, f, t, info in lst:
                yield name, q, f, t, info

    def classes_by_qualified(self, qualified):
        for name, q, f, t, info in self.classes():
            if q == qualified:
                yield q, f, t, info

    def main_classes(self):
        res = []
        for name, q, f, t, info in self.classes():
            if is_runnable(t):
                binary = (info.package + '.' if info.package else '') + t.binary
                res.append((binary, f, t))
        res.sort(key=lambda x: x[:2])        # the same class twice in one file is an error, not a reason to crash
        return res

    # ---------- run configurations ----------
    def run_config(self, name=None):
        name = name or self.config.get('selected')
        for rc in self.config['run_configs']:
            if rc['name'] == name:
                return rc
        return None

    def ensure_run_config(self, main_class):
        simple = main_class.rsplit('.', 1)[-1].replace('$', '.')
        for rc in self.config['run_configs']:
            if rc.get('main') == main_class:
                self.config['selected'] = rc['name']
                self.save_config()
                return rc
        names = {rc['name'] for rc in self.config['run_configs']}
        name, i = simple, 2
        while name in names:
            name = '%s (%d)' % (simple, i)
            i += 1
        rc = {'name': name, 'main': main_class, 'args': '', 'vm': ''}
        self.config['run_configs'].append(rc)
        self.config['selected'] = name
        self.save_config()
        return rc

    def ensure_file_config(self, path, lang):
        """Run configuration for a C/C++/Python file (Java uses main classes)."""
        relp = os.path.relpath(path, self.root)
        for rc in self.config['run_configs']:
            if rc.get('file') == relp and rc.get('lang') == lang:
                self.config['selected'] = rc['name']
                self.save_config()
                return rc
        names = {rc['name'] for rc in self.config['run_configs']}
        base = os.path.basename(path)
        name, i = base, 2
        while name in names:
            name = '%s (%d)' % (base, i)
            i += 1
        rc = {'name': name, 'lang': lang, 'file': relp, 'args': '', 'vm': ''}
        self.config['run_configs'].append(rc)
        self.config['selected'] = name
        self.save_config()
        return rc

    def runnable_files(self, limit=200):
        """[(path, lang)] for C/C++ files with main() and Python files with a __main__ block."""
        from .languages import SOURCE_EXTS, lang_of, has_main
        res = []
        exts = tuple(e for lang, ex in SOURCE_EXTS.items() if lang != 'java' for e in ex)
        for f in self.walk_files(None, exts, limit=2000):
            lang = lang_of(f, self.config.get('lang'))
            base = os.path.basename(f)
            if base.endswith('.d.ts') or '.test.' in base or '.spec.' in base or base.endswith('_test.go') or \
                    os.sep + 'node_modules' + os.sep in f:
                continue
            try:
                with open(f, encoding='utf-8', errors='replace') as fh:
                    if has_main(fh.read(), lang):
                        res.append((f, lang))
            except OSError:
                continue
            if len(res) >= limit:
                break
        return res

    trusted = True
    held = {}

    def restrict(self, keys):
        """Not trusted: the settings that name programs stay in the file but are not used."""
        self.trusted = False
        self.held = {k: self.config.pop(k) for k in keys if k in self.config}

    def save_config(self):
        save_json(os.path.join(self.cfg_dir, 'project.json'), dict(self.odd, **dict(self.held, **self.config)))

    def save_workspace(self, data):
        exp = sorted(os.path.relpath(p, self.root) for p in self.expanded if p.startswith(self.root))
        data['expanded'] = exp + sorted(p for p in self.expanded if any(p == f or p.startswith(f + os.sep) for f in self.folders))
        data['folders'] = self.folders
        save_json(os.path.join(self.cfg_dir, 'workspace.json'), data)
