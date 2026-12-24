"""Editor tests: values at the limits and files that hold something else than expected."""
import contextlib
import signal

from common import Buffer, Dir, check, json, keys, make_app, os, pump, random, re, screen_text, subprocess, sys, textfile, time

UNIX = os.name != 'nt'
WRONG = [None, 5, -1, 1.5, True, 'x', '', [], [None], [1], ['x'], [[1, 2]], [{}], {}, {'a': 1}, {'path': 5}, [{'path': 'a.py'}], [{'path': 5}],
         [{'path': 'a.py', 'line': 'x', 'row': 'x', 'col': [], 'top': {}, 'cond': 5, 'm': []}], [{'path': 'a\0b'}], [{'name': 'a'}], [{'name': 5}],
         [{'path': 'a.py', 'line': -7, 'row': 10 ** 12, 'col': -3, 'top': -5}]]


@contextlib.contextmanager
def at_most(seconds):
    """Ends what hangs (where there are such timers), so that a hang is a failed test and not a test run that never ends."""
    def stop(*_):
        raise TimeoutError('still not done after %s s' % seconds)
    if not hasattr(signal, 'SIGALRM'):
        yield
        return
    old = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def works(fn, seconds=60):
    """-> None, or what went wrong"""
    try:
        with at_most(seconds):
            fn()
    except Exception as e:  # noqa: BLE001
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        return '%s: %s at %s:%d' % (type(e).__name__, str(e)[:80], os.path.basename(tb.tb_frame.f_code.co_filename), tb.tb_lineno)


# ====================================================================== lines without a space
def long_word_tests():
    from tidea import spell
    slow = []
    for name, text in (('letters', 'x' * 20000), ('Russian letters', 'ш' * 20000), ('hex', '0a' * 10000), ('dots', 'x.' * 10000), ('slashes', '/' * 20000),
                       ('a path', 'a/' * 10000), ('backticks', '`' * 20000), ('at signs', 'a@' * 10000), ('pluses', 'a+' * 10000),
                       ('paths', 'foo a/b ' * 2500), ('dashes', '-' * 20000)):
        t = time.process_time()
        why = works(lambda: spell.words_of_line(text), 20)
        spell_time = time.process_time() - t
        if why or spell_time > 2:
            slow.append((name, why or round(spell_time, 1)))
    check('spelling: a line of 20000 characters without a space', not slow, slow)
    line = 'see https://a.bc/wrold, me.too@exmple.com, src/mian.py, C:\\Usres\\me, `cofde` and a mistkae+here'
    check('spelling: addresses, paths and code are left out', [w for _, _, w in spell.words_of_line(line)] == ['see', 'and', 'mistkae', 'here'],
          spell.words_of_line(line))
    check('spelling: only comments and strings', [w for _, _, w in spell.words_of_line('hello "big world" there # last word', [(6, 17), (24, 35)])] ==
          ['big', 'world', 'last', 'word'])
    d = Dir()
    d.write('long.txt', b'x' * 20000 + b'\nshort\n')
    a = make_app(d.root, ['long.txt'])
    t = time.process_time()
    why = works(lambda: (a.draw(), keys(a, 'z'), a.draw()), 30)
    check('a text file with one word of 20000 letters is drawn', not why and time.process_time() - t < 6, why or time.process_time() - t)


# ====================================================================== settings that hold something else
def wrong_settings_tests():
    from tidea import project, trust, updater
    from tidea.project import CONFIG_HOME, forget_json
    os.makedirs(CONFIG_HOME, exist_ok=True)

    def opened(d):
        forget_json()
        a = make_app(d.root, ['a.py'], trusted=False)
        screen_text(a)
        keys(a, 'x', 'Down')
        screen_text(a)
        a.save_workspace()
        return a

    def try_all(what, path, d, texts):
        bad = []
        for text in texts:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
            why = works(lambda: opened(d))
            if why:
                bad.append((text[:60], why))
        check(what, not bad, bad[:6])

    def mixed(names):
        """Each wrong value for all of the settings at once, then mixtures (one start of the IDE for each)."""
        rnd = random.Random(3)
        return [json.dumps(dict.fromkeys(names, v)) for v in WRONG] + [json.dumps({k: rnd.choice(WRONG) for k in names}) for _ in range(25)]
    whole = ['[]', 'null', '5', '"a"', '{', '', '[' * 100000, '[null]']
    d = Dir()
    d.write('a.py', b'x = 1\n' * 5)
    for n in ('settings.json', 'recent.json', 'trusted.json', 'keymap.json', 'templates.json', 'macros.json', 'assistants.json'):
        p = os.path.join(CONFIG_HOME, n)
        kept = open(p, 'rb').read() if os.path.exists(p) else None
        extra = ['{"en": 5}', '{"python": {"a": 1}}', '{"File > Save All": 5}'] if n != 'recent.json' else ['[5]', '["a\\u0000"]']
        if n == 'settings.json':
            extra = [json.dumps({k: v}) for k in updater.KINDS for v in (None, 5, 'x', [], {}, {'chat': 5})]
        try_all('settings: %s of any shape' % n, p, d, whole + extra)
        for f in (p, p + '.broken'):
            if os.path.exists(f):
                os.remove(f)
        if kept is not None:
            with open(p, 'wb') as f:
                f.write(kept)
        forget_json()
    cfg = d.path('.tidea/project.json')
    try_all('project.json of any shape', cfg, d, whole + mixed(project.CONFIG_KINDS))
    ws = d.path('.tidea/workspace.json')
    d.write('.tidea/project.json', b'{}')
    names = ('expanded', 'folders', 'files', 'recent', 'breakpoints', 'bookmarks', 'bp_props', 'soft_wrap', 'folds', 'active', 'project_w', 'bottom_h',
             'bottom_tab', 'show_project', 'bottom_visible', 'break_on_exceptions', 'bp_muted')
    try_all('workspace.json of any shape', ws, d, whole + mixed(names) +
            ['{"folds": {"a.py": 5}}', '{"folds": {"a.py": [[99, 100], [-1, 3], ["a", 1]]}}'])
    os.remove(ws)
    d.write('.tidea/project.json', b'{"lang": "python", "cflags": ["-O2"], "run_configs": [{"name": "good", "lang": "python", "file": "a.py", "args": 5}, 7]}')
    a = opened(d)
    a.project.save_config()
    saved = json.loads(d.read('.tidea/project.json').decode())
    check('project.json: what cannot be used stays in the file', saved.get('cflags') == ['-O2'] and [rc['name'] for rc in saved['run_configs']] == ['good'], saved)
    d.write('.tidea/project.json', b'{"lang": "python", "cflags": "-O2",}')
    a = opened(d)
    a.project.save_config()
    check('project.json with a mistake is kept when it is written', os.path.exists(cfg + '.broken') and d.read('.tidea/project.json.broken').endswith(b'"-O2",}'))
    project.save_json(trust.FILE, {d.root: 'false'})
    check('trust: only a real yes counts', trust.is_trusted(a.project) is None, trust.is_trusted(a.project))
    trust.set_trust(d.root, True)
    check('trust: a yes', trust.is_trusted(a.project) is True)


# ====================================================================== names of files
def file_name_tests():
    d = Dir()
    if sys.platform.startswith('linux'):
        name = os.fsdecode(b'bad\xff.py')
        for n in (name, 'other.py'):
            d.write(n, b'x\n')
        a = make_app(d.root, [name, 'other.py'])
        for b in a.buffers:
            b.move_to(0, 0)
            b.insert('z')
        why = works(lambda: keys(a, 'C-s'))
        check('a name that is no UTF-8: every file is saved', not why and d.read(name) == d.read('other.py') == b'zx\n', why or (d.read(name), d.read('other.py')))
        a.breakpoints = {d.path(name): {0: ''}}
        stopped = []
        a.stop_services = lambda: stopped.append(1)
        why = works(a.shutdown)
        check('a name that is no UTF-8: the IDE ends', not why and stopped == [1], why)
        b = make_app(d.root)
        check('a name that is no UTF-8: tabs and breakpoints come back', {x.path for x in b.buffers} == {d.path(name), d.path('other.py')} and
              b.breakpoints == {d.path(name): {0: ''}}, ([x.path for x in b.buffers], b.breakpoints))
        a = make_app(d.root)
        a.project.save_workspace = lambda data: 1 / 0
        a.stop_services = lambda: stopped.append(2)
        works(a.shutdown)
        check('services are stopped when the workspace cannot be saved', stopped[-1] == 2)
        d.write(name, b'print("ran")\n')
        a = make_app(d.root, [name])
        keys(a, 'S-F10')
        out = lambda: ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('a name that is no UTF-8: the program runs', pump(a, lambda: 'ran' in out(), 30), out()[-300:])
        a.stop_services()
    if UNIX:
        d = Dir()
        d.write('a.py', b'needle\n')
        os.mkfifo(d.path('pipe.py'))
        os.symlink(d.path('missing'), d.path('dangling.py'))
        os.symlink(d.root, d.path('loop'))
        a = make_app(d.root, ['a.py'])
        why = works(lambda: a.open_file(d.path('pipe.py')), 5)
        check('a pipe is not opened', not why and len(a.buffers) == 1 and 'not a regular file' in a.status_text, why or a.status_text)
        a.open_file('/dev/zero')
        check('a device is not opened', len(a.buffers) == 1)
        a.open_file(d.root)
        check('a folder is not opened', len(a.buffers) == 1)
        why = works(lambda: a._fip_search('needle', re.compile('needle'), None, '', 'plain text'), 5)
        check('find in files goes past a pipe', not why and len(a.lists['Find']) == 1, why or a.lists['Find'])
        files = [os.path.relpath(f, d.root) for f in a.project.walk_files()]
        check('files of the project: no pipes, no loops', sorted(f for f in files if not f.startswith('.')) == ['a.py', 'dangling.py'], files)
    d = Dir()
    for n in ('b/z.py', 'b/a.py', 'a.py', 'a/c.txt', 'node_modules/x.py', 'out/y.py', 'b/out/k.py', 'z.py', '.hidden/h.py'):
        d.write(n, b'')
    p = make_app(d.root).project
    found = [os.path.relpath(f, d.root).replace(os.sep, '/') for f in p.walk_files(None, ('.py',))]
    check('files of the project in order', found == ['a.py', 'z.py', '.hidden/h.py', 'b/a.py', 'b/z.py', 'b/out/k.py'], found)
    check('files of the project: a limit', len(p.walk_files(limit=3)) == 3)


# ====================================================================== input of programs
def big_paste_tests():
    if not UNIX:
        return
    from tidea import terminal
    from tidea.javatools import Console, RunSession

    class App:
        def wake(self):
            pass

        def post(self, fn):
            pass

    def session(cmd):
        t = terminal.TerminalSession(App(), '/', cmd=['sh', '-c', cmd])
        t.start(80, 24)
        end = time.time() + 20
        while time.time() < end and 'ready' not in shown(t):
            time.sleep(0.02)
        return t

    def shown(t):
        with t.lock:
            return '\n'.join(''.join(c[0] for c in line) for line in t.emu.main)

    def wait(cond, secs=20):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.02)
        return cond()
    if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:           # started in the background by a script: programs would ignore Ctrl+C
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    text = 'line of text\n' * 20000
    t = session('stty raw -echo; echo ready; sleep 60')
    why = works(lambda: t.write(text), 5)
    check('terminal: a paste into a program that does not read', not why, why)
    t.close()
    check('terminal: it ends all the same', wait(lambda: not t.alive))
    t = session('echo ready; sleep 60; echo after')
    t.write(text)
    wait(t.out.stuck, 5)
    t.write('\x03')
    check('terminal: Ctrl+C gets past a paste that is stuck', wait(lambda: not t.alive, 10) and 'after' not in shown(t))
    t.close()
    d = Dir()
    t = terminal.TerminalSession(App(), d.root, cmd=['sh', '-c', 'trap : INT; echo ready; sleep 60; echo next; while read x; do echo "$x" >> ran; done'])
    t.start(80, 24)
    wait(lambda: 'ready' in shown(t))
    t.write('pasted\n' * 20000)
    wait(t.out.stuck, 5)
    t.write('\x03')
    ok = wait(lambda: 'next' in shown(t), 10)
    t.write('typed\r')
    wait(lambda: os.path.exists(d.path('ran')) and 'typed' in d.read('ran').decode(), 10)
    check('terminal: … and nothing of the paste is left for the shell', ok and d.read('ran') == b'typed\n', (ok, os.path.exists(d.path('ran')) and d.read('ran')[:80]))
    t.close()
    data = ''.join('%d;' % i for i in range(40000))
    t = session('stty raw -echo; echo ready; head -c %d | cksum' % len(data))
    t.write(data[:100000])
    t.write(data[100000:])
    want = subprocess.run(['cksum'], input=data.encode(), stdout=subprocess.PIPE).stdout.decode().split()[0]
    check('terminal: all of a big paste arrives, in order', wait(lambda: want in shown(t)), (want, shown(t)[-200:]))
    t.close()
    t = session('echo ready; read x; echo "got $x"')
    t.write('a\udcffb\r')
    check('terminal: a character that is no text', wait(lambda: 'got a?b' in shown(t)), shown(t))
    t.close()
    c = Console()
    s = RunSession(App(), ['sh', '-c', 'sleep 60'], '/', c)
    s.start()
    why = works(lambda: s.send(text * 2), 5)
    check('a program: a paste it does not read', not why, why)
    s.stop()
    c = Console()
    s = RunSession(App(), ['cksum'], '/', c)
    s.start()
    s.send(data)
    s.close_stdin()
    out = lambda: ''.join(x for line in c.snapshot() for _, x in line)
    check('a program: its input ends after what was sent', wait(lambda: want in out()), out())


# ====================================================================== the terminal emulator
def terminal_sequence_tests():
    from tidea import terminal

    def text(e):
        return [''.join(c[0] for c in line).rstrip() for line in e.main]

    def fed(*parts, size=(20, 5)):
        e = terminal.TermEmu(*size)
        for p in parts:
            e.feed(p)
        return e
    bad = []
    for save, back in (('\x1b[s', '\x1b[u'), ('\x1b7', '\x1b8'), ('\x1b[?1048h', '\x1b[?1048l')):
        e = terminal.TermEmu(80, 40)
        e.feed('\x1b[40;80H' + save)
        e.resize(20, 5)
        why = works(lambda: e.feed(back + 'hello'))
        if why or not (e.row < 5 and e.col < 20):
            bad.append((back, why, e.row, e.col))
    check('terminal: the saved cursor after the window became smaller', not bad, bad)
    check('terminal: digits that are no digits', text(fed('\x1b[²mone\x1b[٣mtwo'))[0] == 'onetwo', text(fed('\x1b[²mone')))
    long = '\x1b]52;c;' + 'QUJD' * 5000 + '\x07'
    dcs = '\x1bPq' + '#0;2;0\n' * 2000 + '\x1b\\'
    tmux = '\x1bPtmux;\x1b\x1b]52;c;' + 'QUJD' * 3000 + '\x07\x1b\\'
    rnd, wrong = random.Random(5), []
    for name, seq in (('OSC', long), ('DCS', dcs), ('for tmux', tmux), ('APC', '\x1b_Gx=1;' + 'A' * 9000 + '\x1b\\'), ('title', '\x1b]0;a title\x07'),
                      ('ST', '\x1b]8;;http://a\x1b\\'), ('screen', '\x1bP\x1b]52;c;QUJD\x07\x1b\\')):
        data = 'before ' + seq + 'after'
        for step in (1, 4096, 16384, 0):
            parts, i = [], 0
            while i < len(data):
                n = step or rnd.randint(1, 5000)
                parts.append(data[i:i + n])
                i += n
            got = text(fed(*parts))
            if got[0] != 'before after' or any(got[1:]):
                wrong.append((name, step, got[:2]))
    check('terminal: long strings (clipboard, pictures) are never shown', not wrong, wrong[:3])
    check('terminal: a string that does not end stops at the next sequence', text(fed('a\x1b]0;no end\x1b[31mb'))[0] == 'ab')
    check('terminal: a cancelled string', text(fed('a\x1b]0;x\x18b'))[0] == 'ab')
    e, answers = fed('x'), []
    e.respond = answers.append
    e.feed('\x1bc\x1b[6n')
    check('terminal: questions are answered after a reset', answers == ['\x1b[1;1R'], answers)
    e = fed('\x1b[?7l' + 'a' * 19 + '日')
    check('terminal: a wide character at the edge stays on the screen', all(len(line) <= 20 for line in e.main), [len(x) for x in e.main])
    e = fed('e' + '\u0301' * 5000)
    check('terminal: marks without end on one letter', len(e.main[0][0][0]) < 20)
    if UNIX:
        class App:
            def wake(self):
                pass
        t = terminal.TerminalSession(App(), '/', cmd=['sh', '-c', 'echo one; sleep 0.5; echo two; sleep 0.5; echo three; sleep 5'])
        t.start(80, 24)
        real, failed = t.emu.feed, []

        def feed(s):
            if not failed:
                failed.append(s)
                raise IndexError('a sequence nobody thought of')
            real(s)
        t.emu.feed = feed
        end = time.time() + 10
        while time.time() < end and 'three' not in ''.join(text(t.emu)):
            time.sleep(0.02)
        check('terminal: an error in one piece does not stop the output', failed and 'three' in ''.join(text(t.emu)), text(t.emu)[:4])
        t.close()


def key_sequence_tests():
    from tidea.term import Decoder

    def decoded(s):
        d = Decoder()
        d.feed(s)
        return d.events(True)
    odd = ['\x1b[1114112u', '\x1b[99999999999u', '\x1b[3;5:1~', '\x1b[²u', '\x1b[27;5;1114112~', '\x1b[55296u', '\x1b[u', '\x1b[;5u', '\x1b[1;²A',
           '\x1b[%su' % ('9' * 5000), '\x1b[1;%sA' % ('9' * 5000), '\x1b[27;;~']
    bad = [(s[:20], why) for s in odd for why in [works(lambda: decoded(s))] if why]
    check('keys: sequences with impossible numbers', not bad, bad)
    check('keys: such a key is unknown', decoded('\x1b[1114112u') == decoded('\x1b[55296u') == ['Unknown'])
    check('keys: the usual ones', decoded('\x1b[3;5~\x1b[3;5:1~\x1b[97;5u\x1b[27;6;83~\x1b[1;2A\x1b[13;2u') == ['C-Del', 'C-Del', 'C-a', 'C-S-s', 'S-Up', 'S-Enter'],
          decoded('\x1b[3;5~\x1b[3;5:1~\x1b[97;5u\x1b[27;6;83~\x1b[1;2A\x1b[13;2u'))


# ====================================================================== the debugger and a busy program
def busy_debug_tests():
    d = Dir()
    d.write('busy.py', b'import re\nprint("go", flush=True)\nre.match("(a+)+$", "a" * 40 + "b")\ny = 2\nprint(y)\n')
    a = make_app(d.root, ['busy.py'])
    keys(a, 'S-F9')
    out = lambda: ''.join(t for line in a.run_console.snapshot() for _, t in line)
    ok = pump(a, lambda: a.debug and a.debug.state == 'running' and 'go' in out(), 40)
    time.sleep(0.3)
    a.buf.move_to(3, 0)
    took = {}
    for name, do in (('a breakpoint', a.toggle_breakpoint), ('no breakpoint', a.toggle_breakpoint), ('pause', a.debug.pause), ('stop', a.action_stop)):
        t = time.time()
        do()
        took[name] = round(time.time() - t, 2)
    check('debugger: a Python program busy in C code does not stop the IDE', ok and max(took.values()) < 1.5, (ok, took, out()[-200:]))
    check('debugger: the busy program ends', pump(a, lambda: not a.debug or not a.debug.active, 20))
    d.write('early.py', b'x = 1\ny = 2\nz = 3\nprint("done", z)\n')
    a.open_file(d.path('early.py'))
    keys(a, 'S-F9')
    a.buf.move_to(2, 0)
    t = time.time()
    a.toggle_breakpoint()                   # the program has not connected yet
    took = time.time() - t
    ok = pump(a, lambda: a.debug and a.debug.suspended and a.debug.location, 40)
    check('debugger: a breakpoint set while the program starts', took < 1.5 and ok and a.debug.location[1] == 2, (took, a.debug and a.debug.location))
    if a.debug:
        a.debug_command('resume')
        pump(a, lambda: not a.debug or not a.debug.active, 20)
    if sys.platform.startswith('linux'):
        name = os.fsdecode(b'odd\xff.py')
        d.write(name, 'x = 1\nprint("done", x, "é日")\n'.encode())
        a.open_file(d.path(name))
        a.breakpoints = {d.path(name): {1: ''}}
        keys(a, 'S-F9')
        ok = pump(a, lambda: a.debug and a.debug.suspended and a.debug.location, 40)
        check('debugger: a file whose name is no UTF-8', ok and a.debug.location[:2] == (d.path(name), 1), (a.debug and a.debug.location, out()[-300:]))
        if ok:
            a.debug_command('resume')
        check('… and it runs to its end', pump(a, lambda: 'done 1 é日' in out(), 20), out()[-300:])
    a.stop_services()


# ====================================================================== regular expressions
def regex_limit_tests():
    from tidea import util
    evil = {'(a+)+$': True, r'(\w+\s*)*x': True, r'(\w+,)*': False, '(.*,)*x': True, '((a+))+': True, 'a+b+': False, r'(\w+\s+)*y': False, '(ab)*': False,
            '(a+)?': False, '[(': False, '': False}
    got = {p: util.endless(p) for p in evil}
    check('regex: which can take for ever', got == evil, {p: v for p, v in got.items() if v != evil[p]})
    odd = ['a{99999999999}', '(' * 3000, '(', '[', '*', '\\', '(?P<n>a)(?P<n>b)']
    bad = []
    for p in odd:
        try:
            util.user_regex(p)
        except re.error:
            continue
        except Exception as e:  # noqa: BLE001
            bad.append((p[:20], type(e).__name__))
    check('regex: every mistake is a re.error', not bad, bad)
    d = Dir()
    d.write('a.py', b'y = ' + b'a' * 40 + b'b\nab ab\n')
    a = make_app(d.root, ['a.py'])

    def search(pattern, repl=None):
        keys(a, 'Esc', 'C-r' if repl is not None else 'C-f')
        fb = a.findbar
        fb.regex, fb.find.text, fb.key_cache = True, pattern, None
        if repl is not None:
            fb.repl.text = repl
        a.draw()
        return fb
    why = works(lambda: search('(a+)+$'), 30)
    fb = a.findbar
    check('regex: a search that would never end is given up', not why and not fb.matches and 'Bad regex' in fb.error, why or fb.error)
    t = time.process_time()
    why = works(lambda: (setattr(a, 'focus', 'editor'), keys(a, 'z', 'z'), a.draw()), 30)
    check('regex: it is not tried again at every key', not why and time.process_time() - t < 1.5, why or time.process_time() - t)
    fb = search('b')
    check('regex: the next search works', len(fb.matches) == 3 and not fb.error, (fb.matches, fb.error))
    check('regex: a mistake is shown', all(not works(lambda: search(p)) and 'Bad regex' in a.findbar.error for p in odd))
    before = list(a.buf.lines)
    bad = [(r, why) for r in ('\\9', '\\g<no>', '\\') for why in [works(lambda: (search('(a)b', r), a.replace_current(), a.replace_all()))] if why or a.buf.lines != before]
    check('replace: a group that is not there changes nothing', not bad and 'Bad regex' in a.status_text, bad or a.status_text)
    search('(a)b', '\\1c')
    a.replace_all()
    check('replace: all', a.buf.lines[1] == 'ac ac', a.buf.lines[:2])
    a.buf.undo()
    check('replace: undone in one step', a.buf.lines == before)
    keys(a, 'Esc', 'Esc')
    a.find_in_files()
    dialog = a.popups[-1]
    vals = [f.value for f in dialog.fields]
    vals[0], vals[-1] = '(a+)+$', 'regular expression'
    res = []
    why = works(lambda: res.append(dialog.on_ok(vals)), 30)
    check('find in files: a search that would never end', not why and 'Bad regular expression' in str(res[0]), why or res)
    from tidea.bigfile import compile_query
    try:
        compile_query('(a+)+$', regex=True)
        refused = False
    except re.error:
        refused = True
    check('big files: such a search is not begun in a thread', refused and compile_query(r'\w+\s', regex=True))
    a.popups.clear()
    a.buf.move_to(0, 0)
    a.goto_line()
    why = works(lambda: (a.popups[-1].on_ok(['9' * 5000]), a.draw()))
    check('go to line: a number of 5000 digits', not why and a.buf.row == len(a.buf.lines) - 1, why or a.buf.row)


# ====================================================================== characters
def width_tests():
    from tidea import screen, util
    want = {'❤️': 1, '👩‍👩‍👧': 6, 'a\u200bb': 2, 'กี่': 1, 'и\u0306': 1, '\u1112\u1161\u11ab': 2, '日本': 4, 'привет': 6, '': 0, 'a\ufeffb': 2, '\u202e': 0, '½': 1}
    got = {s: util.swidth(s) for s in want}
    check('width of characters as in terminals', got == want, {s: (got[s], want[s]) for s in want if got[s] != want[s]})
    d = Dir()
    d.write('c.txt', ('A\x9b2J\x9d0;TITLE\x9c \x7f \x85B\u2028C\n1\n' + 'и\u0306 กี่ ❤️ \u202eabc\n').encode('utf-8'))
    a = make_app(d.root, ['c.txt'])
    text, out = screen_text(a), []
    s = a.screen
    s.write, s.prev = out.append, None
    screen.Screen.flush(s)
    raw = b''.join(out).decode('utf-8')
    check('a file cannot give commands to the terminal', not re.search('[\x7f-\x9f\u2028\u202e]', raw), sorted({hex(ord(c)) for c in raw if '\x7f' <= c <= '\x9f'}))
    check('marks are drawn with their letter', 'и\u0306' in text and 'กี่' in text and 'и\u0306' in raw, text[:300])
    row = next(r for r in s.cells if any(c[0] == 'и\u0306' for c in r))
    x = next(i for i, c in enumerate(row) if c[0] == 'и\u0306')
    check('letters after a mark stand in their place', ''.join(c[0] for c in row[x:x + 9]) == 'и\u0306 กี่ ❤ abc', ''.join(c[0] for c in row[x:x + 9]))
    s.clear()
    s.put(0, 0, 'e' + '\u0301' * 100, s.blank[1])
    check('marks without end on one letter', len(s.cells[0][0][0]) < 20)
    s.put(1, 0, '\u0301x', s.blank[1])
    s.put(2, 3, 'abcde\u0301f', s.blank[1], 5)
    check('a mark at the start and at the edge', s.cells[1][0][0] == 'x' and s.cells[2][7][0] == 'e\u0301' and s.cells[2][8][0] == ' ', s.cells[2][3:9])


# ====================================================================== files
def odd_file_tests():
    d = Dir()
    bad = []
    rnd = random.Random(11)
    for _ in range(3000):
        raw = bytes(rnd.choice([0xef, 0xbb, 0xbf, 10, 13, 65, 0xe9, 0xd0, 0x9f, 0x81, 0x9b, 0xc3, 0xa9, 0xff]) for _ in range(rnd.randint(0, 12)))
        raw = (textfile.BOM if rnd.random() < 0.5 else b'') + raw
        text, fmt = textfile.parse(raw)
        if fmt.encode(text.split('\n'))[0] != raw:
            bad.append(raw)
    check('a byte order mark before text that is no UTF-8 is kept', not bad, bad[:3])
    d.write('b.txt', textfile.BOM + b'caf\xe9 line\nx\n')
    a = make_app(d.root, ['b.txt'])
    a.buf.move_to(1, 0)
    keys(a, 'z', 'C-s')
    check('… also when it is saved', d.read('b.txt') == textfile.BOM + b'caf\xe9 line\nzx\n', d.read('b.txt'))
    a.buf.format.encoding, a.buf.format.bom = 'windows-1252', False         # as File Encoding > Convert to does
    check('converted to another encoding: no mark', a.buf.encode()[0].startswith(b'caf'))
    bad = []
    for text, want in (('indent_size = ²', None), ('indent_size = ' + '9' * 5000, ' ' * 16), ('tab_width = ²\nindent_size = tab\nindent_style = space', None),
                       ('indent_size = 3', '   '), ('indent_size = -1', None), ('indent_size = 0', None), ('indent_style = tab', '\t'),
                       ('indent_size = tab\ntab_width = 2\nindent_style = space', '  ')):
        e = Dir()
        e.write('.editorconfig', ('root = true\n[*.py]\n' + text + '\n').encode())
        e.write('a.py', b'x\n')
        why = works(lambda: Buffer.load(e.path('a.py')).indent)
        got = None if why else Buffer.load(e.path('a.py')).indent
        if why or got != (want or '    '):
            bad.append((text[:30], why or got))
    from tidea import editorconfig
    for glob in ('{1..%s}' % ('9' * 5000), '{-3..3}', '{²..³}'):
        why = works(lambda: editorconfig.parse('[%s]\na = b' % glob))
        if why:
            bad.append((glob[:20], why))
    check('.editorconfig: numbers that are none', not bad, bad)
    cell = {'cell_type': 'code', 'source': ['x'], 'metadata': {}, 'outputs': [], 'execution_count': None}
    base = {'cells': [cell], 'metadata': {}, 'nbformat': 4, 'nbformat_minor': 5}
    shapes = [None, [], {}, dict(base, cells=None), dict(base, cells=[1]), dict(base, metadata=5), dict(base, metadata={'kernelspec': 'x'}),
              dict(base, metadata={'kernelspec': {'language': 5}, 'language_info': []}), dict(base, metadata=None)]
    shapes += [dict(base, cells=[dict(cell, **{k: v})]) for k in cell for v in (None, 5, 'x', [1], [None], {}, [{}], [{'output_type': 5}])]
    shapes += [dict(base, cells=[dict(cell, outputs=[dict({'output_type': t}, **{k: v})])]) for t in ('stream', 'error', 'display_data') for k in
               ('text', 'traceback', 'data', 'name', 'ename') for v in (None, 5, 'x', [1], {}, {'text/plain': 5}, {'image/png': 'a'}, {'image/png': [1]}, {'text/html': {}})]
    bad = []
    x = make_app(d.root)
    for i, raw in enumerate([json.dumps(s).encode() for s in shapes] + [b'[' * 100000, b'\xff{}', b'{']):
        n = 'n%d.ipynb' % i
        d.write(n, raw)

        def use():
            x.open_file(d.path(n))
            assert x.buf.path == d.path(n), x.status_text
            for k in ('Down', 'z', 'C-End', 'Enter', 'C-s'):
                keys(x, k)
                x.draw()
        why = works(use)
        if why:
            bad.append((raw[:120], why))
        del x.buffers[:], x.popups[:]
        x.cur = -1
    check('notebooks of any shape open, are edited and saved', not bad, (len(bad), bad[:4]))
    d.write('half.ipynb', json.dumps(dict(base, cells=[dict(cell, source=['x = "\ud83d"'])])).encode())
    a = make_app(d.root, ['half.ipynb'])
    a.buf.move_to(len(a.buf.lines) - 1, 0)
    why = works(lambda: keys(a, 'z', 'C-s'))
    check('a notebook with half of a character is saved', not why and not a.buf.modified and b'\\ud83d' in d.read('half.ipynb') and b'z' in d.read('half.ipynb'),
          why or d.read('half.ipynb'))
    from tidea import logtable
    d.write('l.jsonl', b'{"level": "info", "msg": "a"}\n' * 3)
    table = type('T', (), {'level': 'level'})
    got = [works(lambda: logtable.severity(json.dumps({'level': v}), table)) for v in ('²', '9' * 5000, '-', 5)]
    check('logs: levels that are no numbers', not any(got) and logtable.severity('{"level": "503"}', table) == 'error' and
          logtable.severity('{"level": 404}', table) == 'warn', got)


def vim_number_tests():
    d = Dir()
    d.write('a.py', b'one\ntwo\nthree\nfour\n')
    a = make_app(d.root, ['a.py'])
    if not a.view_opt('vim', False):
        a.toggle_vim()
    try:
        keys(a, 'g', 'g')
        why = works(lambda: keys(a, '²', 'Esc', 'd', '²', 'Esc', '3', '²', 'Esc'))
        check('Vim: the key ² is no number', not why and a.buf.lines[:4] == ['one', 'two', 'three', 'four'], why or a.buf.lines)
        bad = []
        for cmd in (':' + '9' * 5000, ':+' + '9' * 5000, ':٣', ':²', ':1,' + '9' * 5000 + 'p', ':s/o/\\²/', ':%s/(a+)+$/x/', '/(a+)+$'):
            why = works(lambda: (keys(a, *cmd), keys(a, 'Enter'), a.draw(), keys(a, 'Esc')), 20)
            if why or not 0 <= a.buf.row < len(a.buf.lines):
                bad.append((cmd[:12], why))
        check('Vim: commands with impossible numbers', not bad, bad)
        keys(a, 'g', 'g', '2', 'j')
        check('Vim: a number before a command', a.buf.row == 2, a.buf.row)
    finally:
        a.toggle_vim()


SUITES = [
    ('limits', 'Lines without a space', long_word_tests),
    ('limits', 'Settings that hold something else', wrong_settings_tests),
    ('limits', 'Odd names and pipes', file_name_tests),
    ('limits', 'Big pastes', big_paste_tests),
    ('limits', 'Sequences in the terminal', terminal_sequence_tests),
    ('limits', 'Sequences of keys', key_sequence_tests),
    ('limits', 'A busy program in the debugger', busy_debug_tests),
    ('limits', 'Regular expressions that never end', regex_limit_tests),
    ('limits', 'Marks and wide characters', width_tests),
    ('limits', 'Odd files', odd_file_tests),
    ('limits', 'Numbers in Vim commands', vim_number_tests),
]
