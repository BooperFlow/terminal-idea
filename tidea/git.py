"""Git integration (uses the git command): status, per-line changes vs HEAD, commit, push/pull, branches, blame."""
import difflib
import os
import shutil
import subprocess

from .textfile import parse


# Git runs programs named in the configuration of the repository (core.fsmonitor at every status, filters, hooks…):
# in a project of someone else that is not trusted it does not run at all, and core.fsmonitor never runs by itself.
SAFE = ['-c', 'core.fsmonitor=false']
HELD = 'Git waits until you trust the project (File > Trust This Project…)'


class Git:
    def __init__(self, root, held=False):
        self.root = None
        self.head = None
        self._head_cache = {}
        self.held = held                    # the project is not trusted: no git command runs
        exe = shutil.which('git')
        self.exe = exe
        if not exe:
            return
        rc, out, _ = self.run(['rev-parse', '--show-toplevel'], cwd=root)
        if rc == 0 and out.strip():
            self.root = os.path.realpath(out.strip())
            self.refresh_head()

    @property
    def available(self):
        return self.root is not None

    def run(self, args, cwd=None, input=None, timeout=60, env=None):
        rc, out, err = self.run_bytes(args, cwd, input, timeout, env)
        return rc, out.decode('utf-8', 'replace'), err

    def run_bytes(self, args, cwd=None, input=None, timeout=60, env=None):
        """Like run, but the output stays bytes (contents of files in any encoding)."""
        if not self.exe:
            return 127, b'', 'git is not installed'
        if self.held:
            return 1, b'', HELD
        # ssh and gpg must not ask for a password in the middle of the screen: without a terminal they fail or open a window
        place = {'start_new_session': True} if os.name != 'nt' else {}
        place.update({'input': input} if input is not None else {'stdin': subprocess.DEVNULL})
        env = dict({k: v for k, v in os.environ.items() if k != 'GPG_TTY'}, GIT_TERMINAL_PROMPT='0', GIT_PAGER='cat', LC_ALL=os.environ.get('LC_ALL', 'C.UTF-8'), **(env or {}))
        try:
            r = subprocess.run([self.exe] + SAFE + args, cwd=cwd or self.root, capture_output=True, timeout=timeout, env=env, **place)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, b'', str(e)
        return r.returncode, r.stdout, r.stderr.decode('utf-8', 'replace')

    def refresh_head(self):
        rc, out, _ = self.run(['rev-parse', 'HEAD'])
        head = out.strip() if rc == 0 else None
        if head != self.head:
            self.head = head
            self._head_cache = {}

    def branch(self):
        rc, out, _ = self.run(['rev-parse', '--abbrev-ref', 'HEAD'])
        return out.strip() if rc == 0 else ''

    def rel(self, path):
        return os.path.relpath(os.path.realpath(path), self.root).replace(os.sep, '/')

    # ------------------------------------------------------------ working tree
    def status(self):
        """[(XY, abs_path)] for changed/untracked files and (branch line) as header."""
        rc, out, _ = self.run(['--no-optional-locks', 'status', '--porcelain=v1', '-b', '-uall', '-z'])
        if rc != 0:
            return '', []
        parts = out.split('\0')
        header, items = '', []
        i = 0
        while i < len(parts):
            p = parts[i]
            i += 1
            if not p:
                continue
            if p.startswith('## '):
                header = p[3:]
                continue
            xy, path = p[:2], p[3:]
            if xy[0] in 'RC':          # renamed: next entry is the source path
                i += 1
            items.append((xy, os.path.join(self.root, *path.split('/'))))
        return header, items

    def head_text(self, path):
        from .notebook import shown_text
        if not self.head:
            return None
        rel = self.rel(path)
        if rel in self._head_cache:
            return self._head_cache[rel]
        rc, out, _ = self.run_bytes(['show', 'HEAD:' + rel])
        text = shown_text(path, out, parse(out)[0]) if rc == 0 else None
        self._head_cache[rel] = text
        return text

    def line_changes(self, path, lines):
        """{row: 'add'|'mod'} and set of rows that have deleted lines just above them."""
        base = self.head_text(path)
        if base is None:
            rc, _, _ = self.run(['ls-files', '--error-unmatch', self.rel(path)])
            return ({r: 'add' for r in range(len(lines))} if rc != 0 and self.head else {}), set()
        marks, dels = {}, set()
        old = base.split('\n')
        n = min(len(old), len(lines))
        a = next((i for i in range(n) if old[i] != lines[i]), n)          # the unchanged beginning and end
        z = next((i for i in range(n - a) if old[-1 - i] != lines[-1 - i]), n - a)
        sm = difflib.SequenceMatcher(None, old[a:len(old) - z], lines[a:len(lines) - z], autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            j1, j2 = j1 + a, j2 + a
            if tag == 'insert':
                for r in range(j1, j2):
                    marks[r] = 'add'
            elif tag == 'replace':
                for r in range(j1, j2):
                    marks[r] = 'mod'
            elif tag == 'delete':
                dels.add(j1)
        return marks, dels

    def add(self, paths):
        return self.run(['add', '--'] + [self.rel(p) for p in paths])

    def commit(self, paths, message, amend=False):
        rc, out, err = self.add(paths)
        if rc != 0:
            return rc, out, err
        args = ['commit', '-m', message] + (['--amend'] if amend else []) + ['--'] + [self.rel(p) for p in paths]
        r = self.run(args)
        self.refresh_head()
        return r

    def push(self):
        rc, out, err = self.run(['push'], timeout=180)
        if rc != 0 and 'no upstream' in (err + out):
            rc, out, err = self.run(['push', '-u', 'origin', self.branch()], timeout=180)
        return rc, out, err

    def pull(self):
        r = self.run(['pull', '--ff-only'], timeout=180)
        self.refresh_head()
        return r

    def rollback(self, path, untracked=False):
        if untracked:
            try:
                os.remove(path)
                return 0, '', ''
            except OSError as e:
                return 1, '', str(e)
        rc, out, err = self.run(['checkout', 'HEAD', '--', self.rel(path)])
        return rc, out, err

    def branches(self):
        rc, out, _ = self.run(['branch', '-a', '--format=%(HEAD)%(refname:short)'])
        res = []
        for line in out.splitlines():
            if not line.strip() or line.endswith('/HEAD'):
                continue
            res.append((line.startswith('*'), line[1:].strip()))
        return res

    def checkout(self, branch, create=False):
        if branch.startswith('origin/') and not create:
            local = branch.split('/', 1)[1]
            r = self.run(['checkout', '-b', local, '--track', branch])
            if r[0] != 0:
                r = self.run(['checkout', local])
        else:
            r = self.run(['checkout'] + (['-b'] if create else []) + [branch])
        self.refresh_head()
        return r

    def log(self, path=None, limit=200):
        args = ['log', '--date=short', '--pretty=format:%h\x1f%ad\x1f%an\x1f%s', '-n', str(limit)]
        if path:
            args += ['--follow', '--', self.rel(path)]
        rc, out, _ = self.run(args)
        res = []
        for line in out.splitlines():
            parts = line.split('\x1f')
            if len(parts) == 4:
                res.append(tuple(parts))
        return res

    def show_file(self, rev, path):
        rc, out, _ = self.run_bytes(['show', '%s:%s' % (rev, self.rel(path))])
        return parse(out)[0] if rc == 0 else ''

    def blame(self, path):
        """Per line: 'author date' (or '' for uncommitted lines)."""
        rc, out, _ = self.run(['blame', '--line-porcelain', '--', self.rel(path)], timeout=60)
        if rc != 0:
            return None
        res = []
        cur = {}
        for line in out.splitlines():
            if line.startswith('\t'):
                sha = cur.get('sha', '')
                if sha.startswith('0000000'):
                    res.append('')
                else:
                    import time
                    when = time.strftime('%Y-%m-%d', time.localtime(int(cur.get('author-time', '0') or 0)))
                    res.append('%s %s' % (when, cur.get('author', '')[:12]))
                cur = {}
                continue
            head, _, rest = line.partition(' ')
            if len(head) == 40 and all(c in '0123456789abcdef' for c in head):
                cur['sha'] = head
            else:
                cur[head] = rest
        return res

    def init(self, root):
        r = self.run(['init'], cwd=root)
        if r[0] == 0:
            self.root = os.path.realpath(root)
            self.refresh_head()
        return r
