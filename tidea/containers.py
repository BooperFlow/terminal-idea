"""Build, run and test in a Docker or Podman container: a dev container (devcontainer.json), a Dockerfile or any image.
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

from . import languages, textfile
from .osdep import WINDOWS
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup

DEV_FILES = ('.devcontainer/devcontainer.json', '.devcontainer.json')
IMAGES = {'python': 'python:3', 'c': 'gcc', 'cpp': 'gcc', 'rust': 'rust', 'go': 'golang', 'javascript': 'node', 'typescript': 'node',
          'java': 'eclipse-temurin:25', 'asm': 'gcc'}
WAIT = 'trap "exit 0" TERM; while :; do sleep 3600 & wait $!; done'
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
                (['--security-opt', 'label=disable'] if 'podman' in os.path.basename(tool) else []) +
                [x for k, v in p['env'].items() for x in ('-e', '%s=%s' % (k, v))] +
                [x for n in p['ports'] for x in ('-p', '127.0.0.1:%d:%d' % (n, n))] + ['--entrypoint', 'sh', '--', image, '-c', WAIT])
    user = ['-u', p['user']] if p['user'] else []
    return cmds + [[tool, 'exec'] + user + ['-w', root, name] + c for c in p['after']]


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
            languages.in_container = True
            self.status('Programs run in the container %s' % label)
            if then:
                then()
        self.stream_commands('Container %s' % label, cmds, root, done)

    def leave_container(self):
        c, self.container, languages.in_container = self.container, None, False
        if c:
            subprocess.Popen([c['tool'], 'stop', '-t', '1', c['name']], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def stop_services(self):
        self.leave_container()
        super().stop_services()

    def restart_services(self):
        c, self.container = self.container, None
        super().restart_services()
        self.container, languages.in_container = c, bool(c)

    # ================================================================ running
    def container_command(self, cmd, cwd, env=None, stoppable=None):
        """The command line that does the same in the container (unchanged when the project has none)."""
        c = self.container
        if not c:
            return cmd
        prog = cmd[0]
        if os.path.isabs(prog) and not os.path.realpath(prog).startswith(c['root'] + os.sep):      # a tool of this computer
            prog = os.path.basename(prog)
            if re.fullmatch(r'python[\d.]*', prog):
                prog = 'python3'
        envs = [x for k, v in (env or {}).items() if os.environ.get(k) != v for x in ('-e', '%s=%s' % (k, v))]
        mark = ['sh', '-c', 'echo $$ > "$0"; exec "$@"', stoppable] if stoppable else []
        return [c['tool'], 'exec', '-i', '-w', cwd or c['root']] + c['options'] + envs + [c['name']] + mark + [prog] + cmd[1:]

    def container_run(self, session):
        """RunSession in the container; its stop() has to end the program there too."""
        c = self.container
        mark = '/tmp/.tidea-%s' % uuid.uuid4().hex[:12]
        session.cmd = self.container_command(session.cmd, session.cwd, session.env, mark)
        session.cwd = session.env = None
        kill = 'p=$(cat %s) && { kill -TERM -$p || kill -TERM $p; sleep 1; kill -KILL -$p || kill -KILL $p; } 2>/dev/null' % shlex.quote(mark)
        session.stop_command = [c['tool'], 'exec'] + c['options'] + [c['name'], 'sh', '-c', kill]
        session.console.write('(in the container %s)\n' % c['label'], 'sys')

    def container_shell(self):
        c = self.container
        return [c['tool'], 'exec', '-it', '-e', 'TERM=xterm-256color', '-w', c['root']] + c['options'] + [c['name'], 'sh', '-c', SHELL]

    def run_config_now(self, rc, debug=False):
        choice = self.project.config.get('container')
        if self.container and debug:
            self.status('The debugger works without the container: File > Run in Container… > This computer', error=True)
            return None
        if choice and not self.container and not debug and self.container_declined is not self.project:

            def here():
                self.container_declined = self.project
                self.run_config_now(rc)
            what = choice.get('image') or choice.get('dev') or choice.get('dockerfile')
            self.popups.append(ConfirmDialog('Container', 'This project runs in a container: %s' % what,
                                             [('Start It', lambda: self.start_container(lambda: self.run_config_now(rc))), ('Run on This Computer', here), ('Cancel', None)]))
            return None
        return super().run_config_now(rc, debug)

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'File':
                at = next(i for i, it in enumerate(items) if it and it[0].startswith('Open Remote Project'))
                items.insert(at + 1, ('Run in Container…', '', self.container_dialog))
        return menus
