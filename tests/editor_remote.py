"""Editor tests: Containers, servers, sessions and terminals."""
from common import (Dir, FAKE_DOCKER, FAKE_DOCKER_PS, FAKE_KUBECTL, FAKE_SSH, FAKE_SSH_COPY, HOME, PtyClient, build_text, check,
                    debug_in_container, json, keys, make_app, os, press, pump, pump_until, re, screen_text, shutil, struct,
                    subprocess, sys, time, typed)


def terminal_tests():
    import base64
    from tidea import terminal
    from tidea.util import Clipboard
    old = {k: os.environ.pop(k, None) for k in ('DISPLAY', 'WAYLAND_DISPLAY', 'TMUX', 'SSH_CONNECTION')}
    try:
        if os.name != 'nt' and sys.platform != 'darwin':
            out = []
            c = Clipboard(out.append)
            c.set('Привет 😀\n')
            check('copying over SSH', out == ['\x1b]52;c;%s\x07' % base64.b64encode('Привет 😀\n'.encode()).decode()] and c.get()[0] == 'Привет 😀\n', out)
            c.set('x' * (1 << 21))
            check('a huge text stays in the IDE', len(out) == 1 and len(c.get()[0]) == 1 << 21)
    finally:
        os.environ.update({k: v for k, v in old.items() if v is not None})
    if os.name == 'nt':
        return

    class App:
        wake = staticmethod(lambda: None)
    t = terminal.TerminalSession(App(), HOME)
    t.start(80, 20)
    try:
        check('the shell has its own process group', os.getpgid(t.proc.pid) != os.getpgrp())      # closing it must not end the IDE

        def shown(text, timeout=15):
            end = time.time() + timeout
            while time.time() < end:
                if any(''.join(c[0] for c in row).startswith(text) for row in t.emu.main):
                    return True
                time.sleep(0.05)
            return False
        t.write('echo ready-$((1+1))\r')
        check('the shell answers', shown('ready-2'))
        t.write('sleep 60\r')
        time.sleep(0.7)
        t.write('\x03')
        t.write('echo after-$((1+1))\r')
        check('Ctrl+C stops a program in the terminal', shown('after-2'))
    finally:
        t.close()
    check('the IDE outlives its terminal', t.proc.wait(timeout=10) is not None)


def container_tests():
    from tidea import containers, languages
    from tidea.javatools import java_bin
    check('JSON with comments', containers.parse_jsonc('{ // a\n "u": "http://x/*y*/,}", /* b\n */ "l": [1, 2,], }') == {'u': 'http://x/*y*/,}', 'l': [1, 2]})
    d = Dir()
    d.write('.devcontainer/devcontainer.json', b'{"build": {"dockerfile": "Dockerfile", "context": ".."}, "containerEnv": {"A": "${containerWorkspaceFolder}/x", "B": "${localEnv:HOME}"},'
            b'"forwardPorts": [8080], "postCreateCommand": "echo made > made.txt", /* c */ "remoteUser": "dev",}')
    d.write('.devcontainer/Dockerfile', b'FROM python:3\n')
    p = containers.plan(d.root, {'dev': '.devcontainer/devcontainer.json'})
    cmds = containers.create_commands('docker', 'n', d.root, p)
    check('dev container', cmds[0] == ['docker', 'build', '-t', 'n', '-f', d.path('.devcontainer/Dockerfile'), d.root] and
          'A=%s/x' % d.root in cmds[1] and not any('localEnv' in x for x in cmds[1]) and '127.0.0.1:8080:8080' in cmds[1] and
          cmds[2] == ['docker', 'exec', '-u', 'dev', '-w', d.root, 'n', 'sh', '-c', 'echo made > made.txt'], cmds)
    first = containers.container_name(d.root, p)
    d.write('.devcontainer/Dockerfile', b'FROM python:3.12\n')
    check('a changed Dockerfile is a new container', containers.container_name(d.root, p) != first)
    if sys.platform != 'linux' or not shutil.which('setsid'):
        return
    bins = Dir()
    os.chmod(bins.write('docker', FAKE_DOCKER.encode()), 0o755)
    old = dict(os.environ)
    os.environ.update(PATH=os.pathsep.join([bins.root, os.path.dirname(java_bin()), old['PATH']]), FAKE_DOCKER_LOG=bins.path('log'))
    d = Dir()
    d.write('.devcontainer.json', b'{"image": "python:3", "postCreateCommand": ["sh", "-c", "echo made > made.txt"]}')
    d.write('a.py', b'import os, sys\nprint("in", os.environ.get("IN_CONTAINER"), sys.argv[0])\n')
    d.write('loop.py', b'import time, os\nopen("pid", "w").write(str(os.getpid()))\ntime.sleep(100)\n')
    d.write('m.c', b'#include <stdio.h>\nint main(void) { puts("c-ok"); return 0; }\n')
    d.write('bad.c', b'int main(void) { return y; }\n')
    a = make_app(d.root, ['a.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.container_dialog()
        labels = [i.label for i in a.popups[-1].items]
        check('what to run in', labels == ['This computer', 'Dev container', 'Another image…'], labels)
        keys(a, 'Down', 'Enter')
        check('the container starts', pump(a, lambda: a.container, 20) and d.read('made.txt') == b'made\n' and languages.elsewhere)
        a.action_run()
        check('a program runs in it', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in yes %s' % d.path('a.py') in text(), text())
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: os.path.exists(d.path('pid')) and d.read('pid'), 20)
        pid = int(d.read('pid'))
        a.action_stop()

        def gone():
            try:
                with open('/proc/%d/stat' % pid) as f:
                    return f.read().rsplit(')', 1)[1].split()[0] == 'Z'        # ended; nobody collects it in a container without init
            except OSError:
                return True
        check('Stop ends it there too', pump(a, gone, 10))
        if shutil.which('cc'):
            a.open_file(d.path('m.c'))
            a.action_run()
            check('C is compiled and runs in it', pump(a, lambda: 'c-ok' in text(), 20) and ' cc -std' in bins.read('log').decode(), text())
            pump(a, lambda: not a.run_session.alive)
            a.open_file(d.path('bad.c'))
            a.action_run()
            check('compiler messages lead to the file', pump(a, lambda: any(v and v[0] == d.path('bad.c') for _, v in a.lists['Build']), 20), a.lists['Build'])
        pump(a, lambda: not a.build_running)
        debug_in_container(a, d, text)
        session = a.container
        a.restart_services()
        check('new settings keep the container', a.container is session and languages.elsewhere)
        debug_in_container(a, d, text, ('java',))
        a.stop_services()
        pump(a, lambda: b'stop -t 1' in bins.read('log'))
        check('it stops with the IDE', a.container is None and not languages.elsewhere and b'stop -t 1' in bins.read('log'))

        # ------------------------------------------------------------ Docker Compose
        d2 = Dir()
        d2.write('.devcontainer/devcontainer.json', b'{"dockerComposeFile": ["../compose.yml"], "service": "app", "forwardPorts": [80, 3000, "db:5432"], "containerEnv": {"P": "a$b"},'
                 b'"postCreateCommand": "echo made >> made.txt"}')
        d2.write('compose.yml', b'services: {}')
        d2.write('a.py', b'import os\nprint("in", os.environ.get("IN_CONTAINER"))\n')
        a = make_app(d2.root, ['a.py'])
        a.container_dialog()
        labels = [(i.label, i.detail) for i in a.popups.pop().items]
        check('Compose: offered', ('Docker Compose', 'compose.yml') in labels, labels)
        for i in range(2):
            a.choose_container({'dev': '.devcontainer/devcontainer.json'})
            check('Compose: the service starts', pump(a, lambda: a.container, 20) and a.container['name'] == 'abc123' and d2.read('made.txt') == b'made\n',
                  (a.status_text, build_text(a)[-800:], bins.read('log')[-600:]))
        line = [x for x in bins.read('log').decode().split('\n') if ' up ' in x][-1]
        with open([x for x in line.split() if x.endswith('.json')][0]) as f:
            extra = json.load(f)['services']['app']
        check('Compose: the project is mounted, ports are opened once', extra['volumes'][0]['target'] == d2.root and extra['ports'] == ['127.0.0.1:3000:3000'] and
              extra['environment'] == {'P': 'a$$b'} and 'entrypoint' not in extra and line.endswith('--build'), (extra, line))
        a.action_run()
        check('Compose: a program runs in it', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in yes' in text(), text())
        a.choose_service('docker', {'compose': 'compose.yml'})
        keys(a, 'Down', 'Enter')
        check('Compose: a service without devcontainer.json', pump(a, lambda: a.container and a.container['label'] == 'db', 20), (a.status_text, build_text(a)[-800:]))
        a.choose_container({'compose': 'compose.yml', 'service': 'no'})
        check('Compose: an unknown service', a.status_err and 'no service no' in a.status_text, a.status_text)
        a.stop_services()
        check('Compose: everything stops', b'stop -t 1' in bins.read('log').split(b' up ')[-1])

        a = make_app(d.root, ['a.py'])
        check('opening a project starts nothing', a.container is None)
        a.action_run()
        check('running asks first', a.popups and '.devcontainer.json' in a.popups[-1].message)
        press(a, 'Run on This Computer')
        check('this computer', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in None' in text(), text())
        a.container_declined = None
        a.action_run()
        press(a, 'Start It')
        check('a known container starts again and the program follows', pump(a, lambda: 'in yes' in text(), 20) and b'\nstart tidea-' in bins.read('log'), text())
        a.choose_container({})
        check('back to this computer', a.container is None and 'container' not in a.project.config)
        a.project.config['container'] = {'dev': 'none.json'}
        a.start_container()
        check('a missing file is no crash', 'Dev container' in a.status_text, a.status_text)
        a.stop_services()
    finally:
        languages.elsewhere = False
        os.environ.clear()
        os.environ.update(old)


def ssh_tests():
    from tidea import languages
    from tidea.javatools import java_bin
    if sys.platform != 'linux' or not shutil.which('setsid') or not shutil.which('cc'):
        return
    bins, server, d = Dir(), Dir(), Dir()
    os.chmod(bins.write('ssh', FAKE_SSH.encode()), 0o755)
    old = dict(os.environ)
    os.environ.update(PATH=os.pathsep.join([bins.root, os.path.dirname(java_bin()), old['PATH']]), FAKE_SSH_LOG=bins.path('log'), FAKE_MOUNT=d.root, FAKE_SERVER=server.root, FAKE_HOME=bins.root)
    bins.write('.profile', ('PATH="%s:%s:$PATH"\n' % (bins.root, os.path.dirname(java_bin()))).encode())         # login shells may forget the PATH
    d.write('m.c', b'#include <stdio.h>\nint main(void) { printf("built in %s\\n", __FILE__); return 0; }\n')
    d.write('bad.c', b'int main(void) { return y; }\n')
    d.write("it's.py", b'import os, sys\nprint("in", os.environ.get("IN_SSH"), os.getcwd(), sys.argv[1:])\n')
    d.write('loop.py', b'import time, os\nopen("pid", "w").write(str(os.getpid()))\ntime.sleep(100)\n')
    a = make_app(d.root, ['m.c'])
    a.remote = lambda: {'host': 'me@server', 'path': server.root, 'mount': d.root} if a.project.root == d.root else None
    languages.elsewhere = True

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.action_run()
        check('SSH: C is compiled on the server and runs there', pump(a, lambda: 'built in %s' % server.path('m.c') in text(), 20), (text(), a.lists['Build']))
        pump(a, lambda: not a.run_session.alive)
        a.open_file(d.path('bad.c'))
        a.action_run()
        check('SSH: messages lead to the mounted file', pump(a, lambda: any(v and v[0] == d.path('bad.c') for _, v in a.lists['Build']), 20), a.lists['Build'])
        a.open_file(d.path("it's.py"))
        rc = a.project.ensure_file_config(d.path("it's.py"), 'python')
        rc['args'] = '"a b" \'$HOME\''
        a.action_run()
        check('SSH: names and arguments with quotes', pump(a, lambda: "in yes %s ['a b', '$HOME']" % server.root in text(), 20), text())
        pump(a, lambda: not a.run_session.alive)
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: os.path.exists(server.path('pid')) and server.read('pid'), 20)
        pid = int(server.read('pid'))
        a.action_stop()

        def gone():
            try:
                with open('/proc/%d/stat' % pid) as f:
                    return f.read().rsplit(')', 1)[1].split()[0] == 'Z'
            except OSError:
                return True
        check('SSH: Stop ends the program on the server', pump(a, gone, 10))
        debug_in_container(a, d, text)
        a.restart_services()
        debug_in_container(a, d, text, ('java',))
        cls = os.path.join(a.project.out_dir, 'Dbg.class')
        with open(cls, 'rb') as f:
            here = f.read(8)[7]

        def java(version):
            os.chmod(bins.write('java', ('#!/bin/sh\n[ "$1" = -version ] && { echo \'openjdk version "%s"\' >&2; exit; }\nexec "%s" "$@"\n' % (version, java_bin())).encode()), 0o755)
        java('17.0.1')
        a.restart_services()
        check('SSH: the checks know the Java of the server', pump(a, lambda: a.project.java_there == 17, 20))
        debug_in_container(a, d, text, ('java',))
        with open(cls, 'rb') as f:
            there = f.read(8)[7]
        if a.project.jdk_major > 17:
            check('SSH: compiled for the Java of the server', (here, there) == (a.project.jdk_major + 44, 61) and '--enable-preview' not in text(), (here, there))
        else:
            print('  skip  compiled for an older Java of the server: this computer has the oldest Java the debugger takes')
        java('11.0.1')
        a.restart_services()
        a.action_debug()
        check('SSH: the debugger says which Java it needs', pump(a, lambda: 'needs Java 17' in a.status_text + text(), 20), (a.status_text, text()))
        a.debug and a.debug.stop()
        check('SSH: it ends', pump(a, lambda: not a.debug.active and not a.debug.backend.program.alive, 20), a.debug.state)
        os.remove(bins.path('java'))
        a.restart_services()
        pump(a, lambda: a.project.java_there == a.project.jdk_major, 20)
        place = {os.path.basename(p): a.there(p) for p in (d.path('dbg.py'), '/usr/x')}
        check('SSH: paths there and here', place == {'dbg.py': server.path('dbg.py'), 'x': '/usr/x'} and a.here(server.path('a/b')) == d.path('a/b') and a.here(None) is None and
              a.here('/bin/x') == '/bin/x', place)
        if shutil.which('gdb'):
            real, a.there_is = a.there_is, lambda program: False
            a.open_file(d.path('m.c'))
            a.breakpoints.clear()
            a.toggle_breakpoint(1)
            a.action_debug()
            check('SSH: a server without gdb', pump(a, lambda: a.popups, 20) and 'no gdb on the server' in a.popups[-1].message)
            before = bins.read('log')
            press(a, 'Debug on This Computer')
            check('SSH: the program is debugged on this computer', pump(a, lambda: a.debug and a.debug.suspended, 30) and bins.read('log') == before, (a.status_text, bins.read('log')[len(before):]))
            a.debug and a.debug.stop()
            a.there_is, a.debug_here = real, None
        a.stop_services()
    finally:
        languages.elsewhere = False
        os.environ.clear()
        os.environ.update(old)


def real_container_test():
    """With the real Docker of the CI machine (downloads an image)."""
    from tidea import containers
    tool = containers.engine()
    if not os.environ.get('CI') or not tool or subprocess.run([tool, 'info'], capture_output=True).returncode:
        print('  skip  no Docker, or not on a CI machine')
        return
    d = Dir()
    d.write('a.py', b'import os\nopen("made.txt", "w").write("x")\nprint("system", open("/etc/os-release").read().split()[0], os.getcwd())\n')
    d.write('loop.py', b'import time\nprint("started", flush=True)\ntime.sleep(300)\n')
    a = make_app(d.root, ['a.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.choose_container({'image': 'python:3-alpine'})
        check('Docker: the container starts', pump(a, lambda: a.container, 180), a.build_console.snapshot())
        name = a.container['name']
        a.action_run()
        pump(a, lambda: a.run_session and not a.run_session.alive, 30)
        check('Docker: a program runs in it', 'Alpine' in text() and d.root in text(), text())
        check('Docker: its files belong to the user', os.stat(d.path('made.txt')).st_uid == os.getuid())
        debug_in_container(a, d, text, ('python',))
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: 'started' in text(), 30)
        a.action_stop()
        check('Docker: Stop ends the program', pump(a, lambda: 'loop.py' not in subprocess.run([tool, 'top', name], capture_output=True, text=True).stdout, 15))
    finally:
        a.stop_services()
        subprocess.run([tool, 'rm', '-f', containers.container_name(d.root, containers.plan(d.root, {'image': 'python:3-alpine'}))], capture_output=True)
    if containers.compose_tool(tool):
        d = Dir()
        d.write('compose.yml', b'services:\n  app:\n    image: python:3-alpine\n    depends_on: [other]\n  other:\n    image: python:3-alpine\n    command: sleep 600\n')
        d.write('a.py', b'import socket\nprint("found", bool(socket.gethostbyname("other")))\n')
        a = make_app(d.root, ['a.py'])
        try:
            a.choose_container({'compose': 'compose.yml', 'service': 'app'})
            check('Docker Compose: the service starts', pump(a, lambda: a.container, 180), (a.status_text, getattr(a, 'build_console', None) and a.build_console.snapshot()[-8:]))
            a.action_run()
            check('Docker Compose: it sees the other service', pump(a, lambda: 'found True' in text(), 60), text())
        finally:
            a.stop_services()
    for image, langs in (('python:3', ('c',)), ('node:22-alpine', ('javascript',)), ('eclipse-temurin:25', ('java',))):
        d = Dir()
        a = make_app(d.root, services=True)
        name = None
        try:
            a.choose_container({'image': image})
            check('Docker: %s starts' % image, pump(a, lambda: a.container, 300), a.build_console.snapshot()[-5:])
            name = a.container['name']
            debug_in_container(a, d, text, langs)
        finally:
            a.stop_services()
            if name:
                subprocess.run([tool, 'rm', '-f', name], capture_output=True)


def containers_window_tests():
    """The Containers window with stand-ins for docker and kubectl (the real ones are tested on CI machines)."""
    if os.name == 'nt':
        print('  skip  the stand-ins are scripts for Linux and macOS')
        return
    bins = Dir()
    for name, text in (('docker', FAKE_DOCKER_PS), ('kubectl', FAKE_KUBECTL)):
        os.chmod(bins.write(name, text.replace('/usr/bin/env python3', sys.executable).encode()), 0o755)
    old_path = os.environ['PATH']
    os.environ['PATH'] = bins.root + os.pathsep + old_path
    d = Dir()
    a = make_app(d.root)
    a.cw_tools()

    def wait(cond, secs=10):
        end = time.time() + secs
        while time.time() < end:
            a.process_queue()
            a._big_tick = a._cw_time = 0
            a.periodic()
            if cond():
                return True
            time.sleep(0.05)
        return False

    def row(name):
        for i, (_, t) in enumerate(a.lists.get('Containers', [])):
            if t and t.get('name') == name:
                a.list_sel['Containers'] = i
                return t
        return None

    def calls():
        return bins.read('calls.log').decode() if os.path.exists(bins.path('calls.log')) else ''
    try:
        check('the window is offered when docker or kubectl is there', 'Containers' in a.visible_bottom_tabs())
        a.toggle_containers()
        check('containers, Compose projects and pods are listed', wait(lambda: row('api-7d9f')) and row('shop-web-1') and row('shop') and row('old'),
              screen_text(a)[-1500:])
        text = screen_text(a)
        check('their state is shown', 'Up 3 hours' in text and 'Exited (0)' in text and 'CrashLoopBackOff' in text and 'restarts: 7' in text and 'Compose: shop' in text)
        check('a crashing pod is not shown as running', row('worker-1')['state'] == 'crashloopbackoff')
        a.focus = 'bottom'
        row('shop-web-1')
        keys(a, 'Enter')
        check('Enter offers what can be done', a.popups and [it.label for it in a.popups[-1].items] == ['Logs', 'Terminal', 'Attach Debugger…', 'Stop', 'Restart', 'Remove…'])
        a.popups.clear()
        keys(a, 'l')
        b = a.buf
        check('logs open in the log view, with stderr', getattr(b, 'stream', None) and wait(lambda: len(b.lines) >= 5) and b.lines[3].endswith('ERROR on stderr') and b.follow,
              [b.lines[i] for i in range(len(b.lines))])
        a.close_tab(a.cur)
        a.bottom_tab, a.focus = 'Containers', 'bottom'
        row('shop-db-1')
        keys(a, 't')
        term = a.terminal
        check('a terminal opens in the container', term and term.label == 'shop-db-1' and wait(lambda: 'exec -it' in calls()), calls()[-300:])
        term.write('echo inside-$((40+2))\r')
        check('and works', wait(lambda: any('inside-42' in ''.join(ch[0] for ch in line) for line in term.emu.lines)))
        check('its tab is shown', 'shop-db-1 ×' in screen_text(a))
        a.close_all_terminals()
        a.show_bottom('Containers', focus=True)
        row('old')
        keys(a, 's')
        check('a stopped container is started', wait(lambda: 'old is started' in a.status_text) and wait(lambda: row('old')['state'] == 'running'), a.status_text)
        row('old')
        keys(a, 'Delete')
        check('removing asks first', a.popups and 'Remove the container old?' in a.popups[-1].message)
        press(a, 'Remove')
        check('and removes', wait(lambda: 'old is removed' in a.status_text) and wait(lambda: row('old') is None), a.status_text)
        wait(lambda: row('shop'))
        a.cw_do(row('shop'), 'stop')
        check('a Compose project is stopped', wait(lambda: 'shop is stopped' in a.status_text) and 'compose -p shop stop' in calls())
        row('worker-1')
        keys(a, 's')
        check('pods are not stopped, and it says why', 'Delete removes one' in a.status_text)
        got = []
        a.attach_to = got.append
        a.cw_attach(row('api-7d9f'), 'javascript', 9229)
        check('the debugger reaches a pod through port forwarding', wait(lambda: got) and got[0]['host'] == '127.0.0.1' and got[0]['port'] > 0 and got[0]['lang'] == 'javascript', got)
        check('the port forwarding is listed', wait(lambda: any(t and t.get('kind') == 'forward' for _, t in a.lists['Containers'])) and 'pod/api-7d9f:9229' in screen_text(a))
        f = row('api-7d9f:9229')
        keys(a, 'Delete')
        check('Del stops it', wait(lambda: f['proc'].poll() is not None) and 'stopped' in a.status_text)
        a.cw_attach(row('shop-web-1'), 'java', 5005)
        check('the debugger reaches a published port of a container', got[-1] == {'lang': 'java', 'host': '127.0.0.1', 'port': 5005}, got[-1])
        keys(a, 'n')
        typed(a, 'prod')
        keys(a, 'Enter')
        check('another namespace', wait(lambda: 'get pods -o json -n prod' in calls()) and wait(lambda: 'namespace prod' in screen_text(a)),
              (calls()[-300:], screen_text(a)[-800:]))
        row('api-7d9f')
        keys(a, 'Delete')
        press(a, 'Remove')
        check('a pod is deleted', wait(lambda: 'delete pod api-7d9f' in calls()))
        # live usage, images, volumes, networks, the compose file of the project
        a.cw_namespace = None
        a.cw_refresh()
        check('CPU and memory of a running container and a pod', wait(lambda: 'CPU 12.50% · 48.2MiB' in screen_text(a) and 'CPU 3m · 41Mi' in screen_text(a)),
              screen_text(a)[-1500:])
        d.write('compose.yaml', b'services:\n  web:\n    image: nginx\n')
        a.cw_refresh()
        check('the compose file of the project is offered', wait(lambda: row(d.path('compose.yaml'))) and 'compose.yaml' in screen_text(a))
        keys(a, 'Enter')
        check('with up, down and build', a.popups and [it.value for it in a.popups[-1].items] == ['up', 'build', 'down', 'logs'])
        a.popups.clear()
        a.cw_do(row(d.path('compose.yaml')), 'build')
        check('up --build runs in a terminal tab', a.terminal and a.terminal.label == 'compose up' and
              wait(lambda: 'compose -f %s up -d --build' % d.path('compose.yaml') in calls()), calls()[-300:])
        a.close_all_terminals()
        a.show_bottom('Containers', focus=True)
        keys(a, 'v')
        check('images are listed', wait(lambda: row('nginx:1.27')) and '187MB' in screen_text(a) and 'Images' in screen_text(a), screen_text(a)[-800:])
        row('nginx:1.27')
        keys(a, 'Enter')
        check('an image is run, pulled or removed', a.popups and [it.value for it in a.popups[-1].items] == ['run', 'pull', 'remove'])
        a.popups.clear()
        a.cw_do(row('nginx:1.27'), 'run')
        dlg = a.popups[-1]
        typed(a, 'web2')
        keys(a, 'Tab')
        typed(a, '8081:80')
        keys(a, 'Enter')
        check('a container of it is started', wait(lambda: 'run -d --name web2 -p 8081:80 nginx:1.27' in calls()) and
              wait(lambda: getattr(a, 'cw_view', '') == 'containers'), (calls()[-300:], a.status_text))
        a.cw_view = 'images'
        a.cw_refresh()
        wait(lambda: row('postgres:16'))
        row('postgres:16')
        keys(a, 'Delete')
        check('removing an image asks first', a.popups and 'Remove the image postgres:16?' in a.popups[-1].message)
        press(a, 'Remove')
        check('and removes it', wait(lambda: 'rmi postgres:16' in calls()) and wait(lambda: row('postgres:16') is None and row('nginx:1.27')))
        keys(a, 'v')
        check('volumes', wait(lambda: row('shop_data')) and 'local' in screen_text(a))
        row('cache')
        keys(a, 'Delete')
        check('removing a volume says its data is lost', a.popups and 'data is lost' in a.popups[-1].message)
        press(a, 'Remove')
        check('a volume is removed', wait(lambda: 'volume rm cache' in calls()) and wait(lambda: row('cache') is None))
        keys(a, 'v')
        check('networks', wait(lambda: row('shop_default')) and row('bridge'))
        row('bridge')
        keys(a, 'Delete')
        press(a, 'Remove')
        check('a network that cannot be removed says why', wait(lambda: 'pre-defined network' in a.status_text), a.status_text)
        keys(a, 'v')
        check('and back to the containers', wait(lambda: row('shop-web-1')) and dlg is not None)
    finally:
        os.environ['PATH'] = old_path
        a.stop_services()
        for b in list(a.buffers):
            a.close_tab(a.buffers.index(b), force=True)


def real_containers_window_test():
    """The Containers window with the real Docker of the CI machine: logs, a terminal, the debugger, stop and remove."""
    from tidea import containers
    tool = containers.engine()
    if not os.environ.get('CI') or not tool or subprocess.run([tool, 'info'], capture_output=True).returncode:
        print('  skip  no Docker, or not on a CI machine')
        return
    names = ['tidea-test-logs', 'tidea-test-node']
    for n in names:
        subprocess.run([tool, 'rm', '-f', n], capture_output=True)
    r = subprocess.run([tool, 'run', '-d', '--name', names[0], 'alpine', 'sh', '-c', 'for i in 1 2 3; do echo "line $i"; done; echo "oops" >&2; sleep 600'],
                       capture_output=True, text=True)
    r2 = subprocess.run([tool, 'run', '-d', '--name', names[1], '-p', '127.0.0.1::9229', 'node:22-alpine', 'node', '--inspect=0.0.0.0:9229', '-e',
                         'let n = 0; setInterval(() => { n++; }, 200);'], capture_output=True, text=True)
    check('Docker: the test containers start', r.returncode == 0 and r2.returncode == 0, (r.stderr, r2.stderr))
    d = Dir()
    a = make_app(d.root)

    def wait(cond, secs=30):
        end = time.time() + secs
        while time.time() < end:
            a.process_queue()
            a._big_tick = a._cw_time = 0
            a.periodic()
            a.draw()
            if cond():
                return True
            time.sleep(0.1)
        return False

    def row(name):
        for i, (_, t) in enumerate(a.lists.get('Containers', [])):
            if t and t.get('name') == name:
                a.list_sel['Containers'] = i
                return t
        return None
    try:
        a.toggle_containers()
        check('Docker: the window lists the containers', wait(lambda: row(names[0]) and row(names[1])), screen_text(a)[-1200:])
        a.cw_logs(row(names[0]))
        b = a.buf
        check('Docker: their logs, with stderr', wait(lambda: len(b.lines) >= 5) and          # docker sends stdout and stderr apart: any order
              sorted(b.lines[i] for i in range(4)) == ['line 1', 'line 2', 'line 3', 'oops'],
              [b.lines[i] for i in range(len(b.lines))])
        a.close_tab(a.cur)
        a.cw_terminal(row(names[0]))
        term = a.terminal
        time.sleep(1)
        term.write('echo in-$((6*7)) $(hostname)\r')
        check('Docker: a terminal in the container', wait(lambda: any('in-42' in ''.join(ch[0] for ch in line) for line in term.emu.lines)),
              [''.join(ch[0] for ch in line) for line in term.emu.lines][-5:])
        a.close_all_terminals()
        wait(lambda: row(names[1]) and row(names[1])['ports'])
        a.cw_attach(row(names[1]), 'javascript', 9229)
        check('Docker: the debugger connects to Node.js in a container', wait(lambda: a.debug and a.debug.active and a.debug.backend and
                                                                               getattr(a.debug, 'state', '') != 'terminated', 40) and 'Cannot attach' not in a.status_text,
              (a.status_text, a.run_console.snapshot()[-5:]))
        if a.debug and a.debug.active:
            a.debug.stop()
        a.cw_command(row(names[0]), 'stop')
        check('Docker: Stop', wait(lambda: row(names[0]) and row(names[0])['state'] == 'exited', 40), a.status_text)
        a.cw_command(row(names[0]), 'remove')
        check('Docker: Remove', wait(lambda: row(names[0]) is None, 40), a.status_text)
    finally:
        a.stop_services()
        for b in list(a.buffers):
            a.close_tab(a.buffers.index(b), force=True)
        for n in names:
            subprocess.run([tool, 'rm', '-f', n], capture_output=True)


def session_tests():
    """A session over SSH: the connection drops, the IDE and its program go on, tidea shows them again; Ctrl+Q ends it."""
    if os.name == 'nt':
        print('  skip  sessions are for Linux and macOS')
        return
    import pty
    import select as sel
    import signal as sig
    from tidea import session, trust
    d = Dir()
    d.write('a.py', b'import time\nfor i in range(100000):\n    open("count.txt", "w").write(str(i))\n    time.sleep(0.1)\n')
    trust.set_trust(d.root, True)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, SSH_CONNECTION='10.0.0.1 5000 10.0.0.2 22', TERM='xterm-256color', PYTHONPATH=root)
    env.pop('TIDEA_SESSION', None)

    def client(seconds, keys=(), hang_up=True, until=None):
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, '-m', 'tidea', d.path('a.py')], env)
        import fcntl
        import termios
        import struct
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 110, 0, 0))
        out, end, todo = b'', time.time() + seconds, list(keys)
        while time.time() < end:
            if sel.select([fd], [], [], 0.2)[0]:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    break
            if todo and out and time.time() > todo[0][0] + end - seconds:
                os.write(fd, todo.pop(0)[1])
            if until and until(out):
                break
        if hang_up:
            os.kill(pid, sig.SIGHUP)
            os.close(fd)
        else:
            end = time.time() + 15
            while time.time() < end and os.waitpid(pid, os.WNOHANG)[0] == 0:
                if sel.select([fd], [], [], 0.2)[0]:
                    try:
                        os.read(fd, 65536)
                    except OSError:
                        break
            os.close(fd)
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        return re.sub(rb'\x1b\[[0-9;?<>]*[A-Za-z~]|\x1b\][^\x07]*\x07', b'', out).decode('utf-8', 'replace')

    def count():
        for _ in range(20):                 # the program writes the file again and again: it may be empty just then
            try:
                text = d.read('count.txt').strip()
                if text:
                    return int(text)
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        return -1
    socks = []
    try:
        text = client(25, keys=[(5, b'\x1b[15~')], until=lambda out: count() > 3)
        check('session: the IDE runs in it over SSH', 'Edit' in text, text[-500:])
        check('session: F5 runs the program in it', count() > 3, (count(), text[-800:]))
        socks = [x[0] for x in session.sessions()]
        check('session: it is there after the connection dropped', len(socks) == 1, session.sessions())
        before = count()
        time.sleep(2)
        after = count()
        check('session: its program goes on', before > 0 and after > before, (before, after))
        listed = subprocess.run([sys.executable, '-m', 'tidea', '--sessions'], capture_output=True, text=True, env=env, cwd=root).stdout
        check('session: tidea --sessions lists it', d.root in listed, listed)
        text = client(8)
        check('session: tidea shows it again', 'Edit' in text and 'a.py' in text, text[-500:])
        client(15, keys=[(2, b'\x1b[1;5Q'), (4, b'\x11')], hang_up=False)            # Ctrl+F2 stops the program, Ctrl+Q ends the IDE
        check('session: Ctrl+Q ends it', pump_until(lambda: not session.sessions(), 10), session.sessions())
        reaper = False
        if sys.platform.startswith('linux'):           # orphans come to this process: a zombie the server left would show
            import ctypes
            reaper = ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0       # PR_SET_CHILD_SUBREAPER
        client(12)                                       # a new session, then its server is killed: its IDE must not go on alone
        socks = [x[0] for x in session.sessions()]
        ide = subprocess.run(['pgrep', '-f', 'tidea %s' % d.path('a.py')], capture_output=True, text=True).stdout.split()
        servers = subprocess.run(['pgrep', '-f', 'session-serve %s' % socks[0]], capture_output=True, text=True).stdout.split() if socks else []
        subprocess.run(['pkill', '-f', 'session-serve %s' % socks[0]], capture_output=True) if socks else None
        def running(p):
            state = subprocess.run(['ps', '-o', 'stat=', '-p', p], capture_output=True, text=True).stdout.strip()
            return bool(state) and not state.startswith('Z')        # a zombie has ended (a container may have nobody to reap it)
        check('session: without its server the IDE ends', ide and pump_until(lambda: not any(running(p) for p in ide), 15), ide)
        if reaper:
            def reap():
                for p in servers:                          # the server itself became our child; the IDE must not
                    try:
                        os.waitpid(int(p), os.WNOHANG)
                    except ChildProcessError:
                        pass
                return True
            def left():
                reap()
                return [p for p in ide if subprocess.run(['ps', '-o', 'stat=', '-p', p], capture_output=True, text=True).stdout.strip()]
            check('session: the server waits for its IDE (no zombie)', pump_until(lambda: not left(), 15), left())
            ctypes.CDLL(None).prctl(36, 0, 0, 0, 0)
        # a terminal that is closed while hang-ups are ignored: the IDE ends instead of spinning
        pid, fd = pty.fork()
        if pid == 0:
            sig.signal(sig.SIGHUP, sig.SIG_IGN)
            os.execve(sys.executable, [sys.executable, '-m', 'tidea', '--no-session', d.path('a.py')], env)
        end = time.time() + 8
        while time.time() < end:
            if sel.select([fd], [], [], 0.2)[0]:
                try:
                    os.read(fd, 65536)
                except OSError:
                    break
        os.close(fd)
        check('a closed terminal ends the IDE', pump_until(lambda: os.waitpid(pid, os.WNOHANG)[0] != 0, 10))
    finally:
        for sock in socks:
            if os.path.exists(sock):
                subprocess.run(['pkill', '-f', sock], capture_output=True)


def session_guest_tests():
    """Two people in one session: a guest watches, types only when the owner lets him, and another user joins a shared session."""
    if os.name == 'nt':
        print('  skip  sessions are for Linux and macOS')
        return
    from tidea import session, trust
    d = Dir()
    d.write('a.py', b'x = 1\n')
    trust.set_trust(d.root, True)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    slog = os.path.join(HOME, 'session-guests.log')
    env = dict(os.environ, SSH_CONNECTION='10.0.0.1 5000 10.0.0.2 22', TERM='xterm-256color', PYTHONPATH=root, TIDEA_SESSION_LOG=slog)
    env.pop('TIDEA_SESSION', None)
    py = sys.executable
    owner = guest = other = None

    def session_log():
        try:
            with open(slog, encoding='utf-8') as f:
                return f.read()[-3000:]
        except OSError as e:
            return str(e)
    try:
        owner = PtyClient([py, '-m', 'tidea', d.path('a.py')], env)
        check('guests: the owner runs the IDE', owner.wait_for('Edit'))
        guest = PtyClient([py, '-m', 'tidea', '--join'], env)
        check('guests: tidea --join shows the same IDE', guest.wait_for('a.py') and guest.wait_for('Edit'), guest.text()[-300:])
        sock = session.sessions()[0][0]
        check('guests: the session counts the guest', pump_until(lambda: json.load(open(sock[:-5] + '.guests'))['guests'] == 1, 10))
        guest.send(b'QQQ')
        owner.clear()
        owner.pump(1.5)
        check('guests: a guest cannot type at first', 'QQQ' not in owner.text())
        def typing():
            owner.pump(0.2)
            try:
                with open(sock[:-5] + '.guests', encoding='utf-8') as f:
                    return json.load(f).get('typing')
            except (OSError, ValueError):
                return False
        offered = False
        for _ in range(3):                           # a slow machine may take Esc [ A for Esc: the menu is chosen again
            owner.send(b'\x1bf')                     # File
            owner.pump(1)
            owner.send(b'\x1b[A\x1b[A')              # Up wraps to Exit, Up again: Guests May Type
            owner.pump(0.5)
            offered = offered or 'Guests May Type' in owner.text()
            owner.send(b'\r')
            if pump_until(typing, 5):
                break
            owner.send(b'\x1b')                      # close what is open, if anything
            owner.pump(0.5)
        check('guests: the owner\'s menu offers it', offered)
        check('guests: the session lets them type', typing(), session_log())
        guest.clear()
        owner.clear()
        guest.send(b'WWW\x13')                      # typed and saved (Ctrl+S): the file says it, whatever frames drew it

        def typed_in():
            guest.pump(0.1)
            owner.pump(0.1)
            return b'WWW' in d.read('a.py')
        check('guests: when the owner lets him, he types', pump_until(typed_in, 15) and 'W' in guest.text() and 'W' in owner.text(),
              (d.read('a.py'), owner.text()[-300:]))
        guest.send(b'\x1d')                           # Ctrl+] leaves
        check('guests: Ctrl+] leaves, the session goes on', guest.wait_for('You have left', 10) and session.sessions())
        guest.close()
        guest = None
        sock = session.sessions()[0][0]
        from tidea.session import Hub
        st = json.load(open(sock[:-5] + '.guests'))
        check('guests: the session knows nobody watches now', pump_until(lambda: json.load(open(sock[:-5] + '.guests'))['guests'] == 0, 5), st)
        # sharing with another user: here the same user, through the socket of sharing (the user is checked when he connects)
        import pwd
        me = pwd.getpwuid(os.getuid()).pw_name
        owner.send(b'\x1bf')
        owner.pump(1)
        owner.send(b'\x1b[A\x1b[A\x1b[A\r')            # File, Up ×3: Share Session…
        owner.pump(1)
        owner.send(me.encode() + b'\r')
        check('guests: shared', pump_until(lambda: json.load(open(sock[:-5] + '.guests')).get('share'), 10), open(sock[:-5] + '.guests').read())
        share = json.load(open(sock[:-5] + '.guests'))['share']
        check('guests: only the chosen user may connect', oct(os.stat(os.path.dirname(share)).st_mode)[-3:] == '711')
        other = PtyClient([py, '-m', 'tidea', '--join', share], env)
        check('guests: the user it was shared with joins', other.wait_for('Edit', 15), other.text()[-300:])
        check('guests: Hub knows peers', Hub is not None and session.peer_uid is not None)
    finally:
        for c in (owner, guest, other):
            if c:
                c.close()
        for sock, _, _ in session.sessions():
            subprocess.run(['pkill', '-f', sock], capture_output=True)


def windows_session_tests():
    """Windows: a session in ConPTY that survives its console, shown again by tidea --session; spelling with Windows itself."""
    if os.name != 'nt':
        print('  skip  for Windows')
        return
    from tidea import spell
    for lang, word, right in (('en', 'teh', 'the'), ('ru', 'карова', 'корова')):
        if spell.windows_has(lang):
            got = spell.Checker(lang).check(word)
            check('windows spelling: %s' % lang, got and right in got and spell.Checker(lang).check(right) is None, got)
        else:
            log = spell.winspell_env()['TIDEA_WINSPELL_LOG']
            print('  skip  Windows has no dictionary for %s %s' % (lang, open(log).read()[-800:] if os.path.exists(log) else ''))
    try:
        from winpty import PtyProcess
    except ImportError:
        print('  skip  sessions on Windows: pywinpty is not installed')
        return
    import queue
    import threading
    from tidea import session, trust
    d = Dir()
    d.write('a.py', b'import time\nfor i in range(100000):\n    open("count.txt", "w").write(str(i))\n    time.sleep(0.1)\n')
    trust.set_trust(d.root, True)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root)
    env.pop('TIDEA_SESSION', None)

    def console(args, secs, until=None, keys=()):
        p = PtyProcess.spawn([sys.executable, '-m', 'tidea'] + args, env=env, dimensions=(30, 110))
        q, out = queue.Queue(), []

        def read():
            while True:
                try:
                    q.put(p.read(65536))
                except Exception:  # noqa: BLE001
                    q.put(None)
                    return
        threading.Thread(target=read, daemon=True).start()
        end, todo = time.time() + secs, list(keys)
        while time.time() < end:
            try:
                chunk = q.get(timeout=0.2)
            except queue.Empty:
                chunk = ''
            if chunk is None:
                break
            out.append(chunk)
            if todo and time.time() > end - secs + todo[0][0]:
                p.write(todo.pop(0)[1])
            if until and until():
                break
        text = re.sub(r'\x1b\[[0-9;?<>:]*[A-Za-z~]|\x1b\][^\x07]*\x07', '', ''.join(out))
        return p, text

    def count():
        for _ in range(20):                 # the program writes the file again and again: it may be empty just then
            try:
                text = d.read('count.txt').strip()
                if text:
                    return int(text)
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        return -1
    p = None
    try:
        p, text = console(['--session', d.path('a.py')], 40, keys=[(10, '\x1b[15~')], until=lambda: count() > 3)
        check('windows session: the IDE runs in it', 'Edit' in text.replace(' ', '') or count() > 3, text[-400:])
        p.terminate(force=True)                          # the console is closed
        time.sleep(2)
        check('windows session: it is there after its console has gone', session.sessions(), os.listdir(session.folder()))
        before = count()
        time.sleep(2)
        after = count()
        check('windows session: its program goes on', before > 0 and after > before, (before, after))
        p, text = console(['--session', d.path('a.py')], 25, until=lambda: False)
        check('windows session: tidea --session shows it again', 'a.py' in text, text[-400:])
    finally:
        if p is not None:
            try:
                p.terminate(force=True)
            except Exception:  # noqa: BLE001
                pass
        for sock, _, _ in session.sessions():
            try:
                c = session.connect(sock, timeout=3)
                c.sendall(session.frame(b'w', struct.pack('>HH', 30, 110)) + session.frame(b'd', b'\x1b[1;5Q\x11'))   # Ctrl+F2, Ctrl+Q
                time.sleep(3)
                c.close()
            except OSError:
                pass


def remote_copy_tests():
    """A remote project copied and kept in step over ssh (a stand-in ssh: the server is this computer)."""
    if os.name == 'nt':
        print('  skip  the stand-in ssh is a script for Linux and macOS')
        return
    from tidea.remotesync import Mirror
    bins = Dir()
    os.chmod(bins.write('ssh', ('#!%s\n' % sys.executable + FAKE_SSH_COPY).encode()), 0o755)
    old_path = os.environ['PATH']
    os.environ['PATH'] = bins.root + os.pathsep + old_path
    srv = Dir()
    srv.write('hello.py', b'import os\nprint("on server", os.getcwd())\n')
    srv.write('node_modules/m/x.js', b'1')
    srv.write('run.sh', b'echo hi\n')
    os.chmod(srv.path('run.sh'), 0o755)
    a = make_app(Dir().root)

    def tick(cond, secs=15):
        end = time.time() + secs
        while time.time() < end:
            a._sync_time = 0
            a.process_queue()
            a.periodic()
            if cond():
                return True
            time.sleep(0.1)
        return False

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.open_remote_dialog()
        check('remote copy: the dialog offers it first', a.popups[-1].fields[1].value.startswith('copied here'))
        a.popups[-1].fields[0].edit.text = 'me@server:' + srv.root
        keys(a, 'Enter')
        check('remote copy: opened', pump(a, lambda: a.remote(), 20) and a.remote().get('sync'), a.status_text)
        root = a.project.root
        check('remote copy: the files are here, not what tools make', os.path.isfile(os.path.join(root, 'hello.py')) and
              not os.path.exists(os.path.join(root, 'node_modules')) and os.access(os.path.join(root, 'run.sh'), os.X_OK), os.listdir(root))
        from tidea import trust
        trust.set_trust(root, True)
        a.project.trusted = True
        b = a.open_file(os.path.join(root, 'hello.py'))
        b.lines[1] = 'print("edited here", os.getcwd())'
        b.touch()
        a.save_buffer(b)
        check('remote copy: a save goes to the server', tick(lambda: b'edited here' in srv.read('hello.py')))
        time.sleep(1.1)
        srv.write('made_there.txt', b'x\n')
        with open(srv.path('hello.py'), 'a') as f:
            f.write('# server line\n')
        check('remote copy: changes there come here, an open file too', tick(lambda: os.path.exists(os.path.join(root, 'made_there.txt')) and
                                                                         '# server line' in b.lines), b.lines)
        os.remove(os.path.join(root, 'made_there.txt'))
        check('remote copy: a file deleted here is deleted there', tick(lambda: not os.path.exists(srv.path('made_there.txt'))))
        time.sleep(1.1)
        srv.write('both.txt', b'theirs\n')
        tick(lambda: os.path.exists(os.path.join(root, 'both.txt')))
        time.sleep(1.1)
        srv.write('both.txt', b'theirs again\n')
        with open(os.path.join(root, 'both.txt'), 'w') as f:
            f.write('mine\n')
        check('remote copy: changed on both sides, yours is kept and theirs is beside it',
              tick(lambda: srv.read('both.txt') == b'mine\n' and os.path.exists(os.path.join(root, 'both.txt' + Mirror.CONFLICT))) and
              'both.txt' in a.status_text, a.status_text)
        b.lines[1] = 'print("unsaved run", os.getcwd())'
        b.touch()
        a.open_file(os.path.join(root, 'hello.py'))
        a.action_run()
        check('remote copy: a program runs on the server, with what is not saved yet', pump(a, lambda: 'unsaved run ' + srv.root in text(), 20), text()[-300:])
        os.environ['PATH'] = old_path                  # the server cannot be reached any more
        os.environ['PATH'] = bins.root + '-gone' + os.pathsep + old_path
        a._sync_error = None
        a._sync_soon = True
        tick(lambda: 'cannot be reached' in a.status_text, 10)
        check('remote copy: a server that cannot be reached is said once', 'cannot be reached' in a.status_text, a.status_text)
    finally:
        os.environ['PATH'] = old_path
        a.stop_services()


def session_mark_tests():
    """A mark of the IDE (guests may type, detach) cut in two by a read is still seen, and none of it reaches the terminals;
    a mark without the key of the session (a program's output) does nothing."""
    from tidea import session

    def hub():
        h = session.Hub.__new__(session.Hub)
        h.held, h.guests_type, h.sent, h.key = b'', False, [], b'0123abcd'
        h.write_state = lambda: None
        h.owner = lambda: None
        h.send = lambda c, data: h.sent.append(data)
        h.clients = {'t': {'role': 'owner'}}
        h.opened = []
        h.open_share = h.opened.append
        return h
    full = b'frame\x1b[31m\x1b]777;tidea-guests-type;0123abcd;1\x07rest'
    for cut in range(len(full) + 1):
        h = hub()
        h.output(full[:cut])
        h.output(full[cut:])
        shown = b''.join(h.sent)
        if not h.guests_type or b'777' in shown or shown != b'frame\x1b[31mrest':
            check('session: a mark cut at %d is seen and not shown' % cut, False, (h.guests_type, shown))
            break
    else:
        check('session: a mark cut anywhere by a read is seen and not shown', True)
    h = hub()
    h.output(b'remote: hi\x1b]777;tidea-guests-type;1\x07\x1b]777;tidea-share;nobody\x07\x1b]777;tidea-guests-type;ffff;1\x07'
             b'\x1b]777;tidea-share;ffff;nobody\x07done')
    check('session: marks without the key of the session do nothing', not h.guests_type and not h.opened, (h.guests_type, h.opened))
    check('session: and the ones like ours are not shown', b''.join(h.sent).count(b'777') == 2 and b'tidea-guests-type;ffff' not in b''.join(h.sent),
          b''.join(h.sent))
    old = session.KEY
    session.KEY = '0123abcd'
    try:
        h = hub()
        h.output(session.mark('share', 'ann').encode())
        check('session: the marks the IDE makes are taken', h.opened == ['ann'], h.opened)
    finally:
        session.KEY = old


def terminal_flood_tests():
    """Escape codes with huge numbers (from cat of a file, say) neither eat the memory nor stop the terminal."""
    import time
    from tidea.terminal import TermEmu
    t = TermEmu(24, 80)
    t0 = time.time()
    for code in ('\x1b[2000000000@', '\x1b[999999999999X', '\x1b[99999999S', '\x1b[99999999T', '\x1b[99999999L', '\x1b[99999999b',
                 '\x1b[99999999;99999999H', '\x1b[99999999P', '\x1b[' + '9' * 5000 + 'm'):
        t.feed('ab' + code + 'cd')
    longest = max(len(l) for l in t.lines)
    check('terminal: huge numbers in escape codes do no harm', time.time() - t0 < 2 and longest <= 80, (round(time.time() - t0, 2), longest))
    t.feed('\x1b[2;3Hxy')
    check('terminal: and it goes on as before', t.row == 1 and t.col == 4, (t.row, t.col))


def sync_race_tests():
    """A file saved here while a sync talks to the server is neither overwritten by the server's version nor deleted."""
    if os.name == 'nt':
        print('  skip  the stand-in ssh is a script for Linux and macOS')
        return
    import time
    from tidea.remotesync import Mirror
    bins = Dir()
    os.chmod(bins.write('ssh', ('#!%s\n' % sys.executable + FAKE_SSH_COPY).encode()), 0o755)
    old_path = os.environ['PATH']
    os.environ['PATH'] = bins.root + os.pathsep + old_path
    try:
        srv, here = Dir(), Dir()
        srv.write('a.py', b'one\n')
        srv.write('b.py', b'gone soon\n')
        m = Mirror('host', srv.root, here.root, os.path.join(here.root, '..', 'state-%d.json' % os.getpid()))
        m.sync()
        check('sync race: the first sync copies the files', here.read('a.py') == b'one\n' and here.read('b.py') == b'gone soon\n')
        time.sleep(1.1)
        srv.write('a.py', b'changed on the server\n')        # the server changes a.py and removes b.py
        os.remove(srv.path('b.py'))
        real_fetch, real_list = m.fetch, m.remote_list

        def save_meanwhile(*a, **k):                         # the user saves while the server is asked
            here.write('a.py', b'my words, saved now\n')
            here.write('b.py', b'my words in b\n')
            return real_list(*a, **k)
        m.remote_list = save_meanwhile
        res = m.sync()
        m.remote_list, m.fetch = real_list, real_fetch
        check('sync race: a file saved meanwhile is not overwritten', here.read('a.py') == b'my words, saved now\n' and
              here.read('a.py.from-server') == b'changed on the server\n' and 'a.py' in res['conflicts'], (here.read('a.py'), res))
        check('sync race: nor deleted', here.read('b.py') == b'my words in b\n' and 'b.py' not in res['deleted_here'], res)
        res = m.sync()
        check('sync race: the next sync takes them to the server', srv.read('a.py') == b'my words, saved now\n' and
              srv.read('b.py') == b'my words in b\n', (srv.read('a.py'), srv.read('b.py'), res))
    finally:
        os.environ['PATH'] = old_path


def views_tests():
    """A tool window in a window of its own (tidea --view): it shows the tool window, takes keys and clicks, and closes alone."""
    if os.name == 'nt':
        print('  skip  windows of their own: the test drives a pty')
        return
    import time
    from tidea import views
    d = Dir()
    d.write('a.py', b'x = 1\n')
    a = make_app(d.root, ['a.py'])
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    started = []
    keep = views.new_window
    views.new_window = lambda argv, title, env=None: started.append(PtyClient(argv, dict(os.environ, PYTHONPATH=root, TERM='xterm-256color'), 24, 90)) or 'test'
    try:
        def pump_both(cond, secs=15):
            end = time.time() + secs
            while time.time() < end:
                a.process_queue()
                a.draw()
                for c in started:
                    c.pump(0.05)
                if cond():
                    return True
            return False
        a.lists['Problems'] = [([('a problem here', 'fg', '')], None), ([('another one', 'fg', '')], None)]
        a.views.open('Problems')
        check('views: a window of its own shows the tool window', pump_both(lambda: started and 'another one' in started[0].text() and
                                                                            'Problems' in started[0].text()) and len(a.views.list) == 1,
              started and started[0].text()[-300:])
        a.views.open('Terminal')
        ok = pump_both(lambda: len(started) == 2 and len(a.views.list) == 2)
        started[1].send(b'echo VIEW-$((6*7))\r')
        check('views: the Terminal in a window of its own runs its own shell', ok and pump_both(lambda: 'VIEW-42' in started[1].text()),
              started[1].text()[-300:] if len(started) > 1 else None)
        main_terms = list(getattr(a, 'terminals', []) or [])
        check('views: and is no tab of the Terminal of the IDE', all(t is not a.views.list[1].term for t in main_terms))
        started[0].send(b'\x11')                        # Ctrl+Q in the first window
        check('views: Ctrl+Q closes that window only', pump_both(lambda: len(a.views.list) == 1) and a.views.list[0].tab == 'Terminal',
              [v.tab for v in a.views.list])
        a.stop_services()
        check('views: they end with the IDE', pump_both(lambda: started[1].pump(0.1) is False or not a.views.list, 5) and not a.views.list)
    finally:
        views.new_window = keep
        for c in started:
            c.close()


def views_fallback_tests():
    """No graphical session and no tmux: the command to run in another terminal is shown and copied."""
    from tidea import views
    d = Dir()
    d.write('a.py', b'x = 1\n')
    a = make_app(d.root, ['a.py'])
    keep = views.new_window
    views.new_window = lambda argv, title, env=None: None
    import tidea.session as session
    keep_self = session.self_command
    session.self_command = lambda: ['/a/very/long/path/of/the/python/of/this/machine/' + 'x' * 120 + '/python3', '-m', 'tidea']
    try:
        a.views.open('Problems')
        text = screen_text(a)
        clip = a.clipboard.get()[0]
        check('views: without a window the command is shown', '--view' in text and 'clipboard' in text, text[-400:])
        check('views: and copied', '--view' in clip and a.views.address in clip, clip)
        pop = a.popups[-1]
        shown = [l for l in pop.lines if l.strip() and not l.startswith(('No window', 'Run this'))]
        check('views: a long command is shown whole, in lines', ''.join(shown).replace(' ', '') == clip.replace(' ', '') and all(len(l) <= 80 for l in shown) and
              all(l in text for l in shown), (shown, text[-600:]))
    finally:
        views.new_window = keep
        session.self_command = keep_self
        a.stop_services()


def views_input_tests():
    """A window of its own: pasted text, the wheel, text selected with the mouse and Ctrl+C there (the IDE side, no pty)."""
    import socket
    from tidea import term as curses
    from tidea.views import View
    d = Dir()
    d.write('a.py', b'x = 1\n')
    a = make_app(d.root, ['a.py'])
    s1, s2 = socket.socketpair()
    try:
        name = a.ai_name()
        view = View(a, s1, name, 20, 80)
        a.views.list.append(view)
        ch = a.claude_chat()
        a.draw()
        a.views.event(view, {'k': ['Paste', 'pasted text']})          # JSON has no tuples
        check('views: pasted text goes into the question of the assistant', ch.input == 'pasted text', ch.input)
        a.views.event(view, {'k': ['Paste', 7]})
        a.views.event(view, {'k': ['a', 'b', 'c']})
        check('views: a key that is no key is left alone', ch.input == 'pasted text', ch.input)
        ch.input = ''
        for i in range(60):
            ch.add('assistant', 'answer line %d' % i)
        a.views.event(view, {'m': [5, 5, curses.BUTTON4_PRESSED]})
        check('views: the wheel scrolls the assistant, it does not bring back the last question', ch.input == '' and ch.scroll == 3,
              (ch.input, ch.scroll))
        a.views.event(view, {'m': [5, 5, curses.BUTTON5_PRESSED]})
        a.draw()
        cells = view.screen.cells
        row = next((y for y in range(1, len(cells)) if ''.join(c[0] for c in cells[y]).strip()), None)
        line = ''.join(c[0] for c in cells[row]).rstrip()
        x0 = len(line) - len(line.lstrip())
        a.clipboard.set('')
        a.views.event(view, {'m': [x0, row, curses.BUTTON1_PRESSED]})
        a.views.event(view, {'m': [x0 + 3, row, curses.REPORT_MOUSE_POSITION]})
        a.draw()
        check('views: a drag selects', view.bsel is not None and view.screen.cells[row][x0][1] == a.theme.attr('white', 'selection'),
              view.bsel)
        check('views: the selection is not the IDE\'s', not getattr(a, 'bsel', None))
        a.views.event(view, {'m': [x0 + 3, row, curses.BUTTON1_RELEASED]})
        check('views: letting go copies it', a.clipboard.get()[0] == line.strip()[:4], (a.clipboard.get(), line))
        a.clipboard.set('')
        a.views.event(view, {'k': 'C-c'})
        check('views: Ctrl+C copies the selection', a.clipboard.get()[0] == line.strip()[:4] and view.bsel is None, a.clipboard.get())
        a.views.event(view, {'m': [x0, row, curses.HOVER]})
        check('views: a mouse that only moves changes nothing', view.bsel is None)
    finally:
        a.views.list = []
        s1.close()
        s2.close()
        a.stop_services()


def drawing_tests():
    """Frames drawn fast: one cell a character at once gives the same cells as one at a time; wake() ends the wait for a key."""
    import random
    import threading
    import time
    from tidea import term
    from tidea.screen import Screen
    from tidea.util import narrow
    a = make_app(Dir().root)
    from tidea.util import cw

    def one_by_one(scr, y, x, text, style, maxw=None):          # the plain way: a letter with its marks at a time
        if y < 0 or y >= scr.h or not text:
            return
        row = scr.cells[y]
        end = scr.w if maxw is None else min(scr.w, x + maxw)
        marks = len(text) - len(text.lstrip('\u0301'))
        before = x - 2 if 1 < x <= scr.w and row[x - 1][0] == '' else x - 1
        if marks and 0 <= before < scr.w and x < end and row[before][0][:1].isalnum():       # they belong to what is there already
            row[before] = ((row[before][0] + '\u0301' * marks)[:max(8, len(row[before][0]))], row[before][1])
        for ch in re.findall('[^\u0301]\u0301*', text[marks:]):
            if x >= end:
                break
            ch = ' ' if ch[0] in '\t\x01\x7f' else ch[:8] if ch[0].isalnum() else ch[0]
            wdt = cw(ch[0])
            if x < 0:
                x += wdt
                continue
            if x + wdt > end:
                break
            if row[x][0] == '' and x > 0:
                row[x - 1] = (' ', row[x - 1][1])
            row[x] = (ch, style)
            if wdt == 2:
                row[x + 1] = ('', style)
            elif x + 1 < scr.w and row[x + 1][0] == '':
                row[x + 1] = (' ', style)
            x += wdt
    fast, slow = Screen(a.theme, write=lambda d: None), Screen(a.theme, write=lambda d: None)
    for s in (fast, slow):
        s.resize(3, 12)
        s.clear()
    rnd = random.Random(7)
    alphabet = 'ab ─│→Пр\t\x01\x7f中😀é\u0301'
    ok, args = True, None
    for i in range(5000):
        if i % 7 == 0:
            fast.clear()
            slow.clear()
        y, x = rnd.randrange(-1, 4), rnd.randrange(-3, 14)
        text = ''.join(rnd.choice(alphabet if i % 2 else 'abc ─Пр中') for _ in range(rnd.randrange(0, 9)))
        maxw = rnd.choice((None, 0, 1, 3, 20))
        args = (y, x, text, maxw)
        fast.put(y, x, text, i % 3, maxw)
        one_by_one(slow, y, x, text, i % 3, maxw)
        if fast.cells != slow.cells:
            ok = False
            break
    check('drawing: cells written at once are the cells written one by one', ok, (args, fast.cells, slow.cells))
    check('drawing: Cyrillic and box drawing are one cell each', narrow('Привет ─│→') and not narrow('中') and not narrow('e\u0301'))
    if os.name != 'nt':
        r, w = os.pipe()
        t = term.Terminal()
        t.in_fd = r
        try:
            threading.Timer(0.1, t.wake).start()
            start = time.time()
            k = t.read_key(3000)
            took = time.time() - start
            check('drawing: wake() ends the wait for a key at once', k is None and took < 1, took)
            os.write(w, b'q')
            check('drawing: and keys still come', t.read_key(1000) == 'q')
            for _ in range(50):
                t.wake()
            start = time.time()
            first = t.read_key(1000)
            took1 = time.time() - start
            t.read_key(200)
            took2 = time.time() - start - took1
            check('drawing: many wakes are one wake', first is None and took1 < 0.8 and 0.15 < took2 < 1.5, (took1, took2))
            t.wake()
            t.read_key(1000)                    # at once: the last frame was long ago
            frame = t._last_woken
            t.wake()
            t.read_key(1000)
            gap = time.time() - frame
            check('drawing: at most about 60 frames a second', 0.014 < gap < 0.8, gap)
        finally:
            os.close(r)
            os.close(w)
    a.stop_services()
