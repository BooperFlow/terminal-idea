"""Threads and memory of a running Java program, with jcmd of the JDK: a thread dump that shows deadlocks first, and the memory
by class. The program may run here, in the container of the project or on its server."""
import os
import re
import shutil
import subprocess
import threading
import time

from .i18n import trm
from .widgets import ListItem, ListPopup

ACTIONS = [('Threads and Deadlocks', 'Thread.print -l', 'threads'), ('Memory by Class', 'GC.class_histogram', 'memory'),
           ('Memory Summary', 'GC.heap_info', 'heap')]


def jcmd_path():
    from .javatools import java_bin
    java = java_bin()
    if java:
        cand = os.path.join(os.path.dirname(java), 'jcmd' + ('.exe' if os.name == 'nt' else ''))
        if os.path.isfile(cand):
            return cand
    return shutil.which('jcmd')


def deadlock_line(text):
    """The line where jcmd reports a deadlock, or None."""
    for i, line in enumerate(text.split('\n')):
        if line.startswith('Found one Java-level deadlock') or line.startswith('Found ') and 'deadlock' in line:
            return i
    return None


def summary(kind, text):
    if kind == 'threads':
        threads = len(re.findall(r'^"[^"]*" #', text, re.M)) or len(re.findall(r'^"', text, re.M))
        blocked = len(re.findall(r'java\.lang\.Thread\.State: BLOCKED', text))
        dead = len(re.findall(r'^Found \S+ Java-level deadlock', text, re.M))
        return threads, blocked, dead
    return None


class JavaMonitorMixin:
    def java_monitor_dialog(self):
        """Run → Java Threads and Memory…: a Java program that runs, then what to see of it."""
        if not self.project:
            return
        self.status('Looking for Java programs…')

        def work():
            try:
                found = [(shown, how) for shown, how in self.processes() if how['lang'] == 'java']
            except (OSError, subprocess.TimeoutExpired):
                found = []
            self.post(lambda: show(found))

        def show(found):
            self.status('')
            if not found:
                self.status('No Java program runs there' if self.container or self.remote() else 'No Java program runs', error=True)
                return
            items = [ListItem(shown[:90], 'Java, %d' % how['pid'], how, 'run') for shown, how in found]
            self.popups.append(ListPopup('Java Threads and Memory', items, lambda it: self.java_monitor_actions(it.value), width=110))
        threading.Thread(target=work, daemon=True).start()

    def java_monitor_actions(self, how):
        items = [ListItem(trm(label), cmd, (cmd, kind), 'action') for label, cmd, kind in ACTIONS]
        self.popups.append(ListPopup('Java program %d' % how['pid'], items, lambda it: self.java_monitor(how['pid'], *it.value), width=70))

    def java_monitor(self, pid, command, kind):
        elsewhere = bool(self.container or self.remote())
        jcmd = 'jcmd' if elsewhere else jcmd_path()
        if not jcmd:
            self.status('jcmd is not found: it comes with a JDK (not a JRE)', error=True)
            return
        cmd = [jcmd, str(pid)] + command.split()
        if elsewhere:
            cmd = self.place_command(cmd, None)
        self.status('Asking the program (jcmd)…')

        def work():
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60, stdin=subprocess.DEVNULL,
                                   **({'creationflags': 0x08000000} if os.name == 'nt' else {}))
                text, code = r.stdout + (('\n' + r.stderr) if r.stderr.strip() else ''), r.returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                text, code = str(e), 1
            self.post(lambda: done(text, code))

        def done(text, code):
            if code or not text.strip() or 'AttachNotSupportedException' in text or 'Unable to open socket' in text:
                exc = next((line.split('Exception:', 1)[1].strip() for line in text.splitlines() if 'Exception:' in line), None)
                why = (exc or (text.strip().splitlines() or ['jcmd failed'])[-1])[:200]
                if 'No such process' in text or 'not found' in why.lower() and 'jcmd' not in why:
                    why = 'the program has ended'
                if 'not found' in text and elsewhere and 'jcmd' in text:
                    why = 'jcmd is not there: the program needs a JDK (not a JRE)'
                self.status('The program did not answer: %s' % why, error=True)
                return
            label = '%s of %d' % ({'threads': 'threads', 'memory': 'memory', 'heap': 'heap'}[kind], pid)
            b = self.open_text(text, label)
            if b is None:
                return
            if kind == 'threads':
                threads, blocked, dead = summary(kind, text)
                at = deadlock_line(text)
                if at is not None:
                    b.row, b.top = at, max(0, at - 2)
                    self.follow_caret = True
                    self.status('Deadlock: the threads wait for each other — see below (%d threads, %d blocked)' % (threads, blocked), error=True)
                else:
                    self.status('%d threads, %d blocked, no deadlock' % (threads, blocked))
            elif kind == 'memory':
                self.status('Memory by class: the biggest first (instances, bytes, class)')
            else:
                self.status('The heap of %d' % pid)
        threading.Thread(target=work, daemon=True).start()

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'Run':
                at = next((i for i, it in enumerate(items) if it and it[0] == 'Attach to Process…'), None)
                if at is not None:
                    items.insert(at + 1, ('Java Threads and Memory…', '', self.java_monitor_dialog))
        return menus


def stamp():
    return time.strftime('%H%M%S')
