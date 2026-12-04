"""Build, run, debug and test in a Docker or Podman container: a dev container (devcontainer.json), a Dockerfile or any image;
projects opened over SSH do it on their server.
The project is mounted at the same path as on this computer, so messages of compilers and tests lead to the right files."""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid

from . import debugplace, languages, textfile
from .osdep import WINDOWS
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup

DEV_FILES = ('.devcontainer/devcontainer.json', '.devcontainer.json')
IMAGES = {'python': 'python:3', 'c': 'gcc', 'cpp': 'gcc', 'rust': 'rust', 'go': 'golang', 'javascript': 'node', 'typescript': 'node',
          'java': 'eclipse-temurin:25', 'asm': 'gcc'}
WAIT = 'trap "exit 0" TERM; while :; do sleep 3600 & wait $!; done'
# ends the program whose process number is in the file $0 with everything it has started
KILL = 'p=$(cat %s) && { kill -TERM -$p || kill -TERM $p; sleep 1; kill -KILL -$p || kill -KILL $p; } 2>/dev/null'
SHELL = 'command -v bash >/dev/null && exec bash; exec sh'


def engine():
    return None if WINDOWS else shutil.which('docker') or shutil.which('podman')


def parse_jsonc(text):
    """JSON with comments and trailing commas."""
    string = r'"(?:[^"\\]|\\.)*"'
    text = re.sub(string + r'|//[^\n]*|/\*.*?\*/', lambda m: m.group() if m.group()[0] == '"' else ' ', text, flags=re.S)
    return json.loads(re.sub(string + r'|,(?=\s*[}\]])', lambda m: m.group() if m.group()[0] == '"' else '', text))


def dev_container(root, name):
    """devcontainer.json -> what start() needs; ValueError when it cannot be used."""
    with open(os.path.join(root, *name.split('/')), 'rb') as f:
        data = parse_jsonc(textfile.parse(f.read())[0])
    if not isinstance(data, dict):
        raise ValueError('not an object')
    folder = os.path.dirname(os.path.join(root, *name.split('/')))
    build = data.get('build') if isinstance(data.get('build'), dict) else {}
    dockerfile = build.get('dockerfile') or data.get('dockerFile')
    if not data.get('image') and not dockerfile:
        raise ValueError('it has no image and no Dockerfile (Docker Compose is not supported)')

    def value(v):
        for k in ('localWorkspaceFolder', 'containerWorkspaceFolder'):
            v = v.replace('${%sBasename}' % k, os.path.basename(root)).replace('${%s}' % k, root)
        return v
    env = {k: value(str(v)) for part in ('containerEnv', 'remoteEnv') for k, v in (data.get(part) or {}).items() if v is not None}
    after = data.get('postCreateCommand') or []
    after = list(after.values()) if isinstance(after, dict) else [after] if after else []
    return {'image': data.get('image') or '', 'dockerfile': os.path.normpath(os.path.join(folder, dockerfile)) if dockerfile else '',
            'context': os.path.normpath(os.path.join(folder, build.get('context') or data.get('context') or '.')),
            'args': {k: value(str(v)) for k, v in (build.get('args') or {}).items()},
            'env': {k: v for k, v in env.items() if '${' not in v},
            'user': data.get('remoteUser') or data.get('containerUser') or '',
            'ports': [p for p in data.get('forwardPorts') or [] if isinstance(p, int)],
            'after': [c if isinstance(c, list) else ['sh', '-c', value(c)] for c in after]}


def plan(root, choice):
    """The stored choice {'dev': file} / {'dockerfile': file} / {'image': name} -> what start() needs."""
    if choice.get('dev'):
        return dev_container(root, choice['dev'])
    p = {'image': choice.get('image', ''), 'dockerfile': '', 'context': root, 'args': {}, 'env': {}, 'user': '', 'ports': [], 'after': []}
    if choice.get('dockerfile'):
        p['dockerfile'] = os.path.join(root, *choice['dockerfile'].split('/'))
    return p


def container_name(root, p):
    text = json.dumps([root, p], sort_keys=True)
    if p['dockerfile']:
        text += textfile.read_text(p['dockerfile'])          # a changed Dockerfile means a new container
    return 'tidea-%s-%s' % (re.sub(r'[^a-z0-9]+', '-', os.path.basename(root).lower()).strip('-') or 'project',
                            hashlib.sha1(text.encode('utf-8', 'replace')).hexdigest()[:10])


def create_commands(tool, name, root, p):
    """Commands that make a running container."""
    cmds, image = [], p['image']
    if p['dockerfile']:
        image = name
        cmds.append([tool, 'build', '-t', image, '-f', p['dockerfile']] + [x for k, v in p['args'].items() for x in ('--build-arg', '%s=%s' % (k, v))] +
                    [p['context']])
    cmds.append([tool, 'run', '-d', '--name', name, '--mount', 'type=bind,source=%s,target=%s' % (root, root), '-w', root] +
                [x for d in java_caches(root) for x in ('--mount', 'type=bind,source=%s,target=%s,readonly' % (d, d))] +
                (['--security-opt', 'label=disable'] if 'podman' in os.path.basename(tool) else []) +
                [x for k, v in p['env'].items() for x in ('-e', '%s=%s' % (k, v))] +
                [x for n in p['ports'] for x in ('-p', '127.0.0.1:%d:%d' % (n, n))] + ['--entrypoint', 'sh', '--', image, '-c', WAIT])
    user = ['-u', p['user']] if p['user'] else []
    return cmds + [[tool, 'exec'] + user + ['-w', root, name] + c for c in p['after']]


def java_caches(root):
    """Libraries of Maven and Gradle projects: the classpath of the IDE leads there."""
    home = os.path.expanduser('~')
    res = []
    if os.path.isfile(os.path.join(root, 'pom.xml')):
        res.append(os.path.join(home, '.m2', 'repository'))
    if any(os.path.isfile(os.path.join(root, f)) for f in ('build.gradle', 'build.gradle.kts')):
        res.append(os.path.join(home, '.gradle', 'caches', 'modules-2', 'files-2.1'))
    return [d for d in res if os.path.isdir(d)]


def user_options(tool, p):
    """Files written in the container must belong to the user."""
    if p['user']:
        return ['-u', p['user']]
    if sys.platform != 'linux' or 'podman' in os.path.basename(tool):
        return []
    try:
        r = subprocess.run([tool, 'info', '-f', '{{.SecurityOptions}}'], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [] if 'rootless' in r.stdout else ['-u', '%d:%d' % (os.getuid(), os.getgid()), '-e', 'HOME=/tmp']


class ContainersMixin:
    container = None              # the running container of the project: {'tool', 'name', 'root', 'options', 'label'}
    container_declined = None     # the project that runs on this computer until it is opened again

    # ================================================================ choosing
    def container_dialog(self):
        if not self.project:
            return
        tool, root = engine(), self.project.root
        if not tool:
            self.status('Containers need Docker or Podman on Linux or macOS', error=True)
            return
        if self.remote():
            self.status('This project runs on its server', error=True)
            return
        now = self.project.config.get('container') or {}
        items = [ListItem('This computer', '', {}, 'run')]
        items += [ListItem('Dev container', f, {'dev': f}, 'package') for f in DEV_FILES if os.path.isfile(os.path.join(root, *f.split('/')))]
        items += [ListItem('Dockerfile', f, {'dockerfile': f}, 'package') for f in ('Dockerfile', 'Containerfile') if os.path.isfile(os.path.join(root, f))]
        if now.get('image'):
            items.append(ListItem('Image', now['image'], now, 'package'))
        items.append(ListItem('Another image…', '', None, 'action'))
        for it in items:
            if it.value == now:
                it.right = '✓'

        def image(vals):
            if not re.fullmatch(r'\w[\w./:@-]*', vals[0].strip()):
                return 'Type the name of an image, e.g. python:3'
            self.choose_container({'image': vals[0].strip()})

        def pick(it):
            if it.value is None:
                lang = self.buf.lang if self.buf else None
                self.popups.append(InputDialog('Container Image', [Field('Image:', IMAGES.get(lang, 'debian'))], image, width=60))
            else:
                self.choose_container(it.value)
        self.popups.append(ListPopup('Build and Run in…', items, pick, width=70))

    def choose_container(self, choice):
        self.leave_container()
        if choice:
            self.project.config['container'] = choice
        else:
            self.project.config.pop('container', None)
        self.project.save_config()
        if choice:
            self.start_container()
        else:
            self.status('Programs run on this computer')

    # ================================================================ starting and stopping
    def start_container(self, then=None):
        tool, project = engine(), self.project
        root = project.root
        try:
            p = plan(root, project.config['container'])
        except (OSError, ValueError, AttributeError, TypeError) as e:
            self.status('Dev container: %s' % e, error=True)
            return
        if not tool:
            self.status('Containers need Docker or Podman on Linux or macOS', error=True)
            return
        name = container_name(root, p)
        label = p['image'] or os.path.basename(p['dockerfile'])
        exists = subprocess.run([tool, 'container', 'inspect', name], capture_output=True).returncode == 0
        cmds = [[tool, 'start', name]] if exists else create_commands(tool, name, root, p)
        self.build_tool_view = True
        self.show_bottom('Build', focus=False)
        self.status('Starting the container %s…' % label)

        def done(rc, out, ms):
            if rc != 0:
                if not exists:              # half-made: the next attempt starts from the beginning
                    subprocess.Popen([tool, 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.status('The container did not start: see the Build window', error=True)
                return
            if project is not self.project:
                subprocess.Popen([tool, 'stop', '-t', '1', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            self.container = {'tool': tool, 'name': name, 'root': os.path.realpath(root), 'options': user_options(tool, p), 'label': label}
            languages.elsewhere = True
            self.status('Programs run in the container %s' % label)
            if then:
                then()
        self.stream_commands('Container %s' % label, cmds, root, done, here=True)

    def leave_container(self):
        c, self.container, languages.elsewhere = self.container, None, False
        if c:
            subprocess.Popen([c['tool'], 'stop', '-t', '1', c['name']], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def stop_services(self):
        self.leave_container()
        super().stop_services()

    def start_services(self):
        super().start_services()
        languages.elsewhere = bool(self.container or self.remote())

    def restart_services(self):
        c, self.container = self.container, None
        super().restart_services()
        self.container, languages.elsewhere = c, bool(c or self.remote())

    # ================================================================ running
    build_here = False            # a program is debugged on this computer: a project on a server is built here for it

    def place_command(self, cmd, cwd, env=None, mark=None, tty=False):
        """The command line that does the same in the container or on the server of the project (unchanged when it has none).
        mark: a file there for the number of the process."""
        c, r = self.container, None if self.container or self.build_here else self.remote()
        if not c and not r:
            return cmd
        prog = cmd[0]
        root = c['root'] if c else os.path.realpath(r['mount'])
        if os.path.isabs(prog) and not os.path.realpath(prog).startswith(root + os.sep):      # a tool of this computer
            prog = os.path.basename(prog)
            if re.fullmatch(r'python[\d.]*', prog):
                prog = 'python3'
        cmd = [prog] + cmd[1:]
        env = {k: v for k, v in (env or {}).items() if os.environ.get(k) != v}
        if r:
            return self.remote_command(r, cmd, cwd, env, mark)
        envs = [x for k, v in env.items() for x in ('-e', '%s=%s' % (k, v))]
        marked = ['sh', '-c', 'echo $$ > "$0"; exec "$@"', mark] if mark else []
        return [c['tool'], 'exec', '-it' if tty else '-i', '-w', cwd or c['root']] + c['options'] + envs + [c['name']] + marked + cmd

    def place_output(self, text):
        """Paths in the output of a server lead to the mounted files."""
        r = None if self.container or self.build_here else self.remote()
        return re.sub(r'(?<![\w./-])%s(?=/)' % re.escape(r['path'].rstrip('/')), lambda m: r['mount'], text) if r else text

    def run_elsewhere(self, session):
        """Point a RunSession to the container or server; its stop() has to end the program there too."""
        where = 'in the container %s' % self.container['label'] if self.container else 'on %s over ssh' % self.remote()['host'] if self.remote() else ''
        if not where:
            return
        mark = '/tmp/.tidea-%s' % uuid.uuid4().hex[:12]
        self.build_here = False
        session.cmd = self.place_command(session.cmd, session.cwd, session.env, mark)
        session.cwd = session.env = None
        session.stop_command = self.place_command(['sh', '-c', KILL % mark], None)
        session.console.write('(%s)\n' % where, 'sys')

    def container_shell(self):
        c = self.container
        return [c['tool'], 'exec', '-it', '-e', 'TERM=xterm-256color', '-w', c['root']] + c['options'] + [c['name'], 'sh', '-c', SHELL]

    def ask_container(self, again):
        """True when the container of the project has to be started first; again() is called after that."""
        choice = self.project.config.get('container') if self.project else None
        if not choice or self.container or self.container_declined is self.project:
            return False

        def here():
            self.container_declined = self.project
            again()
        what = choice.get('image') or choice.get('dev') or choice.get('dockerfile')
        self.popups.append(ConfirmDialog('Container', 'This project runs in a container: %s' % what,
                                         [('Start It', lambda: self.start_container(again)), ('Run on This Computer', here), ('Cancel', None)]))
        return True

    def run_config_now(self, rc, debug=False):
        if self.ask_container(lambda: self.run_config_now(rc, debug)):
            return None
        self.build_here = debug
        return super().run_config_now(rc, debug)

    def run_tests(self, selector=None, lang=None, debug=False):
        if self.ask_container(lambda: self.run_tests(selector, lang, debug)):
            return None
        self.build_here = debug
        return super().run_tests(selector, lang, debug)

    def action_build(self, then=None):
        if then is None:
            self.build_here = False
        return super().action_build(then)

    # ================================================================ debugging
    def start_debug(self, rc):
        if not self.container:
            return super().start_debug(rc)
        if debugplace.needs_gdb(rc.get('lang', 'java')) and not self.in_container_has('gdb'):
            self.popups.append(ConfirmDialog('Debugger', 'There is no gdb in the container %s.' % self.container['label'],
                                             [('Install It', lambda: self.install_in_container('gdb', lambda: self.start_debug(rc))), ('Cancel', None)]))
            return None
        return super().start_debug(rc)

    def in_container_has(self, program):
        c = self.container
        try:
            return subprocess.run([c['tool'], 'exec', c['name'], 'sh', '-c', 'command -v ' + program], capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def install_in_container(self, package, then):
        c = self.container
        script = ('if command -v apt-get; then apt-get update && apt-get install -y --no-install-recommends {0}; elif command -v apk; then apk add {0}; '
                  'elif command -v dnf; then dnf install -y {0}; else echo "No known package manager"; exit 1; fi').format(package)
        self.build_tool_view = True
        self.show_bottom('Build', focus=False)

        def done(rc, out, ms):
            if rc == 0 and self.container is c:
                then()
            elif rc:
                self.status('Not installed: see the Build window', error=True)
        self.stream_commands('Installing %s' % package, [[c['tool'], 'exec', '-u', '0', c['name'], 'sh', '-c', script]], c['root'], done, here=True)

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'File':
                at = next(i for i, it in enumerate(items) if it and it[0].startswith('Open Remote Project'))
                items.insert(at + 1, ('Run in Container…', '', self.container_dialog))
        return menus
