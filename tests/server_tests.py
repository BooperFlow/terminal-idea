#!/usr/bin/env python3
"""Real servers: OpenSSH with sshfs, PostgreSQL, MySQL or MariaDB, a Kubernetes cluster of kind. They run as the current user on free ports and end with the test.
What is not installed is skipped; with TIDEA_NEED_SERVERS=1 (CI) that is a failure.
Run: python3 tests/server_tests.py"""
import getpass
import glob
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import common as editor_tests          # the helpers of the editor tests
from common import Dir, check, debug_in_container, pump
from harness import HOME, keys, make_app

from tidea import containers, sqlhelp, tools

NEEDED = os.environ.get('TIDEA_NEED_SERVERS') == '1'
STARTED = []


def program(name, *folders):
    return shutil.which(name) or next((p for f in folders for p in sorted(glob.glob(os.path.join(f, name)), reverse=True)), None)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def start(cmd, log, **kw):
    with open(log, 'wb') as f:
        STARTED.append(subprocess.Popen(cmd, stdout=f, stderr=f, stdin=subprocess.DEVNULL, start_new_session=True, **kw))


def wait(ready, seconds=60):
    until = time.time() + seconds
    while time.time() < until:
        try:
            if ready():
                return True
        except tools.DB_ERRORS:
            pass
        time.sleep(0.3)
    return False


def tail(log):
    with open(log, errors='replace') as f:
        return f.read()[-1500:]


def missing(what):
    print('  skip  %s: not installed' % what)
    if NEEDED:
        check('%s is installed' % what, False)


def ptrace_allowed():
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            return f.read().strip() == '0'
    except OSError:
        return True


# ================================================================ databases
def database(kind, name, url):
    """The same for every kind of database: what a user does in the Database window."""
    run = tools.mysql_query if kind == 'mysql' else tools.psql_query
    run(url, 'CREATE TABLE "Tbl 1" (id INT PRIMARY KEY, txt VARCHAR(90))'.replace('"', '`' if kind == 'mysql' else '"'))
    table = '`Tbl 1`' if kind == 'mysql' else '"Tbl 1"'
    r = run(url, "INSERT INTO %s VALUES (1, 'two\nlines, \"q\" < я😀'), (2, NULL), (3, '')" % table)
    check('%s: INSERT' % name, '3' in str(r), r)
    r = run(url, 'SELECT * FROM %s ORDER BY id' % table)
    check('%s: SELECT' % name, r[0] == ['id', 'txt'] and r[1] == [['1', 'two\nlines, "q" < я😀'], ['2', 'NULL'], ['3', '']], r)
    r = run(url, 'SELECT * FROM %s WHERE id > 9' % table)
    check('%s: no rows' % name, not r[1], r)
    try:
        run(url, 'SELECT nothing FROM nowhere')
        check('%s: errors' % name, False)
    except RuntimeError as e:
        check('%s: errors' % name, 'nowhere' in str(e), e)
    d = Dir()
    a = make_app(d.root)
    a.db_add()
    f = a.popups[-1].fields
    f[1].choice, f[2].edit.text = 2 if kind == 'mysql' else 1, url
    keys(a, 'Enter')
    check('%s: the tables are listed' % name, pump(a, lambda: 'Tbl 1' in str(a.lists['Database']), 20), (a.status_text, a.lists['Database']))
    a.list_sel['Database'] = next((i for i, x in enumerate(a.lists['Database']) if 'Tbl 1' in str(x)), 0)
    a.database_key('Enter')
    check('%s: a table opens' % name, pump(a, lambda: 'two' in str(a.lists['Database']), 20), (a.status_text, a.lists['Database']))
    rows = tools.db_run(d.root, a.db_get(), sqlhelp.COLUMNS[kind])[1]
    check('%s: columns for the suggestions' % name, [r[:2] for r in rows] == [['Tbl 1', 'id'], ['Tbl 1', 'txt']] and all(r[2] for r in rows), rows)
    d.write('q.sql', b'SELECT 40 + 2 AS answer;\n')
    a.open_file(d.path('q.sql'))
    a.action_run()
    check('%s: F5 in a .sql file' % name, pump(a, lambda: '42' in str(a.lists['Database']), 20), (a.status_text, a.lists['Database']))


def postgres_tests():
    initdb, server = (program(n, '/usr/lib/postgresql/*/bin') for n in ('initdb', 'postgres'))
    if not initdb or not server or not shutil.which('psql'):
        return missing('PostgreSQL')
    d, port = Dir(), free_port()
    d.write('pw', b'secret')
    subprocess.run([initdb, '-D', d.path('data'), '-U', 'me', '-A', 'scram-sha-256', '--pwfile', d.path('pw'), '-E', 'UTF8', '--locale=C'], check=True, capture_output=True)
    start([server, '-D', d.path('data'), '-p', str(port), '-h', '127.0.0.1', '-k', tempfile.gettempdir()], d.path('log'))
    url = 'postgresql://me:%s@127.0.0.1:%d/postgres'
    if not wait(lambda: tools.psql_query(url % ('secret', port), 'SELECT 1')):
        return check('PostgreSQL starts', False, tail(d.path('log')))
    database('postgres', 'PostgreSQL', url % ('secret', port))
    t = time.time()
    try:
        tools.psql_query('postgresql://me@127.0.0.1:%d/postgres' % port, 'SELECT 1')
        check('PostgreSQL: without a password', False)
    except RuntimeError as e:
        check('PostgreSQL: a missing password is an error, not a question', 'password' in str(e) and time.time() - t < 5, e)


def mysql_tests():
    client = shutil.which('mariadb') or shutil.which('mysql')
    server, install = program('mariadbd', '/usr/sbin'), program('mariadb-install-db')
    tool = containers.engine()
    d, port = Dir(), free_port()
    os.makedirs(d.path('tmp'))
    if client and server and install:
        base = os.path.dirname(os.path.dirname(os.path.realpath(server)))
        subprocess.run([install, '--no-defaults', '--basedir=' + base, '--datadir=' + d.path('data'), '--auth-root-authentication-method=normal', '--skip-test-db'],
                       check=True, capture_output=True)
        d.write('init.sql', b"CREATE DATABASE shop;\nCREATE USER 'me'@'127.0.0.1' IDENTIFIED BY 'p@ss';\nGRANT ALL ON shop.* TO 'me'@'127.0.0.1';\n")
        start([server, '--no-defaults', '--basedir=' + base, '--datadir=' + d.path('data'), '--port=%d' % port, '--bind-address=127.0.0.1', '--socket=' + d.path('tmp/s'),
               '--pid-file=' + d.path('tmp/pid'), '--tmpdir=' + d.path('tmp'), '--init-file=' + d.path('init.sql'), '--skip-name-resolve'], d.path('log'))
        name, stop = 'MariaDB', None
    elif client and tool and NEEDED:
        name, stop = 'MySQL', [tool, 'rm', '-f', 'tidea-mysql-test']
        subprocess.run([tool, 'run', '-d', '--name', 'tidea-mysql-test', '-e', 'MYSQL_ROOT_PASSWORD=x', '-e', 'MYSQL_DATABASE=shop', '-e', 'MYSQL_USER=me',
                        '-e', 'MYSQL_PASSWORD=p@ss', '-p', '127.0.0.1:%d:3306' % port, 'mysql:8.4'], check=True)
        d.write('log', b'see docker logs')
    else:
        return missing('MySQL or MariaDB')
    try:
        url = 'mysql://me:p%%40ss@127.0.0.1:%d/shop' % port
        if not wait(lambda: tools.mysql_query(url, 'SELECT 1'), 120):
            return check('%s starts' % name, False, tail(d.path('log')))
        database('mysql', name, url)
    finally:
        if stop:
            subprocess.run(stop, capture_output=True)


# ================================================================ a project on a server
def ssh_tests():
    sshd = program('sshd', '/usr/sbin')
    if not sshd or not shutil.which('sshfs') or not os.path.exists('/dev/fuse'):
        return missing('OpenSSH server with sshfs')
    keys_, server, bins, port = Dir(), Dir(), Dir(), free_port()
    for k in ('host', 'user'):
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', keys_.path(k)], check=True)
    sftp = program('sftp-server', '/usr/lib/openssh', os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sshd))), 'lib/openssh'))
    config = ['Port %d' % port, 'ListenAddress 127.0.0.1', 'HostKey ' + keys_.path('host'), 'AuthorizedKeysFile ' + keys_.path('user.pub'), 'StrictModes no',
              'UsePAM no', 'PidFile none', 'PasswordAuthentication no', 'KbdInteractiveAuthentication no', 'Subsystem sftp ' + sftp]
    for option, name in (('SshdSessionPath', 'sshd-session'), ('SshdAuthPath', 'sshd-auth')):          # an unpacked OpenSSH 10
        helper = os.path.join(os.path.dirname(sftp), name)
        if os.path.exists(helper) and not os.path.exists('/usr/lib/openssh/' + name):
            config.append('%s %s' % (option, helper))
    keys_.write('sshd', '\n'.join(config + ['']).encode())
    start([sshd, '-D', '-e', '-f', keys_.path('sshd')], keys_.path('log'))
    keys_.write('ssh', ('Host testserver\n  HostName 127.0.0.1\n  Port %d\n  User %s\n  IdentityFile %s\n  IdentitiesOnly yes\n  StrictHostKeyChecking no\n'
                        '  UserKnownHostsFile /dev/null\n  LogLevel ERROR\n' % (port, getpass.getuser(), keys_.path('user'))).encode())
    os.chmod(bins.write('ssh', ('#!/bin/sh\nexec %s -F %s "$@"\n' % (shutil.which('ssh'), keys_.path('ssh'))).encode()), 0o755)
    old = os.environ['PATH']
    os.environ['PATH'] = bins.root + os.pathsep + old
    server.write('a b.py', b'import os, sys\nprint("on", "SSH_CONNECTION" in os.environ, os.getcwd())\n')
    server.write('m.c', b'#include <stdio.h>\nint main(void) { printf("built in %s\\n", __FILE__); return 0; }\n')
    server.write('loop.py', b'import os, time\nopen("pid", "w").write(str(os.getpid()))\ntime.sleep(300)\n')
    first = Dir()
    a = make_app(first.root)
    mount = None

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        if not wait(lambda: subprocess.run(['ssh', '-o', 'BatchMode=yes', 'testserver', 'true'], capture_output=True).returncode == 0, 15):
            return check('OpenSSH: the server starts', False, tail(keys_.path('log')))
        a.open_remote_dialog()
        a.popups[-1].fields[0].edit.text = 'testserver:' + server.root
        a.popups[-1].fields[1].choice = 1                   # mounted with sshfs (copy_test is the other way)
        keys(a, 'Enter')
        check('OpenSSH: the project opens', pump(a, lambda: a.remote(), 40), (a.status_text, tail(keys_.path('log'))))
        if not a.remote():
            return None
        mount = a.project.root
        a.popups.clear()
        if not a.project.trusted:
            from tidea import trust
            trust.set_trust(a.project.root, True)
            a.project.trusted = True
        a.open_file(os.path.join(mount, 'a b.py'))
        a.action_run()
        check('OpenSSH: a program runs there', pump(a, lambda: 'on True ' + server.root in text(), 30), (a.status_text, text()))
        pump(a, lambda: not a.run_session.alive)
        a.open_file(os.path.join(mount, 'm.c'))
        a.action_run()
        check('OpenSSH: C is compiled there', pump(a, lambda: 'built in %s/m.c' % server.root in text(), 30), (text(), a.lists['Build']))
        pump(a, lambda: not a.run_session.alive)
        a.open_file(os.path.join(mount, 'loop.py'))
        a.action_run()
        pump(a, lambda: os.path.exists(server.path('pid')) and server.read('pid'), 30)
        pid = int(server.read('pid'))
        a.action_stop()

        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        check('OpenSSH: Stop ends it there', pump(a, gone, 15))
        server.write('app.log', b'first line\n')
        a.open_file(os.path.join(mount, 'app.log'))
        a.toggle_follow()
        log = a.buf

        def follow_wait(cond, secs=20):
            end = time.time() + secs
            while time.time() < end:
                a.process_queue()
                a._big_tick = 0
                a.periodic()
                if cond():
                    return True
                time.sleep(0.1)
            return False
        check('OpenSSH: a log on the server is followed', getattr(log, 'stream', None) and follow_wait(lambda: log.lines[0] == 'first line'),
              (a.status_text, [log.lines[i] for i in range(len(log.lines))]))
        with open(server.path('app.log'), 'ab') as f:
            f.write(b'2026-12-05 ERROR added on the server\n')
        check('OpenSSH: what is added there is shown at once', follow_wait(lambda: len(log.lines) == 3 and 'added on the server' in log.lines[1], 10) and log.row == 2,
              [log.lines[i] for i in range(len(log.lines))])
        a.close_tab(a.buffers.index(log))
        from tidea.javatools import java_bin, javac_cmd
        if java_bin() and shutil.which('jcmd'):
            server.write('Wait.java', b'public class Wait { public static void main(String[] a) throws Exception { System.out.println("up"); Thread.sleep(300000); } }\n')
            subprocess.run(javac_cmd() + ['-d', server.path('wcls'), server.path('Wait.java')], check=True)
            jproc = subprocess.Popen([java_bin(), '-cp', server.path('wcls'), 'Wait'], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
            try:
                jproc.stdout.readline()
                a.javamon.java_monitor(jproc.pid, 'Thread.print -l', 'threads')
                check('OpenSSH: the threads of a Java program on the server', pump(a, lambda: 'no deadlock' in a.status_text or 'did not' in a.status_text, 40) and
                      'no deadlock' in a.status_text and '"main"' in a.buf.lines[3] + ''.join(a.buf.lines[i] for i in range(min(60, len(a.buf.lines)))), a.status_text)
                a.close_tab(a.cur)
            finally:
                jproc.kill()
        copy_test(server)
        remote = Dir()
        remote.root = mount
        debug_in_container(a, remote, text)
        a.restart_services()
        debug_in_container(a, remote, text, ('java',))
        for name, source, row, cmd in (('serve.py', 'import time\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        time.sleep(0.02)\nloop()\n', 4, sys.executable),
                                       ('serve.js', 'let n = 0;\nsetInterval(() => {\n  n++;\n}, 20);\n', 2, shutil.which('node'))):
            if not cmd or (name.endswith('.py') and (not shutil.which('gdb') or not ptrace_allowed())):
                print('  skip  attaching to %s' % name)
                continue
            server.write(name, source.encode())
            proc = subprocess.Popen([cmd, server.path(name)], stdin=subprocess.DEVNULL)
            try:
                time.sleep(0.5)
                how = next((how for _, how in a.processes() if how['pid'] == proc.pid), None)
                a.breakpoints.clear()
                a.open_file(os.path.join(mount, name))
                a.toggle_breakpoint(row)
                a.attach_to(how)
                ok = pump(a, lambda: a.debug and a.debug.suspended, 40)
                check('OpenSSH: attached to %s' % name, ok and a.debug.location == (os.path.join(mount, name), row), (a.status_text, a.debug and a.debug.location))
                a.action_stop()
                check('OpenSSH: %s goes on' % name, pump(a, lambda: not a.debug.active, 20) and proc.poll() is None)
            finally:
                proc.kill()
                proc.wait()
    finally:
        a.stop_services()
        if a.project and mount:
            a.unmount_remote()
        if mount and os.path.ismount(mount):
            subprocess.run([shutil.which('fusermount3') or 'fusermount', '-u', '-z', mount])
        os.environ['PATH'] = old


def copy_test(server):
    """The same server without sshfs: the project is copied and kept in step over ssh."""
    first = Dir()
    b = make_app(first.root)

    def tick(cond, secs=20):
        end = time.time() + secs
        while time.time() < end:
            b._sync_time = 0
            b.process_queue()
            b.periodic()
            if cond():
                return True
            time.sleep(0.2)
        return False

    def text():
        return ''.join(t for line in b.run_console.snapshot() for _, t in line)
    try:
        b.open_remote_dialog()
        b.popups[-1].fields[0].edit.text = 'testserver:' + server.root
        keys(b, 'Enter')
        check('OpenSSH copy: the project is copied without sshfs', pump(b, lambda: b.remote() and b.remote().get('sync'), 60) and
              os.path.isfile(os.path.join(b.project.root, 'a b.py')), (b.status_text, b.project and b.project.root))
        if not b.remote():
            return
        from tidea import trust
        trust.set_trust(b.project.root, True)
        b.project.trusted = True
        buf = b.open_file(os.path.join(b.project.root, 'a b.py'))
        buf.lines.insert(0, '# edited in the copy')
        buf.touch()
        b.save_buffer(buf)
        check('OpenSSH copy: a saved file goes to the server', tick(lambda: server.read('a b.py').startswith(b'# edited in the copy')))
        time.sleep(1.1)
        server.write('from_server.txt', b'made there\n')
        check('OpenSSH copy: a file made there comes here', tick(lambda: os.path.isfile(os.path.join(b.project.root, 'from_server.txt'))))
        b.action_run()
        check('OpenSSH copy: the program runs on the server', pump(b, lambda: 'on True ' + server.root in text(), 30), (b.status_text, text()))
        pump(b, lambda: not b.run_session.alive)
        b.open_file(os.path.join(b.project.root, 'm.c'))
        b.action_run()
        check('OpenSSH copy: C is compiled and runs on the server', pump(b, lambda: 'built in %s/m.c' % server.root in text(), 40),
              (text(), b.lists['Build']))
        pump(b, lambda: not b.run_session.alive)
        from tidea.javatools import java_bin
        if java_bin() and shutil.which('java'):
            jv = os.path.join(b.project.root, 'Hello.java')
            with open(jv, 'w') as f:
                f.write('public class Hello { public static void main(String[] a) { System.out.println("java in " + System.getProperty("user.dir")); } }\n')
            b.open_file(jv)
            b.action_run()
            check('OpenSSH copy: Java built here runs on the server', pump(b, lambda: 'java in ' + server.root in text(), 90), (b.status_text, text()))
    finally:
        b.stop_services()


# ================================================================ Kubernetes (a kind cluster in Docker)
POD = """apiVersion: v1
kind: Pod
metadata:
  name: tidea-node
spec:
  containers:
  - name: app
    image: node:22-alpine
    command: ["sh", "-c", "echo pod-started; exec node --inspect=0.0.0.0:9229 -e 'let n = 0; setInterval(() => { n++; console.log(\\"tick\\", n) }, 1000)'"]
"""


def kubernetes_tests():
    kind, kubectl, docker = shutil.which('kind'), shutil.which('kubectl'), shutil.which('docker')
    if not (kind and kubectl and docker):
        return missing('kind, kubectl and Docker')
    cluster = 'tidea-test'
    r = subprocess.run([kind, 'create', 'cluster', '--name', cluster, '--wait', '180s'], capture_output=True, text=True)
    if r.returncode:
        return check('Kubernetes: the cluster starts', False, r.stderr[-1500:])
    d = Dir()
    a = make_app(d.root)

    def wait_ui(cond, secs=60):
        end = time.time() + secs
        while time.time() < end:
            a.process_queue()
            a._big_tick = a._cw_time = 0
            a.periodic()
            a.draw()
            if cond():
                return True
            time.sleep(0.2)
        return False

    def row(name):
        for i, (_, t) in enumerate(a.lists.get('Containers', [])):
            if t and t.get('name') == name:
                a.list_sel['Containers'] = i
                return t
        return None
    try:
        d.write('pod.yaml', POD.encode())
        r = subprocess.run([kubectl, 'apply', '-f', d.path('pod.yaml')], capture_output=True, text=True)
        ready = subprocess.run([kubectl, 'wait', '--for=condition=Ready', 'pod/tidea-node', '--timeout=240s'], capture_output=True, text=True)
        check('Kubernetes: the pod starts', r.returncode == 0 and ready.returncode == 0, (r.stderr, ready.stderr,
              subprocess.run([kubectl, 'describe', 'pod', 'tidea-node'], capture_output=True, text=True).stdout[-1200:]))
        a.toggle_containers()
        check('Kubernetes: the pod is listed', wait_ui(lambda: row('tidea-node') and row('tidea-node')['state'] == 'running'), editor_tests.screen_text(a)[-1500:])
        a.cw_logs(row('tidea-node'))
        b = a.buf
        check('Kubernetes: its logs', wait_ui(lambda: len(b.lines) > 2 and b.lines[0] == 'pod-started' and 'tick' in b.lines[len(b.lines) - 2]),
              [b.lines[i] for i in range(len(b.lines))])
        a.close_tab(a.cur)
        a.cw_terminal(row('tidea-node'))
        term = a.terminal
        time.sleep(1)
        term.write('echo in-pod-$((6*7))\r')
        check('Kubernetes: a terminal in the pod', wait_ui(lambda: any('in-pod-42' in ''.join(ch[0] for ch in line) for line in term.emu.lines), 30),
              [''.join(ch[0] for ch in line) for line in term.emu.lines][-5:])
        a.close_all_terminals()
        d.write('tick.js', b'// stand-in\n')
        a.cw_attach(row('tidea-node'), 'javascript', 9229)
        check('Kubernetes: the debugger connects through port forwarding', wait_ui(lambda: a.debug and a.debug.active and getattr(a.debug, 'state', '') != 'terminated', 60) and
              'Cannot attach' not in a.status_text, (a.status_text, a.run_console.snapshot()[-5:]))
        if a.debug and a.debug.active:
            a.debug.stop()
        a.show_bottom('Containers')                     # the debugger has shown its own window
        a.cw_command(row('tidea-node'), 'remove')
        check('Kubernetes: a pod is deleted', wait_ui(lambda: row('tidea-node') is None, 120), editor_tests.screen_text(a)[-800:])
    finally:
        a.stop_services()
        for b in list(a.buffers):
            a.close_tab(a.buffers.index(b), force=True)
        subprocess.run([kind, 'delete', 'cluster', '--name', cluster], capture_output=True)


def main():
    try:
        for title, fn in (('PostgreSQL', postgres_tests), ('MySQL and MariaDB', mysql_tests), ('A project on a server', ssh_tests), ('Kubernetes', kubernetes_tests)):
            print(title, flush=True)
            fn()
    finally:
        for p in STARTED:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in STARTED:
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        shutil.rmtree(HOME, ignore_errors=True)
    print('\n%s' % ('SERVER TESTS PASSED' if not editor_tests.FAILS else 'FAILED: %s' % ', '.join(editor_tests.FAILS)), flush=True)
    return 1 if editor_tests.FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
