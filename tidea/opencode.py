"""OpenCode tool window: the same chat as Claude's, through the user's own OpenCode CLI (`opencode`, version 2).

Each message runs `opencode run --format json` in the project directory and continues the same session. The mode is enforced
by permission rules in OPENCODE_CONFIG_CONTENT; they only work with a private server (--standalone), because the shared
background server of OpenCode has read its configuration already.
"""
import json
import os
import re
import shutil
import subprocess
import threading

from .claude import DEV_COMMANDS, SYSTEM_PROMPT, ClaudeChat, describe_tool
from .osdep import EXE
from .project import EXCLUDED, SKIP_DIRS

INSTALL_HINT = ('OpenCode is not installed. Install it: curl -fsSL https://opencode.ai/install | bash   '
                'then run `opencode` once to connect a model.')
UPGRADE_HINT = 'This version of OpenCode is too old: run `opencode upgrade` (2.3 or newer is needed).'
PATCHED = re.compile(r'^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$', re.M)
DENIED = re.compile(r'permission|polic|denied|blocked|reject', re.I)
UNKNOWN = object()      # the old contents of a file are not known: it cannot be reverted


def find_opencode():
    for p in (shutil.which('opencode'), os.path.expanduser('~/.opencode/bin/opencode' + EXE)):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def mode_config(mode):
    """OpenCode configuration that limits the agent to what the mode allows; {} for Full."""
    if mode == 'full':
        return {}
    # Agent rules from here come last, so a project's own opencode.json cannot lift them. '*_*': MCP tools, other folders.
    denied = ['shell', 'subagent', 'execute', 'webfetch', 'websearch', '*_*'] + (['edit'] if mode == 'ask' else [])
    rules = [{'action': a, 'resource': '*', 'effect': 'deny'} for a in denied]
    allowed = ['read', 'glob', 'grep', 'skill']
    if mode == 'code':
        rules += [{'action': 'shell', 'resource': c + ' *', 'effect': 'allow'} for c in DEV_COMMANDS]
        allowed += ['edit', 'shell']
    # tools of plugins can have any name: everything not listed is off
    policies = [{'action': 'tool.use', 'resource': '*', 'effect': 'deny'}]
    policies += [{'action': 'tool.use', 'resource': a + ':*', 'effect': 'allow'} for a in allowed]
    return {'agents': {'build': {'permissions': rules}}, 'policies': policies}


def mode_env(mode):
    env = dict(os.environ)
    config = mode_config(mode)
    if config:
        try:
            own = json.loads(env.get('OPENCODE_CONFIG_CONTENT') or '{}')
        except ValueError:
            own = {}
        env['OPENCODE_CONFIG_CONTENT'] = json.dumps({**(own if isinstance(own, dict) else {}), **config})
    return env


def explain(errors):
    """The message for a run that failed before it answered."""
    text = '\n'.join(re.sub(r'\x1b\[[\d;]*m', '', e) for e in errors[-6:])
    return UPGRADE_HINT if re.search(r'standalone|archived|unknown (argument|flag|option)|unrecognized', text, re.I) else text


class Snapshot:
    """Contents of the project files before OpenCode changes them: it reports an edit only when it is done."""
    MAX_FILE, MAX_TOTAL, MAX_FILES = 2 << 20, 100 << 20, 20000

    def __init__(self, project):
        self.project = project
        self.root = os.path.realpath(project.root)
        self.files = {}         # path -> (stat, bytes or UNKNOWN)
        self.total = 0
        self.complete = True

    def scan(self, until=float('inf')):
        """Read new and changed files; the ones changed after the time `until` may be OpenCode's work already."""
        found = self.project.walk_files(limit=self.MAX_FILES)
        self.complete = len(found) < self.MAX_FILES
        for f in found:
            path = self.root + f[len(self.project.root):]
            try:
                st = os.stat(path)
                old = self.files.get(path)
                stamp = (st.st_mtime_ns, st.st_size)
                if (old and old[0] == stamp) or st.st_mtime >= until:
                    continue
                others = self.total - (len(old[1]) if old and old[1] is not UNKNOWN else 0)
                data = UNKNOWN
                if os.path.isfile(path) and st.st_size <= self.MAX_FILE and others + st.st_size <= self.MAX_TOTAL:
                    with open(path, 'rb') as fh:
                        data = fh.read()
                    others += len(data)
                self.total = others
                self.files[path] = (stamp, data)
            except OSError:             # deleted just now, perhaps by OpenCode: what is known about it stays
                self.files.setdefault(path, (None, UNKNOWN))

    def before(self, path):
        """Old bytes of a file, None for a new file, UNKNOWN when it cannot be told."""
        if path in self.files:
            return self.files[path][1]
        if not self.complete or not path.startswith(self.root + os.sep):
            return UNKNOWN
        folders = os.path.relpath(path, self.root).split(os.sep)[:-1]
        if folders and (folders[0] in EXCLUDED or SKIP_DIRS.intersection(folders)):
            return UNKNOWN      # folders that are not scanned
        return None


class OpenCodeChat(ClaudeChat):
    key, name, product, icon = 'opencode', 'OpenCode', 'OpenCode', '◈'
    efforts = ('minimal', 'low', 'medium', 'high', 'max')        # opencode run --variant (what the model has of them)
    safe_untrusted = False      # its project configuration (opencode.json) can start MCP servers: only in trusted projects

    @staticmethod
    def effort_args(level):
        return ['--variant', level] if level else []
    install_hint = INSTALL_HINT
    install_short = 'OpenCode was not found: curl -fsSL https://opencode.ai/install | bash'
    about = 'Chat with OpenCode (opencode CLI) and the model you have connected there.'
    login_hint = 'If no model is connected, open OpenCode full screen (Alt+Shift+A) and run /connect.'
    find = staticmethod(find_opencode)

    def __init__(self, app):
        super().__init__(app)
        self.before = None

    def command(self, exe):
        cmd = [exe, 'run', '--standalone', '--format', 'json', '--agent', 'build'] + self.chat_effort()
        if self.mode == 'full':
            cmd.append('--auto')
        if self.session_id:
            cmd += ['--session', self.session_id]
            if self.fork_next:
                cmd.append('--fork')
                self.fork_next = False
        return cmd

    def environment(self, mode=None):
        return mode_env(mode or self.mode)

    def fullscreen_args(self, session):
        return ['--session', session] if session else []

    def message(self, prompt, context):
        return '%s\n\n<ide_instructions>\n%s Current mode: %s.\n</ide_instructions>\n%s' % (
            prompt, SYSTEM_PROMPT, self.mode.capitalize(), context)

    def prepare(self, cwd):
        """Runs before the prompt is sent, so nothing has been edited yet."""
        self.cwd = cwd
        self.before = None
        if self.app.project and self.mode != 'ask':
            before = Snapshot(self.app.project)
            before.scan()
            self.before = before

    def explain(self, errors):
        return explain(errors)

    def _event(self, ev):
        t, part = ev.get('type'), ev.get('part') or {}
        self.session_id = ev.get('sessionID') or self.session_id
        if t == 'text' and part.get('text'):
            self.add('assistant', part['text'].strip('\n'))
        elif t == 'step_start' and self.before and ev.get('timestamp'):
            # what the user saved meanwhile (file times lag behind the clock a little)
            self.before.scan(until=ev['timestamp'] / 1000 - 0.5)
        elif t == 'step_finish':
            self.cost += part.get('cost') or 0.0
        elif t == 'retry':
            self.add('info', 'Trying again: %s' % (ev.get('error') or {}).get('message', ''))
        elif t == 'tool_use':
            self._tool(part.get('tool', ''), part.get('state') or {})
        elif t == 'error':
            self.add('error', str((ev.get('error') or {}).get('message') or 'error'))
            return True
        return False

    def _tool(self, name, state):
        inp = state.get('input') or {}
        paths = PATCHED.findall(inp.get('patchText') or '') if name == 'patch' else [inp.get('path')]
        label = describe_tool(name.capitalize(), {'path': ', '.join(paths)} if name == 'patch' else inp)
        failed = state.get('status') == 'error'
        if failed:
            error = str(state.get('error') or 'failed').strip().split('\n')[0]
            self.add('tool', '%s — %s' % (label, error[:160]))
            if self.mode != 'full' and DENIED.search(error):
                self.denied(name, inp.get('command'))
        else:
            self.add('tool', label)
        if name == 'shell':
            self.app.post(self.app.claude_project_changed)
        elif name == 'patch' or (name in ('edit', 'write') and not failed):
            for p in paths:
                if not p:
                    continue
                path = os.path.realpath(os.path.join(self.cwd, p))
                old = self.before.before(path) if self.before else UNKNOWN
                if old is not UNKNOWN:
                    self.preimages.setdefault(path, old)
                self.app.post(lambda p=path: self.app.claude_file_changed(p, self.name))

    # ---------------------------------------------------------------- conversations
    def load_sessions(self, cwd, show):
        self.app.status('Reading the conversations…')

        def work():
            found = project_sessions(cwd)
            self.app.post(lambda: show(found))
        threading.Thread(target=work, daemon=True).start()

    def attach(self, session):
        def work():
            history = session_history(session['id'], session['cwd'])
            self.app.post(lambda: super(OpenCodeChat, self).attach({**session, 'history': history}))
        threading.Thread(target=work, daemon=True).start()


def _json(args, cwd):
    exe = find_opencode()
    try:
        r = subprocess.run([exe] + args, capture_output=True, stdin=subprocess.DEVNULL, cwd=cwd, timeout=60) if exe else None
        return json.loads(r.stdout.decode('utf-8', 'replace')) if r else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def project_sessions(cwd, limit=20):
    """OpenCode conversations started in this directory, newest first."""
    here = os.path.realpath(cwd)
    found = _json(['session', 'list', '--standalone', '--format', 'json', '--max-count', '100'], cwd) or []
    return [{'id': s['id'], 'title': s.get('title') or '(untitled)', 'mtime': (s.get('updated') or 0) / 1000, 'cwd': cwd}
            for s in found if os.path.realpath(s.get('directory') or '') == here][:limit]


def session_history(session, cwd):
    out = []
    for m in (_json(['session', 'export', session, '--standalone'], cwd) or {}).get('messages') or []:
        if m.get('type') == 'user':
            text = (m.get('text') or '').split('\n\n<ide_instructions>')[0]
        elif m.get('type') == 'assistant':
            text = '\n\n'.join(c.get('text') or '' for c in m.get('content') or [] if c.get('type') == 'text')
        else:
            continue
        if text.strip():
            out.append((m['type'], text.strip()))
    return out


def oneshot(prompt, cwd, on_done, timeout=240, effort=''):
    """Ask OpenCode once (read-only, not kept in the list of conversations) on a worker thread; see claude.oneshot."""
    exe = find_opencode()
    if not exe:
        on_done('', INSTALL_HINT)
        return

    def work():
        cmd = [exe, 'run', '--standalone', '--archived', '--format', 'json', '--agent', 'build'] + OpenCodeChat.effort_args(effort)
        try:
            r = subprocess.run(cmd, input=prompt.encode('utf-8'), capture_output=True, cwd=cwd, env=mode_env('ask'), timeout=timeout)
        except subprocess.TimeoutExpired:
            on_done('', 'no answer within %d s' % timeout)
            return
        except OSError as e:
            on_done('', str(e))
            return
        answer, error = [], ''
        for line in r.stdout.decode('utf-8', 'replace').splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get('type') == 'step_start':
                answer = []         # only the last step is the answer, the earlier ones talk about reading files
            elif ev.get('type') == 'text':
                answer.append(ev['part']['text'])
            elif ev.get('type') == 'error':
                error = str((ev.get('error') or {}).get('message') or 'error')
        if r.returncode != 0 and not error:
            error = explain(r.stderr.decode('utf-8', 'replace').strip().splitlines()) or 'exit code %d' % r.returncode
        on_done('' if error else '\n'.join(answer), error)
    threading.Thread(target=work, daemon=True).start()


OpenCodeChat.ask_once = staticmethod(oneshot)
