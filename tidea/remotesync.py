"""Remote projects without sshfs: the files are copied to this computer with ssh and tar and kept in step both ways.

Only `ssh` is needed (also on Windows and macOS). Editing, searching and the checks of the IDE work on the copy, so a slow
server does not slow them down; programs, builds, tests and the terminal run on the server, as with sshfs. Folders that tools
make again (node_modules, target, build…) stay on the server only.

The state of the last sync is kept for every file: a file changed on one side only goes to the other one, a file deleted on
one side is deleted on the other; changed on both sides, your version is kept and the server's one is saved next to it.
"""
import io
import json
import os
import posixpath
import shlex
import subprocess
import tarfile
import threading
import time

from . import textfile

EXCLUDED = ('node_modules', 'target', 'build', 'dist', '.gradle', '.venv', 'venv', '__pycache__', '.tox', '.mypy_cache',
            '.pytest_cache', '.idea', '.cache', '.next', '.terraform')      # out/ is not left out: the IDE builds Java there
LIST = r'''cd %(path)s 2>/dev/null || exit 3
find . \( %(prune)s \) -prune -o -type f -printf '%%T@ %%s %%p\n' 2>/dev/null && exit 0
python3 -c 'import os,sys
for b, ds, fs in os.walk("."):
    ds[:] = [d for d in ds if d not in sys.argv[1:]]
    for f in fs:
        p = os.path.join(b, f)
        try:
            s = os.lstat(p)
        except OSError:
            continue
        if os.path.isfile(p) and not os.path.islink(p):
            print("%%f %%d %%s" %% (s.st_mtime, s.st_size, p))' %(names)s'''


def ssh_options():
    """One connection for all the commands (not on Windows, whose ssh cannot share one)."""
    if os.name == 'nt':
        return ['-o', 'BatchMode=yes']
    from .project import CACHE_HOME
    folder = os.path.join(CACHE_HOME, 'ssh')
    os.makedirs(folder, mode=0o700, exist_ok=True)
    return ['-o', 'BatchMode=yes', '-o', 'ControlMaster=auto', '-o', 'ControlPersist=120', '-o', 'ControlPath=%s' % os.path.join(folder, '%C')]


class SyncError(Exception):
    pass


class Mirror:
    """A folder of a server and its copy here."""

    def __init__(self, host, path, local, state_file, ssh='ssh', excluded=EXCLUDED):
        self.host, self.path, self.local = host, path.rstrip('/') or '/', os.path.realpath(local)
        self.state_file, self.ssh, self.excluded = state_file, ssh, tuple(excluded)
        self.lock = threading.Lock()
        try:
            with open(state_file, encoding='utf-8') as f:
                self.state = json.load(f)
        except (OSError, ValueError):
            self.state = {}                     # rel -> [local mtime_ns, local size, remote mtime (s), remote size]

    # ---------- the server
    def run(self, script, data=None, timeout=300):
        cmd = [self.ssh] + ssh_options() + [self.host, 'exec sh -c ' + shlex.quote(script)]
        try:
            kw = {'creationflags': 0x08000000} if os.name == 'nt' else {}
            r = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout, **kw)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SyncError(str(e))
        return r

    def remote_list(self):
        prune = ' -o '.join('-name %s' % shlex.quote(n) for n in self.excluded)
        r = self.run(LIST % {'path': shlex.quote(self.path), 'prune': prune, 'names': ' '.join(shlex.quote(n) for n in self.excluded)}, timeout=120)
        if r.returncode == 3:
            raise SyncError('%s is not a folder on %s' % (self.path, self.host))
        if r.returncode:
            raise SyncError((r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['ssh: exit %d' % r.returncode])[-1])
        found = {}
        for line in r.stdout.decode('utf-8', 'surrogateescape').splitlines():
            parts = line.split(' ', 2)
            if len(parts) == 3 and parts[2].startswith('./'):
                try:
                    found[parts[2][2:]] = (int(float(parts[0])), int(parts[1]))
                except ValueError:
                    continue
        return found

    # ---------- this computer
    def local_list(self):
        found = {}
        for base, dirs, files in os.walk(self.local):
            dirs[:] = [d for d in dirs if d not in self.excluded]
            for f in files:
                p = os.path.join(base, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if os.path.isfile(p) and not os.path.islink(p) and not f.endswith((self.CONFLICT, '.tidea-sync')):
                    found[os.path.relpath(p, self.local).replace(os.sep, '/')] = (st.st_mtime_ns, st.st_size)
        return found

    def local_path(self, rel):
        p = os.path.realpath(os.path.join(self.local, *rel.split('/')))
        if p != self.local and not p.startswith(self.local + os.sep):
            raise SyncError('a path out of the project: %s' % rel)
        return p

    # ---------- moving files
    def push(self, rels):
        """Files of this computer to the server (one tar stream; tar keeps their times)."""
        if not rels:
            return {}
        buf = io.BytesIO()
        sent = {}
        with tarfile.open(fileobj=buf, mode='w', format=tarfile.GNU_FORMAT) as tar:
            for rel in rels:
                try:
                    p = self.local_path(rel)
                    st = os.stat(p)
                    with textfile.open_regular(p) as f:
                        info = tar.gettarinfo(arcname='./' + rel, fileobj=f)
                        info.uid = info.gid = 0
                        info.uname = info.gname = ''
                        tar.addfile(info, f)
                    sent[rel] = (st.st_mtime_ns, st.st_size, int(st.st_mtime), st.st_size)
                except OSError:
                    continue
        r = self.run('mkdir -p %s && tar -C %s -xf -' % (shlex.quote(self.path), shlex.quote(self.path)), buf.getvalue())
        if r.returncode:
            raise SyncError('cannot write on %s: %s' % (self.host, r.stderr.decode('utf-8', 'replace').strip()[-200:]))
        return sent

    def fetch(self, rels):
        """{rel: (bytes, mtime, mode, size)} of files of the server."""
        if not rels:
            return {}
        names = ''.join('./%s\n' % rel for rel in rels).encode('utf-8', 'surrogateescape')
        r = self.run('cd %s && tar -cf - -T - 2>/dev/null; exit 0' % shlex.quote(self.path), names)
        got = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(r.stdout), mode='r|') as tar:
                for m in tar:
                    if not m.isfile():
                        continue
                    rel = posixpath.normpath(m.name[2:] if m.name.startswith('./') else m.name)
                    if rel.startswith('../') or rel.startswith('/') or rel == '..':
                        continue
                    got[rel] = (tar.extractfile(m).read(), int(m.mtime), m.mode, m.size)
        except tarfile.TarError as e:
            raise SyncError('the files did not come: %s' % e)
        return got

    def write_local(self, rel, data, mtime, mode, name=None):
        p = self.local_path(name or rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tidea-sync'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, p)
        if mode & 0o111 and os.name != 'nt':
            os.chmod(p, os.stat(p).st_mode | 0o111)
        os.utime(p, (mtime, mtime))
        return os.stat(p)

    def stamp(self, rel):
        """(mtime_ns, size) of the file here now, or None."""
        try:
            st = os.lstat(self.local_path(rel))
        except (OSError, SyncError):
            return None
        return (st.st_mtime_ns, st.st_size)

    def pull(self, rels, before=None):
        """Files of the server to this computer -> ({rel: stamps}, [rel changed here meanwhile]). before: {rel: stamp} when
        the round began; a file saved here since then is kept, and the server's one goes next to it (….from-server)."""
        got, late = {}, []
        for rel, (data, mtime, mode, size) in self.fetch(rels).items():
            if before is not None and self.stamp(rel) != (tuple(before[rel]) if rel in before else None):
                self.write_local(rel, data, mtime, mode, name=rel + self.CONFLICT)
                late.append(rel)
                continue
            st = self.write_local(rel, data, mtime, mode)
            got[rel] = (st.st_mtime_ns, st.st_size, mtime, size)
        return got, late

    def delete_remote(self, rels):
        if rels:
            data = b''.join(b'./' + rel.encode('utf-8', 'surrogateescape') + b'\0' for rel in rels)
            self.run('cd %s && xargs -0 rm -f --' % shlex.quote(self.path), data)

    def delete_local(self, rels, before=None):
        """Remove files here that the server removed -> the ones kept because they were changed here meanwhile."""
        kept = []
        for rel in rels:
            if before is not None and self.stamp(rel) != (tuple(before[rel]) if rel in before else None):
                kept.append(rel)                # saved here since the round began: it goes to the server next time
                continue
            try:
                os.remove(self.local_path(rel))
            except (OSError, SyncError):
                pass
        return kept

    # ---------- the sync
    CONFLICT = '.from-server'

    def sync(self, push_only=False):
        """One round both ways (push_only: only what changed here, without asking the server first).
        -> {'pulled', 'pushed', 'deleted_here', 'deleted_there', 'conflicts'}: lists of files"""
        with self.lock:
            local = self.local_list()
            state = self.state
            res = {'pulled': [], 'pushed': [], 'deleted_here': [], 'deleted_there': [], 'conflicts': []}
            changed_here = {r for r, v in local.items() if r not in state or tuple(state[r][:2]) != tuple(v)}
            gone_here = {r for r in state if r not in local}
            remote = {} if push_only else self.remote_list()
            changed_there = {r for r, v in remote.items() if r not in state or tuple(state[r][2:]) != tuple(v)}
            gone_there = set() if push_only else {r for r in state if r not in remote}
            both = sorted(changed_here & changed_there)
            if both:                                 # the same file changed on both sides: equal, or a conflict
                theirs = self.fetch([r for r in both if local[r][1] == remote[r][1]] or [])
                for rel in both:
                    mine = None
                    if rel in theirs:
                        try:
                            with open(self.local_path(rel), 'rb') as f:
                                mine = f.read()
                        except OSError:
                            pass
                    if mine is not None and mine == theirs[rel][0]:
                        state[rel] = list(local[rel]) + list(remote[rel])
                    else:
                        res['conflicts'].append(rel)
                if res['conflicts']:                 # theirs next to yours; yours goes to the server
                    for rel, (data, mtime, mode, size) in self.fetch(res['conflicts']).items():
                        self.write_local(rel, data, mtime, mode, name=rel + self.CONFLICT)
            settled = set(both) - set(res['conflicts'])
            to_push = sorted((changed_here - settled - gone_there) | set(res['conflicts']))
            to_pull = sorted(changed_there - changed_here - gone_here)
            to_del_there = sorted(gone_here - changed_there)
            to_del_here = sorted(gone_there - changed_here)
            pulled, late = self.pull(to_pull, local)
            for rel, v in pulled.items():
                state[rel] = list(v)
                res['pulled'].append(rel)
            res['conflicts'] += late                 # saved here while the server's version came: both are kept
            for rel, v in self.push(to_push).items():
                state[rel] = list(v)
                res['pushed'].append(rel)
            if to_del_there:
                self.delete_remote(to_del_there)
                res['deleted_there'] = to_del_there
            if to_del_here:
                kept = self.delete_local(to_del_here, local)
                res['deleted_here'] = [r for r in to_del_here if r not in kept]
            for rel in to_del_there + to_del_here:
                state.pop(rel, None)
            if any(res.values()):
                self.save()
            return res

    def pending(self):
        """Something changed here since the last sync (cheap: no server)."""
        local = self.local_list()
        return any(r not in self.state or tuple(self.state[r][:2]) != tuple(v) for r, v in local.items()) or \
            any(r not in local for r in self.state)

    def save(self):
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        tmp = self.state_file + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_file)




class RemoteSyncMixin:
    """The copy of a remote project in the IDE: copied when it is opened, then kept in step every few seconds and after a save."""
    SYNC_EVERY = 4

    def mirror(self):
        r = self.remote() if self.project else None
        if not r or not r.get('sync'):
            return None
        m = self.__dict__.get('_mirror')
        if m is None or m.local != os.path.realpath(r['mount']):
            from .project import CACHE_HOME
            state = os.path.join(CACHE_HOME, 'remote-copy', os.path.basename(r['mount']) + '.json')
            m = self.__dict__['_mirror'] = Mirror(r['host'], r['path'], r['mount'], state)
        return m

    def open_remote_copy(self, host, path):
        """The first copy (in the background), then the project opens."""
        import re
        from .project import CACHE_HOME
        name = re.sub(r'[^\w.-]', '_', host + path)
        local = os.path.join(CACHE_HOME, 'remote-copy', name)
        os.makedirs(local, exist_ok=True)
        m = Mirror(host, path, local, os.path.join(CACHE_HOME, 'remote-copy', name + '.json'))
        self.status('Copying %s:%s…' % (host, path))

        def work():
            try:
                res = m.sync()
                error = None
            except SyncError as e:
                res, error = None, str(e)
            self.post(lambda: done(res, error))

        def done(res, error):
            if error:
                self.status('Not connected: %s (log in without a password first: ssh-copy-id %s)' % (error, host), error=True)
                return
            self.__dict__['_mirror'] = m
            self.open_remote(host, path, local, sync=True)
            if self.remote():
                self.status('Remote project %s:%s: %d files here, kept in step; programs run on %s' % (host, path, len(m.state), host))
        threading.Thread(target=work, daemon=True).start()

    def sync_before_command(self, r):
        m = self.mirror()
        if m is None:
            return
        try:
            if m.pending():
                self.report_sync(m.sync(push_only=True))
        except SyncError as e:
            self.status('Not copied to %s: %s' % (r['host'], e), error=True)

    def sync_tick(self):
        m = self.mirror()
        if m is None or getattr(self, '_sync_busy', False):
            return
        now = time.time()
        if now - getattr(self, '_sync_time', 0) < self.SYNC_EVERY and not getattr(self, '_sync_soon', False):
            return
        self._sync_time, self._sync_soon, self._sync_busy = now, False, True

        def work():
            try:
                res, error = m.sync(), None
            except SyncError as e:
                res, error = None, str(e)
            except OSError as e:
                res, error = None, str(e)
            self.post(lambda: done(res, error))

        def done(res, error):
            self._sync_busy = False
            if error:
                if not getattr(self, '_sync_error', None):
                    self.status('%s cannot be reached: %s (the files stay here and go there later)' % (m.host, error), error=True)
                self._sync_error = error
                return
            if getattr(self, '_sync_error', None):
                self.status('%s is reached again' % m.host)
            self._sync_error = None
            self.report_sync(res)
        threading.Thread(target=work, daemon=True).start()

    def report_sync(self, res):
        if res['pulled'] or res['deleted_here']:
            self.check_external_changes()
            if self.project:
                self.project.invalidate_tree()
                self.refresh_index(force=True)
            self.dirty = True
        if res['conflicts']:
            self.status('%s was changed here and on the server: yours is kept, theirs is %s' % (
                res['conflicts'][0], res['conflicts'][0] + Mirror.CONFLICT), error=True)
        elif res['pulled'] or res['deleted_here']:
            n = len(res['pulled']) + len(res['deleted_here'])
            self.status('From the server: %s' % (res['pulled'] + res['deleted_here'])[0] if n == 1 else 'From the server: %d files' % n)

    def save_buffer(self, b, overwrite=False, ask=True):
        ok = super().save_buffer(b, overwrite, ask)
        if ok and self.mirror() is not None:
            self._sync_soon = True                  # it goes to the server at the next tick
        return ok

    def on_stop_services(self):
        m = self.mirror() if self.project else None
        if m is not None:
            try:
                if m.pending():
                    m.sync(push_only=True)          # nothing saved is left behind
            except SyncError:
                pass
        self.__dict__.pop('_mirror', None)
