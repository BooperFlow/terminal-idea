"""The Containers window: containers of Docker or Podman (with their Docker Compose projects) and pods of Kubernetes.
Their logs open in the log view, a shell in them in a terminal tab; they are started, stopped and removed here, and the
debugger connects to a Java or Node.js program in them (through kubectl port-forward for pods).
In a project on a server the commands run there."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from .containers import SHELL
from .i18n import trm
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup

LIST_TIMEOUT = 20


def run(cmd, timeout=LIST_TIMEOUT):
    """-> (exit code, output, errors); 127 when the program is missing."""
    try:
        kw = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                           stdin=subprocess.DEVNULL, **kw)
        return r.returncode, r.stdout, r.stderr.strip()
    except FileNotFoundError:
        return 127, '', '%s is not installed' % cmd[0]
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, '', str(e)


def parse_docker(out):
    """Output of `docker ps -a --format {{json .}}` (one object a line) or `podman ps -a --format json` (a list)."""
    out = out.strip()
    if not out:
        return []
    try:
        items = json.loads(out) if out.startswith('[') else [json.loads(line) for line in out.splitlines() if line.strip()]
    except ValueError:
        return []
    rows = []
    for it in items:
        names = it.get('Names')
        name = names[0] if isinstance(names, list) and names else names or it.get('Name') or it.get('ID') or it.get('Id', '')[:12]
        labels = it.get('Labels') or {}
        if isinstance(labels, str):
            labels = dict(kv.split('=', 1) for kv in labels.split(',') if '=' in kv)
        ports = it.get('Ports') or ''
        if isinstance(ports, list):        # podman
            ports = ', '.join('%s:%s->%s/%s' % (p.get('host_ip') or '0.0.0.0', p.get('host_port'), p.get('container_port'), p.get('protocol', 'tcp'))
                              for p in ports if isinstance(p, dict) and p.get('host_port'))
        state = (it.get('State') or '').lower()
        status = it.get('Status') or state
        rows.append({'kind': 'docker', 'id': it.get('ID') or it.get('Id', '')[:12], 'name': name, 'image': it.get('Image', ''),
                     'state': state or ('running' if str(status).startswith('Up') else 'exited'), 'status': str(status), 'ports': ports,
                     'project': labels.get('com.docker.compose.project') or labels.get('io.podman.compose.project') or '',
                     'service': labels.get('com.docker.compose.service') or labels.get('io.podman.compose.service') or ''})
    rows.sort(key=lambda r: (r['project'] == '', r['project'], r['service'] or r['name']))
    return rows


def parse_pods(out):
    try:
        data = json.loads(out)
    except ValueError:
        return []
    rows = []
    for it in data.get('items', []):
        meta, status, spec = it.get('metadata', {}), it.get('status', {}), it.get('spec', {})
        cs = status.get('containerStatuses') or []
        ready = sum(1 for c in cs if c.get('ready'))
        phase = status.get('phase', '')
        waiting = next((c['state']['waiting'].get('reason') for c in cs if c.get('state', {}).get('waiting')), None)
        if meta.get('deletionTimestamp'):
            phase = 'Terminating'
        rows.append({'kind': 'pod', 'name': meta.get('name', ''), 'ns': meta.get('namespace', ''), 'phase': waiting or phase,
                     'ready': '%d/%d' % (ready, len(spec.get('containers') or cs)), 'restarts': sum(c.get('restartCount', 0) for c in cs),
                     'containers': [c.get('name') for c in spec.get('containers') or []],
                     'state': 'running' if phase == 'Running' and not waiting else (waiting or phase).lower()})
    rows.sort(key=lambda r: r['name'])
    return rows


def published(ports, inner):
    """The port on this computer that leads to port inner of the container: '0.0.0.0:32768->5005/tcp' -> 32768."""
    m = re.search(r'(?:[\d.]+|\[::\]|::):(\d+)->%d/tcp' % inner, ports or '')
    return int(m.group(1)) if m else None


class ContainersWindowMixin:
    """The Containers tool window."""

    # ---------- where the commands run
    def cw_wrap(self, cmd, tty=False):
        """The command line: here, or on the server of a remote project."""
        r = self.remote() if hasattr(self, 'remote') else None
        if r:
            return self.remote_command(r, cmd, None, {}, tty=tty)
        return cmd

    def cw_tools(self):
        """-> (docker or podman or None, kubectl or None), found once (on the server for a remote project)."""
        r = self.remote() if hasattr(self, 'remote') else None
        key = r['host'] if r else ''
        cache = getattr(self, '_cw_tools', None)
        if cache and cache[0] == key:
            return cache[1]
        if r:
            code, out, _ = run(self.cw_wrap(['sh', '-c', 'command -v docker || command -v podman; command -v kubectl >/dev/null && echo kubectl']))
            lines = out.split()
            engine = next((os.path.basename(x) for x in lines if x.endswith(('docker', 'podman'))), None)
            tools = (engine, 'kubectl' if 'kubectl' in lines else None)
        else:
            engine = shutil.which('docker') or shutil.which('podman')
            tools = (engine, shutil.which('kubectl'))
        self._cw_tools = (key, tools)
        return tools

    def has_containers(self):
        cache = getattr(self, '_cw_tools', None)
        if cache is None:
            if getattr(self, '_cw_looking', False):
                return False
            self._cw_looking = True
            threading.Thread(target=lambda: (self.cw_tools(), setattr(self, '_cw_looking', False)), daemon=True).start()
            return False
        return any(cache[1])

    # ---------- the list
    def cw_refresh(self, quiet=False):
        if getattr(self, '_cw_busy', False):
            return
        self._cw_busy = True
        self._cw_time = time.time()
        if not quiet and not self.lists.get('Containers'):
            self.lists['Containers'] = [([(trm('Looking for containers…'), 'dim', 'i')], None)]

        def work():
            try:
                engine, kubectl = self.cw_tools()
                docker, docker_error, pods, kube_error, context = [], '', [], '', ''
                if engine:
                    name = os.path.basename(engine)
                    code, out, err = run(self.cw_wrap([engine, 'ps', '-a', '--format', 'json' if name.startswith('podman') else '{{json .}}']))
                    docker, docker_error = (parse_docker(out), '') if code == 0 else ([], err.splitlines()[-1] if err else 'exit %d' % code)
                if kubectl:
                    code, out, err = run(self.cw_wrap([kubectl, 'config', 'current-context']), 10)
                    if code == 0 and out.strip():
                        context = out.strip()
                        ns = getattr(self, 'cw_namespace', None)
                        code, out, err = run(self.cw_wrap([kubectl, 'get', 'pods', '-o', 'json'] + (['-n', ns] if ns else [])))
                        pods, kube_error = (parse_pods(out), '') if code == 0 else ([], err.splitlines()[-1] if err else 'exit %d' % code)
                self.post(lambda: self.cw_show(engine, docker, docker_error, kubectl, context, pods, kube_error))
            finally:
                self._cw_busy = False
        threading.Thread(target=work, daemon=True).start()

    def cw_show(self, engine, docker, docker_error, kubectl, context, pods, kube_error):
        rows = []
        keys = trm('Enter: actions · l logs · t terminal · s start/stop · Del remove · d debugger · r refresh')
        if not engine and not kubectl:
            rows.append(([(trm('Neither Docker, Podman nor kubectl is installed on the server' if self.remote() else 'Neither Docker, Podman nor kubectl is installed'), 'dim', 'i')], None))
        if engine:
            name = os.path.basename(engine).split('.')[0].capitalize()
            rows.append(([(name, 'bright', 'b'), ('  ' + (trm('%d containers') % len(docker) if not docker_error else ''), 'dim', ''),
                          ('    ' + keys, 'dim', 'i')], None))
            if docker_error:
                rows.append(([('  ✖ ' + docker_error, 'red', '')], None))
            elif not docker:
                rows.append(([('  ' + trm('No containers'), 'dim', 'i')], None))
            project = None
            for c in docker:
                if c['project'] != project:
                    project = c['project']
                    if project:
                        rows.append(([('  ▾ ', 'dim', ''), ('Compose: %s' % project, 'accent', 'b')], {'kind': 'compose', 'name': project, 'engine': engine}))
                c['engine'] = engine
                up = c['state'] == 'running'
                indent = '    ' if c['project'] else '  '
                rows.append(([(indent + ('● ' if up else '○ '), 'green' if up else 'dim', ''), (c['service'] or c['name'], 'fg', 'b' if up else ''),
                              ('  ' + c['image'], 'dim', ''), ('  ' + c['status'], 'green' if up else 'dim', ''),
                              ('  ' + c['ports'], 'blue', '') if c['ports'] else ('', 'dim', '')], c))
        if kubectl and (context or kube_error):
            ns = getattr(self, 'cw_namespace', None)
            rows.append(([('Kubernetes', 'bright', 'b'), ('  %s · %s' % (context, trm('namespace %s') % ns if ns else trm('namespace of the context')), 'dim', ''),
                          ('    ' + trm('n: namespace · p: port forwarding'), 'dim', 'i')], None))
            if kube_error:
                rows.append(([('  ✖ ' + kube_error, 'red', '')], None))
            elif not pods:
                rows.append(([('  ' + trm('No pods'), 'dim', 'i')], None))
            for p in pods:
                p['kubectl'] = kubectl
                up = p['state'] == 'running'
                rows.append(([('  ' + ('● ' if up else '○ '), 'green' if up else ('red' if p['phase'] in ('CrashLoopBackOff', 'Error', 'Failed', 'ImagePullBackOff') else 'dim'), ''),
                              (p['name'], 'fg', 'b' if up else ''), ('  ' + p['phase'], 'green' if up else 'yellow', ''), ('  ' + p['ready'], 'dim', ''),
                              ('  ' + trm('restarts: %d') % p['restarts'] if p['restarts'] else '', 'yellow', '')], p))
        for f in list(getattr(self, 'port_forwards', [])):
            alive = f['proc'].poll() is None
            rows.append(([('  ⇄ ', 'blue' if alive else 'dim', ''), ('localhost:%s → %s' % (f['local'] or '…', f['target']), 'fg' if alive else 'dim', ''),
                          ('  ' + (trm('Del stops it') if alive else trm('ended: %s') % (f.get('error') or '')), 'dim', 'i')], f))
        old = self.lists.get('Containers') or []
        sel = self.list_sel.get('Containers', 0)
        target = old[sel][1] if 0 <= sel < len(old) else None
        self.lists['Containers'] = rows
        if target is not None:          # the same container stays selected
            same = next((i for i, (_, t) in enumerate(rows) if t is not None and t.get('kind') == target.get('kind') and t.get('name') == target.get('name')), None)
            if same is not None:
                self.list_sel['Containers'] = same
        self.list_sel['Containers'] = max(0, min(self.list_sel.get('Containers', 0), len(rows) - 1))
        if target is None and rows and rows[self.list_sel['Containers']][1] is None:
            self.list_sel['Containers'] = next((i for i, (_, t) in enumerate(rows) if t is not None), 0)
        self.dirty = True

    def containers_tick(self):
        """Refreshed every few seconds while the window is shown."""
        if self.bottom_visible and self.bottom_tab == 'Containers' and time.time() - getattr(self, '_cw_time', 0) > 4:
            self.cw_refresh(quiet=True)

    def cw_selected(self):
        items = self.lists.get('Containers', [])
        sel = self.list_sel.get('Containers', 0)
        return items[sel][1] if 0 <= sel < len(items) else None

    def toggle_containers(self):
        if self.bottom_visible and self.bottom_tab == 'Containers':
            self.bottom_visible = False
            return
        self.show_bottom('Containers', focus=True)
        self.cw_refresh()

    # ---------- keys and actions
    def containers_key(self, k):
        c = self.cw_selected()
        acts = {'l': 'logs', 't': 'terminal', 's': 'toggle', 'R': 'restart', 'Delete': 'remove', 'd': 'debug', 'p': 'forward'}
        if k in ('r', 'F5'):
            self.cw_refresh()
        elif k == 'n':
            self.cw_namespace_dialog()
        elif k == 'Enter':
            if c:
                self.cw_actions(c)
        elif k in acts:
            if c:
                self.cw_do(c, acts[k])
        else:
            return False
        return True

    def cw_actions(self, c):
        kind = c['kind']
        if kind == 'forward':
            items = [('Stop Port Forwarding', 'remove')]
        elif kind == 'compose':
            items = [('Logs of All Services', 'logs'), ('Start All Services', 'start'), ('Stop All Services', 'stop'), ('Restart All Services', 'restart')]
        elif kind == 'pod':
            items = [('Logs', 'logs'), ('Terminal', 'terminal'), ('Attach Debugger…', 'debug'), ('Port Forwarding…', 'forward'), ('Delete Pod…', 'remove')]
        else:
            up = c['state'] == 'running'
            items = [('Logs', 'logs')] + ([('Terminal', 'terminal'), ('Attach Debugger…', 'debug'), ('Stop', 'stop'), ('Restart', 'restart')] if up else
                                          [('Start', 'start')]) + [('Remove…', 'remove')]
        title = 'Pod %s' % c['name'] if kind == 'pod' else 'Compose: %s' % c['name'] if kind == 'compose' else c.get('target') or c['name']
        self.popups.append(ListPopup(title, [ListItem(trm(label), '', act, 'action') for label, act in items], lambda it: self.cw_do(c, it.value)))

    def cw_do(self, c, act):
        kind = c['kind']
        if kind == 'forward':
            if act == 'remove':
                self.cw_stop_forward(c)
            return
        if act == 'toggle':
            if kind == 'pod':
                self.status('Pods are not stopped: Delete removes one (its deployment starts it again)')
                return
            act = 'stop' if c.get('state') == 'running' else 'start'
        if act == 'logs':
            self.cw_logs(c)
        elif act == 'terminal':
            self.cw_terminal(c)
        elif act == 'debug':
            self.cw_debug_dialog(c)
        elif act == 'forward':
            if kind != 'pod':
                self.status('Port forwarding is for pods; a container publishes its ports when it is created (-p)')
                return
            self.cw_forward_dialog(c)
        elif act == 'remove':
            if kind == 'compose':
                return
            what = trm('Remove the pod %s?') % c['name'] if kind == 'pod' else trm('Remove the container %s?') % c['name']
            self.popups.append(ConfirmDialog('Remove', what + ('\n' + trm('Its deployment may start a new one.') if kind == 'pod' else ''),
                                             [('Remove', lambda: self.cw_command(c, 'remove')), ('Cancel', None)], default=1, danger=True))
        else:
            self.cw_command(c, act)

    def cw_command(self, c, act):
        kind = c['kind']
        if kind == 'pod':
            cmd = [c['kubectl'], 'delete', 'pod', c['name'], '-n', c['ns'], '--wait=false']
        elif kind == 'compose':
            cmd = [c['engine'], 'compose', '-p', c['name'], act]
        else:
            cmd = [c['engine'], {'remove': 'rm', 'stop': 'stop', 'start': 'start', 'restart': 'restart'}[act]] + (['-f'] if act == 'remove' else []) + [c['id'] or c['name']]
        self.status({'remove': 'Removing %s…', 'stop': 'Stopping %s…', 'start': 'Starting %s…', 'restart': 'Restarting %s…'}[act] % c['name'])

        def work():
            code, out, err = run(self.cw_wrap(cmd), 120)
            self.post(lambda: done(code, err))

        def done(code, err):
            if code:
                self.status('%s: %s' % (c['name'], (err.splitlines() or ['exit %d' % code])[-1]), error=True)
            else:
                self.status({'remove': '%s is removed', 'stop': '%s is stopped', 'start': '%s is started', 'restart': '%s is restarted'}[act] % c['name'])
            self.cw_refresh(quiet=True)
        threading.Thread(target=work, daemon=True).start()

    def cw_logs(self, c):
        kind = c['kind']
        if kind == 'pod':
            cmd = [c['kubectl'], 'logs', '-f', '--all-containers=true', '--prefix=%s' % ('true' if len(c['containers']) > 1 else 'false'), '-n', c['ns'], c['name']]
            label = 'pod %s' % c['name']
        elif kind == 'compose':
            cmd = [c['engine'], 'compose', '-p', c['name'], 'logs', '-f', '--no-color']
            label = 'compose %s' % c['name']
        else:
            cmd = [c['engine'], 'logs', '-f', c['id'] or c['name']]
            label = '%s (logs)' % c['name']
        b = self.open_stream(self.cw_wrap(cmd), label, merge=True)
        if b is not None:
            self.status('Logs of %s: Filter Lines… in the View menu shows only some of them' % c['name'])

    def cw_terminal(self, c):
        if c['kind'] == 'pod':
            cmd = [c['kubectl'], 'exec', '-it', '-n', c['ns'], c['name']] + (['-c', c['containers'][0]] if len(c['containers']) > 1 else []) + ['--', 'sh', '-c', SHELL]
        else:
            cmd = [c['engine'], 'exec', '-it', '-e', 'TERM=xterm-256color', c['id'] or c['name'], 'sh', '-c', SHELL]
        self.open_terminal(self.cw_wrap(cmd, tty=True), c['name'])

    def cw_namespace_dialog(self):
        def ok(vals):
            self.cw_namespace = vals[0].strip() or None
            self.cw_refresh()
            return None
        self.popups.append(InputDialog('Kubernetes Namespace', [Field('Namespace (empty = that of the context):', getattr(self, 'cw_namespace', None) or '')], ok, width=70))

    # ---------- port forwarding and the debugger
    def cw_forward(self, c, local, inner, then=None):
        """kubectl port-forward in the background; then(local port) when it is ready."""
        cmd = self.cw_wrap([c['kubectl'], 'port-forward', '-n', c['ns'], 'pod/%s' % c['name'], '%s:%d' % (local or '', inner)])
        try:
            kw = {'creationflags': 0x08000000} if os.name == 'nt' else {'start_new_session': True}
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, **kw)
        except OSError as e:
            self.status('Cannot start kubectl: %s' % e, error=True)
            return None
        f = {'kind': 'forward', 'name': '%s:%d' % (c['name'], inner), 'proc': proc, 'local': local, 'target': 'pod/%s:%d' % (c['name'], inner), 'error': ''}
        self.port_forwards = getattr(self, 'port_forwards', []) + [f]

        def read_out():
            for line in proc.stdout:
                m = re.search(r'Forwarding from (?:127\.0\.0\.1|\[::1\]):(\d+)', line)
                if m and not f.get('ready'):
                    f['local'], f['ready'] = int(m.group(1)), True
                    self.post(lambda: (self.status('localhost:%d leads to %s' % (f['local'], f['target'])), self.cw_refresh(quiet=True),
                                       then and then(f['local'])))

        def read_err():
            for line in proc.stderr:
                if line.strip():
                    f['error'] = line.strip()[-160:]
            proc.wait()
            self.post(lambda: (f.get('ready') or self.status('Port forwarding ended: %s' % (f['error'] or 'exit %s' % proc.returncode), error=True),
                               self.cw_refresh(quiet=True)))
        threading.Thread(target=read_out, daemon=True).start()
        threading.Thread(target=read_err, daemon=True).start()
        return f

    def cw_stop_forward(self, f):
        if f['proc'].poll() is None:
            f['proc'].terminate()
        self.port_forwards = [x for x in getattr(self, 'port_forwards', []) if x is not f]
        self.status('Port forwarding to %s is stopped' % f['target'])
        self.cw_refresh(quiet=True)

    def cw_forward_dialog(self, c):
        def ok(vals):
            try:
                inner = int(vals[1])
                local = int(vals[0]) if vals[0].strip() else 0
            except ValueError:
                return 'Type port numbers'
            self.cw_forward(c, local, inner)
            return None
        self.popups.append(InputDialog('Port Forwarding: %s' % c['name'], [Field('Port on this computer (empty = any free one):', ''), Field('Port in the pod:', '8080')],
                                       ok, width=72))

    def cw_debug_dialog(self, c):
        if self.remote() and c['kind'] == 'pod':
            self.status('The debugger connects to pods from this computer: open the project here', error=True)
            return

        def ok(vals):
            lang = 'java' if vals[0] == 'Java' else 'javascript'
            try:
                inner = int(vals[1])
            except ValueError:
                return 'Type a port number'
            self.cw_attach(c, lang, inner)
            return None
        fields = [Field('Program:', choices=['Java', 'Node.js']), Field('Its debugging port:', '5005')]
        self.popups.append(InputDialog('Attach Debugger: %s' % c['name'], fields, ok, width=78,
                                       hint='Java: -agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=*:5005 · Node.js: --inspect=0.0.0.0:9229'))

    def cw_attach(self, c, lang, inner):
        if c['kind'] == 'pod':
            self.cw_forward(c, 0, inner, lambda local: self.attach_to({'lang': lang, 'host': '127.0.0.1', 'port': local}))
            return
        host, port = self.container_address(c, inner)
        if host is None:
            self.status(port, error=True)          # why
            return
        self.attach_to({'lang': lang, 'host': host, 'port': port})

    def container_address(self, c, inner):
        """-> (host, port) where port inner of a container is reached from here, or (None, why)."""
        port = published(c.get('ports'), inner)
        r = self.remote() if hasattr(self, 'remote') else None
        if port:
            return (r['host'].split('@')[-1] if r else '127.0.0.1'), port
        if sys.platform.startswith('linux') and not r:          # the networks of containers are reached directly on Linux
            code, out, _ = run([c['engine'], 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}', c['id'] or c['name']])
            ip = next(iter(out.split()), '') if code == 0 else ''
            if ip:
                return ip, inner
        return None, 'Port %d of %s is not published: create the container with -p %d:%d' % (inner, c['name'], inner, inner)

    # ---------- the IDE
    def stop_services(self):
        for f in getattr(self, 'port_forwards', []):
            if f['proc'].poll() is None:
                f['proc'].terminate()
        self.port_forwards = []
        super().stop_services()

    def list_open(self, tab):
        if tab == 'Containers':
            c = self.cw_selected()
            if c:
                self.cw_actions(c)
            return
        super().list_open(tab)

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'View':
                at = next((i for i, it in enumerate(items) if it and it[0] == 'Database'), len(items) - 1)
                items.insert(at + 1, ('Containers', '', self.toggle_containers))
                if len(self.all_terminals()) > 1:
                    items.insert(at + 2, ('Next Terminal Tab', '', lambda: self.switch_terminal(self.all_terminals().index(self.terminal) + 1)))
        return menus
