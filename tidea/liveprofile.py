"""Profiling a program that is running already: Java through jcmd (a Flight Recording of some seconds),
Python 3.14 and newer through sys.remote_exec (a sampler of stacks and tracemalloc run inside it for some seconds).
The result is shown in the Profiler window like that of Run → Profile."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from .widgets import Field, InputDialog, ListItem, ListPopup
from .hooks import Part

WINDOWS = os.name == 'nt'
NO_WINDOW = {'creationflags': 0x08000000} if WINDOWS else {}

# run in the program by sys.remote_exec: it starts a thread and returns at once
SAMPLER = r'''
import sys, threading, time, json, os

def _tidea_sample(out, secs, memory):
    tm = None
    if memory:
        import tracemalloc as tm
        mine = not tm.is_tracing()
        if mine:
            tm.start(1)
    me = threading.get_ident()
    own, total, samples = {}, {}, 0
    end = time.monotonic() + secs
    while time.monotonic() < end:
        for tid, f in sys._current_frames().items():
            if tid == me:
                continue
            key = (f.f_code.co_filename, f.f_code.co_firstlineno, f.f_code.co_name)
            own[key] = own.get(key, 0) + 1
            seen = set()
            while f is not None:
                k = (f.f_code.co_filename, f.f_code.co_firstlineno, f.f_code.co_name)
                if k not in seen:
                    seen.add(k)
                    total[k] = total.get(k, 0) + 1
                f = f.f_back
        samples += 1
        time.sleep(0.005)
    mem = []
    if tm is not None:
        try:
            for st in tm.take_snapshot().statistics('lineno')[:300]:
                fr = st.traceback[0]
                mem.append([fr.filename, fr.lineno, st.size, st.count])
        finally:
            if mine:
                tm.stop()
    rows = [[k[0], k[1], k[2], own.get(k, 0), n] for k, n in total.items()]
    tmp = out + '.part'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump({'samples': samples, 'threads': len(sys._current_frames()) - 1, 'rows': rows, 'memory': mem}, fh)
    os.replace(tmp, out)

threading.Thread(target=_tidea_sample, args=(OUT, SECS, MEMORY), daemon=True, name='tidea-profiler').start()
'''


def human_bytes(n):
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1000 or unit == 'GB':
            return ('%d %s' if unit == 'B' else '%.1f %s') % (n, unit)
        n /= 1000.0


def python_rows(data, root):
    """The sampler's counts -> rows of the Profiler window: functions of the project by the share of samples they are on the stack."""
    samples = max(1, data.get('samples', 1)) * max(1, data.get('threads', 1))
    rows = []
    for f, line, name, own, total in sorted(data.get('rows', []), key=lambda r: -r[4]):
        if root and not os.path.abspath(f).startswith(root + os.sep):
            continue
        rows.append((100.0 * total / samples, '%s()' % name,
                     '%s:%d · on the stack %d · on top %d' % (os.path.relpath(f, root) if root else f, line, total, own), (f, max(0, line - 1), 0)))
    mem = []
    allocated = sum(m[2] for m in data.get('memory', [])) or 1
    for f, line, size, count in data.get('memory', []):
        if root and not os.path.abspath(f).startswith(root + os.sep):
            continue
        mem.append((100.0 * size / allocated, '%s:%d' % (os.path.relpath(f, root) if root else f, line),
                    '%s in %d blocks' % (human_bytes(size), count), (f, max(0, line - 1), 0)))
    return rows, mem


class LiveProfiler(Part):
    """Profiling a program that runs already. An object of its own: app.profiler."""
    def profile_process_dialog(self):
        """Run → Profile a Running Program…"""
        if not self.app.project:
            return
        if self.app.remote() or getattr(self.app, 'container', None):
            self.app.status('Running programs are profiled on this computer: open the project here', error=True)
            return
        self.app.status('Looking for running programs…')

        def work():
            try:
                found = [(shown, how) for shown, how in self.app.processes() if how['lang'] in ('java', 'python')]
            except (OSError, subprocess.TimeoutExpired):
                found = []
            self.app.post(lambda: show(found))

        def show(found):
            self.app.status('')
            if not found:
                self.app.status('No running Java or Python program was found', error=True)
                return
            items = [ListItem(shown[:90], '%s, %d' % ('Java' if how['lang'] == 'java' else 'Python', how['pid']), how, 'run') for shown, how in found]
            self.app.popups.append(ListPopup('Profile a Running Program', items, lambda it: self.profile_process_options(it.value), width=110))
        threading.Thread(target=work, daemon=True).start()

    def profile_process_options(self, how):
        def ok(vals):
            try:
                secs = int(vals[0])
            except ValueError:
                return 'Type a number of seconds'
            if not 1 <= secs <= 600:
                return 'From 1 to 600 seconds'
            self.profile_process(how, secs, vals[1] == 'CPU and memory')
            return None
        self.app.popups.append(InputDialog('Profile %d' % how['pid'], [Field('For how many seconds:', '10'),
                                                                     Field('What:', choices=['CPU and memory', 'CPU'])], ok, width=70,
                                       hint='The program goes on while it is measured'))

    def profile_process(self, how, secs, memory=True):
        out_dir = os.path.join(self.app.project.root, 'out', 'profile')
        os.makedirs(out_dir, exist_ok=True)
        what = 'Java' if how['lang'] == 'java' else 'Python'
        self.app.status('Profiling %s %d for %d s…' % (what, how['pid'], secs))
        target = self._profile_java_process if how['lang'] == 'java' else self._profile_python_process

        def work():
            try:
                target(how, secs, memory, out_dir)
            except RuntimeError as e:
                self.app.post(lambda e=str(e): self.app.status('Cannot profile it: %s' % e, error=True))
        threading.Thread(target=work, daemon=True).start()

    # ---------- Java: a Flight Recording started by jcmd
    def _profile_java_process(self, how, secs, memory, out_dir):
        from .javatools import java_bin
        java = java_bin()
        jcmd = os.path.join(os.path.dirname(java), 'jcmd' + ('.exe' if WINDOWS else '')) if java else None
        if not jcmd or not os.path.isfile(jcmd):
            jcmd = shutil.which('jcmd')
        if not jcmd:
            raise RuntimeError('jcmd of a JDK is needed')
        jfr = os.path.join(out_dir, 'process-%d.jfr' % how['pid'])
        if os.path.exists(jfr):
            os.remove(jfr)
        r = subprocess.run([jcmd, str(how['pid']), 'JFR.start', 'name=tidea-%d' % int(time.time()), 'settings=profile',
                            'duration=%ds' % secs, 'filename=%s' % jfr], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL, **NO_WINDOW)
        if r.returncode or 'Started recording' not in r.stdout:
            raise RuntimeError(((r.stdout + r.stderr).strip().splitlines() or ['jcmd failed'])[-1])
        if not self._wait_file(jfr, secs + 60):
            raise RuntimeError('the recording was not written')
        self.app._profile_jfr(jfr, os.path.join(os.path.dirname(jcmd), 'java'), memory=memory)

    @staticmethod
    def _wait_file(path, secs):
        """A file that is complete: it exists and its size stays the same for a moment."""
        end, last = time.time() + secs, -1
        while time.time() < end:
            size = os.path.getsize(path) if os.path.exists(path) else -1
            if size > 0 and size == last:
                return True
            last = size
            time.sleep(0.5)
        return False

    # ---------- Python: a sampler put in by sys.remote_exec (3.14)
    def _profile_python_process(self, how, secs, memory, out_dir):
        from .livedebug import explain_remote_exec, remote_exec_ready
        exe, why = remote_exec_ready(how)
        if not exe:
            raise RuntimeError(why)
        out = os.path.join(out_dir, 'process-%d.json' % how['pid'])
        if os.path.exists(out):
            os.remove(out)
        fd, script = tempfile.mkstemp(prefix='tidea-profile-', suffix='.py')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write('OUT, SECS, MEMORY = %r, %d, %r\n' % (out, secs, memory) + SAMPLER)
        try:
            r = subprocess.run([exe, '-I', '-c', 'import sys; sys.remote_exec(%d, %r)' % (how['pid'], script)], capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL, **NO_WINDOW)
            if r.returncode:
                raise RuntimeError(explain_remote_exec(r.stderr))
            end = time.time() + secs + 60
            while not os.path.exists(out) and time.time() < end:
                time.sleep(0.3)
        finally:
            time.sleep(0.5)                     # the program reads the script when it gets to it
            try:
                os.remove(script)
            except OSError:
                pass
        if not os.path.exists(out):
            raise RuntimeError('the program did not answer: its main thread is busy outside Python')
        self.show_python_samples(out)

    def show_python_samples(self, path):
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        rows, mem = python_rows(data, os.path.abspath(self.app.project.root))
        if not rows and not mem:
            self.app.post(lambda: self.app.status('No samples in the code of the project', error=True))
            return
        title = 'Python profile (%d samples: share of time on the stack, project code)' % data.get('samples', 0)
        self.app._profile_show(title, rows, [('Memory allocated while it was measured, by line', mem)] if data.get('memory') else ())

    def add_menus(self, menus):
        for title, items in menus:
            if title == 'Run':
                at = next((i for i, it in enumerate(items) if it and it[0].startswith('Profile')), None)
                if at is not None:
                    items.insert(at + 1, ('Profile a Running Program…', '', self.profile_process_dialog))


def run_sampler_here(out, secs, memory=True):
    """For tests: the sampler in this process, as sys.remote_exec would run it."""
    exec(compile('OUT, SECS, MEMORY = %r, %r, %r\n' % (out, secs, memory) + SAMPLER, '<tidea-profiler>', 'exec'), {'__name__': 'tidea_profiler'})


if __name__ == '__main__' and len(sys.argv) > 1:
    run_sampler_here(sys.argv[1], float(sys.argv[2]))
