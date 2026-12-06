#!/usr/bin/env python3
"""Runs every menu command on different files and window sizes, types into the dialogs that open, and closes them.
Any exception fails the test, also the ones the IDE would only write to its error log. Run: python3 tests/menu_tests.py"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import traceback

TEMP = tempfile.mkdtemp(prefix='tidea-menus-')
os.environ.update(GH_CONFIG_DIR=os.path.join(TEMP, 'gh'), GIT_CONFIG_GLOBAL=os.devnull)
for name in ('DISPLAY', 'WAYLAND_DISPLAY'):           # no windows, no system clipboard
    os.environ.pop(name, None)

import harness  # noqa: E402
from tidea.bigfile import UserMessage  # noqa: E402
from tidea import views  # noqa: E402

views.new_window = lambda argv, title, env=None: None  # Open in a New Window: no real terminal window (tmux, macOS Terminal)

# leaves the IDE, talks to the network or starts an interactive program
SKIP = re.compile(r'Exit|Claude|OpenCode|✦|Update|Push|Pull|GitHub|Remote|Settings Repository|Maven Central|Open Project|New Project|Clone', re.I)
FILES = {
    'src/Main.java': b'public class Main {\n  int f(int a) { return a; }\n  public static void main(String[] args) { System.out.println(new Main().f(1)); }\n}\n',
    'a.py': b'import os\ndef f(a):\n    return a\nprint(f(1))\n', 'j.json': b'{"a": 1}\n', 'empty.txt': b'',
    'x.asm': b'global main\nsection .text\nmain:\n    mov eax, 0\n    ret\n',
}


def main():
    root = os.path.join(TEMP, 'project')
    os.makedirs(os.path.join(root, 'src'))
    for name, data in FILES.items():
        with open(os.path.join(root, *name.split('/')), 'wb') as f:
            f.write(data)
    with open(os.path.join(root, 'big.log'), 'wb') as f:        # over 8 MB: the read-only view
        f.write(b''.join(b'2026-12-05 10:00:%02d %s request %d\n' % (i % 60, b'ERROR' if i % 50 == 0 else b'INFO', i) for i in range(300000)))
    if shutil.which('git'):
        for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'one']):
            subprocess.run(['git'] + args, cwd=root, capture_output=True)
    errors = {}
    where = ['']

    def log(*args):
        lines = traceback.format_exc().strip().split('\n')
        errors.setdefault(lines[-1] + '  ' + (lines[-3].strip() if len(lines) > 3 else ''), where[0])
    threading.excepthook = lambda x: errors.setdefault('thread: %r' % x.exc_value, where[0])
    a = harness.make_app(root, list(FILES), services=True)
    a.log_error = log

    def step():
        a.process_queue()
        a.periodic()
        a.completion_tick()
        a.draw()

    def run(fn, *args):
        try:
            fn(*args)
        except UserMessage:                  # the IDE shows it in the status bar
            pass
        except Exception:  # noqa: BLE001
            log()
    end = time.time() + 60
    while time.time() < end and a.intel and not (a.intel.loaded or a.intel.helper.error):
        run(step)
        time.sleep(0.05)
    count = 0
    for size, names in (((40, 140), ['src/Main.java', 'a.py', 'x.asm', 'big.log', None]), ((12, 50), ['j.json', 'empty.txt']), ((24, 80), ['src/Main.java'])):
        a.term.h, a.term.w = size
        for name in names:
            for title, items in a.menus_base():
                for item in items:
                    if not item or SKIP.search(item[0]):
                        continue
                    where[0] = '%s > %s, %s, window %dx%d' % (title, item[0], name or 'no file', size[1], size[0])
                    a.popups, a.quit, a.focus, a.view_mode = [], False, 'editor', None
                    kept = a.buffers
                    if name is None:
                        a.buffers, a.cur = [], -1
                    else:
                        run(a.open_file, os.path.join(root, *name.split('/')))
                    count += 1
                    run(item[2])
                    run(step)
                    while name == 'big.log' and a.buf is not None and getattr(a.buf, 'loading', 1) < 1:
                        time.sleep(0.02)
                    for k in ('Down', 'x', 'Backspace', 'Tab', 'Up'):
                        if a.popups:
                            run(a.handle_key, k)
                            run(a.draw)
                    for _ in range(6):
                        if a.popups:
                            run(a.handle_key, 'Esc')
                    if a.popups:
                        errors.setdefault('Esc does not close %s' % type(a.popups[-1]).__name__, where[0])
                        a.popups = []
                    run(step)
                    if name is None:
                        a.buffers, a.cur = kept, 0
                    if a.run_session and a.run_session.alive:
                        run(a.action_stop)
    for error, place in errors.items():
        print('  FAIL  %s\n        %s' % (place, error))
    print('%d commands run, %s' % (count, 'MENU TESTS PASSED' if not errors else '%d errors' % len(errors)), flush=True)
    a.stop_services()
    shutil.rmtree(TEMP, ignore_errors=True)
    shutil.rmtree(harness.HOME, ignore_errors=True)
    os._exit(1 if errors else 0)


if __name__ == '__main__':
    main()
