"""Claude tool window: chat with Claude through the user's own Claude Code CLI (`claude`, subscription login).

Each message runs `claude -p --output-format stream-json` in the project directory and resumes the same
session, so the conversation continues. "Ask" mode only allows reading the project; "Edit" mode lets
Claude edit files (auto-accepted), never run shell commands. The IDE context (open file, caret,
selection, compiler messages) is attached to every prompt.
"""
import json
import os
from .osdep import kill_tree, popen_group_kwargs
import re
import shutil
import time
import subprocess
import threading

SYSTEM_PROMPT = (
    'You are working inside Terminal IDEA, a terminal IDE for Java, C, C++ and Python, on the project in the current directory. '
    'Each user message may end with an <ide_context> block: the open file, caret, selection, compiler messages '
    'and the exact commands to build and run this project with the right JDK. '
    'Answer in the language the user writes in; be concise. '
    'In Code and Full mode, implement requested changes directly in the project files (the IDE shows your '
    'edits live), keep the code compiling and verify with the build command when useful. '
    'In Ask mode you can only read files: explain and suggest instead of editing.')
READ_TOOLS = ['Read', 'Grep', 'Glob', 'TodoWrite']
DEV_COMMANDS = ['javac', 'java', 'jar', 'ls', 'find', 'grep', 'cat', 'head', 'tail', 'wc', 'tree', 'mkdir', 'touch',
                'mvn', 'gradle', './gradlew', './mvnw', 'git status', 'git diff', 'git log', 'git show',
                'cargo', 'rustc', 'rustfmt', 'go', 'gofmt', 'node', 'tsc', 'kotlinc']
CODE_TOOLS = READ_TOOLS + ['Edit', 'MultiEdit', 'Write', 'NotebookEdit'] + ['Bash(%s:*)' % c for c in DEV_COMMANDS]
FULL_TOOLS = READ_TOOLS + ['Edit', 'MultiEdit', 'Write', 'NotebookEdit', 'Bash', 'WebFetch', 'WebSearch']
MODES = ('ask', 'code', 'full')
MODE_LABEL = {'ask': 'Ask', 'code': 'Code ✎', 'full': 'Full ⚡'}
EDIT_TOOL_NAMES = {'Edit', 'MultiEdit', 'Write', 'NotebookEdit'}
INSTALL_HINT = 'Claude Code is not installed. Install it: curl -fsSL https://claude.ai/install.sh | bash   then run `claude` once to log in.'


def find_claude():
    for p in (shutil.which('claude'), os.path.expanduser('~/.local/bin/claude'),
              os.path.expanduser('~/.claude/local/claude')):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


# A project that is not trusted: Claude Code -p asks nothing and would run its hooks (.claude/settings.json) and MCP servers
# (.mcp.json). With these it reads only the user's own settings.
UNTRUSTED_ARGS = ['--setting-sources', 'user', '--strict-mcp-config', '--settings', '{"disableAllHooks": true}']


class ClaudeChat:
    """The chat of an assistant (see assistants.py): OpenCodeChat and the assistants of assistants.json are the same chat with other programs."""
    key, name, product, icon = 'claude', 'Claude', 'Claude Code', '✦'
    efforts = ('low', 'medium', 'high', 'xhigh', 'max')          # claude --effort
    safe_untrusted = True       # can be asked about a project that is not trusted without running anything of the project

    def trust_args(self):
        p = getattr(self.app, 'project', None)
        return [] if p is None or p.trusted else list(UNTRUSTED_ARGS)

    @staticmethod
    def effort_args(level):
        return ['--effort', level] if level else []

    def chat_effort(self):
        """The arguments for the effort chosen for the chat (File > AI Effort…)."""
        from . import assistants, updater
        return self.effort_args(assistants.effort(updater.settings(), 'chat', type(self)))
    install_hint = INSTALL_HINT
    install_short = 'Claude Code was not found: curl -fsSL https://claude.ai/install.sh | bash'
    about = 'Chat with Claude through your Claude Code login (claude CLI) — no API key needed.'
    login_hint = 'If you are not logged in, open Claude Code full screen (Alt+Shift+A) and run /login.'
    find = staticmethod(find_claude)

    def __init__(self, app):
        self.app = app
        self.entries = []          # [kind, text]: user / assistant / tool / error / info
        self.lock = threading.Lock()
        self.proc = None
        self.stopped = False
        self.session_id = None
        self.mode = 'code'
        self.pending_tools = {}    # tool_use id -> (name, file path)
        self.preimages = {}        # path -> bytes before Claude's first edit in the current run (None: new file)
        self.input = ''
        self.scroll = 0
        self.streamed = False
        self.cost = 0.0
        self.fork_next = False     # first message after picking an existing session: branch it off

    @property
    def busy(self):
        return self.proc is not None and self.proc.poll() is None

    def add(self, kind, text):
        with self.lock:
            self.entries.append([kind, text])
        self.app.wake()

    def _append_assistant(self, text):
        with self.lock:
            if not self.entries or self.entries[-1][0] != 'assistant':
                self.entries.append(['assistant', ''])
            self.entries[-1][1] += text
        self.app.wake()

    def snapshot(self):
        with self.lock:
            return [list(e) for e in self.entries]

    def new_chat(self):
        self.stop()
        self.proc = None           # what the stopped program still says is not part of the new chat
        with self.lock:
            self.entries = []
        self.session_id = None
        self.cost = 0.0
        self.scroll = 0

    def attach(self, session):
        """Continue an existing conversation (from the CLI or another window) in this chat."""
        self.stop()
        self.proc = None
        with self.lock:
            self.entries = [[kind, text] for kind, text in session['history'][-16:]]
            self.entries.append(['info', 'Continuing %s conversation "%s" (%s). Your next message branches it off, '
                                         'so the original window is not disturbed.' % (self.product, session['title'], ago(session['mtime']))])
        self.session_id = session['id']
        self.fork_next = True
        self.scroll = 0

    def next_mode(self):
        return MODES[(MODES.index(self.mode) + 1) % len(MODES)]

    def stop(self):
        if self.busy:
            self.stopped = True
            kill_tree(self.proc)
            force = threading.Timer(5, kill_tree, (self.proc, True))
            force.daemon = True
            force.start()
            self.add('info', 'Stopped.')

    # ---------------------------------------------------------------- the program behind the chat
    def command(self, exe):
        tools = {'ask': READ_TOOLS, 'code': CODE_TOOLS, 'full': FULL_TOOLS}[self.mode]
        cmd = [exe, '-p', '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
               '--append-system-prompt', SYSTEM_PROMPT + ' Current mode: %s.' % self.mode.capitalize(),
               '--allowedTools', ','.join(tools),
               '--permission-mode', 'default' if self.mode == 'ask' else 'acceptEdits'] + self.chat_effort() + self.trust_args()
        if self.session_id:
            cmd += ['--resume', self.session_id]
            if self.fork_next:   # never write into a session another Claude Code window may be using
                cmd.append('--fork-session')
                self.fork_next = False
        return cmd

    def environment(self, mode=None):
        env = dict(os.environ)
        env.pop('ANTHROPIC_API_KEY', None)   # use the user's Claude subscription login, not an API key
        return env

    def fullscreen_args(self, session):
        return ['--resume', session] if session else []

    def message(self, prompt, context):
        return prompt + (('\n\n' + context) if context else '')

    def prepare(self, cwd):
        pass

    def explain(self, errors):
        return '\n'.join(errors[-6:])

    def load_sessions(self, cwd, show):
        show(project_sessions(cwd))

    def denied(self, tool, command):
        self.add('info', 'Not allowed in %s mode: %s %s (Tab switches the mode: Ask → Code → Full)'
                 % (self.mode.capitalize(), tool, (command or '')[:60]))

    def send(self, prompt, context, cwd, on_done=None, jdk_home=None):
        exe = self.find()
        if not exe:
            self.add('error', self.install_hint)
            return
        if self.busy:
            self.add('info', '%s is still answering — wait or press Ctrl+C to stop.' % self.name)
            return
        self.add('user', prompt)
        self.scroll = 0
        self.preimages = {}
        cmd, message, env = self.command(exe), self.message(prompt, context), self.environment()
        if jdk_home:   # `javac` / `java` resolve to the project SDK
            env['JAVA_HOME'] = jdk_home
            env['PATH'] = os.path.join(jdk_home, 'bin') + os.pathsep + env.get('PATH', '')
        try:
            self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=env, **popen_group_kwargs())
        except OSError as e:
            self.add('error', 'Cannot start %s: %s' % (self.product, e))
            return
        self.streamed = self.stopped = False
        proc = self.proc

        def feed():
            try:
                self.prepare(cwd)
                proc.stdin.write(message.encode('utf-8'))
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
        threading.Thread(target=feed, daemon=True).start()
        threading.Thread(target=self._read, args=(proc, on_done), daemon=True).start()

    def _read(self, proc, on_done):
        errors = []

        def drain_err():
            for raw in proc.stderr:
                line = raw.decode('utf-8', 'replace').rstrip()
                if line:
                    errors.append(line)
        t = threading.Thread(target=drain_err, daemon=True)
        t.start()
        got_result = False
        for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                errors.append(line)
                continue
            if proc is self.proc:
                got_result |= self._event(ev)
        proc.wait()
        t.join(timeout=2)
        if not got_result:
            msg = self.explain(errors) or '%s exited with code %s' % (self.product, proc.returncode)
            if proc.returncode not in (0, -15, 143) and not self.stopped and proc is self.proc:
                self.add('error', msg + '\n' + self.login_hint)
        if on_done:
            self.app.post(on_done)
        self.app.wake()

    def _event(self, ev):
        """Handle one stream-json event; returns True for the final result."""
        t = ev.get('type')
        if t == 'system' and ev.get('subtype') == 'init':
            self.session_id = ev.get('session_id') or self.session_id
        elif t == 'stream_event':
            e = ev.get('event') or {}
            if e.get('type') == 'content_block_delta' and (e.get('delta') or {}).get('type') == 'text_delta':
                self.streamed = True
                self._append_assistant(e['delta'].get('text', ''))
            elif e.get('type') == 'message_start':
                self.streamed = False
        elif t == 'assistant':
            for block in (ev.get('message') or {}).get('content') or []:
                if block.get('type') == 'text' and not self.streamed:
                    self._append_assistant(block.get('text', ''))
                elif block.get('type') == 'tool_use':
                    name, inp = block.get('name', ''), block.get('input') or {}
                    self.add('tool', describe_tool(name, inp))
                    path = inp.get('file_path') or inp.get('notebook_path')
                    if name in EDIT_TOOL_NAMES and path:
                        path = os.path.realpath(path)
                        from .assistant import assistant_own_file
                        if assistant_own_file(path):
                            path = None                 # its own memory and settings: not the user's code
                    self.pending_tools[block.get('id')] = (name, path)
                    if name in EDIT_TOOL_NAMES and path:
                        if path not in self.preimages:
                            try:
                                with open(path, 'rb') as fh:
                                    self.preimages[path] = fh.read()
                            except OSError:
                                self.preimages[path] = None
            self.streamed = False
        elif t == 'user':
            for block in (ev.get('message') or {}).get('content') or []:
                if isinstance(block, dict) and block.get('type') == 'tool_result':
                    name, path = self.pending_tools.pop(block.get('tool_use_id'), (None, None))
                    if block.get('is_error'):
                        continue
                    if name in EDIT_TOOL_NAMES and path:
                        self.app.post(lambda p=path: self.app.claude_file_changed(p, self.name))
                    elif name and name.startswith('Bash'):
                        self.app.post(self.app.claude_project_changed)
        elif t == 'result':
            self.session_id = ev.get('session_id') or self.session_id
            self.cost += ev.get('total_cost_usd') or 0.0
            if ev.get('is_error'):
                self.add('error', str(ev.get('result') or ev.get('subtype') or 'error'))
            elif ev.get('result') and not any(e[0] == 'assistant' for e in self.snapshot()[-3:]):
                self._append_assistant(ev['result'])
            for d in ev.get('permission_denials') or []:
                self.denied(d.get('tool_name', '?'), (d.get('tool_input') or {}).get('command'))
            return True
        return False


def describe_tool(name, inp):
    target = inp.get('file_path') or inp.get('path') or inp.get('pattern') or inp.get('command') or ''
    if target and os.path.isabs(target):
        target = os.path.basename(target)
    return '%s %s' % (name, target) if target else name


def wrap_markdown(entries, width):
    """Lay out chat entries as rows of (text, style) segments with light Markdown (code blocks, `code`, **bold**)."""
    rows = []
    for kind, text in entries:
        if kind == 'user':
            first = True
            for para in text.split('\n'):
                for chunk in _wrap(para, width - 6):
                    rows.append([('You › ' if first else '      ', 'accent_b'), (chunk, 'bright')])
                    first = False
            rows.append([])
            continue
        if kind in ('tool', 'error', 'info'):
            style = {'tool': 'dim', 'error': 'red', 'info': 'yellow'}[kind]
            prefix = {'tool': '  ⚙ ', 'error': '✖ ', 'info': '• '}[kind]
            for chunk in _wrap(text, width - 4):
                rows.append([(prefix + chunk, style)])
                prefix = '  '
            continue
        in_code = False
        for line in text.split('\n'):
            if line.strip().startswith('```'):
                in_code = not in_code
                lang = line.strip()[3:]
                rows.append([('  ┄┄ ' + lang if in_code and lang else '  ┄┄', 'dim')])
                continue
            if in_code:
                for chunk in _wrap(line, width - 4, hard=True):
                    rows.append([('  ' + chunk, 'code')])
                continue
            style = 'fg'
            if line.startswith('#'):
                line, style = line.lstrip('#').strip(), 'heading'
            for chunk in _wrap(line, width - 2):
                rows.append(_inline(chunk, style))
        rows.append([])
    return rows


def _inline(text, style):
    segs, cur, mode, i = [], '', style, 0
    while i < len(text):
        if text[i] == '`':
            if cur:
                segs.append((cur, mode))
            cur = ''
            mode = 'inline_code' if mode != 'inline_code' else style
            i += 1
            continue
        if text.startswith('**', i):
            if cur:
                segs.append((cur, mode))
            cur = ''
            mode = 'bold' if mode != 'bold' else style
            i += 2
            continue
        cur += text[i]
        i += 1
    if cur:
        segs.append((cur, mode))
    return [(' ', style)] + segs if segs else []


def _wrap(text, width, hard=False):
    width = max(10, width)
    if len(text) <= width:
        return [text]
    out = []
    while len(text) > width:
        cut = -1 if hard else text.rfind(' ', 0, width)
        if cut <= width // 3:
            cut = width
        out.append(text[:cut])
        text = text[cut:].lstrip(' ') if not hard else text[cut:]
    out.append(text)
    return out


def ago(ts):
    d = max(0, time.time() - ts)
    for unit, sec in (('d', 86400), ('h', 3600), ('min', 60)):
        if d >= sec:
            return '%d %s ago' % (d // sec, unit)
    return 'just now'


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def project_sessions(cwd, limit=20):
    """Claude Code conversations started in this project directory (~/.claude/projects/<path>/*.jsonl)."""
    base = os.path.join(os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'), 'projects')
    d = os.path.join(base, re.sub(r'[^A-Za-z0-9]', '-', os.path.realpath(cwd)))
    try:
        files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith('.jsonl')]
    except OSError:
        return []
    files.sort(key=os.path.getmtime, reverse=True)
    out = []
    for f in files[:limit]:
        title, history = '', []
        try:
            with open(f, encoding='utf-8', errors='replace') as fh:
                for line in fh:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    t = e.get('type')
                    if t == 'summary' and e.get('summary'):
                        title = e['summary']
                    elif t in ('user', 'assistant') and not e.get('isSidechain') and not e.get('isMeta'):
                        text = _text_of((e.get('message') or {}).get('content')).strip()
                        if not text or text.startswith('<'):
                            continue
                        history.append(('user' if t == 'user' else 'assistant', text))
                        history = history[-40:]
                        if t == 'user' and not title:
                            title = text.split('\n')[0][:70]
        except OSError:
            continue
        if history:
            out.append({'id': os.path.basename(f)[:-6], 'mtime': os.path.getmtime(f), 'title': title or '(untitled)',
                        'history': history})
    return out


def oneshot(prompt, cwd, on_done, timeout=240, effort='', untrusted=False):
    """Ask Claude once (no session, read-only tools) on a worker thread; on_done(text, error) runs there."""
    exe = find_claude()
    if not exe:
        on_done('', INSTALL_HINT)
        return

    def work():
        env = dict(os.environ)
        env.pop('ANTHROPIC_API_KEY', None)   # the user's Claude subscription login, not an API key
        cmd = [exe, '-p', '--output-format', 'text', '--allowedTools', 'Read,Grep,Glob', '--permission-mode', 'default'] + ClaudeChat.effort_args(effort)
        cmd += UNTRUSTED_ARGS if untrusted else []
        try:
            r = subprocess.run(cmd, input=prompt.encode('utf-8'), capture_output=True, cwd=cwd, env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            on_done('', 'no answer within %d s' % timeout)
            return
        except OSError as e:
            on_done('', str(e))
            return
        out = r.stdout.decode('utf-8', 'replace')
        if r.returncode != 0 and not out.strip():
            err = r.stderr.decode('utf-8', 'replace').strip().splitlines()
            on_done('', (err[-1] if err else 'exit code %d' % r.returncode) + ' (not logged in? Alt+Shift+A → /login)')
            return
        on_done(out, '')
    threading.Thread(target=work, daemon=True).start()


ClaudeChat.ask_once = staticmethod(oneshot)
