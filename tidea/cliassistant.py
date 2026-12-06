"""Assistants without code of their own: any program that answers a prompt (Gemini CLI, Codex, Aider, Ollama…), listed in
assistants.json in the settings folder:

    [{"name": "Gemini", "product": "Gemini CLI", "command": ["gemini", "-p", "{prompt}"], "icon": "◆",
      "interactive": ["gemini"], "install": "npm install -g @google/gemini-cli", "edits": true}]

"command" answers in the chat ({prompt} is the question with what the editor shows; without it the question goes to the
program's input); "ask" the same for one question (the command is used when it is missing); "interactive" is opened full
screen; "edits": the program changes files, so they are shown and can be reviewed and reverted like Claude's edits;
"env": more environment variables; "effort": the arguments that ask for a level of effort ({effort} is the level),
e.g. ["-c", "model_reasoning_effort={effort}"], with "efforts": the levels it knows (low, medium, high by default).
The answer is the program's output as it comes.
"""
import json
import os
import re
import shutil
import subprocess
import threading

from .claude import ClaudeChat
from .osdep import kill_tree, popen_group_kwargs

ANSI = re.compile(r'\x1b\[[\d;?]*[A-Za-z]|\x1b\][^\x07]*\x07')


def config_path():
    from .project import CONFIG_HOME
    return os.path.join(CONFIG_HOME, 'assistants.json')


def fill(args, text):
    return [a.replace('{prompt}', text) for a in args]


def spec_efforts(spec):
    if not spec.get('effort'):
        return ()
    return tuple(str(e) for e in spec.get('efforts') or ('low', 'medium', 'high'))


class CommandChat(ClaudeChat):
    """A chat whose answers come from a program that is started for every question."""
    key, name, product, icon = 'command', 'Assistant', 'Assistant', '◆'
    spec = {}
    efforts = ()
    safe_untrusted = False      # any program: it may read the project's own settings and run what they name

    @property
    def install_hint(self):
        return '%s was not found: %s' % (self.product, self.spec.get('install') or 'install %s' % self.spec['command'][0])

    install_short = install_hint
    about = 'Chat with a program that answers questions'
    login_hint = ''

    def find(self):
        exe = self.spec['command'][0]
        exe = os.path.expanduser(exe)
        return exe if os.path.isabs(exe) and os.access(exe, os.X_OK) else shutil.which(exe)

    def environment(self, mode=None):
        return dict(os.environ, **{k: str(v) for k, v in (self.spec.get('env') or {}).items()})

    def send(self, prompt, context, cwd, on_done=None, jdk_home=None):
        self._question = ClaudeChat.message(self, prompt, context)
        if not self.busy and self.find():
            self.prepare(cwd)                   # the files as they were, before the program starts: it may edit at once
            self._prepared = True
        try:
            super().send(prompt, context, cwd, on_done, jdk_home)
        finally:
            self._prepared = False

    @classmethod
    def effort_args(cls, level):
        return [str(a).replace('{effort}', level) for a in cls.spec.get('effort') or []] if level else []

    def command(self, exe):
        return [exe] + fill(self.spec['command'][1:], getattr(self, '_question', '')) + self.chat_effort()

    def message(self, prompt, context):
        uses_args = any('{prompt}' in a for a in self.spec['command'])
        return '' if uses_args else ClaudeChat.message(self, prompt, context)

    def fullscreen_args(self, session):
        return list((self.spec.get('interactive') or [self.spec['command'][0]])[1:])

    def load_sessions(self, cwd, show):
        show([])

    def prepare(self, cwd):
        if getattr(self, '_prepared', False):
            return                              # done before the program was started
        self.cwd = cwd
        self.before = None
        if self.spec.get('edits') and self.app.project and self.mode != 'ask':
            from .opencode import Snapshot
            before = Snapshot(self.app.project)
            before.scan()
            self.before = before

    def _read(self, proc, on_done):
        errors = []

        def drain_err():
            for raw in proc.stderr:
                line = ANSI.sub('', raw.decode('utf-8', 'replace')).rstrip()
                if line:
                    errors.append(line)
        t = threading.Thread(target=drain_err, daemon=True)
        t.start()
        for raw in iter(lambda: proc.stdout.read1(4096) if hasattr(proc.stdout, 'read1') else proc.stdout.readline(), b''):
            if proc is self.proc:
                self._append_assistant(ANSI.sub('', raw.decode('utf-8', 'replace')).replace('\r\n', '\n'))
        proc.wait()
        t.join(timeout=2)
        if proc.returncode not in (0, -15, 143) and not self.stopped and proc is self.proc:
            self.add('error', '\n'.join(errors[-6:]) or '%s exited with code %s' % (self.product, proc.returncode))
        self.changed_files()
        if on_done:
            self.app.post(on_done)
        self.app.wake()

    def changed_files(self):
        """The files the program has changed: shown in the editor and offered for review, like Claude's edits."""
        if not getattr(self, 'before', None):
            return
        from .opencode import Snapshot, UNKNOWN
        after = Snapshot(self.app.project)
        after.scan()
        for path, (stamp, data) in after.files.items():
            old = self.before.files.get(path)
            if old is not None and old[0] == stamp:
                continue
            pre = None if old is None else old[1]
            if pre is not UNKNOWN:
                self.preimages.setdefault(path, pre)
            self.app.post(lambda p=path: self.app.claude_file_changed(p, self.name))

    @classmethod
    def ask_once(cls, prompt, cwd, on_done, timeout=240, effort=''):
        exe = cls.find(cls)
        if not exe:
            on_done('', cls.install_hint.fget(cls))
            return
        args = cls.spec.get('ask') or cls.spec['command']
        uses_args = any('{prompt}' in a for a in args)

        def work():
            try:
                r = subprocess.run([exe] + fill(args[1:], prompt) + cls.effort_args(effort), input=None if uses_args else prompt.encode('utf-8'), capture_output=True, cwd=cwd,
                                   env=cls.environment(cls), timeout=timeout, stdin=subprocess.DEVNULL if uses_args else None)
            except subprocess.TimeoutExpired:
                on_done('', 'no answer within %d s' % timeout)
                return
            except OSError as e:
                on_done('', str(e))
                return
            out = ANSI.sub('', r.stdout.decode('utf-8', 'replace'))
            if r.returncode and not out.strip():
                err = r.stderr.decode('utf-8', 'replace').strip().splitlines()
                on_done('', err[-1] if err else 'exit code %d' % r.returncode)
                return
            on_done(out, '')
        threading.Thread(target=work, daemon=True).start()


def make(spec):
    """A class of chat for one entry of assistants.json; ValueError when the entry cannot be used."""
    if not isinstance(spec, dict) or not spec.get('name') or not isinstance(spec.get('command'), list) or not spec['command']:
        raise ValueError('an assistant needs "name" and "command" (a list)')
    name = str(spec['name'])
    key = re.sub(r'\W+', '-', str(spec.get('key') or name).lower()).strip('-')
    if key in ('claude', 'opencode') and not spec.get('key'):
        key = 'user-' + key
    return type(re.sub(r'\W', '', name) + 'Chat', (CommandChat,), {
        'key': key, 'name': name, 'product': str(spec.get('product') or name), 'icon': str(spec.get('icon') or '◆')[:1],
        'spec': dict(spec, command=[str(a) for a in spec['command']]), 'efforts': spec_efforts(spec),
        'about': 'Chat with %s (%s)' % (spec.get('product') or name, spec['command'][0])})


def load_user_assistants():
    """The assistants of assistants.json; a broken file is ignored (the IDE says why in the Settings)."""
    path = config_path()
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    found = []
    for spec in data if isinstance(data, list) else data.get('assistants', []) if isinstance(data, dict) else []:
        try:
            found.append(make(spec))
        except ValueError:
            continue
    return found


__all__ = ['CommandChat', 'make', 'load_user_assistants', 'kill_tree', 'popen_group_kwargs']
