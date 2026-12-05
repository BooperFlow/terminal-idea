#!/usr/bin/env python3
"""Editor tests: saving, encodings, conflicts with other programs, undo, carets, recovery — in a real App without a terminal.
Run: python3 tests/editor_tests.py   (tests/run_tests.py runs it too)"""
import json
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import traceback

import faulthandler
faulthandler.enable()                   # a crash in C code (ctypes, COM) shows where it was

from harness import HOME, keys, make_app, screen_text, typed

import translation_tests

from tidea import textfile
from tidea.buffer import Buffer

FAILS = []


def check(name, cond, info=''):
    print(('  ok    ' if cond else '  FAIL  ') + name + ('   ' + repr(info) if info != '' and not cond else ''))
    if not cond:
        FAILS.append(name)


def build_text(a):
    """What the Build window shows."""
    c = getattr(a, 'build_console', None)
    return ''.join(t for line in c.snapshot() for _, t in line) if c else ''


class Dir:
    """A temporary project folder."""

    def __init__(self, **files):
        self.root = os.path.realpath(tempfile.mkdtemp(dir=HOME))

    def path(self, name):
        return os.path.join(self.root, *name.split('/'))

    def write(self, name, data):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def read(self, name):
        with open(self.path(name), 'rb') as f:
            return f.read()


def press(app, label):
    """Press a button of the top dialog."""
    d = app.popups.pop()
    next(fn for text, fn in d.buttons if text.startswith(label))()


def idle(app):
    """The user has not touched the keyboard for a minute."""
    app.last_activity = time.time() - 60
    app._last_autosave_check = app._last_recovery = 0
    app.autosave_tick()


# ================================================================ files on disk
def format_tests():
    d = Dir()
    cases = {'utf-8': 'Привет\n'.encode(), 'windows-1251': 'Привет, мир\r\n'.encode('cp1251'), 'latin': 'caf\xe9 stra\xdfe\n'.encode('cp1252'),
             'BOM': b'\xef\xbb\xbfhi\n', 'empty': b'', 'only a BOM': b'\xef\xbb\xbf', 'no newline at the end': b'a\nb', 'CR only': b'a\rb\r',
             'mixed endings': b'a\r\nb\nc\rd', 'blank lines': b'\n\r\n\n\n', 'undefined bytes': bytes(range(1, 256))}
    for name, data in cases.items():
        b = Buffer.load(d.write('f.txt', data))
        b.touch()
        b.save()
        check('unchanged bytes: ' + name, d.read('f.txt') == data, d.read('f.txt'))
    rnd = random.Random(1)
    bad = None
    for _ in range(1500):
        data = bytes(rnd.choice([10, 13, 13, 10, 32, 65, 0xd0, 0x9f, 0xe9, 0xef, 0xbb, 0xbf, rnd.randrange(1, 256)]) for _ in range(rnd.randrange(0, 30)))
        text, fmt = textfile.parse(data)
        if fmt.encode(text.split('\n'))[0] != data:
            bad = data
    check('unchanged bytes: random files', bad is None, bad)
    check('Russian and western text are told apart', textfile.decode_bytes('Класс'.encode('cp1251')) == ('Класс', 'windows-1251')
          and textfile.decode_bytes(b'caf\xe9') == ('caf\xe9', 'windows-1252'))

    b = Buffer.load(d.write('m.txt', b'a\r\nb\nc\r\nd\n'))
    b.lines[1:2] = ['b2', 'new']
    b.changed(1)
    b.save()
    check('mixed endings: untouched lines keep theirs', d.read('m.txt').startswith(b'a\r\nb2') and d.read('m.txt').endswith(b'c\r\nd\n'), d.read('m.txt'))
    b = Buffer.load(d.write('m.txt', b'a\r\nb\nc'))
    b.set_text('')
    b.save()
    check('mixed endings: deleting everything', d.read('m.txt') == b'', d.read('m.txt'))

    b = Buffer.load(d.write('r.txt', 'Мир\n'.encode('cp1251')))
    b.lines[0] += ' → 日本'
    b.changed(0)
    b.save()
    check('characters the encoding cannot store: saved as UTF-8', d.read('r.txt') == 'Мир → 日本\n'.encode() and b.encoding == 'utf-8')
    b = Buffer.load(d.write('crlf.txt', b'a\r\nb\r\n'))
    d.write('crlf.txt', b'a\nb\n')
    b.reload()
    b.touch()
    b.save()
    check('reload takes over the new line endings', d.read('crlf.txt') == b'a\nb\n', d.read('crlf.txt'))

    if os.name != 'nt':
        p = d.write('x.sh', b'#!/bin/sh\n')
        os.chmod(p, 0o755)
        b = Buffer.load(p)
        b.touch()
        b.save()
        check('file mode is kept', stat.S_IMODE(os.stat(p).st_mode) == 0o755)
        os.link(p, d.path('hard.sh'))
        os.symlink(p, d.path('soft.sh'))
        b = Buffer.load(d.path('soft.sh'))
        b.lines[0] = 'new'
        b.changed(0)
        b.save()
        check('hard and symbolic links survive', d.read('hard.sh') == b'new\n' and os.path.islink(d.path('soft.sh')), d.read('hard.sh'))
        if os.getuid():
            os.chmod(p, 0o444)
            b.lines[0] = 'x'
            b.changed(0)
            try:
                b.save()
                ok = False
            except PermissionError:
                ok = True
            check('read-only files are refused', ok and b.modified and d.read('x.sh') == b'new\n')
            os.mkdir(d.path('ro'))
            p = d.write('ro/f.txt', b'1')
            os.chmod(d.path('ro'), 0o555)
            b = Buffer.load(p)
            b.lines[0] = '2'
            b.changed(0)
            b.save()
            os.chmod(d.path('ro'), 0o755)
            check('writable file in a read-only folder', d.read('ro/f.txt') == b'2')
    check('no temporary files are left', not [f for f in os.listdir(d.root) if 'tidea-tmp' in f])


def conflict_tests():
    d = Dir()
    d.write('a.txt', b'one\n')
    a = make_app(d.root, ['a.txt'])
    b = a.buf
    check('the editor shows the file', 'one' in screen_text(a))
    typed(a, 'X')
    idle(a)
    check('autosave saves edits', d.read('a.txt') == b'Xone\n' and not b.modified)

    typed(a, 'Y')
    d.write('a.txt', b'other program\n')
    idle(a)                                     # before the change was noticed
    check('autosave does not overwrite another program', d.read('a.txt') == b'other program\n' and b.modified and b.conflict)
    check('autosave opens no dialog while you type', not a.popups)
    check('the edits are in the recovery file', b.path and os.path.exists(a._recovery_file(b.path)))
    check('the status bar shows the conflict', 'changed on disk' in screen_text(a))
    a.focus_lost()
    check('losing the focus does not overwrite either', d.read('a.txt') == b'other program\n')
    keys(a, 'C-s')
    keys_before = len(a.popups)
    a.save_all()
    check('Ctrl+S asks once', keys_before == 1 and len(a.popups) == 1 and 'changed on disk' in screen_text(a), a.popups)
    press(a, 'Keep')
    check('keep my edits', d.read('a.txt') == b'XYone\n' and not b.modified and not b.conflict, d.read('a.txt'))
    check('the overwritten version is in Local History', any(a.history.read(s) == 'other program\n' for s in a.history.list(b.path)))

    typed(a, 'Z')
    d.write('a.txt', b'theirs\n')
    os.utime(b.path, (1, 1))
    a.check_external_changes()
    check('a change on disk keeps unsaved edits', b.conflict and b.lines[0] == 'XYZone')
    keys(a, 'C-s')
    press(a, 'Show')
    check('difference with the disk', 'theirs' in screen_text(a))
    a.popups.clear()
    a.save_all()
    press(a, 'Load')
    check('load from disk', b.lines == ['theirs', ''] and not b.modified and not b.conflict)
    b.undo()
    check('undo brings the edits back', b.lines[0] == 'XYZone' and b.modified)
    b.redo()
    d.write('a.txt', b'theirs 2\n')
    os.utime(b.path, (2, 2))
    a.check_external_changes()
    check('an unedited file follows the disk', b.lines[0] == 'theirs 2' and not b.modified, b.lines)
    version = b.version
    os.utime(b.path, (3, 3))
    a.check_external_changes()
    check('touching a file does not reload it', b.version == version)
    typed(a, 'Q')
    d.write('a.txt', b'Qtheirs 2\n' if b.lines[0].startswith('Q') else ('\n'.join(b.lines)).encode())
    check('the same change on disk is no conflict', a.save_buffer(b) and not a.popups)
    typed(a, 'W')
    os.remove(b.path)
    check('a deleted file is written again', a.save_buffer(b) and os.path.exists(b.path))

    typed(a, 'V')
    d.write('a.txt', b'again\n')
    n = len(a.buffers)
    a.close_tab(a.cur)
    press(a, 'Save')
    check('closing a tab: not closed when it cannot be saved', len(a.buffers) == n and d.read('a.txt') == b'again\n')
    a.popups.clear()
    a.action_exit()
    press(a, 'Save All')
    check('exit: stays open when a file cannot be saved', not a.quit)
    a.popups.clear()
    root = a.project.root
    a.open_project(tempfile.mkdtemp(dir=HOME))
    check('another project: not opened over unsaved edits', a.project.root == root and a.buffers[:1] == [b])
    a.popups.clear()
    a.close_tab(a.cur)
    press(a, "Don't")
    check("closing a tab: Don't Save", b not in a.buffers and not os.path.exists(a._recovery_file(b.path)))


def recovery_tests():
    d = Dir()
    a_txt, gone, ru = d.write('a.txt', b'old'), d.path('sub/gone.txt'), d.write('ru.txt', 'Мир\r\n'.encode('cp1251'))
    a = make_app(d.root)
    os.makedirs(a._recovery_dir(), exist_ok=True)
    for p, text in ((a_txt, 'edited'), (gone, 'precious'), (ru, 'Мир\nи труд')):
        with open(a._recovery_file(p), 'w') as f:
            json.dump({'path': p, 'time': 0, 'text': text}, f)
    with open(os.path.join(a._recovery_dir(), 'broken.json'), 'w') as f:
        f.write('{"path')
    a.check_recovery()
    check('recovery is offered', len(a.popups) == 1)
    press(a, 'Recover')
    texts = {b.name: b.text() for b in a.buffers}
    check('recovered: edited, deleted and windows-1251 files', texts == {'a.txt': 'edited', 'gone.txt': 'precious', 'ru.txt': 'Мир\nи труд'}, texts)
    a.save_all()
    check('recovered files are saved in their format', d.read('ru.txt') == 'Мир\r\nи труд'.encode('cp1251') and d.read('sub/gone.txt') == b'precious')
    a.check_recovery()
    check('nothing left to recover', not a.popups, a.popups)


def project_edit_tests():
    """Edits of files that are not open in the editor."""
    d = Dir()
    ru = '// Привет Main\r\nclass Use { Main m; }\r\n'
    d.write('Main.java', b'class Main {}\n')
    d.write('Use.java', ru.encode('cp1251'))
    a = make_app(d.root, ['Main.java'])
    a.rename_class('Main', 'App')
    check('renaming a class keeps encoding and line endings', d.read('Use.java') in
          (ru.replace('Main m', 'App m').encode('cp1251'), ru.replace('Main', 'App').encode('cp1251')), d.read('Use.java'))
    d.write('Use.java', ru.encode('cp1251'))
    rx = a._fip_regex('Привет', 'match case')
    a._fip_search('Привет', rx, 'Пока', '*.java', 'match case')
    a.fip_apply()
    check('replace in files finds and keeps windows-1251', d.read('Use.java') == ru.replace('Привет', 'Пока').encode('cp1251'), d.read('Use.java'))
    a.apply_workspace_edit({'changes': {'file://' + d.path('Use.java'): [
        {'range': {'start': {'line': 0, 'character': 0}, 'end': {'line': 0, 'character': 2}}, 'newText': '///'}]}}) if os.name != 'nt' else None
    check('language server edits keep the format', os.name == 'nt' or d.read('Use.java').startswith('/// Пока'.encode('cp1251')), d.read('Use.java'))

    before = d.read('Use.java')
    d.write('Use.java', b'rewritten\n')
    a.claude_review_offer({d.path('Use.java'): before})
    a.popups.clear()
    a.claude_revert(d.path('Use.java'))
    check("reverting Claude's edit restores the bytes", d.read('Use.java') == before)

    b = a.open_file(d.path('Use.java'))
    a.encoding_popup()
    p = a.popups.pop()
    p.on_select(next(i for i in p.items if i.value == ('enc', 'utf-8', False)))
    check('convert to UTF-8', d.read('Use.java') == before.decode('cp1251').encode(), d.read('Use.java'))
    p.on_select(next(i for i in p.items if i.value == ('eol', '\n')))
    check('convert to LF', b'\r' not in d.read('Use.java'))
    p.on_select(next(i for i in p.items if i.value == ('enc', 'koi8-r', False)))
    b.reload()
    check('a chosen encoding survives reload', b.encoding == 'koi8-r' and 'Пока' in b.lines[0], b.lines[0])


def git_encoding_tests():
    if not shutil.which('git'):
        return
    from tidea.git import Git
    d = Dir()
    text = 'Привет\n' + 'x\n' * 12 + 'конец\n'
    p = d.write('r.txt', text.encode('cp1251'))

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.autocrlf=false'] + list(args), cwd=d.root,
                              capture_output=True)
    git('init', '-q')
    git('config', 'user.name', 't')
    git('config', 'user.email', 't@t')
    git('config', 'core.autocrlf', 'false')
    git('add', '.')
    git('commit', '-qm', '1')
    g = Git(d.root)
    marks, dels = g.line_changes(p, text.split('\n'))
    check('git marks: windows-1251 file is unchanged', not marks and not dels, (marks, dels))
    d.write('r.txt', text.replace('Привет', 'Приветик').replace('конец', 'финиш').encode('cp1251'))
    a = make_app(d.root)
    rc, out, err = a._commit_partial(g, [p], {p: [0]}, 'part', False)
    check('partial commit keeps windows-1251', rc == 0 and git('show', 'HEAD:r.txt').stdout == text.replace('Привет', 'Приветик').encode('cp1251'),
          (rc, err, git('show', 'HEAD:r.txt').stdout))


# ================================================================ editing
def undo_tests():
    d = Dir()
    d.write('redo.txt', b'')
    a = make_app(d.root, ['redo.txt'])
    typed(a, 'abc')
    keys(a, 'C-z', 'M-S-z')
    check('Alt+Shift+Z is redo', a.buf.lines == ['abc'], a.buf.lines)
    d = Dir()
    d.write('p.py', b'a=1\nb=2\nc=3\n')
    a = make_app(d.root, ['p.py'])
    b = a.buf
    a.breakpoints[b.path] = {2: ''}
    keys(a, 'Enter')
    moved = dict(a.breakpoints[b.path])
    keys(a, 'C-z')
    back = dict(a.breakpoints[b.path])
    keys(a, 'C-S-z')
    check('breakpoints follow undo and redo', (moved, back, a.breakpoints[b.path]) == ({3: ''}, {2: ''}, {3: ''}), (moved, back, a.breakpoints[b.path]))
    b.set_text('foo\nfoo\nfoo')
    b.row = b.col = 0
    keys(a, 'M-j', 'M-j', 'M-j')
    typed(a, 'abcdefgh')
    check('several carets type together', b.lines == ['abcdefgh'] * 3, b.lines)
    for _ in range(8):
        keys(a, 'C-z')
    typed(a, 'Z')
    check('typing after undo with several carets', ''.join(b.lines).count('Z') == 1, b.lines)
    b.set_text('')
    typed(a, 'ab')
    a.save_all()
    typed(a, 'c')
    keys(a, 'C-z')
    check('undo stops at the saved text', b.text() == 'ab' and not b.modified, b.lines)

    ops = ['Enter', 'Backspace', 'Del', 'Tab', 'S-Tab', 'C-Backspace', 'C-Del', 'C-d', 'C-y', 'C-/', 'M-S-Up', 'M-S-Down', 'C-w', 'Up', 'Down',
           'Left', 'Right', 'Home', 'End', 'S-Up', 'S-Down', 'S-Left', 'S-Right', 'C-Left', 'C-Right', 'C-S-Right', 'C-Home', 'C-End', 'C-a', 'PgDn',
           'M-j', 'M-S-j', 'C-M-S-j', 'M--', 'M-=', 'C-x', 'C-c', 'C-v', 'C-z', 'C-S-z', 'Esc', '(', '"', '{', '}', ' ', 'я', 'x', ('Paste', 'p\nq'), ('Paste', 'zz')]
    start = 'def f(a):\n    if a:\n        return "x"\n\n\tb = [1, 2]\n'
    rnd = random.Random(7)
    for lang in ('py', 'java', 'txt', 'json'):
        d.write('t.' + lang, start.encode())
        b = a.open_file(d.path('t.' + lang))
        problem = None
        for run in range(40):
            b.set_text(start)
            b.undo_stack, b.redo_stack, b.carets, b.folds, b.row, b.col, b.last_kind = [], [], [], {}, 0, 0, None
            log = []
            try:
                for _ in range(60):
                    k = rnd.choice(ops)
                    log.append(k)
                    a.editor_key(k)
                    if not (0 <= b.row < len(b.lines) and 0 <= b.col <= len(b.lines[b.row])) or any('\n' in l for l in b.lines):
                        raise AssertionError('caret %d:%d' % (b.row, b.col))
                a.draw()
                end = list(b.lines)
                while b.redo():
                    end = list(b.lines)
                steps = 0
                while b.undo():
                    steps += 1
                if b.text() != start:
                    raise AssertionError('undo: %r' % b.text())
                while b.redo():
                    pass
                if b.lines != end:
                    raise AssertionError('redo')
            except Exception as e:  # noqa: BLE001
                problem = (repr(e), log)
                break
        check('random editing, undo and redo (.%s)' % lang, problem is None, problem)
        a.popups.clear()


# ================================================================ highlighting
def markup_tests():
    from tidea import markup
    from tidea.highlight import tokenize

    def kinds(syntax, text):
        out, state = [], 0
        for line in text.split('\n'):
            toks, state = tokenize(line, state, syntax)
            out += [(line[a:z], k) for a, z, k in toks]
        return out

    for syntax, text, want in [
        ('json', '{"a\\"b": "v", "n": -1.5e3, "t": true} // c', [('"v"', 'string'), ('-1.5e3', 'number'), ('true', 'keyword'), ('// c', 'comment')]),
        ('yaml', 'on: {tags: [\'v*\']}\nrun: |\n  a: b # text\n\n  x\nnext: no # c\nurl: http://x/#y', [
            ('tags', 'field'), ("'v*'", 'string'), ('a: b # text', 'string'), ('x', 'string'), ('next', 'field'), ('no', 'keyword'), ('# c', 'comment'),
            ('http://x/#y', 'ident')]),
        ('toml', '[a.b]\nx = """p\nq = 1"""\ny = [1, "#"] # c', [('[a.b]', 'keyword'), ('q = 1"""', 'string'), ('"#"', 'string'), ('# c', 'comment')]),
        ('ini', "; c\n[s]\nname = it's", [('; c', 'comment'), ('[s]', 'keyword'), ("it's", 'string')]),
        ('css', 'a:hover, .b > #c { color: #fff; width: 2px }\n/* x\ny */', [('hover', 'keyword'), ('.b', 'method_decl'), ('#c', 'constant'), ('color', 'field'),
                                                                         ('#fff', 'number'), ('y */', 'comment')]),
        ('html', '<a href="x\ny">T&amp;</a><!-- c\nd --><script>let s = "</b>"\n</script><p>', [
            ('<a', 'keyword'), ('href', 'field'), ('&amp;', 'escape'), ('d -->', 'comment'), ('let', 'keyword'), ('</script', 'keyword'), ('<p', 'keyword')]),
        ('text', "don't", []),
    ]:
        got = kinds(syntax, text)
        missing = [w for w in want if w not in got]
        check('%s colors' % syntax, not missing and (want or not got), (missing, got))
    check('syntax by file name', [markup.syntax_of(n) for n in ('a/X.JSON', 'pom.xml', 'Cargo.lock', '.env', 'a.py', None)] ==
          ['json', 'html', 'toml', 'ini', None, None])
    rnd = random.Random(5)
    alphabet = list('ab01 \t:#-"\'\\\\{}[]()<>/=&*!|?%.,;@$é') + ['/*', '*/', '<!--', '-->', '<script>', '</script>', '"""', "\'\'\'", '<style>', 'url(', '|', '---']
    bad = None
    for syntax in markup.TOKENIZERS:
        for _ in range(3000):
            state = 0
            for _ in range(3):
                line = ''.join(rnd.choice(alphabet) for _ in range(rnd.randrange(14)))
                toks, state = tokenize(line, state, syntax)
                ends = [0] + [x for t in toks for x in t[:2]]
                if ends != sorted(ends) or ends[-1] > len(line):
                    bad = (syntax, line, toks)
    check('tokens are ordered and inside the line', bad is None, bad)
    d = Dir()
    d.write('p.html', b'<p>\n  <b>x</b>\n')
    a = make_app(d.root, ['p.html'])
    b = a.buf
    b.row = 1
    keys(a, 'C-/')
    once = b.lines[1]
    b.row = 1
    keys(a, 'C-/')
    check('comments in HTML', (once, b.lines[1]) == ('  <!-- <b>x</b> -->', '  <b>x</b>'), (once, b.lines[1]))


# ================================================================ Vim mode
VIM = [   # text with | at the caret, keys, result (checked against Neovim)
    ('one |two three', 'dw', 'one |three'), ('one |two', 'dw', 'one| '), ('|one two three', '2dw', '|three'), ('o|ne two', 'cwX^', 'o|X two'),
    ('one t|wo three', 'diw', 'one | three'), ('one t|wo three', 'daw', 'one |three'), ('f(a, |b) x', 'di(', 'f(|) x'), ('f(a, |b) x', 'ca(Q^', 'f|Q x'),
    ('x = "a |b" y', 'ci"z^', 'x = "|z" y'), ('a|bc', 'x', 'a|c'), ('ab|c', 'x', 'a|b'), ('|abcdef', '3x', '|def'), ('a|bc', 'rz', 'a|zc'),
    ('|a\nb\nc', 'dd', '|b\nc'), ('a\nb\n|c', 'dd', 'a\n|b'), ('|a\nb\nc', '2dd', '|c'), ('|a\nb', 'ddp', 'b\n|a'), ('a\n|b', 'ddP', '|b\na'),
    ('|a\nb\nc', 'dj', '|c'), ('a\nb\n|c', 'dk', '|a'), ('|only', 'dd', '|'), ('a |b c', 'D', 'a| '), ('a |b c', 'Cz^', 'a |z'),
    ('|a b', 'yiwP', '|aa b'), ('|ab', 'yyp', 'ab\n|ab'), ('|a\nb', 'yjP', '|a\nb\na\nb'), ('|a\n  b', 'J', 'a| b'), ('|a\nb\nc', '3J', 'a b| c'),
    ('|abc', '~~', 'AB|c'), ('a |word', 'gUiw', 'a |WORD'), ('|AB c', 'guu', '|ab c'), ('|a\nb', '>>', '    |a\nb'), ('    |a', '<<', '|a'),
    ('|a b c d', 'dw.', '|c d'), ('|a a', 'cwX^w.', 'X |X'), ('|a\nb', 'Ax^j.', 'ax\nb|x'), ('|a', '3ix^', 'xx|xa'),
    ('|a', 'ox^', 'a\n|x'), ('|a', 'Ox^', '|x\na'), ('|a', '2ox^', 'a\nx\n|x'), ('|abc abc', 'fc', 'ab|c abc'), ('|abc abc', '2fc', 'abc ab|c'),
    ('|abc,d', 'dt,', '|,d'), ('a(|b(c)d)e', '%', 'a(b(c|)d)e'),
    ('|ab cd', 'yewviwp', 'ab a|b'), ('|a\nb', 'yyjVp', 'a\n|a'), ('|a b', 'xu', '|a b'), ('|a b', 'xxuu', '|a b'), ('|a b', 'dwu', '|a b'),
    ('|x\ny', '"ayyj"_dd"ap', 'x\n|x'), ('|foo a foo', '*', 'foo a |foo'), ('|a.b', 'qqxq@q', '|b'), ('|a\na\na', 'qqA!^jq2@q', 'a!\na!\na|!'),
    ('|<b>x</b>', 'fxcitQ^', '<b>|Q</b>'), ('{\n  |a\n  b\n}', 'di{', '{\n|}'), ('|a b', 'в$', '|') , ('|a b', 'чч', '|b'),
    ('|ab\nab\nab', '¤jjIx^', '|xab\nxab\nxab'), ('a|b\nab', '¤jd', '|a\na'), ('|ab\nc', '¤j$Ax^', '|abx\ncx'), ('|ab\nab', '¤jcX^', '|Xb\nXb'),
    ('|ab\ncd', '¤jy$p', 'ab|a\ncdc'), ('|ab\ncd', '¤jlrz', '|zz\nzz'), ('|abc\n\nabc', 'l¤jjd', 'a|c\n\nac'), ('|ab\ncd', '¤jlU', '|AB\nCD'),
    ('|a b\na b', '¤jIx^u', '|a b\na b'), ('|ab\nab\nab\nab', '¤jIx^jj.', 'xab\nxab\n|xab\nxab'),
    ('|a b\na a', ':%s/a/z/g\n', 'z b\n|z z'), ('|ab', ':s/\\(b\\)/x/\n', '|ab'), ('|ab', ':s/(b)/[\\1&]/\n', '|a[bb]'), ('|a\nb\nc', ':2\n', 'a\n|b\nc'),
    ('|a\nb\nc', ':2,3d\n', '|a'), ('|a\nb\nc', 'Vj:d\n', '|c'), ('|a b c', '/c\n', 'a b |c'), ('|c b c', '/c\nn', '|c b c'), ('|a b', 'i\n^', '\n|a b'),
]


def vim_tests():
    d = Dir()
    d.write('a.txt', b'x')
    d.write('b.txt', b'second\n')
    a = make_app(d.root, ['a.txt'])
    a.toggle_vim()
    b = a.buf
    bad = []
    for text, seq, want in VIM:
        before = text.replace('|', '')
        b.set_text(before)
        head = text[:text.index('|')]
        b.row, b.col, b.anchor = head.count('\n'), len(head) - head.rfind('\n') - 1, None
        a.vim, a.popups, a.findbar = None, [], None
        b.undo_stack, b.redo_stack, b.last_kind = [], [], None
        for ch in seq:
            keys(a, {'^': 'Esc', '\n': 'Enter', '¤': 'C-v'}.get(ch, ch))
        got = list(b.lines)
        got[b.row] = got[b.row][:b.col] + '|' + got[b.row][b.col:]
        if '\n'.join(got) != want:
            bad.append((text, seq, want, '\n'.join(got)))
        while b.undo():
            pass
        if b.text() != before:
            bad.append((text, seq, 'undo', b.text()))
    check('Vim commands (%d)' % len(VIM), not bad, bad)

    b.set_text('one two')
    b.row = b.col = 0
    b.undo_stack = []
    a.vim = None
    keys(a, 'c', 'w')
    check('the status bar shows the mode', 'INSERT' in screen_text(a) and not a.screen.block_cursor)
    typed(a, 'new text')
    keys(a, 'Backspace', 'Esc')
    check('a whole insertion is one undo step', b.text() == 'new tex two' and len(b.undo_stack) == 1, (b.text(), len(b.undo_stack)))
    screen_text(a)
    check('block cursor in normal mode', a.screen.block_cursor)
    keys(a, 'C-s')
    check('IDE shortcuts still work', not b.modified and d.read('a.txt') == b'new tex two')
    keys(a, 'd', 'C-n', 'w')
    a.popups.clear()
    check('an IDE shortcut cancels a half-typed command', b.text() == 'new tex two', b.text())
    b.anchor, b.row, b.col = (0, 0), 0, 3             # selected with the mouse
    keys(a, 'd')
    check('operators work on a mouse selection', b.text() == ' tex two', b.text())
    typed(a, ':w')
    keys(a, 'Enter')
    check(':w', d.read('a.txt') == b' tex two')
    typed(a, ':e b.txt')
    keys(a, 'Enter')
    check(':e opens a file', a.buf.name == 'b.txt')
    typed(a, 'x:q')
    keys(a, 'Enter')
    check(':q asks about unsaved changes', len(a.popups) == 1 and a.buf.name == 'b.txt')
    a.popups.clear()
    typed(a, ':q!')
    keys(a, 'Enter')
    check(':q! closes without saving', a.buf is b and d.read('b.txt') == b'second\n')
    a.toggle_vim()
    typed(a, 'dd')
    check('Vim mode off: letters are typed', 'dd' in b.text())


# ================================================================ interactive rebase
def rebase_tests():
    if not shutil.which('git'):
        return
    from tidea.rebase import RebasePopup
    d = Dir()

    def git(*args):
        return subprocess.run(['git'] + list(args), cwd=d.root, capture_output=True, encoding='utf-8').stdout.strip()
    git('init', '-q')
    for k, v in (('user.name', 't'), ('user.email', 't@t'), ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')):
        git('config', k, v)

    def commit(name, message):
        d.write(name, message.encode())
        git('add', '.')
        git('commit', '-qm', message)

    def subjects():
        return git('log', '--format=%s').split('\n')
    for n in 'abcde':
        commit(n + '.txt', n)
    a = make_app(d.root)
    a.git_refresh = lambda: None

    def rebase(*seq):
        a.popups.clear()
        a.git_interactive_rebase()
        check('the rebase window opens', isinstance(a.popups[-1], RebasePopup) and 'Interactive' in screen_text(a))
        for k in seq:
            if len(k) > 1 and k[0] == '=':
                typed(a, k[1:])
            else:
                keys(a, k)
    rebase('Enter')
    check('nothing to rebase', a.popups and 'Nothing' in a.popups[-1].error)
    rebase('M-Down', 'Enter')
    check('reorder', subjects() == ['d', 'e', 'c', 'b', 'a'], subjects())
    d.write('a.txt', b'dirty')
    rebase('Down', 'Down', 'd', 'Enter')
    check('drop, with uncommitted changes', subjects() == ['d', 'e', 'b', 'a'] and d.read('a.txt') == b'dirty' and not os.path.exists(d.path('c.txt')), subjects())
    git('checkout', '-q', 'a.txt')
    rebase('r', 'End', '= "$x" \'#1\' нов', 'Enter', 'Enter')
    check('reword', subjects()[0] == 'd "$x" \'#1\' нов', subjects())
    git('commit', '-q', '--amend', '-m', '#7 hash')
    rebase('s', 'Enter')
    check('squash keeps both messages', git('log', '-1', '--format=%B') == 'e\n\n#7 hash' and len(subjects()) == 3, git('log', '-1', '--format=%B'))
    rebase('End', 's', 'Enter')
    check('the oldest commit cannot be squashed', 'oldest' in a.popups[-1].error)
    rebase('End', 'r', 'C-u', '=root', 'Enter', 'Enter')
    check('reword the first commit of the repository', subjects()[-1] == 'root', subjects())
    rebase('End', 'Up', 'f', 'Enter')
    check('fixup into the first commit', subjects() == ['e', 'root'], subjects())

    commit('x.txt', 'one')
    commit('x.txt', 'two')
    head = git('rev-parse', 'HEAD')
    rebase('M-Down', 'Enter')
    check('a conflict stops the rebase', a.popups and a.popups[-1].title == 'Rebase in progress', a.status_text)
    press(a, 'Abort')
    check('abort restores the branch', git('rev-parse', 'HEAD') == head and not a.rebase_in_progress(a.git))
    rebase('M-Down', 'Enter')
    for _ in range(4):
        if not a.rebase_in_progress(a.git):
            break
        d.write('x.txt', b'merged %d' % _)
        git('add', '.')
        a.popups.clear()
        a.git_interactive_rebase()
        press(a, 'Continue')
    check('continue after resolving', not a.rebase_in_progress(a.git) and subjects()[:2] == ['one', 'two'], subjects())
    git('checkout', '-q', '-b', 'side', 'HEAD~1')
    commit('s.txt', 's')
    git('checkout', '-q', '-')
    git('merge', '-q', '--no-edit', 'side')
    a.popups.clear()
    a.git_interactive_rebase()
    check('merges are not flattened', not a.popups and 'merge' in a.status_text)


# ================================================================ speed
def pump(a, until, timeout=10):
    """Run the main loop without keys until something is true."""
    t = time.time()
    while time.time() - t < timeout:
        a.process_queue()
        a.overlay_tick()
        a.draw()
        if until():
            return True
        time.sleep(0.02)
    return False


def speed_tests():
    from tidea import refactor
    from tidea.codeinsight import Item
    from tidea.usages import unused_spans
    check('a function declared three times', refactor.function_params_index(['def f(a):', 'def f(a, b):', 'def f(c):', 'def g(x):'], 'python') == {'g': ['x']})
    d = Dir()
    d.write('Two.java', b'class A { public static void main(String[] a) {} }\nclass A { public static void main(String[] a) {} }\n')
    a = make_app(d.root)
    a.refresh_index(force=True)
    check('the same class twice in a file', len(a.project.main_classes()) == 2)

    src = open(os.path.join(os.path.dirname(textfile.__file__), 'features.py'), encoding='utf-8').read()
    d = Dir()
    d.write('big.py', ('def unused_first():\n    pass\n' + src * 3 + '\ndef unused_last():\n    pass\n').encode())
    a = make_app(d.root, ['big.py'])
    b = a.buf
    fresh = lambda: unused_spans(b, a.usage_counts, b.diags)  # noqa: E731
    flat = lambda: sorted((r, s, e) for r, v in b.overlays['unused']['value'].items() for s, e, _ in v)  # noqa: E731
    check('decorations appear in the background', pump(a, lambda: b.overlays['unused']['key'] and not a.overlay_wait) and flat() == sorted(fresh()) and flat())
    b.move_to(2000, 0)
    before = flat()
    times = []
    for ch in 'abcdefghij':
        t = time.time()
        keys(a, ch)
        a.draw()
        times.append(time.time() - t)
    times.sort()
    check('typing in a file of %d lines is fast' % len(b.lines), times[5] < 0.3, times)
    check('no analysis while typing', flat() == before)
    keys(a, 'Enter', 'Enter')
    check('decorations move with their lines', flat() == [(r + 2 if r > 2000 else r, s, e) for r, s, e in before])
    check('and are brought up to date after a pause', pump(a, lambda: b.overlays['unused']['key'] and b.overlays['unused']['key'][0] == b.version)
          and flat() == sorted(fresh()))

    rnd = random.Random(4)
    problem = None
    for _ in range(300):                # nesting depths are updated from the edited line on
        r = rnd.randrange(len(b.lines))
        b.move_to(r, rnd.randrange(len(b.lines[r]) + 1))
        b.insert(rnd.choice(['(', ')', '{', '}', '"', '"""', '#', '\n', 'x', 'y = [1]\n'])) if rnd.random() < 0.8 else b.delete_lines()
        got = list(a.bracket_depths(b))
        b._bd = None
        if got != a.bracket_depths(b):
            problem = r
            break
    check('bracket depths after random edits', problem is None, problem)

    class Intel:                        # suggestions: every word of the text
        calls, loaded = 0, True
        warm_up = staticmethod(lambda buf: None)

        def complete(self, buf, explicit):
            self.calls += 1
            time.sleep(0.05)
            line = buf.lines[buf.row][:buf.col]
            start = len(line.rstrip('abcdefghijklmnopqrstuvwxyz_'))
            items = [Item(w, 'var') for w in ('alpha', 'alphabet', 'beta') if w.startswith(line[start:])]
            for it in items:
                it.score = 10000
            return (start, items) if items else None
    d.write('s.py', b'')
    b = a.open_file(d.path('s.py'))
    a.intel = Intel()
    a.lsp_for = lambda b, wait=0: None
    typed(a, 'al')
    check('typing does not wait for suggestions', a.completion is None and a.intel.calls == 0)
    a.completion_tick()
    check('suggestions arrive', pump(a, lambda: a.completion) and [i.label for i in a.completion.items] == ['alpha', 'alphabet'])
    typed(a, 'phab')
    check('the list follows the typed text at once', [i.label for i in a.completion.items] == ['alphabet'])
    keys(a, 'Tab')
    check('accepting a suggestion', b.text() == 'alphabet' and not a.completion, b.text())
    typed(a, ' al')
    a.completion_tick()
    keys(a, 'Esc')
    pump(a, lambda: not a.completion_busy)
    check('no list after Esc', a.completion is None)
    typed(a, 'p')
    a.completion_tick()
    typed(a, 'h')
    a.completion_tick()
    pump(a, lambda: not a.completion_busy)
    a.completion_tick()
    check('the latest request wins', pump(a, lambda: a.completion) and a.completion.start_col == 9)
    keys(a, 'Esc', 'End', 'Enter')
    pump(a, lambda: not a.completion_busy)
    typed(a, 'be')
    keys(a, 'Tab')                      # at once: the list is not there yet
    check('Tab waits for the suggestions', b.lines[b.row] == 'beta', b.lines)
    typed(a, ' = zz')
    t = time.time()
    keys(a, 'Tab')
    check('Tab does not wait when there are none', time.time() - t < 0.6 and b.lines[b.row].rstrip() == 'beta = zz', b.lines)
    a.intel = None
    a.buffers, a.cur = [], -1
    a.cut(), a.copy(), a.paste()
    check('cut, copy and paste without a file', not a.buffers)


# ================================================================ big projects
def index_tests():
    import pickle
    from tidea import indexcache
    from tidea.project import Project
    d = Dir()
    n = 130
    for i in range(n):
        d.write('src/p%d/C%d.java' % (i % 7, i), ('package p%d;\npublic class C%d extends C0 {\n  int f%d(int a) { return a; }\n}\n' % (i % 7, i, i)).encode())

    def shape(p):
        return sorted((name, q, f, t.line, [(m.name, m.params, m.line) for m in t.members], t.extends) for name, q, f, t, info in p.classes())
    plain = Project(d.root)
    plain.refresh_index()
    want = shape(plain)
    os.remove(indexcache._path(d.root))                 # written by the scan above
    a = make_app(d.root)
    a.refresh_index()
    check('a big project opens before it is read', a.project.big and not a.project.index)
    pump(a, lambda: a.project.indexed)
    check('the background index is complete', shape(a.project) == want and len(want) == n, len(shape(a.project)))
    check('it is kept on disk', os.path.exists(indexcache._path(d.root)))
    reads = []
    real = textfile.read
    textfile.read = lambda p: reads.append(p) or real(p)
    try:
        Project(d.root).refresh_index()                  # adds the file that was open in the editor
        reads.clear()
        p = Project(d.root)
        p.refresh_index()
        check('the next start does not parse again', shape(p) == want and not reads, len(reads))
        d.write('src/p1/C1.java', b'package p1; class Changed { }')
        os.remove(d.path('src/p2/C2.java'))
        p = Project(d.root)
        p.refresh_index()
        names = {c[0] for c in p.classes()}
        check('changed and deleted files are noticed', 'Changed' in names and not names & {'C1', 'C2'} and len(reads) == 1, (len(names), reads))
        for data in (b'', b'garbage', pickle.dumps({'version': 'other', 'files': {}}), pickle.dumps(os.system), pickle.dumps([1])):
            with open(indexcache._path(d.root), 'wb') as f:
                f.write(data)
            check('a bad cache is ignored (%r)' % data[:12], indexcache.load(d.root) == {})
    finally:
        textfile.read = real

    def wait(cond):
        def step():
            a.last_index_time = 0
            a.refresh_index()
            return cond()
        return pump(a, step)
    check('changes on disk arrive in the open IDE', wait(lambda: 'Changed' in a.project.index and 'C2' not in a.project.index))
    b = a.open_file(d.path('src/p3/C3.java'))
    b.set_text('package p3; class Unsaved { }')
    check('unsaved text counts', wait(lambda: 'Unsaved' in a.project.index and 'C3' not in a.project.index))
    a.close_tab(a.buffers.index(b), force=True)
    check('a closed file counts as it is on disk', wait(lambda: 'C3' in a.project.index and 'Unsaved' not in a.project.index))
    a.open_project(d.root)
    a.refresh_index(force=True)
    check('an action waits for the first index', a.project.indexed and 'C4' in a.project.index)
    other = Dir()
    other.write('src/Only.java', b'class Only { }')
    a.project.indexed = False
    a.project._index_stamp.clear()
    a.last_index_time = 0
    a.refresh_index()                                   # still reading the first project
    a.open_project(other.root)
    pump(a, lambda: False, 0.6)
    check('a late result does not mix into another project', set(a.project.index) == {'Only'}, list(a.project.index)[:3])
    a.stop_services()


# ================================================================ output: terminal, run console
def output_tests():
    from tidea.javatools import Console
    from tidea.terminal import TermEmu

    def text(con):
        return [''.join(t for _, t in line) for line in con.snapshot()]
    c = Console()
    c.write('first\r')
    c.write('\nsecond\n')
    check('a line break split between two portions', text(c) == ['first', 'second'], text(c))
    c = Console()
    c.write('10%\r')
    first = text(c)
    c.write('20%\r')
    second = text(c)
    c.write('\n')
    check('progress lines are shown and replaced', (first, second, text(c)) == (['10%'], ['20%'], ['20%']), (first, second, text(c)))
    c = Console()
    c.write('out\r', 'out')
    c.write('err\n', 'err')
    c.write('\n', 'out')
    check('output and errors do not eat each other', 'outerr' in text(c)[0], text(c))

    d = Dir()
    d.write('a.txt', b'x')
    a = make_app(d.root, ['a.txt'])
    t = time.time()
    for _ in range(640):
        a.run_console.write('a' * 8192)
    a.run_console.write('END')
    a.bottom_visible, a.bottom_tab = True, 'Run'
    for _ in range(5):
        screen = screen_text(a)
    check('a line of 5 MB', time.time() - t < 2 and 'aaaEND' in screen, time.time() - t)

    class Slow(TermEmu):                # one character at a time: what the fast path has to equal
        def _put_run(self, chars):
            for ch in chars:
                self._put(ch)
    parts = ['a', 'hello world ', 'Привет', 'x' * 37, '┌──┐', '日本', '🙂', 'e\u0301', '\n', '\r\n', '\r', '\b', '\t', '\x1b[31m', '\x1b[0m', '\x1b[K',
             '\x1b[1K', '\x1b[J', '\x1b[H', '\x1b[3;5H', '\x1b[2P', '\x1b[3@', '\x1b[4X', '\x1b[2L', '\x1b[M', '\x1b[2;4r', '\x1b[r', '\x1b[?7l', '\x1b[?7h',
             '\x1b[?1049h', '\x1b[?1049l', '\x1b[5C', '\x1b[3D', '\x1b[A', '\x1b(0', '\x1b(B', 'lqk', '\x1b7', '\x1b8', '\x1bM', '\x1b[3b', '\x1b', '[']
    rnd, bad = random.Random(3), None
    for _ in range(3000):
        size = rnd.choice([(5, 3), (10, 4), (40, 6)])
        fast, slow = TermEmu(*size, scrollback=8), Slow(*size, scrollback=8)
        seq = [''.join(rnd.choice(parts) for _ in range(rnd.randrange(1, 9))) for _ in range(4)]
        for s in seq:
            fast.feed(s)
            slow.feed(s)
        if (fast.main, fast.alt, fast.row, fast.col, fast.wrap_pending) != (slow.main, slow.alt, slow.row, slow.col, slow.wrap_pending):
            bad = (size, seq)
    check('terminal: runs of text equal single characters', bad is None, bad)
    e = TermEmu(20, 3)
    e.feed('日本\rab')
    check('terminal: text over a wide character', ''.join(c[0] for c in e.main[0]) == 'ab本', e.main[0])
    e = TermEmu(120, 20)
    t = time.time()
    e.feed('some text line here\r\n' * 50000)
    check('terminal: a megabyte of output', time.time() - t < (6 if os.environ.get('CI') else 2), time.time() - t)


def settings_tests():
    from tidea import project, updater
    st = updater.settings()
    st['theme'] = 'High Contrast'
    check('settings: changes count only when saved', updater.settings().get('theme') != 'High Contrast')
    updater.save_settings(st)
    check('settings: saved at once', updater.settings()['theme'] == 'High Contrast')
    reads = []
    real = os.stat
    project.os.stat = lambda *a, **k: reads.append(a) or real(*a, **k)
    try:
        for _ in range(500):
            updater.settings()
    finally:
        project.os.stat = real
    check('settings: the disk is not read for every question', len(reads) < 10, len(reads))
    with open(updater.SETTINGS_FILE, 'w') as f:
        f.write('{"theme": "Darcula", "from": "another window"}')
    time.sleep(0.6)
    check('settings: another window is noticed', updater.settings().get('from') == 'another window')
    with open(updater.SETTINGS_FILE, 'w') as f:
        f.write('{"theme": "Dar')
    project.forget_json()
    check('settings: a damaged file is no crash', updater.settings()['update_mode'] == 'ask')
    os.remove(updater.SETTINGS_FILE)
    project.forget_json()
    check('settings: no file', updater.settings()['update_mode'] == 'ask')


def project_panel_tests():
    from tidea import term
    d = Dir()
    for n in 'abcdef':
        d.write(n + '.txt', b'text\n')
    a = make_app(d.root, [n + '.txt' for n in 'abcdef'])

    def click(y, x, state=term.BUTTON1_PRESSED):
        a.handle_mouse(term.Mouse(x, y, state))
        a.handle_mouse(term.Mouse(x, y, term.BUTTON1_RELEASED))
    for width in range(16, 40):                       # any of them can put a tab's × under the button
        a.show_project, a.project_w, a.focus = True, width, 'editor'
        screen_text(a)
        y, x, h, w = a.r_project
        click(y, x + w - 2)
        screen_text(a)
        hidden = not a.show_project and not a.r_project[3]
        click(y, x + w - 2, term.BUTTON1_DOUBLE_CLICKED)
        if not hidden or len(a.buffers) != 6 or a.focus != 'editor':
            break
    check('project panel: the button hides it, a double click closes no file', hidden and len(a.buffers) == 6 and a.focus == 'editor', width)
    row = screen_text(a).split('\n')[1]
    check('project panel: a button in the toolbar brings it back', '» Project' in row, row)
    click(1, row.index('»'))
    row = screen_text(a).split('\n')[1]
    check('project panel: shown again', a.r_project[3] and a.focus == 'project' and '»' not in row, row)
    a.handle_key('M-1')
    check('project panel: Alt+1 hides it', not a.show_project and a.focus == 'editor')
    for w in range(30, 141):
        a.term.w = w
        screen_text(a)


def move_tests():
    """Files are moved, renamed and copied; afterwards the programs must still compile and say the same."""

    def java(a, d, main):
        out = os.path.join(tempfile.mkdtemp(dir=HOME))
        files = [os.path.join(p, f) for p, _, fs in os.walk(d.path('src')) for f in fs if f.endswith('.java')]
        r = subprocess.run(['javac', '-d', out] + files, capture_output=True, text=True)
        return r.stderr if r.returncode else subprocess.run(['java', '-cp', out, main], capture_output=True, text=True).stdout

    def project():
        d = Dir()
        d.write('src/app/Main.java', b'package app;\n\nimport app.model.*;\nimport app.util.Text;\nimport static app.util.Text.up;\n\npublic class Main {\n'
                b'    public static void main(String[] a) {\n        // Item and Helper\n        System.out.println(up(new Item("x").name) + new Helper().id() + app.util.Text.N + Kind.ONE);\n    }\n}\n')
        d.write('src/app/Helper.java', b'package app;\n\npublic class Helper {\n    public int id() { return app.util.Text.N; }\n}\n')
        d.write('src/app/model/Item.java', b'package app.model;\n\npublic class Item {\n    public final String name;\n    public Kind kind = Kind.ONE;\n    public Item(String n) { name = n; }\n}\n')
        d.write('src/app/model/Kind.java', b'package app.model;\n\npublic enum Kind { ONE, TWO }\n')
        d.write('src/app/util/Text.java', b'package app.util;\n\npublic class Text {\n    public static final int N = 7;\n    public static String up(String s) { return s.toUpperCase(); }\n}\n')
        return d
    steps = [('one class of a package imported with a star', 'src/app/model/Kind.java', 'src/app/util/Kind.java', 'app.Main'),
             ('a class used without an import', 'src/app/Helper.java', 'src/app/model/Helper.java', 'app.Main'),
             ('the class with main', 'src/app/Main.java', 'src/Main.java', 'Main'),
             ('a class with static imports', 'src/app/util/Text.java', 'src/other/deep/Text.java', 'app.Main'),
             ('into the package that uses it', 'src/app/util/Text.java', 'src/app/Text.java', 'app.Main'),
             ('a package', 'src/app/model', 'src/lib/model', 'app.Main'),
             ('a renamed package', 'src/app', 'src/shop', 'shop.Main')]
    if shutil.which('javac'):
        for title, src, dst, main in steps:
            d = project()
            a = make_app(d.root, ['src/app/Main.java'])
            error = a.move_file(d.path(src), d.path(dst))
            out = java(a, d, main)
            check('moving Java: ' + title, not error and out == 'X77ONE\n', error or out)
        d = project()
        a = make_app(d.root)
        for src, dst in (('src/app/Helper.java', 'src/z/Helper.java'), ('src/z/Helper.java', 'src/app/util/Helper.java'), ('src/app/util', 'src/u'),
                         ('src/u/Helper.java', 'src/app/Helper.java'), ('src/app/model/Item.java', 'src/u/Item.java')):
            a.move_file(d.path(src), d.path(dst))
        out = java(a, d, 'app.Main')
        check('moving Java: many times', out == 'X77ONE\n', out)
        d = project()
        a = make_app(d.root)
        a.copy_file(d.path('src/app/Helper.java'), d.path('src/app/Helper2.java'))
        a.copy_file(d.path('src/app/model/Item.java'), d.path('src/app/util/Item.java'))
        a.copy_file(d.path('src/app'), d.path('src/copy'))
        out = java(a, d, 'app.Main') + java(a, d, 'copy.Main')
        check('copying Java: classes and packages', out == 'X77ONE\n' * 2 and 'class Helper2' in d.read('src/app/Helper2.java').decode(), out)
        check('copying Java: the copy uses its own classes', b'import copy.util.Text;' in d.read('src/copy/Main.java'), d.read('src/copy/Main.java'))

    def python(d, *cmd):
        r = subprocess.run([sys.executable] + list(cmd), cwd=d.root, capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        return r.stdout + r.stderr[-300:]

    def py_project():
        d = Dir()
        d.write('main.py', 'import tools.text\nimport helper, os\nfrom tools import text as t, \\\n    num\nfrom tools.num import (\n    one,  # the first\n    two,\n)\n'
                'é = "helper"; print(é, tools.text.up("я"), t.up("b"), num.one(), one(), two(), helper.h())\n'.encode())
        d.write('helper.py', b'from tools import num\ndef h():\n    from tools.text import up\n    return up("h") + str(num.one())\n')
        d.write('tools/__init__.py', b'')
        d.write('tools/text.py', b'from . import num\nfrom .num import one\ndef up(s):\n    return s.upper() + str(one())\n')
        d.write('tools/num.py', b'def one():\n    return 1\ndef two():\n    return 2\n')
        return d
    want = 'helper Я1 B1 1 1 2 H11\n'
    for title, src, dst in (('a module of a package', 'tools/num.py', 'tools/math/num.py'), ('out of the package', 'tools/text.py', 'text.py'),
                            ('into a package', 'helper.py', 'tools/helper.py'), ('a package', 'tools', 'lib/tools'), ('a renamed package', 'tools', 'kit'),
                            ('a renamed module', 'tools/num.py', 'tools/number.py'), ('nothing depends on it', 'main.py', 'main2.py')):
        d = py_project()
        a = make_app(d.root, ['main.py'])
        error = a.move_file(d.path(src), d.path(dst))
        out = python(d, 'main2.py' if src == 'main.py' else 'main.py')
        check('moving Python: ' + title, not error and out == want, (error, out, d.read('main2.py' if src == 'main.py' else 'main.py').decode()))
    d = py_project()
    a = make_app(d.root)
    d.write('main.py', d.read('main.py') + b'if __name__ == "__main__":\n    pass\n')
    a.move_file(d.path('main.py'), d.path('bin/main.py'))
    check('moving Python: what cannot be imported is reported', a.status_err and 'main.py' in a.status_text, a.status_text)

    node = shutil.which('node')
    for title, src, dst in (('a module', 'lib/b.mjs', 'x/y/b.mjs'), ('a folder', 'lib', 'x/lib'), ('the program', 'a.mjs', 'x/a.mjs'), ('the index', 'lib/index.js', 'index.js')):
        d = Dir()
        d.write('a.mjs', b"import {b} from './lib/b.mjs'\nimport { createRequire } from 'module'\nconst require = createRequire(import.meta.url)\nconsole.log(b, require('./lib'), './lib/b.mjs')\n")
        d.write('lib/b.mjs', b'import {c} from "./c.mjs"\nexport const b = 1 + c\n')
        d.write('lib/c.mjs', b'export const c = 2\n')
        d.write('lib/index.js', b'module.exports = 5\n')
        a = make_app(d.root)
        error = a.move_file(d.path(src), d.path(dst))
        if node:
            r = subprocess.run([node, dst if src == 'a.mjs' else 'a.mjs'], cwd=d.root, capture_output=True, text=True)
            check('moving JavaScript: ' + title, not error and r.stdout == '3 5 ./lib/b.mjs\n', r.stdout + r.stderr)
    d = Dir()
    d.write('a.ts', b"import {b} from './b.js'\nimport x from './x'\nimport y from 'b'\n")
    d.write('b.ts', b'')
    d.write('x/index.ts', b'')
    make_app(d.root).move_file(d.path('a.ts'), d.path('q/a.ts'))
    check('moving TypeScript: endings stay as written', d.read('q/a.ts') == b"import {b} from '../b.js'\nimport x from '../x'\nimport y from 'b'\n", d.read('q/a.ts'))
    d = Dir()
    d.write('a.c', b'#include <stdio.h>\n#include "inc/b.h"\n')
    d.write('inc/b.h', b'#include "c.h"\n')
    d.write('inc/c.h', b'')
    a = make_app(d.root, ['a.c', 'inc/b.h'])
    a.breakpoints[d.path('inc/b.h')] = {0: ''}
    a.buffers[1].insert('// new\n')
    a.move_file(d.path('inc/b.h'), d.path('b.h'))
    check('moving C: includes', d.read('a.c') == b'#include <stdio.h>\n#include "b.h"\n' and d.read('b.h').endswith(b'#include "inc/c.h"\n'), d.read('b.h'))
    check('moving: tabs, unsaved text and breakpoints go with the file', a.buffers[1].path == d.path('b.h') and b'// new' in d.read('b.h') and
          d.path('b.h') in a.breakpoints and not a.buffers[1].modified)

    # ---------------------------------------------------------------- keys, limits
    d = Dir()
    d.write('a/x.txt', b'1\r\n')
    d.write('b/y.txt', b'2\n')
    a = make_app(d.root)
    a.focus = 'project'

    def at(name):
        a.select_path(d.path(name))
        a.focus = 'project'
        screen_text(a)
    at('a/x.txt')
    keys(a, 'C-c')
    at('b')
    keys(a, 'C-v')
    check('tree: Ctrl+C and Ctrl+V', d.read('b/x.txt') == b'1\r\n' and d.read('a/x.txt') == b'1\r\n')
    at('b')
    keys(a, 'C-v')
    check('tree: a taken name asks for another', a.popups and a.popups[-1].fields[0].edit.text == 'x2.txt')
    keys(a, 'Enter')
    check('tree: the second copy', os.path.exists(d.path('b/x2.txt')))
    at('b/y.txt')
    keys(a, 'C-x')
    at('a')
    keys(a, 'C-v')
    check('tree: Ctrl+X moves', os.path.exists(d.path('a/y.txt')) and not os.path.exists(d.path('b/y.txt')))
    keys(a, 'C-v')
    check('tree: cut files are pasted once', a.status_text.startswith('Nothing to paste'), a.status_text)
    check('tree: a folder does not go into itself', a.move_file(d.path('a'), d.path('a/b/a')) and a.copy_file(d.path('a'), d.path('a/a')) and os.path.exists(d.path('a/y.txt')))
    check('tree: nothing is overwritten', a.move_file(d.path('a/x.txt'), d.path('b/x.txt')) == 'Already exists')
    a.move_dialog(d.path('a/x.txt'))
    a.popups[-1].fields[0].edit.text = '../..'
    keys(a, 'Enter')
    check('tree: moving out of the project is refused', os.path.exists(d.path('a/x.txt')) and a.popups)

    # ---------------------------------------------------------------- the tree follows the editor
    from tidea import updater
    d = Dir()
    d.write('deep/er/a.txt', b'')
    d.write('b.txt', b'')
    a = make_app(d.root, ['b.txt', 'deep/er/a.txt'])
    screen_text(a)
    check('tree: follows the editor', a.tree_nodes[a.tree_sel].path == d.path('deep/er/a.txt'))
    a.tree_sel = 0
    screen_text(a)
    check('tree: only when the file changes', a.tree_sel == 0)
    updater.save_settings(dict(updater.settings(), tree_follow=False))
    a.switch_tab(0)
    screen_text(a)
    check('tree: following can be turned off', a.tree_sel == 0)
    updater.save_settings({k: v for k, v in updater.settings().items() if k != 'tree_follow'})

    # ---------------------------------------------------------------- colours of Git
    def git(*args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t'] + list(args), cwd=d.root, capture_output=True, check=True)
    d = Dir()
    for n in ('same.txt', 'sub/changed.txt', 'old name.txt'):
        d.write(n, b'text of %s\n' % n.encode() * 5)
    git('init', '-q')
    git('add', '.')
    git('commit', '-qm', 'one')
    d.write('sub/changed.txt', b'2\n')
    d.write('новый.txt', b'2\n')
    git('mv', 'old name.txt', 'new name.txt')
    a = make_app(d.root)
    a.git.__init__(d.root)
    a.periodic()
    pump(a, lambda: a.tree_git, 10)
    names = {os.path.relpath(p, d.root): c for p, c in a.tree_git.items()}
    check('tree: colours of Git', names.get('sub') == names.get(os.path.join('sub', 'changed.txt')) == names.get('new name.txt') == 'blue' and names.get('новый.txt') == 'green' and
          'same.txt' not in names, names)


def editorconfig_tests():
    from tidea import editorconfig as ec
    import re as _re

    def hit(glob, path):
        return bool(_re.fullmatch(ec.to_regex(glob), path))
    cases = [('*.py', 'a.py', 1), ('*.py', 'a/b.py', 0), ('**.py', 'a/b.py', 1), ('a/**/b', 'a/b', 1), ('a/**/b', 'a/x/y/b', 1), ('*.{js,ts}', 'x.ts', 1), ('*.{js,ts}', 'x.py', 0),
             ('{a,b{c,d}}.x', 'bd.x', 1), ('[!a]b', 'cb', 1), ('[!a]b', 'ab', 0), ('f{1..3}', 'f2', 1), ('f{1..3}', 'f4', 0), ('{single}.x', '{single}.x', 1), ('a?c', 'abc', 1),
             ('[ab', '[ab', 1), ('a.b', 'axb', 0), ('{Makefile,*.mk}', 'x.mk', 1), ('a\\*b', 'a*b', 1), ('{a,b', '{a,b', 1)]
    bad = [c for c in cases if hit(c[0], c[1]) != bool(c[2])]
    check('.editorconfig: patterns', not bad, bad)
    for glob in ('[', '[]', '[!]', '{', '}', '{{', '{,}', '***', '\\', '[a-', '[z-a]', '{3..1}', '{1..999999999}', '[[:alpha:]]', ']['):
        ec.parse('[%s]\na=b\n' % glob)
    d = Dir()
    d.write('.editorconfig', b'root = true\n[*]\nindent_style = space\nindent_size = 4\ninsert_final_newline = true\ntrim_trailing_whitespace = true\n'
            b'[*.js]\nindent_size = 2 ; two\n[*.{go,tsv}]\nindent_style = tab\n[sub/**]\nindent_size = 3\n[*.md]\ntrim_trailing_whitespace = false\n[*.bat]\nend_of_line = crlf\n')
    d.write('sub/.editorconfig', b'[x.js]\nindent_size = 8\n')
    for name, unit in (('a.js', '  '), ('a.py', '    '), ('a.go', '\t'), ('sub/a.js', '   '), ('sub/x.js', ' ' * 8), ('sub/deep/a.c', '   ')):
        got = Buffer(d.write(name, b'x\n')).indent
        check('.editorconfig: indentation of ' + name, got == unit, got)
    a = make_app(d.root, ['a.js'])
    b = a.buf
    b.lines = ['if (x) ', '']
    b.row, b.col = 0, 7
    typed(a, '{')
    keys(a, 'Enter')
    typed(a, 'a();  ')
    keys(a, 'Up', 'End', 'C-s')
    check('.editorconfig: typing and saving', d.read('a.js') == b'if (x) {\n  a();\n}\n', d.read('a.js'))
    d.write('b.py', b'x = 1   \ny = 2   ')
    b = a.open_file(d.path('b.py')) or a.buf
    b.move_to(1, 8)
    b.snapshot()
    b.lines[0] = 'x = 3   '
    b.changed(0)
    a.save_all()
    check('.editorconfig: the line with the caret keeps its spaces', d.read('b.py') == b'x = 3\ny = 2   \n', d.read('b.py'))
    a.edit('undo')
    check('.editorconfig: undo after that', b.lines[0] == 'x = 1   ' or b.lines[0] == 'x = 1', b.lines)
    a.edit('redo')
    check('.editorconfig: and redo', b.text() == 'x = 3\ny = 2   \n', b.lines)
    ec.create(d.path('n.bat'), 'a\nb\n')
    ec.create(d.path('n.go'), 'f() {\n    x\n        y\n}\n')
    check('.editorconfig: new files', d.read('n.bat') == b'a\r\nb\r\n' and d.read('n.go') == b'f() {\n\tx\n\t\ty\n}\n', (d.read('n.bat'), d.read('n.go')))

    # ---------------------------------------------------------------- without the file: like the rest of the text
    d = Dir()
    d.write('two.js', b'function f() {\n  if (a) {\n    b()\n  }\n}\n')
    d.write('Makefile', b'all:\n')
    d.write('a.go', b'package main\n')
    d.write('t.java', b'class A {\n\tint x;\n\t/**\n\t * d\n\t */\n\tvoid f() {\n\t}\n}\n')
    d.write('four.py', b'def f(a,\n      b):\n    if a:\n        return 1\n')
    d.write('new.py', b'')
    d.write('k.yml', b'a:\n')
    got = [Buffer.load(d.path(n)).indent for n in ('two.js', 'Makefile', 'a.go', 't.java', 'four.py', 'new.py', 'k.yml')]
    check('indentation: found in the text', got == ['  ', '\t', '\t', '\t', '    ', '    ', '  '], got)
    a = make_app(d.root, ['Makefile'])
    keys(a, 'Down', 'Tab')
    check('indentation: Tab in a Makefile', a.buf.lines[1] == '\t', a.buf.lines)
    b = Buffer.load(d.path('t.java'))
    b.move_to(5, 0)
    b.lines.insert(5, '\t\t')
    b.move_to(5, 2)
    b.backspace()
    check('indentation: Backspace takes one tab', b.lines[5] == '\t', b.lines[5])
    for unit, name in (('  ', 'two.js'), ('    ', 'four.py'), ('\t', 't.java')):
        b = Buffer.load(d.path(name))
        old = list(b.lines)
        b.select_all()
        b.indent_lines(1)
        more = all(l == unit + o for l, o in zip(b.lines, old) if o)
        b.indent_lines(-1)
        check('indentation: there and back, ' + name, more and b.lines == old, b.lines)


def clone_tests():
    from tidea.gitx import clone_url
    check('clone: addresses', [clone_url(x) for x in ('a/b', 'git clone https://x.y/z.git', '--upload-pack=x', 'two words', '', 'git@github.com:a/b.git')] ==
          ['https://github.com/a/b', 'https://x.y/z.git', None, None, None, 'git@github.com:a/b.git'])
    d = Dir()
    d.write('origin/a.txt', b'1\n')
    for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'one']):
        subprocess.run(['git'] + args, cwd=d.path('origin'), check=True, capture_output=True)
    a = make_app(d.root)
    a.term.suspend = a.term.resume = a.resync_terminal = lambda: None
    a.clone_dialog()
    a.popups[-1].fields[0].edit.text = d.path('origin')
    a.popups[-1].fields[1].edit.text = d.path('copies')
    keys(a, 'Enter')
    a.process_queue()
    check('clone: the copy is opened', a.project.root == d.path('copies/origin') and os.path.exists(d.path('copies/origin/a.txt')), a.project.root)
    a.clone_dialog()
    a.popups[-1].fields[0].edit.text = d.path('origin')
    a.popups[-1].fields[1].edit.text = d.path('copies')
    keys(a, 'Enter')
    check('clone: a folder with files stays', a.popups and 'already exists' in a.popups[-1].error, a.popups)
    a.stop_services()


def database_tests():
    """The clients of the servers are stand-ins that answer like the real ones."""
    from tidea import tools
    if os.name == 'nt':
        return
    bins, d = Dir(), Dir()
    fake = """#!%s
import os, sys
sql = ' '.join(sys.argv)
open(sys.argv[0] + '.log', 'a').write(os.environ.get('MYSQL_PWD', '') + ' ' + sql + '\\n')
for key, answer in %r:
    if key in sql:
        if key == 'BAD':
            sys.exit(answer)
        sys.stdout.write(answer)
        break
"""
    xml = '<?xml version="1.0"?>\n<resultset statement="x" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">%s</resultset>'
    os.chmod(bins.write('mysql', (fake % (sys.executable, [
        ('table_name', xml % '<row><field name="n">my`table</field><field name="t">BASE TABLE</field></row>'), ('INSERT', xml % '<row><field name="rows affected">2</field></row>'),
        ('CREATE', ''), ('EMPTY', xml % ''), ('BAD', 'ERROR 1064 (42000): syntax'), ('', xml % '<row><field name="a">1 &lt; 2\x01</field><field name="b" xsi:nil="true" /></row>')])).encode()), 0o755)
    os.chmod(bins.write('psql', (fake % (sys.executable, [('INSERT', 'INSERT 0 1\n'), ('EMPTY', 'id\n'), ('-w', 'id,text\n1,"two\nlines, and ""quotes"""\n2,NULL\n')])).encode()), 0o755)
    real = shutil.which
    tools.shutil.which = lambda n, *a, **k: {'mariadb': None, 'mysql': bins.path('mysql'), 'psql': bins.path('psql')}[n] if n in ('mariadb', 'mysql', 'psql') else real(n, *a, **k)
    try:
        url = 'mysql://me:p%40ss@host:3307/shop'
        check('MySQL: rows', tools.mysql_query(url, 'SELECT') == (['a', 'b'], [['1 < 2\ufffd', 'NULL']], ''), tools.mysql_query(url, 'SELECT'))
        line = bins.read('mysql.log').decode().split('\n')[0]
        check('MySQL: the address', line.startswith('p@ss ') and all(x in line for x in ('--host=host', '--port=3307', '--user=me', '--database=shop')) and 'p@ss' not in line[5:], line)
        check('MySQL: other answers', tools.mysql_query(url, 'INSERT x;') == (['rows affected'], [['2']], '') and tools.mysql_query(url, 'CREATE')[2] == 'OK' and
              tools.mysql_query(url, 'EMPTY')[2] == '0 rows')
        try:
            tools.mysql_query(url, 'BAD')
            check('MySQL: errors', False)
        except RuntimeError as e:
            check('MySQL: errors', '1064' in str(e))
        check('PostgreSQL: commas, line ends and NULL', tools.psql_query('db', 'SELECT') == (['id', 'text'], [['1', 'two\nlines, and "quotes"'], ['2', 'NULL']], ''), tools.psql_query('db', 'SELECT'))
        check('PostgreSQL: no rows, and changes', tools.psql_query('db', 'EMPTY') == (['id'], [], '') and tools.psql_query('db', 'INSERT')[2] == 'INSERT 0 1')
        a = make_app(d.root)
        a.db_add()
        f = a.popups[-1].fields
        f[1].choice, f[2].edit.text = 2, 'host/db'
        keys(a, 'Enter')
        check('MySQL: a wrong address', a.popups and 'mysql://' in a.popups[-1].error)
        f[2].edit.text = 'mysql://me@host/shop'
        keys(a, 'Enter')
        check('MySQL: the tables are listed', pump(a, lambda: len(a.lists['Database']) == 2), a.lists['Database'])
        a.list_sel['Database'] = 1
        a.database_key('Enter')
        check('MySQL: a table opens', pump(a, lambda: 'NULL' in str(a.lists['Database'])) and '`my``table`' in bins.read('mysql.log').decode(), a.lists['Database'])
    finally:
        tools.shutil.which = real


def trust_tests():
    d = Dir()
    import zipfile
    from tidea import lombok
    d.write('lib/x', b'')
    with zipfile.ZipFile(d.path('lib/lombok.jar'), 'w') as z:
        z.writestr(lombok._ENTRY, '')
    d.write('A.java', b'class A {}\n')
    d.write('.tidea/project.json', b'{"lang": "java", "python": "./evil", "cflags": "-fplugin=./evil.so"}')
    a = make_app(d.root, ['A.java'], trusted=False)
    a.process_queue()
    check('trust: asked for a new project', a.popups and 'lombok.jar' in a.popups[-1].message and not a.project.trusted)
    check('trust: nothing of it runs before', not a.project.processor_flags() and 'python' not in a.project.config and 'cflags' not in a.project.config)
    a.project.save_config()
    check('trust: its settings are kept', json.loads(d.read('.tidea/project.json'))['python'] == './evil')
    a.popups.clear()
    b = make_app(d.root, ['A.java'], trusted=False)
    b.process_queue()
    check('trust: asked once', not b.popups and not b.project.trusted and 'Only view' in b.status_text)
    check('trust: the menu offers it', any(it and it[0] == 'Trust This Project…' for it in b.menus()[0][1]))
    b.trust_dialog()
    press(b, 'Trust')
    check('trust: everything is on', b.project.trusted and b.project.processor_flags() and b.project.config.get('python') == './evil' and b.buf.name == 'A.java',
          (b.project.trusted, b.project.processor_flags(), b.project.config, b.buf, b.status_text))
    b.stop_services()
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, trusted=False)
    a.process_queue()
    check('trust: no question about plain files', not a.popups and a.project.trusted)


def tests_on_save_tests():
    from tidea import autotest, languages
    d = Dir()
    for name, text in (('shop/cart.py', 'def total(a):\n    return sum(a)\n'), ('shop/other.py', 'x = 1\n'), ('tests/test_cart.py', 'from shop.cart import total\n\ndef test_sum():\n    assert total([1, 2]) == 3\n'),
                       ('tests/test_all.py', 'import shop.other\n\nclass TestX:\n    def test_x(self):\n        assert shop.other.x == 1\n'),
                       ('src/main/java/a/Calc.java', 'package a;\nclass Calc {}\n'), ('src/test/java/a/CalcTest.java', 'package a;\nclass CalcTest {}\n'),
                       ('go/m.go', 'package m\n'), ('go/n_test.go', 'package m\nfunc TestN(t *testing.T) {}\n'), ('js/sum.js', ''), ('js/sum.test.js', "test('adds', () => {});\n"),
                       ('r/lib.rs', '#[test]\nfn one() {}\n')):
        d.write(name, text.encode())
    a = make_app(d.root)
    p = a.project
    got = {n: [os.path.relpath(f, d.root).replace(os.sep, '/') for f in autotest.related(p, d.path(n))]
           for n in ('shop/cart.py', 'shop/other.py', 'tests/test_all.py', 'src/main/java/a/Calc.java', 'go/m.go', 'js/sum.js')}
    check('tests of a file', got == {'shop/cart.py': ['tests/test_cart.py'], 'shop/other.py': ['tests/test_all.py'], 'tests/test_all.py': ['tests/test_all.py'],
                                     'src/main/java/a/Calc.java': ['src/test/java/a/CalcTest.java'], 'go/m.go': ['go/n_test.go'], 'js/sum.js': ['js/sum.test.js']}, got)
    got = [autotest.selectors(fw, [d.path(n)]) for fw, n in (('junit', 'src/test/java/a/CalcTest.java'), ('gotest', 'go/n_test.go'), ('nodetest', 'js/sum.test.js'), ('cargo', 'r/lib.rs'))]
    check('their names', got == [['a.CalcTest'], ['TestN'], ['adds'], ['one']], got)
    check('the place of a failed test', autotest.pytest_id(d.root, 'tests.test_all.TestX', 'test_x[1]') == d.path('tests/test_all.py') + '::TestX::test_x')
    if not shutil.which('node') or languages.node_version(languages.node_exe()) < (20, 0):
        print('  skip  running them: no Node.js')
        return
    d = Dir()
    d.write('package.json', b'{}')
    d.write('sum.js', b'module.exports = (a, b) => a + b;\n')
    d.write('sum.test.js', b"const test = require('node:test');\ntest('adds', () => { if (require('./sum')(1, 2) !== 3) throw new Error('no'); });\n")
    d.write('b.test.js', b"const test = require('node:test');\ntest('other', () => {});\n")
    a = make_app(d.root, ['sum.js'])
    a.bottom_visible = False

    def save(text):
        a.buf.lines = text.split('\n') + ['']
        a.buf.touch()
        a.save_buffer(a.buf)

    def ticked(cond):
        def step():
            a._last_autosave_check = 0
            a.autosave_tick()
            return cond()
        return pump(a, step, 20)
    save('module.exports = (a, b) => a + b + 0;')
    check('off: nothing runs', not getattr(a, 'tests_due', None))
    a.toggle_tests_on_save()
    a.test_results = []
    save('module.exports = (a, b) => a + b + 0 + 0;')
    check('a save runs the tests of the file', ticked(lambda: a.test_results) and 'adds' in str(a.test_results) and 'other' not in str([r for r in a.test_results if r[2] == 'passed']), getattr(a, 'test_results', None))
    check('passed: no window opens', not a.bottom_visible and not a.tests_quiet)
    a.test_results = []
    save('module.exports = (a, b) => a - b;')
    check('a failed test opens the window', ticked(lambda: a.test_results) and a.bottom_visible and a.bottom_tab == 'Tests' and a.failed_tests(), getattr(a, 'test_results', None))
    a.open_file(d.path('b.test.js'))
    save("const test = require('node:test');\ntest('other', () => {});")
    old = a.test_results
    check('the failed test runs again with the next save', ticked(lambda: a.test_results is not old) and a.failed_tests() and 'other' in str(a.test_results), a.test_results)
    a.toggle_tests_on_save()
    save('x')
    check('switched off again', not a.tests_due)


def live_debug_tests():
    """Programs that run already: new code in Java, and attaching."""
    from tidea import languages, livedebug
    from tidea.javatools import java_bin
    d = Dir()
    code = 'public class Loop {\n    static int f(int n) {\n        return n + 1;\n    }\n    public static void main(String[] a) throws Exception {\n        for (int i = 0; i < 3000; i++) {\n            System.out.println("v" + f(0));\n            Thread.sleep(50);\n        }\n    }\n}\n'
    path = d.write('src/Loop.java', code.encode())
    a = make_app(d.root, ['src/Loop.java'], services=True)

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)

    def edit(old, new):
        a.buf.lines = a.buf.text().replace(old, new).split('\n')
        a.buf.touch()
    a.toggle_breakpoint(2)
    a.action_debug()
    check('new code: the program stops', pump(a, lambda: a.debug and a.debug.suspended, 60), a.status_text)
    a.debug.resume()
    pump(a, lambda: a.debug.suspended, 20)
    edit('n + 1', 'n + 70')
    a.action_build()
    check('new code: replaced', pump(a, lambda: 'new code' in a.status_text, 60), (a.status_text, a.lists['Build']))
    a.debug.resume()
    a.debug.state == 'running' and pump(a, lambda: a.debug.suspended, 20)
    check('new code: breakpoints stay', a.debug.suspended and a.debug.location == (path, 2), (a.debug.state, a.debug.location))
    a.toggle_breakpoint(2)
    a.debug.resume()
    check('new code: it runs', pump(a, lambda: 'v70' in text(), 20), text()[-100:])
    edit('static int f', 'static int g() { return 1; }\n    static int f')
    a.action_build()
    check('new code: a new method is explained', pump(a, lambda: 'inside methods' in a.status_text, 60), a.status_text)
    edit('n + 70', 'n + ;')
    a.action_build()
    check('new code: errors', pump(a, lambda: 'Build failed' in a.status_text, 60) and a.debug.active, a.status_text)
    last = text().count('v70')
    check('new code: the program goes on', pump(a, lambda: text().count('v70') > last, 20))
    a.debug.stop()
    pump(a, lambda: not a.debug.active, 20)

    def attach(proc, lang, name, row, var):
        """Attach, stop at a breakpoint, look at a variable, disconnect: the program must go on."""
        a.breakpoints.clear()
        a.open_file(d.path(name))
        a.attach_dialog()
        pump(a, lambda: a.popups, 30)
        item = next((i for i in a.popups[-1].items if i.value and i.value['pid'] == proc.pid), None) if a.popups else None
        a.popups.clear()
        check('%s: the program is listed' % lang, item and item.value['lang'] == lang, (item and item.value))
        if not item:
            return
        a.attach_to(item.value)
        check('%s: attached' % lang, pump(a, lambda: a.status_text.startswith(('Attached', 'Cannot')), 60) and a.status_text.startswith('Attached'), (a.status_text, text()))
        a.toggle_breakpoint(row)                            # while it runs
        ok = pump(a, lambda: a.debug.suspended, 30)
        check('%s: a breakpoint' % lang, ok and a.debug.location == (d.path(name), row) and var in {v.name for v in a.debug.vars}, (a.debug.state, a.debug.location, [v.name for v in a.debug.vars]))
        a.debug.step('over')
        check('%s: a step' % lang, pump(a, lambda: a.debug.suspended, 20) and a.debug.location[1] != row, a.debug.location)
        a.action_stop()
        check('%s: disconnected' % lang, pump(a, lambda: not a.debug.active, 20), a.debug.state)
        size = os.path.getsize(d.path('log'))
        check('%s: the program goes on' % lang, pump(a, lambda: proc.poll() is None and os.path.getsize(d.path('log')) > size, 20), proc.poll())
    cases = [('java', 'src/Serve.java', 'public class Serve {\n    public static void main(String[] a) throws Exception {\n        int n = 0;\n        while (n < 5000) {\n            n++;\n            System.out.println(n);\n            Thread.sleep(20);\n        }\n    }\n}\n', 5, 'n',
              lambda p: [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,quiet=y,address=127.0.0.1:%d' % port, '-cp', d.path('cls'), 'Serve'])]
    import socket
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    if languages.node_exe():
        cases.append(('javascript', 'serve.js', 'let n = 0;\nsetInterval(() => {\n  n++;\n  console.log(n);\n}, 20);\n', 3, 'n', lambda p: [languages.node_exe(), p]))
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            allowed = f.read().strip() == '0'
    except OSError:
        allowed = False
    if sys.platform == 'linux' and shutil.which('gdb') and allowed:
        cases.append(('python', 'serve.py', 'import time\n\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        print(n, flush=True)\n        time.sleep(0.02)\n\nloop()\n', 6, 'n', lambda p: [sys.executable, p]))
        cases.append(('python', 'busy.py', 'def loop():\n    n = 0\n    while True:\n        n += 1\n        if n % 20000 == 0:\n            print(n, flush=True)\n\nloop()\n', 3, 'n', lambda p: [sys.executable, p]))
        if shutil.which('cc'):
            cases.append(('cpp', 'serve.c', '#include <stdio.h>\n#include <unistd.h>\nint main(void) {\n    int n = 0;\n    while (1) {\n        n++;\n        printf("%d\\n", n);\n        fflush(stdout);\n        usleep(20000);\n    }\n}\n', 6, 'n', lambda p: [d.path('serve')]))
    else:
        print('  skip  attaching to Python and C: no gdb, or the system does not allow it')
    py314 = os.environ.get('TIDEA_PY314') or shutil.which('python3.14') or shutil.which('python3.15') or (sys.executable if sys.version_info >= (3, 14) else None)
    if py314 and (livedebug.python_version(py314) or (0,)) >= (3, 14) and (sys.platform != 'linux' or allowed):
        cases.append(('python', 'serve14.py', 'import time\n\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        print(n, flush=True)\n        time.sleep(0.02)\n\nloop()\n',
                      6, 'n', lambda p: [py314, p]))
        print('  (attaching to Python %s with sys.remote_exec)' % '.'.join(map(str, livedebug.python_version(py314))))
    else:
        print('  skip  attaching to Python 3.14 (sys.remote_exec): no Python 3.14 here (TIDEA_PY314)')
    for lang, name, source, row, var, cmd in cases:
        p = d.write(name, source.encode())
        if lang == 'java':
            from tidea.javatools import javac_cmd
            subprocess.run(javac_cmd() + ['-g', '-d', d.path('cls'), p], check=True)
        if lang == 'cpp':
            subprocess.run(['cc', '-g', '-o', d.path('serve'), p], check=True)
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen(cmd(p), stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        try:
            pump(a, lambda: os.path.getsize(d.path('log')), 20)
            attach(proc, lang, name, row, var)
        finally:
            proc.kill()
            proc.wait()
    if shutil.which('gdb') and shutil.which('cc') and sys.platform == 'linux':
        p = d.write('w.c', b'int main(void) {\n    volatile long n = 0;\n    while (1) {\n        n++;\n    }\n}\n')
        a.breakpoints.clear()
        a.open_file(p)
        a.action_debug()
        pump(a, lambda: a.debug and a.debug.active and getattr(a.debug.backend, 'proc', None), 30)
        pump(a, lambda: False, 1.5)
        a.debug_command('pause')
        check('C: Pause while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.reason == 'pause', (a.debug.state, a.debug.reason))
        a.debug.resume()
        pump(a, lambda: False, 0.5)
        a.toggle_breakpoint(3)
        check('C: a new breakpoint while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.location == (p, 3), a.debug.location)
        a.debug.stop()
        pump(a, lambda: not a.debug.active, 10)
    if languages.node_exe():
        d.write('log', b'')
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen([languages.node_exe(), d.path('serve.js')], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        a.breakpoints.clear()
        pump(a, lambda: os.path.getsize(d.path('log')), 20)
        a.attach_to({'lang': 'javascript', 'pid': proc.pid, 'port': 0})
        a.debug.stop()                      # before it is connected
        pump(a, lambda: False, 3)
        size = os.path.getsize(d.path('log'))
        check('stopped while connecting: the program goes on', not a.debug.active and pump(a, lambda: os.path.getsize(d.path('log')) > size, 10), a.debug.state)
        proc.kill()
        proc.wait()
    found = livedebug.program_kind(1, '/usr/bin/java', ['java', '-agentlib:jdwp=transport=dt_socket,server=y,address=*:5005', 'M'], [])
    check('the port of a Java program', found['port'] == 5005 and livedebug.program_kind(1, '/usr/bin/bash', ['bash'], ['/home/me']) is None, found)
    a.stop_services()


def sql_tests():
    import sqlite3
    from tidea import sqlhelp
    d = Dir()
    con = sqlite3.connect(d.path('shop.db'))
    con.executescript('CREATE TABLE users (id INTEGER, email TEXT, "First Name" TEXT); CREATE TABLE orders (id INTEGER, user_id INTEGER, total REAL);')
    con.close()
    d.write('.tidea/databases.json', b'[{"name": "db", "kind": "sqlite", "path": "shop.db"}]')
    d.write('q.sql', b'\n')
    a = make_app(d.root, ['q.sql'])

    def complete(text, key=None):
        """The text with | as the caret -> labels of the suggestions after typing its last character."""
        before, after = text.split('|')
        a.completion = None
        a.buf.lines = (before[:-1] + after).split('\n')
        a.buf.touch()
        head = before[:-1].split('\n')
        a.buf.row, a.buf.col = len(head) - 1, len(head[-1])
        keys(a, before[-1])
        pump(a, lambda: a.completion, 2)
        if key and a.completion:
            keys(a, key)
            return a.buf.text()
        return [i.label for i in a.completion.items] if a.completion else []
    first = complete('SELECT * FROM u|')
    check('SQL: tables after FROM', first and first[0] == 'users' and 'orders' not in first[:1] and 'UNION' not in first, first)
    cases = {'columns of the table used later': ('SELECT em| FROM users', 'email'), 'columns of an alias': ('SELECT o.t| FROM users u JOIN orders o', 'total'),
             'keywords': ('SEL|', 'SELECT'), 'small letters': ('sel|', 'select'), 'all columns after a dot': ('SELECT u.| FROM users u', 'id')}
    for name, (text, want) in cases.items():
        got = complete(text)
        check('SQL: ' + name, got and got[0] == want, got)
    check('SQL: no columns of other tables', 'total' not in complete('SELECT t| FROM users'))
    check('SQL: names with spaces are quoted', complete('SELECT Fi| FROM users', 'Enter').startswith('SELECT "First Name" FROM'), a.buf.text())
    check('SQL: nothing in comments', not complete('-- fro|'))
    a.db_query('CREATE TABLE zebra (stripes INTEGER)')
    pump(a, lambda: 'zebra' in str(a.lists['Database']), 10)
    pump(a, lambda: False, 0.3)
    check('SQL: a new table is known', complete('SELECT * FROM ze|') == ['zebra'], a.lists['Database'])
    check('SQL: names for PostgreSQL and MySQL', (sqlhelp.quoted('Tbl', 'postgres'), sqlhelp.quoted('Tbl', 'mysql'), sqlhelp.quoted('order', 'mysql')) == ('"Tbl"', 'Tbl', '`order`'))
    os.remove(d.path('.tidea/databases.json'))
    b = make_app(d.root, ['q.sql'])
    a = b
    check('SQL: keywords without a database', complete('WHE|') [:2] == ['WHEN', 'WHERE'], complete('WHE|'))


def worktree_tests():
    d = Dir()
    repo = os.path.join(d.root, 'repo')
    os.makedirs(repo)

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false'] + list(args), cwd=repo, capture_output=True, text=True, check=True).stdout
    git('init', '-q', '-b', 'main')
    git('config', 'core.autocrlf', 'false')
    for i in range(12):
        d.write('repo/a.txt', b'number %d\n' % i)
        d.write('repo/.gitignore', b'.tidea\n')
        git('add', '.')
        git('commit', '-q', '-m', 'commit %d' % i)
    a = make_app(repo, ['a.txt'])
    real_sha = git('log', '--format=%h', '--grep', 'commit 7$').strip()

    def begin(command=''):
        a.git_bisect()
        pick = a.popups.pop()
        pick.on_select(next(i for i in pick.items if i.label.endswith('commit 1')))
        a.popups[-1].fields[0].edit.text = command
        keys(a, 'Enter')
    begin()
    for _ in range(8):
        if 'came with' in a.popups[-1].title:
            break
        n = int(d.read('repo/a.txt').split()[1])
        check('bisect: the editor shows the old version', a.buf.lines[0] == 'number %d' % n, a.buf.lines[0])
        press(a, 'Mistake' if n >= 7 else 'It Works')
    check('bisect: the commit is found', 'came with' in a.popups[-1].title and 'commit 7' in a.popups[-1].message and real_sha in a.popups[-1].message, (a.popups[-1].title, a.popups[-1].message))
    press(a, 'Back')
    check('bisect: back on the branch', git('branch', '--show-current').strip() == 'main' and a.buf.lines[0] == 'number 11', a.buf.lines[0])
    if shutil.which('sh'):
        begin('test $(cut -d" " -f2 a.txt) -lt 7')
        check('bisect: a command finds it', pump(a, lambda: a.popups, 60) and 'commit 7' in a.popups[-1].message, (a.status_text, a.build_console.snapshot()[-9:]))
        press(a, 'Show It')
        check('bisect: the commit is shown', 'commit 7' in str(a.popups[-1].lines) and git('branch', '--show-current').strip() == 'main')
        a.popups.clear()
    begin()
    for _ in range(20):
        if a.popups:
            press(a, 'Cannot')
    check('bisect: only skipped commits', not a.popups and 'Only skipped' in a.status_text, a.status_text)
    a.bisect_reset(a.git)
    a.buf.lines[0] = 'mine'
    a.buf.touch()
    a.git_bisect()
    check('bisect: changes are not lost', not a.popups and 'stash' in a.status_text, a.status_text)
    git('checkout', '-q', 'a.txt')
    a.check_external_changes()
    a.git_worktrees()
    pop = a.popups.pop()
    pop.on_select(pop.items[0])
    a.popups[-1].fields[0].edit.text = 'feature/x'
    keys(a, 'Enter')
    new = os.path.join(d.root, 'repo-feature-x')
    check('worktree: made next to the project', os.path.isfile(os.path.join(new, 'a.txt')) and a.popups[-1].title == 'Worktree', (a.popups and a.popups[-1].title))
    a.popups.clear()
    from tidea import gitmore
    check('worktree: listed', gitmore.worktrees(a.git) == [(repo, 'main'), (new, 'feature/x')], gitmore.worktrees(a.git))
    d.write('repo-feature-x/new.txt', b'x')
    a.remove_worktree(a.git, new)
    check('worktree: files that are not committed are not deleted silently', a.popups and os.path.exists(new))
    press(a, 'Delete')
    check('worktree: removed', not os.path.exists(new) and 'feature/x' in git('branch'))
    a.new_worktree(a.git)
    a.popups[-1].fields[0].edit.text = 'feature/x'
    keys(a, 'Enter')
    press(a, 'Open')
    check('worktree: a known branch opens as a project', a.project.root == new and a.git.branch() == 'feature/x', a.project.root)
    a.popups.clear()


def notebook_tests():
    from tidea import notebook
    from tidea.notebook import NotebookBuffer
    code = ['import math\n', '# %magic in a comment\n', '# \\%odd\n', '%matplotlib inline\n', '!echo hi\n', 'x = (5\n', '  % 3)\n', '# %%\n', '# %% [markdown]\n', '\n', 'x']
    nb = {'cells': [{'cell_type': 'markdown', 'id': 'a1', 'metadata': {}, 'source': ['# Title\n', '\n', ' indented *text*\n', '# %%']},
                    {'cell_type': 'code', 'execution_count': 3, 'id': 'b2', 'metadata': {'tags': ['t']}, 'outputs': [{'data': {'text/plain': ['2']}, 'execution_count': 3, 'metadata': {}, 'output_type': 'execute_result'}], 'source': code},
                    {'cell_type': 'code', 'execution_count': None, 'id': 'c3', 'metadata': {}, 'outputs': [], 'source': []},
                    {'cell_type': 'raw', 'id': 'd4', 'metadata': {}, 'source': ['я 😀\n', '']}],
          'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}}, 'nbformat': 4, 'nbformat_minor': 5}
    raw = (json.dumps(nb, indent=1, ensure_ascii=False) + '\n').encode()
    nb['cells'][3]['source'] = ['я 😀\n']
    raw = (json.dumps(nb, indent=1, ensure_ascii=False) + '\n').encode()
    d = Dir()
    d.write('n.ipynb', raw)
    b = Buffer.load(d.path('n.ipynb'))
    before = list(b.lines)
    b.tidy()
    check('notebook: nothing to tidy in a file of Jupyter', b.lines == before, b.lines)
    b.touch()
    b.save()
    check('notebook: unchanged bytes', isinstance(b, NotebookBuffer) and d.read('n.ipynb') == raw, (b.text(), d.read('n.ipynb').decode()))
    rnd = random.Random(4)
    bad = None
    pieces = ['# %%', '# %% [markdown]', '#', '# ', '%time x', '%%time', '!ls', '# !ls', '# \\!ls', '# \\\\%%', '  % b', '', ' ', 'x = 1', '\t%cd', '# \\%% [raw]', '%% x', '# %%x']
    for _ in range(3000):
        kind = rnd.choice(['code', 'markdown', 'raw'])
        source = '\n'.join(rnd.choice(pieces) for _ in range(rnd.randrange(0, 6)))
        got = notebook.parse_cells(notebook.notebook_text({'cells': [{'cell_type': kind, 'source': source}, {'cell_type': 'code', 'source': 'z'}]}).split('\n'))
        if [x[:2] for x in got] != [(kind, source), ('code', 'z')]:
            bad = (kind, source, got)
    check('notebook: any text survives', bad is None, bad)
    d.write('julia.ipynb', raw.replace(b'"language": "python"', b'"language": "julia"'))
    d.write('broken.ipynb', b'{"cells": [')
    jl = Buffer.load(d.path('julia.ipynb'))
    check('notebook: one of Julia is a notebook too', isinstance(jl, NotebookBuffer) and jl.language == 'julia' and jl.lines[0].startswith('# %%') and jl.lang is None, jl.lines[:2])
    check('notebook: a broken one is shown as it is', not isinstance(Buffer.load(d.path('broken.ipynb')), NotebookBuffer))
    d.write('new.ipynb', b'')
    a = make_app(d.root, ['new.ipynb'])

    def cell(text):
        row = a.buf.cells()[a.buf.cell_at(a.buf.row)][1] + 1
        a.buf.move_to(row, 0)
        a.buf.insert(text)

    def run(which='one'):
        a.run_cells(which)
        return pump(a, lambda: not a.kernels or not next(iter(a.kernels.values())).busy, 30)

    def out(i):
        return [line for o in a.buf.cells()[i][0]['outputs'] for line in notebook.output_text(o)]
    cell('import time\nx = 20\nprint("hello я")\nx + 1')
    run()
    check('notebook: output and the last value', out(0) == ['hello я', '21'], out(0))
    check('notebook: results are beside the cell', 'hello я' in screen_text(a) and '[1] import time' in screen_text(a), screen_text(a))
    keys(a, 'S-Enter')
    pump(a, lambda: not next(iter(a.kernels.values())).busy, 20)
    check('notebook: the next cell is new', len(a.buf.cells()) == 2 and a.buf.cell_at(a.buf.row) == 1, a.buf.text())
    cell('x * 2')
    run()
    check('notebook: variables stay', out(1) == ['40'], out(1))
    a.new_cell()
    cell('def f():\n    return 1 / 0\nf()')
    run()
    check('notebook: an error', 'ZeroDivisionError: division by zero' in out(2) and any('<cell' in x and 'in f' in x for x in out(2)) and 'nbkernel' not in str(out(2)), out(2))
    a.new_cell()
    cell('!echo from the shell\nname = input("who? ")\nname.upper()')
    a.run_cells('one')
    check('notebook: input() asks', pump(a, lambda: a.popups, 20) and 'who?' in str([f.label for f in a.popups[-1].fields]))
    typed(a, 'ann')
    keys(a, 'Enter')
    pump(a, lambda: not next(iter(a.kernels.values())).busy, 20)
    check('notebook: shell commands', out(3) == ['from the shell', 'who? ann', "'ANN'"], out(3))
    if True:                                            # Windows too: the helper is told to interrupt the cell
        a.new_cell()
        cell('while True:\n    time.sleep(0.05)')
        a.run_cells('one')
        pump(a, lambda: False, 0.5)
        a.action_stop()
        check('notebook: Stop interrupts the cell', pump(a, lambda: a.kernels and not next(iter(a.kernels.values())).busy, 10) and 'KeyboardInterrupt' in str(out(4)), out(4))
        a.buf.move_to(a.buf.cells()[1][1] + 1, 0)
        run()
        check('notebook: the variables are still there', out(1) == ['40'], out(1))
        a.buf.move_to(a.buf.cells()[4][1] + 1, 0)
        a.run_cells('one')
        pump(a, lambda: False, 0.5)
        next(iter(a.kernels.values())).send(interrupt=True)          # the way of Windows, on every system
        check('notebook: the helper interrupts a cell when it is told to', pump(a, lambda: not next(iter(a.kernels.values())).busy, 10) and 'KeyboardInterrupt' in str(out(4)), out(4))
        a.buf.move_to(a.buf.cells()[1][1] + 1, 0)
        run()
        check('notebook: and keeps the variables', out(1) == ['40'], out(1))
    a.export_html()
    page = d.read('new.html').decode()
    check('notebook: exported to HTML with code, results and text', page.startswith('<!DOCTYPE html>') and '<pre>import time\nx = 20' in page and
          '<pre>hello я\n</pre>' in page and 'ZeroDivisionError' in page and '<pre>21</pre>' in page, page[:600])
    check('notebook: results are unsaved changes', a.buf.modified)
    a.save_buffer(a.buf)
    saved = json.loads(d.read('new.ipynb'))
    check('notebook: saved as Jupyter does', saved['cells'][0]['outputs'][0] == {'name': 'stdout', 'output_type': 'stream', 'text': ['hello я\n']} and
          saved['cells'][0]['outputs'][1]['data']['text/plain'] == ['21'] and saved['cells'][3]['source'][0] == '!echo from the shell\n' and all(c['id'] for c in saved['cells']), saved['cells'][0])
    d.write('closed.ipynb', json.dumps({'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['a = 1\n', 'needle = "x"']}], 'metadata': {}, 'nbformat': 4, 'nbformat_minor': 4}).encode())
    notebook.rewrite(d.path('closed.ipynb'), notebook.file_text(d.path('closed.ipynb')).replace('needle', 'pin'))
    check('notebook: replacing in a closed one', json.loads(d.read('closed.ipynb'))['cells'][0]['source'] == ['a = 1\n', 'pin = "x"'] and a._file_lines(d.path('closed.ipynb'))[2] == 'pin = "x"')
    a.buf.change_id = -1
    a.write_recovery([a.buf])
    a.buf.saved_id = a.buf.change_id
    a.popups.clear()
    a.check_recovery()
    check('notebook: a saved one is not offered for recovery', not a.popups, (a.buf.text(), notebook.file_text(a.buf.path)))
    first = a.buf.cells()[0][0]
    a.buf.move_to(1, 0)
    a.buf.insert('# edited\n')
    check('notebook: an edited cell keeps its result', a.buf.cells()[0][0] is first and out(0)[-1] == '21')
    a.buf.snapshot('edit')
    a.buf.set_text('# %%\n\n')
    a.buf.cells()
    a.buf.undo()
    check('notebook: undo brings the results back', out(0)[-1:] == ['21'], out(0))
    a.restart_notebook()
    a.buf.move_to(a.buf.cells()[1][1] + 1, 0)
    run()
    check('notebook: a new Python has no variables', 'NameError' in str(out(1)), out(1))
    k = next(iter(a.kernels.values()))
    a.stop_services()
    check('notebook: Python ends with the project', pump(a, lambda: k.proc.poll() is not None, 10))

def notebook_debug_tests():
    from tidea import notebook
    d = Dir()
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['x = 5\n', 'def f(v):\n', '    return v + 1']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['y = x * 2\n', 'z = f(y)\n', 'print("z is", z)\n', 'z']}],
          'metadata': {'kernelspec': {'name': 'python3', 'language': 'python'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('d.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['d.ipynb'])
    b = a.buf

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]
    try:
        b.move_to(1, 0)
        a.run_cells('one')
        pump(a, lambda: a.kernels and not next(iter(a.kernels.values())).busy, 30)
        row = b.lines.index('z = f(y)')
        a.toggle_breakpoint(row)
        check('notebook: a breakpoint in a cell', a.breakpoints.get(b.path) == {row: ''}, a.breakpoints)
        b.move_to(row, 0)
        a.action_debug()
        check('notebook: Shift+F9 debugs the cell and stops at the breakpoint', pump(a, lambda: a.debug and a.debug.suspended, 30) and a.debug.location == (b.path, row),
              (a.debug and a.debug.location, a.status_text))
        names = {v.name: v.value for v in a.debug.vars}
        check('notebook: its variables, without those of the kernel', names.get('y') == '10' and names.get('x') == '5' and 'In' not in names, names)
        check('notebook: the line is marked in the notebook', any('➜' in line and 'z = f(y)' in line for line in screen_text(a).split('\n')))
        a.debug.step('over')
        check('notebook: a step', pump(a, lambda: a.debug.suspended, 10) and a.debug.location == (b.path, row + 1) and
              {v.name: v.value for v in a.debug.vars}.get('z') == '11', a.debug.location)
        a.debug.resume()
        check('notebook: the cell ends with its result', pump(a, lambda: a.debug.state == 'terminated', 10) and out(1) == ['z is 11', '11'], out(1))
        b.move_to(row, 0)
        a.action_debug()
        pump(a, lambda: a.debug and a.debug.suspended, 30)
        a.action_stop()
        check('notebook: Stop ends the cell', pump(a, lambda: a.debug.state == 'terminated', 10) and out(1) == ['(stopped in the debugger)'], out(1))
        a.toggle_breakpoint(row)
        b.move_to(row, 0)
        a.action_debug()
        check('notebook: without breakpoints the cell runs through', pump(a, lambda: a.debug.state == 'terminated', 15) and out(1) == ['z is 11', '11'], out(1))
        a.run_cells('one')
        check('notebook: and runs normally after it', pump(a, lambda: not next(iter(a.kernels.values())).busy, 15) and out(1) == ['z is 11', '11'], out(1))
    finally:
        a.stop_services()

def jupyter_kernel_tests():
    """Notebooks in kernels of Jupyter: a stand-in kernel on the real libzmq, and ipykernel when it is installed (CI)."""
    import ctypes.util
    from tidea import jupyter
    old = os.environ.get('JUPYTER_PATH')
    j = Dir()
    j.write('kernels/fake/kernel.json', json.dumps({'argv': [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fake_kernel.py'),
                                                            '{connection_file}'], 'display_name': 'Fake Kotlin', 'language': 'kotlin'}).encode())
    os.environ['JUPYTER_PATH'] = j.root
    try:
        check('jupyter: installed kernels are found', 'fake' in jupyter.kernelspecs(), list(jupyter.kernelspecs()))
        if not ctypes.util.find_library('zmq') and not os.path.exists('/usr/lib/x86_64-linux-gnu/libzmq.so.5'):
            print('  skip  the stand-in kernel needs libzmq')
        else:
            fake_kernel_test()
        if ctypes.util.find_library('zmq') or os.path.exists('/usr/lib/x86_64-linux-gnu/libzmq.so.5'):
            dying_kernel_test(j)
        python_kernel = next((s for s in jupyter.kernelspecs().values() if any('ipykernel' in a for a in s['argv'])), None)
        if python_kernel:
            ipykernel_test(python_kernel)
        else:
            print('  skip  ipykernel is not installed')
        r_kernel = next((s for s in jupyter.kernelspecs().values() if (s.get('language') or '').lower() == 'r'), None)
        if r_kernel:
            r_kernel_test(r_kernel)
        else:
            print('  skip  IRkernel (R) is not installed')
    finally:
        if old is None:
            os.environ.pop('JUPYTER_PATH', None)
        else:
            os.environ['JUPYTER_PATH'] = old


def fake_kernel_test():
    from tidea import notebook
    d = Dir()
    cells = [['print hello\n', 'value 42'], ['input name?\n', 'html <b>x</b>'], ['sleep 30'], ['error boom\n', 'print never']]
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': c} for c in cells] +
          [{'cell_type': 'markdown', 'metadata': {}, 'source': ['# Notes']}],
          'metadata': {'kernelspec': {'name': 'fake', 'language': 'kotlin', 'display_name': 'Fake Kotlin'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('k.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['k.ipynb'])
    b = a.buf

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))

    def run(i):
        b.move_to(b.cells()[i][1] + 1, 0)
        a.run_cells('one')
    try:
        check('jupyter: the cells of Kotlin are marked with its comments', b.lines[:3] == ['// %%', 'print hello', 'value 42'] and '// # Notes' in b.lines and
              b.comment_prefix == '//', b.lines)
        run(0)
        check('jupyter: a cell runs in the kernel', pump(a, lambda: a.kernels and not kernel().busy, 60) and out(0) == ['hello', '42'] and
              b.cells()[0][0]['execution_count'] == 1, (out(0), a.status_text))
        run(1)
        check('jupyter: the kernel asks', pump(a, lambda: a.popups, 20))
        typed(a, 'ann')
        keys(a, 'Enter')
        check('jupyter: the answer and a result in HTML', pump(a, lambda: not kernel().busy, 20) and out(1) == ['got ann', 'html'] and
              b.cells()[1][0]['outputs'][-1]['data']['text/html'] == ['<b>x</b>'], out(1))
        run(2)
        pump(a, lambda: False, 0.5)
        a.action_stop()
        check('jupyter: Stop interrupts the cell', pump(a, lambda: not kernel().busy, 15) and out(2) == ['KeyboardInterrupt'], out(2))
        run(3)
        check('jupyter: an error stops the cell', pump(a, lambda: not kernel().busy, 15) and out(3) == ['FakeError: boom'] and 'failed' in a.status_text, out(3))
        a.save_buffer(b)
        saved = json.loads(d.read('k.ipynb'))
        check('jupyter: saved with the results and the kernel', saved['metadata']['kernelspec']['name'] == 'fake' and
              saved['cells'][0]['source'] == ['print hello\n', 'value 42'] and saved['cells'][0]['outputs'][0]['text'] == ['hello\n'], saved['cells'][0])
        a.kernel_dialog()
        names = [i.label for i in a.popups[-1].items]
        check('jupyter: Notebook Kernel… lists the IDE\'s Python and the installed kernels', names[0].startswith('Python') and 'Fake Kotlin' in names, names)
        a.popups[-1].on_select(a.popups[-1].items[0])
        a.popups.clear()
        check('jupyter: back to Python: the marks become those of Python', b.lines[0] == '# %%' and b.language == 'python', b.lines[:3])
        proc = kernel().proc if a.kernels else None
        check('jupyter: the old kernel ends', proc is None or pump(a, lambda: proc.poll() is not None, 10))
    finally:
        a.stop_services()

def dying_kernel_test(j):
    """A kernel that ends at once is started again; one that always ends says why in the cell."""
    from tidea import notebook
    d = Dir()
    flag = d.path('died')
    fake = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fake_kernel.py')
    d.write('dying.py', ('import os, sys, runpy\nif not os.path.exists(%r):\n    open(%r, "w").write("x")\n    print("cannot bind", flush=True)\n'
                         '    sys.exit(3)\nrunpy.run_path(%r, run_name="__main__")\n' % (flag, flag, fake)).encode())
    j.write('kernels/dying/kernel.json', json.dumps({'argv': [sys.executable, d.path('dying.py'), '{connection_file}'], 'display_name': 'Dying',
                                                     'language': 'kotlin'}).encode())
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['print hello']}],
          'metadata': {'kernelspec': {'name': 'dying', 'language': 'kotlin'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('k.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['k.ipynb'])

    def out():
        return [line for o in a.buf.cells()[0][0]['outputs'] for line in notebook.output_text(o)]
    try:
        a.buf.move_to(1, 0)
        a.run_cells('one')
        k = next(iter(a.kernels.values()))
        check('jupyter: a kernel that ends at once is started again', pump(a, lambda: not k.busy, 30) and out() == ['hello'] and k.jk.starts == 2,
              (out(), k.jk.starts))
        j.write('kernels/dying/kernel.json', json.dumps({'argv': [sys.executable, '-c', 'print("boom: a module is missing"); raise SystemExit(1)',
                                                                  '{connection_file}'], 'display_name': 'Dying', 'language': 'kotlin'}).encode())
        a.restart_notebook()
        a.run_cells('one')
        check('jupyter: one that always ends says why', pump(a, lambda: not a.kernels or not next(iter(a.kernels.values())).busy, 30) and
              'boom: a module is missing' in out() and 'has ended' in a.status_text, (out(), a.status_text))
    finally:
        a.stop_services()


def ipykernel_test(spec):
    from tidea import notebook
    d = Dir()
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['import time\nprint(6 * 7)\n21 * 2']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['while True:\n    time.sleep(0.05)']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['name = input("who? ")\nname.upper()']}],
          'metadata': {'kernelspec': {'name': spec['name'], 'language': 'python', 'display_name': spec.get('display_name', '')}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('i.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['i.ipynb'])
    b = a.buf
    b.jupyter_spec = spec

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))
    try:
        b.move_to(1, 0)
        a.run_cells('one')
        check('ipykernel: a cell runs', pump(a, lambda: a.kernels and not kernel().busy, 120) and out(0) == ['42', '42'], (out(0), a.status_text,
              a.kernels and ''.join(kernel().jk.output[-10:])))
        b.move_to(b.cells()[1][1] + 1, 0)
        a.run_cells('one')
        pump(a, lambda: False, 1)
        a.action_stop()
        check('ipykernel: Stop interrupts it', pump(a, lambda: not kernel().busy, 20) and 'KeyboardInterrupt' in str(out(1)), out(1))
        b.move_to(b.cells()[2][1] + 1, 0)
        a.run_cells('one')
        check('ipykernel: input() asks', pump(a, lambda: a.popups, 30))
        typed(a, 'ann')
        keys(a, 'Enter')
        check('ipykernel: and gets the answer', pump(a, lambda: not kernel().busy, 20) and out(2)[-1] == "'ANN'", out(2))
    finally:
        a.stop_services()

def r_kernel_test(spec):
    from tidea import notebook
    d = Dir()
    nb = {'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['x <- 6 * 7\nprint(x)\nx + 1']},
                    {'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['stop("boom")']}],
          'metadata': {'kernelspec': {'name': spec['name'], 'language': 'R', 'display_name': 'R'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d.write('r.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['r.ipynb'])
    b = a.buf

    def out(i):
        return [line for o in b.cells()[i][0]['outputs'] for line in notebook.output_text(o)]

    def kernel():
        return next(iter(a.kernels.values()))
    try:
        b.move_to(1, 0)
        a.run_cells('one')
        check('R: a cell runs in IRkernel', pump(a, lambda: a.kernels and not kernel().busy, 180) and '[1] 42' in out(0) and '[1] 43' in out(0),
              (out(0), a.status_text, a.kernels and ''.join(kernel().jk.output[-10:])))
        b.move_to(b.cells()[1][1] + 1, 0)
        a.run_cells('one')
        check('R: an error', pump(a, lambda: not kernel().busy, 60) and 'boom' in str(out(1)), out(1))
    finally:
        a.stop_services()


def folder_tests():
    d = Dir()
    d.write('front/app.js', b'function greet() {}\n')
    d.write('back/src/Api.java', b'public class Api {\n    public static void main(String[] a) { System.out.println("from " + "back"); }\n}\n')
    d.write('back/tool.py', b'import os\ndef needle():\n    pass\nprint("ran in", os.path.basename(os.getcwd()))\n')
    front, back = d.path('front'), d.path('back')
    if shutil.which('git'):
        for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'x']):
            subprocess.run(['git'] + args, cwd=back, check=True)
    a = make_app(front, ['app.js'])
    a.add_folder_dialog()
    a.popups[-1].fields[0].edit.text = '../back'
    keys(a, 'Enter')
    names = [(n.name, n.depth) for n in a.tree_nodes]
    check('folders: both are in the tree', ('front', 0) in names and ('back', 0) in names and 'back' in screen_text(a), names)
    a.add_folder_dialog()
    a.popups[-1].fields[0].edit.text = back + '/src'
    keys(a, 'Enter')
    check('folders: no folder twice', a.popups and 'already' in a.popups[-1].error)
    a.popups.clear()
    check('folders: searched together', {os.path.basename(f) for f in a.project.all_files()} >= {'app.js', 'Api.java', 'tool.py'} and d.path('back/tool.py') not in a.project.walk_files())
    a.delete_path(back)
    a.rename_path(back)
    check('folders: the folder itself is safe', not a.popups and os.path.isdir(back))
    a.open_file(d.path('back/tool.py'))
    a.select_path(d.path('back/tool.py'))
    check('folders: the tree follows the editor there', a.tree_nodes[a.tree_sel].path == d.path('back/tool.py'))
    a.action_run()
    check('folders: a script runs where it is', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'ran in back' in str(a.run_console.snapshot()), a.run_console.snapshot())
    if shutil.which('git'):
        a.buf.lines[1] = 'def changed():'
        a.buf.touch()
        a.save_buffer(a.buf)
        a.tree_git_next = 0
        a.tree_git_tick()
        check('folders: colours and marks of the other Git', pump(a, lambda: a.tree_git.get(d.path('back/tool.py')) == 'blue', 10) and pump(a, lambda: 1 in a.vcs_marks(a.buf)[0], 10), (a.tree_git, a.vcs_marks(a.buf)))
        a.git_follow()
        check('folders: Git follows the open file to its repository', a.git.root == back and 'back' in a.status_text, (a.git.root, a.status_text))
        for k in ('GIT_AUTHOR', 'GIT_COMMITTER'):
            os.environ.setdefault(k + '_NAME', 't')
            os.environ.setdefault(k + '_EMAIL', 't@t')
        error = a.git_commit_with([d.path('back/tool.py')], 'in back')
        check('folders: a commit goes to that repository', not error and pump(a, lambda: 'in back' in subprocess.run(['git', 'log', '-1', '--format=%s'], cwd=back, capture_output=True, text=True).stdout, 15),
              subprocess.run(['git', 'log', '-3', '--format=%s'], cwd=back, capture_output=True, text=True).stdout)
        a.open_file(d.path('front/app.js'))
        a.git_follow()
        check('folders: and back to the main folder', a.git is getattr(a, 'main_git', None) and a.git.root != back, a.git.root)
    # tests of the other folder run there
    d.write('back/test_tool.py', b'def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 1 == 2\n')
    real_pytest = subprocess.run([sys.executable, '-c', 'import pytest'], capture_output=True).returncode == 0
    if not real_pytest:
        d.write('back/pytest.py', FAKE_PYTEST_RUN)
    a.open_file(d.path('back/test_tool.py'))
    a.run_tests()
    check('folders: tests of another folder run in it', pump(a, lambda: getattr(a, 'test_results', None), 60) and {r[1] for r in a.test_results} >= {'test_one', 'test_two'} and
          not os.path.exists(d.path('front/out')), (a.status_text, a.test_results, a.lists['Tests'][:3]))
    a.test_results = []
    a.save_workspace()
    a = make_app(front)
    check('folders: they are remembered', a.project.folders == [back])
    a.open_file(d.path('back/src/Api.java'))
    a.action_run()
    check('folders: Java needs its main folder', a.popups and a.popups[-1].title == 'Main folder')
    press(a, 'Make It')
    check('folders: the main folder changes, the tabs stay', a.project.root == back and a.project.folders == [front] and a.buf.name == 'Api.java', (a.project.root, a.project.folders, a.buf and a.buf.name))
    a.popups.clear()
    check('folders: and the program runs', pump(a, lambda: 'from back' in str(a.run_console.snapshot()), 40), (a.status_text, a.run_console.snapshot()))
    a.term.h, size = 20, a.term.h
    a.open_menu(6)
    last = a.popups[-1].items[-1][0]
    hidden = last not in screen_text(a)
    keys(a, 'Up')
    shown = screen_text(a)
    check('long menus scroll on low screens', hidden and last in shown and '▲' in shown and a.popups[-1].sel == len(a.popups[-1].items) - 1, shown)
    keys(a, 'Down')
    check('and back', a.popups[-1].top == 0 if screen_text(a) else False)
    a.popups.clear()
    a.term.h = size
    a.remove_folder(front)
    check('folders: removed from the window only', a.project.folders == [] and os.path.isfile(d.path('front/app.js')))
    a.stop_services()


# ================================================================ search everywhere
def search_tests():
    d = Dir()
    for i in range(200):
        d.write('p%d/f%d.py' % (i % 5, i), ('def run_%d(a):\n    pass\n\nclass Thing%d:\n    def stop(self):\n        pass\n' % (i, i)).encode())
    a = make_app(d.root, ['p1/f1.py'])
    a.search_everywhere('Symbols')
    p = a.popups[-1]
    typed(a, 'run_1')
    check('a big project: the search opens before the files are read', a._sym_busy and not p.view)
    pump(a, lambda: not a._sym_busy)
    check('and fills itself', len(p.view) > 100 and p.view[0].label == 'run_1', len(p.view))
    keys(a, 'Down', 'Down')
    chosen = p.view[p.sel].label
    d.write('p0/new.py', b'def run_1a():\n    pass\n')
    a._sym_time = 0
    a.symbol_index()
    pump(a, lambda: not a._sym_busy)
    check('new symbols do not move the selection', p.view[p.sel].label == chosen and any(i.label == 'run_1a' for i in p.view), (chosen, p.view[p.sel].label))
    typed(a, '99')
    narrow = [i.label for i in p.view]
    keys(a, 'Backspace', 'Backspace', 'Backspace')
    wide = len(p.view)
    typed(a, '199')
    check('typing on and back', narrow == ['run_199'] == [i.label for i in p.view] and wide > 150, (narrow, wide))
    keys(a, 'Enter')
    check('Enter opens the symbol', a.buf.name == 'f199.py' and a.buf.row == 0)
    a.buf.set_text('def unsaved_one():\n    pass\n')
    a._sym_time = 0
    a.symbol_index()
    pump(a, lambda: not a._sym_busy)
    check('unsaved text counts', any(s[0] == 'unsaved_one' for s in a.symbol_index()) and not any(s[0] == 'run_199' for s in a.symbol_index()))
    small = Dir()
    small.write('a.py', b'def only():\n    pass\n')
    a = make_app(small.root, ['a.py'])
    a.search_everywhere('Symbols')
    check('a small project: symbols at once', [i.label for i in a.popups[-1].view] == ['only'])


# ================================================================ assembly in the editor
def assembly_editor_tests():
    from tidea import asm
    d = Dir()
    d.write('a.asm', b'')
    d.write('b.s', b'main: ret\n')
    a = make_app(d.root, ['a.asm'])
    b = a.buf
    check('assembly files', [f.name for f in (b, a.open_file(d.path('b.s')))] == ['a.asm', 'b.s'] and b.lang == a.buf.lang == 'asm')
    a.open_file(b.path)
    typed(a, 'main:')
    keys(a, 'Enter')
    typed(a, "mov eax, 5 ; don't")
    keys(a, 'Enter')
    typed(a, 'ret')
    check('indentation after a label, apostrophes in comments', b.lines == ['main:', "    mov eax, 5 ; don't", '    ret'], b.lines)
    b.move_to(1, 0)
    keys(a, 'C-/')
    once = b.lines[1]
    b.move_to(1, 0)
    keys(a, 'C-/')
    check('comments', (once, b.lines[1]) == (";    mov eax, 5 ; don't", "    mov eax, 5 ; don't"), (once, b.lines[1]))
    b.set_text('section .text\nmain:mov   eax,5;c\n\tret')
    a.reformat_code()
    check('formatting', b.lines == ['section .text', 'main: mov eax, 5  ;c', '    ret'], b.lines)
    keys(a, 'C-z')
    check('undoing it', b.lines[1] == 'main:mov   eax,5;c')
    b.set_text('section .text\nmain:\n    mov eax, 5\n    inc eax\n    dec eax\n    ret')
    b.anchor, b.row, b.col = (3, 0), 4, 4
    keys(a, 'C-M-m')
    if asm.ARM:
        a.popups.clear()
    else:
        keys(a, 'C-u')
        typed(a, 'main')
        keys(a, 'Enter')
        check('extract procedure: a used name is refused', a.popups and 'used' in a.popups[-1].error)
        keys(a, 'C-u')
        typed(a, 'work')
        keys(a, 'Enter')
        check('extract procedure', b.lines == ['section .text', 'main:', '    mov eax, 5', '    call work', '    ret', '', 'work:', '    inc eax', '    dec eax', '    ret'], b.lines)
        keys(a, 'C-z')
        check('one step to undo', b.lines[3] == '    inc eax')
    b.set_text(asm.hello()[1] if not asm.ARM else 'global main\nhello: db 1\nsection .text\nmain:\n.next:\n    jmp .next\n')
    a.file_structure()
    labels = [i.label for i in a.popups.pop().items]
    check('structure: labels and data', 'hello' in labels and any(x.endswith('main') for x in labels) and '    .next' in labels, labels)
    a.search_everywhere('Symbols')
    typed(a, 'main')
    check('symbols', any('main' in i.label and i.right == 'a.asm' for i in a.popups.pop().view))
    shown = screen_text(a)
    check('a run mark next to main', any('▶' in line and 'main:' in line for line in shown.split('\n')))
    row = next(i for i, line in enumerate(b.lines) if 'jmp .next' in line or 'jle .next' in line)
    b.move_to(row, b.lines[row].index('next') + 1)
    a._rename_in_buffer(b, 'next', 'again')
    check('renaming a local label', '.again:' in b.text() and 'next' not in b.text(), b.text())
    for fn in (a.reformat_code, a.change_signature_action, a.extract_variable_action, a.inline_action, a.surround_with, a.generate, a.quick_fix):
        before = b.text()
        fn()
        a.popups.clear()
        check('%s leaves assembly alone' % fn.__name__, b.text() == before)
    for text, gas, want in (('mov rax, 0ffh ; c', False, ['keyword', 'builtin', 'op', 'number', 'comment']),
                            ("x: db 'C:\\', 0", False, ['method_decl', 'op', 'annotation', 'string', 'op', 'number']),
                            ('movq $5, %rax # c', True, ['keyword', 'op', 'number', 'op', 'builtin', 'comment']),
                            ('.section .text', True, ['annotation', 'op', 'ident'])):
        got = [k for _, _, k in asm.tokenize(text, 0, gas)[0]]
        check('assembly colors: %s' % text, got == want, got)
    rnd, bad = random.Random(2), None
    for _ in range(20000):
        line = ''.join(rnd.choice(['mov ', 'rax', '%', '$', '.', ':', ';', '#', '"', "'", '`', '\\', '/*', '*/', '//', '5', 'h', ' ', 'я', ',', 'b.eq', 'db ']) for _ in range(rnd.randrange(12)))
        for gas in (False, True):
            toks, _ = asm.tokenize(line, rnd.choice([0, 0, 1]), gas)
            ends = [0] + [x for t in toks for x in t[:2]]
            if ends != sorted(ends) or ends[-1] > len(line):
                bad = (line, toks)
    check('assembly tokens are ordered', bad is None, bad)
    out = asm.parse_output("a.asm:5: error: parser: instruction expected\na.asm:6: warning: label alone [-w+label-orphan]\n"
                           "/usr/bin/ld: /p/m.s:3:(.text+0x1): undefined reference to `foo'\nC:\\x\\a.asm:7: error: bad\nmain.S:3:10: fatal error: x.h: No such file\n", '/p')
    check('assembler messages', [(os.path.basename(p.replace('\\', '/')), r, s) for p, r, c, s, m in out] ==
          [('a.asm', 4, 'ERROR'), ('a.asm', 5, 'WARNING'), ('m.s', 2, 'ERROR'), ('a.asm', 6, 'ERROR'), ('main.S', 2, 'ERROR')], out)


# ================================================================ debugger connections
def connection_tests():
    import queue
    from tidea.debugger import PythonBackend
    from tidea.debugx import DapBackend

    class Reset:
        def readline(self):
            raise ConnectionResetError(10054, 'reset by the stopped program')

    for cls, field in ((PythonBackend, 'error'), (DapBackend, 'message')):
        backend = cls.__new__(cls)
        answer = queue.Queue()
        backend.pending = {1: answer}
        backend.program = type('Program', (), {'finished': lambda self, code: None})()
        (backend._read if cls is PythonBackend else backend._reader)(Reset())
        check('%s: a reset connection ends the waiting' % cls.__name__, field in answer.get(timeout=1))


# ================================================================ compilers
def toolchain_tests():
    from tidea import javatools, toolchains
    d = Dir()
    cls = 'public class %s { public static void main(String[] a) { System.out.println("Привет".length() + "Привет"); } }\r\n'
    files = [d.write('Ru.java', (cls % 'Ru').encode('cp1251')), d.write('Bom.java', textfile.BOM + (cls % 'Bom').encode())]
    plain = d.write('Plain.java', (cls % 'Plain').encode())
    check('only unusual sources are copied for the compiler', javatools.utf8_copy(plain) == '' and all(javatools.utf8_copy(f) for f in files))
    check('encoding for a compiler', (textfile.common_encoding(files[:1]), textfile.common_encoding([plain]), textfile.common_encoding([files[0], plain])) ==
          ('windows-1251', 'utf-8', 'utf-8'))
    if javatools.java_bin():
        h = javatools.Helper()
        out = d.path('out')
        args = []
        for f in files + [plain]:
            args += [f, javatools.utf8_copy(f)]
        rows = h.request('BUILD', '', out, '', *args)
        h.close()
        runs = [subprocess.run([javatools.java_bin(), '-Dstdout.encoding=UTF-8', '-Dfile.encoding=UTF-8', '-cp', out, c], capture_output=True).stdout.strip()
                for c in ('Ru', 'Bom', 'Plain')]
        check('Java builds windows-1251 sources and a BOM', runs == ['6Привет'.encode()] * 3, (rows, runs))

    check('language list', toolchains.parse('C++, ts,kotlin,js') == ['java', 'cpp', 'javascript', 'kotlin'] and toolchains.parse(' ') == [], toolchains.parse('C++, ts,kotlin,js'))
    try:
        toolchains.parse('java,cobol')
        check('unknown language', False)
    except ValueError as e:
        check('unknown language', str(e) == 'cobol')
    calls = []
    saved = toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install
    ready = {'python'}
    toolchains.winget = toolchains.system_install = lambda what, extra=None: calls.append(what) or what not in ('GoLang.Go', 'go')
    toolchains.installed = lambda key: key in ready or (key == 'cpp' and len(calls) == 2)

    def broken():
        raise OSError('checksum mismatch')
    toolchains.install_kotlin = broken
    try:
        n = toolchains.install(['python', 'go', 'kotlin', 'cpp'])
        check('installing languages: skips what is there, goes on after an error', n == 2 and len(calls) == 2, (n, calls))
        check('installing languages: tools the IDE does not find are an error', toolchains.install(['asm']) == 1)
    finally:
        toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install = saved
    setup = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'packaging', 'windows', 'tidea.iss'), encoding='utf-8-sig').read()
    import re
    check('the setup program offers the same languages', set(re.findall(r"AddLanguage\(\d, '(\w+)'", setup)) == set(toolchains.LANGUAGES))


# ================================================================ AI assistants
FAKE_OPENCODE = r"""#!%s
import json, os, sys, time
args, here = sys.argv[1:], os.getcwd()
def out(kind, **data):
    print(json.dumps({'type': kind, 'timestamp': int(time.time() * 1000), 'sessionID': 'ses_1', **data}), flush=True)
def tool(name, inp, **state):
    out('tool_use', part={'tool': name, 'state': {'status': 'completed', 'input': inp, **state}})
def put(name, text):
    os.makedirs(os.path.dirname(os.path.join(here, name)), exist_ok=True)
    open(os.path.join(here, name), 'w').write(text)
if args[:2] == ['session', 'list']:
    print(json.dumps([{'id': 'ses_9', 'title': 'Old talk', 'updated': 1000, 'directory': here},
                      {'id': 'ses_8', 'title': 'Elsewhere', 'updated': 1000, 'directory': '/'}]))
    sys.exit()
if args[:2] == ['session', 'export']:
    print(json.dumps({'messages': [{'type': 'user', 'text': 'hi\n\n<ide_instructions>x'}, {'type': 'idle'},
                                   {'type': 'assistant', 'content': [{'type': 'text', 'text': 'hello'}, {'type': 'tool'}]}]}))
    sys.exit()
prompt = sys.stdin.read()
json.dump({'args': args, 'prompt': prompt, 'config': os.environ.get('OPENCODE_CONFIG_CONTENT', '')}, open(os.environ['FAKE_LOG'], 'w'))
if prompt.startswith('old version'):
    sys.exit('Unknown argument: standalone')
if prompt.startswith('wait'):
    out('text', part={'text': 'thinking'})
    time.sleep(60)
if prompt.startswith('broken'):
    out('error', error={'type': 'unknown', 'message': 'No model'})
    sys.exit(1)
out('step_start', part={})
if prompt.startswith('edit'):
    out('text', part={'text': 'Let me look.'})
    put('a.txt', 'changed\n')
    tool('edit', {'path': 'a.txt', 'oldString': 'x', 'newString': 'y'})
    put('new/b.txt', 'b\n')
    tool('write', {'path': os.path.join(here, 'new', 'b.txt'), 'content': 'b'})
    if os.path.exists('gone.txt'):
        os.remove('gone.txt')
    put('out/c.txt', 'generated\n')
    tool('patch', {'patchText': '*** Begin Patch\n*** Delete File: gone.txt\n*** Update File: out/c.txt\n*** End Patch'})
    out('tool_use', part={'tool': 'shell', 'state': {'status': 'error', 'input': {'command': 'rm -rf /'}, 'error': 'Permission denied: shell'}})
    out('step_finish', part={'cost': 0.5})
    out('step_start', part={})
out('text', part={'text': 'Done.'})
"""

FAKE_CLAUDE = r"""#!%s
import json, os, sys
prompt = sys.stdin.read()
def out(**ev):
    print(json.dumps(ev), flush=True)
json.dump({'args': sys.argv[1:], 'prompt': prompt, 'key': os.environ.get('ANTHROPIC_API_KEY')}, open(os.environ['FAKE_LOG'], 'w'))
out(type='system', subtype='init', session_id='c1')
out(type='assistant', message={'content': [{'type': 'text', 'text': 'Hello'}]})
out(type='result', session_id='c1', total_cost_usd=0.1, result='Hello', permission_denials=[{'tool_name': 'Bash', 'tool_input': {'command': 'rm x'}}])
"""


def assistant_tests():
    from tidea import opencode, updater
    from tidea.assistant import ai_text
    old_settings, old_path = dict(updater.settings()), os.environ['PATH']

    def choose(value):
        updater.save_settings({**updater.settings(), 'assistant': value})
    d = Dir()
    d.write('a.txt', 'Привет\r\n'.encode('cp1251'))
    d.write('gone.txt', b'old\n')
    d.write('out/c.txt', b'built\n')
    a = make_app(d.root, ['a.txt'])
    a.bottom_tab = 'Run'
    a.resync_terminal = lambda: None
    labels = lambda: [it[0] for _, items in a.menus() for it in items if it]
    check('Claude alone is the default', a.ai_tabs() == ('Claude',) and 'Ask Claude…' in labels() and 'OpenCode' not in labels(), a.ai_tabs())
    a.settings_dialog()
    dialog = a.popups.pop()
    field = next(f for f in dialog.fields if f.label.startswith('AI assistant'))
    next(f for f in dialog.fields if f.label.startswith('Interface language')).choice = 1
    for i, (value, tabs) in enumerate((('claude', ['Claude']), ('opencode', ['OpenCode']), ('both', ['Claude', 'OpenCode']))):
        field.choice = i
        err = dialog.on_ok([f.value for f in dialog.fields])
        a.popups.clear()
        check('settings: %s' % value, not err and updater.settings()['assistant'] == value and
              [t for t in a.visible_bottom_tabs() if t in ('Claude', 'OpenCode')] == tabs, (err, a.visible_bottom_tabs()))
        if value == 'opencode':
            check('menus name the chosen assistant', 'Ask OpenCode…' in labels() and not any('Claude' in x for x in labels()), labels())
    a.show_bottom('OpenCode', focus=True)
    a.show_bottom('Run')
    check('the last used assistant answers', a.ai_name() == 'OpenCode')
    a.show_bottom('OpenCode')
    choose('claude')
    a.ai_tab_check()
    check('the window of a switched off assistant is not left open', a.bottom_tab == 'Claude' and 'Claude' in screen_text(a))
    check('names of tool windows stay', ai_text('Claude', 'OpenCode') == 'Claude' and ai_text('Claude Code (full screen)', 'OpenCode') == 'OpenCode (full screen)')

    rules = lambda mode: {(r['action'], r['resource']): r['effect'] for r in opencode.mode_config(mode)['agents']['build']['permissions']}
    check('Ask cannot edit or run commands', rules('ask')[('edit', '*')] == rules('ask')[('shell', '*')] == 'deny' and 'allow' not in rules('ask').values())
    check('Code runs only development commands', ('edit', '*') not in rules('code') and rules('code')[('shell', '*')] == 'deny' and
          rules('code')[('shell', 'javac *')] == 'allow' and ('shell', 'rm *') not in rules('code'))
    check('Full has no limits', opencode.mode_config('full') == {})

    if os.name != 'nt':
        exe = d.path('../fake-bin/opencode')
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        with open(exe, 'w') as f:
            f.write(FAKE_OPENCODE.replace('%s', sys.executable, 1))
        os.chmod(exe, 0o755)
        os.environ['PATH'] = os.path.dirname(exe) + os.pathsep + old_path
        os.environ['FAKE_LOG'] = log = os.path.join(HOME, 'opencode.json')
        choose('both')
        a.show_bottom('OpenCode', focus=True)
        ch = a.claude_chat()

        def until(test, seconds=15):
            end = time.time() + seconds
            while time.time() < end:
                a.process_queue()
                if test():
                    return True
                time.sleep(0.02)
            return False

        def sent():
            with open(log) as f:
                return json.load(f)

        def ask(text):
            finished = []
            real, a.post = a.post, lambda fn: (finished.append(1) if getattr(fn, '__name__', '') == 'done' else None, real(fn))[1]
            a.claude_send(text)
            ok = until(lambda: finished and not ch.busy)
            a.process_queue()
            a.post = real
            return ok
        try:
            check('OpenCode answers', ask('edit the files'), ch.snapshot())
            texts = [e[1] for e in ch.snapshot() if e[0] == 'assistant']
            check('its answer is shown', texts == ['Let me look.', 'Done.'] and ch.session_id == 'ses_1' and ch.cost == 0.5, ch.snapshot())
            check('a refused command is explained', any('Not allowed in Code mode: shell rm -rf /' in e[1] for e in ch.snapshot()), ch.snapshot())
            check('the prompt has the context, the run its rules', 'ide_context' in sent()['prompt'] and '--standalone' in sent()['args'] and
                  '"javac *"' in sent()['config'] and '--auto' not in sent()['args'], sent()['args'])
            check('changed files are offered for review', a.popups and 'OpenCode changed 3 files' in a.popups[-1].title, [getattr(p, 'title', p) for p in a.popups])
            review, first = a.claude_pending, a.popups[-1]
            check('files in build folders cannot be reverted by mistake', d.path('out/c.txt') not in review[2], review[2])
            d.write('other.txt', b'2\n')
            a.claude_review_offer({d.path('other.txt'): b'1\n'}, 'Claude')      # the other assistant finishes meanwhile
            a.popups = [first]
            press(a, 'Revert All')
            check('Revert All restores exactly these files', d.read('a.txt') == 'Привет\r\n'.encode('cp1251') and d.read('gone.txt') == b'old\n' and
                  not os.path.exists(d.path('new/b.txt')) and d.read('other.txt') == b'2\n' and d.read('out/c.txt') == b'generated\n')
            a.popups.clear()
            ch.mode = 'full'
            ask('hello')
            check('the conversation goes on; Full approves everything', sent()['args'][-3:] == ['--auto', '--session', 'ses_1'] and not sent()['config'], sent())
            ch.mode = 'code'
            ask('old version')
            check('an old OpenCode is explained', any(opencode.UPGRADE_HINT in e[1] for e in ch.snapshot() if e[0] == 'error'), ch.snapshot())
            ask('broken')
            check('errors are shown', ch.snapshot()[-1] == ['error', 'No model'], ch.snapshot()[-1])
            a.claude_send('wait')
            until(lambda: ch.snapshot()[-1][1] == 'thinking')
            check('both can work at the same time', ch.busy and not (a.show_bottom('Claude'), a.claude_chat().busy)[1])
            a.show_bottom('OpenCode')
            ch.stop()
            check('Stop', until(lambda: not ch.busy) and ch.snapshot()[-1] == ['info', 'Stopped.'], ch.snapshot()[-1])
            a.claude_send('wait')
            until(lambda: ch.snapshot()[-1][1] == 'thinking')
            ch.new_chat()
            time.sleep(0.3)
            check('a new chat starts empty', not ch.busy and ch.session_id is None and ch.snapshot() == [], ch.snapshot())
            a.claude_sessions_popup()
            check('conversations of this folder', until(lambda: a.popups) and [i.label for i in a.popups[-1].items] == ['Old talk'])
            p = a.popups.pop()
            p.on_select(p.items[0])
            check('an old conversation is continued', until(lambda: ch.session_id == 'ses_9') and
                  ch.snapshot()[:2] == [['user', 'hi'], ['assistant', 'hello']], ch.snapshot())
            ask('hello')
            check('… in a copy', sent()['args'][-3:] == ['--session', 'ses_9', '--fork'], sent()['args'])
            got = []
            a.ai_oneshot('edit', lambda text, err: got.append((text, err)))
            check('short questions: only the answer, read-only', until(lambda: got) and got == [('Done.', '')] and '"edit"' in sent()['config'], got)
            got.clear()
            a.ai_oneshot('broken', lambda text, err: got.append((text, err)))
            check('short questions: errors', until(lambda: got) and got == [('', 'No model')], got)

            claude = os.path.join(os.path.dirname(exe), 'claude')
            with open(claude, 'w') as f:
                f.write(FAKE_CLAUDE.replace('%s', sys.executable, 1))
            os.chmod(claude, 0o755)
            a.show_bottom('Claude', focus=True)
            ch = a.claude_chat()
            os.environ['ANTHROPIC_API_KEY'] = 'x'
            ask('hi')
            del os.environ['ANTHROPIC_API_KEY']
            check('Claude answers', [e[1] for e in ch.snapshot()][:2] == ['hi', 'Hello'] and 'Not allowed in Code mode: Bash rm x' in ch.snapshot()[2][1] and
                  sent()['key'] is None and 'acceptEdits' in sent()['args'], (ch.snapshot(), sent()))
            ask('again')
            check('Claude continues its conversation', sent()['args'][-2:] == ['--resume', 'c1'], sent()['args'])

            before = opencode.Snapshot(a.project)
            before.scan()
            t = time.time()
            d.write('a.txt', b'typed by the user\n')
            os.utime(d.path('a.txt'), (t - 5, t - 5))
            d.write('other.txt', b'changed by the assistant\n')
            os.utime(d.path('other.txt'), (t + 5, t + 5))
            before.scan(until=t)
            check('edits the user makes meanwhile are kept by Revert', before.before(d.path('a.txt')) == b'typed by the user\n' and
                  before.before(d.path('other.txt')) == b'2\n' and before.before(d.path('x.txt')) is None and
                  before.before('/etc/hosts') is opencode.UNKNOWN)
        finally:
            for c in a.ai_chats.values():
                c.stop()
            os.environ['PATH'] = old_path
    updater.save_settings(old_settings)


# ================================================================ language servers in the interface
def server_tests():
    from tidea import lsp
    for line, col, units in (('abc', 2, 2), ('😀b', 1, 2), ('я😀😀x', 3, 5), ('😀', 5, 6), ('', 0, 0)):
        check('UTF-16 columns: %r' % line, lsp.from_units(line, units) == col and (col > len(line) or lsp.to_units(line, col) == units))
    check('edits after emoji', lsp.apply_text_edits(['"😀" a a'], [(0, 5, 0, 6, 'bb'), (0, 7, 0, 8, 'cc')]) == ['"😀" bb cc'],
          lsp.apply_text_edits(['"😀" a a'], [(0, 5, 0, 6, 'bb'), (0, 7, 0, 8, 'cc')]))

    d = Dir()
    d.write('main.rs', b'fn main() {}\n')
    d.write('deep.rs', b'struct A;\nimpl A {\n    const fn hidden_one() {}\n}\n')
    a = make_app(d.root, ['main.rs'])

    class Client:
        name, dead, lang = 'fake-server', False, 'rust'
        capabilities = {'documentSymbolProvider': True, 'workspaceSymbolProvider': True}
        asked = []

        def sync(self, path, text):
            pass

        def outline(self, path):
            return [(0, 'from_server', 'fn()', 12, 0, 3)]

        def workspace_symbols(self, query):
            self.asked.append(query)
            return [('hidden_one', 'A', 12, d.path('deep.rs'), 2, 13), ('main', '', 12, d.path('main.rs'), 0, 3), ('hidden_std', '', 12, '/usr/lib/x.rs', 0, 0)]
    a.lsp = lsp.LspManager(a)
    a.lsp.clients['rust'] = c = Client()
    c.ready = type('Ready', (), {'is_set': staticmethod(lambda: True), 'wait': staticmethod(lambda t: True)})
    a.file_structure()
    check('structure from the server', [(i.label, i.value) for i in a.popups.pop().items] == [('from_server', (0, 3))])
    a.show_structure = True
    typed(a, '// ')
    check('the structure window does not wait', 'from_server' in screen_text(a))
    c.dead = True
    a.buf.set_text('fn main() {}\n')
    a.file_structure()
    check('without the server: the own structure', [i.label for i in a.popups.pop().items] != ['from_server'])
    c.dead = False
    a.buf.set_text('fn main() {}\n')
    a.search_everywhere('Symbols')
    p = a.popups[-1]
    typed(a, 'hidden')
    check('symbols only the server knows', pump(a, lambda: p.view) and [(i.label, i.value) for i in p.view] == [('hidden_one', (d.path('deep.rs'), 2, 13))],
          [(i.label, i.value) for i in p.view])
    check('one question for a typed word', c.asked == ['hidden'], c.asked)
    for _ in 'hidden':
        keys(a, 'Backspace')
    typed(a, 'main')
    pump(a, lambda: c.asked[-1] == 'main')
    pump(a, lambda: False, 0.3)
    check('no symbol twice', [i.label for i in p.view] == ['main'], [i.label for i in p.view])
    keys(a, 'Esc')

    class App:
        project = a.project
        buffers = []
        failed = None
        post = staticmethod(lambda fn: fn())

        def lsp_failed(self, client):
            self.failed = client.name
    if os.name != 'nt':
        from tidea.lsp import path_to_uri as uri
        here = Dir()
        for name in ('old.rs', 'dead.rs', 'kept.rs'):
            here.write(name, name.encode())
        a2 = make_app(here.root, ['old.rs', 'dead.rs'])
        text = lambda new: [{'range': {'start': {'line': 0, 'character': 0}, 'end': {'line': 0, 'character': 0}}, 'newText': new}]  # noqa: E731
        n = a2.apply_workspace_edit({'documentChanges': [
            {'kind': 'create', 'uri': uri(here.path('sub/new.rs'))}, {'textDocument': {'uri': uri(here.path('sub/new.rs'))}, 'edits': text('mod x;')},
            {'kind': 'rename', 'oldUri': uri(here.path('old.rs')), 'newUri': uri(here.path('moved/to.rs'))},
            {'textDocument': {'uri': uri(here.path('moved/to.rs'))}, 'edits': text('// ')}, {'kind': 'delete', 'uri': uri(here.path('dead.rs'))}]})
        check('a server creates, renames and deletes files', n == 4 and here.read('sub/new.rs') == b'mod x;' and here.read('moved/to.rs') == b'old.rs' and
              [(b.path, b.text()) for b in a2.buffers] == [(here.path('moved/to.rs'), '// old.rs')] and not os.path.exists(here.path('dead.rs')),
              (n, [(b.path, b.text()) for b in a2.buffers], a2.status_text))
        check('a deleted file is in the local history', [open(s['file']).read() for s in a2.history.list(here.path('dead.rs'))] == ['dead.rs'])
        outside = Dir()
        outside.write('x.rs', b'mine')
        for change in ({'kind': 'delete', 'uri': uri(outside.path('x.rs'))}, {'kind': 'create', 'uri': uri(here.path('kept.rs'))},
                       {'kind': 'delete', 'uri': uri(here.path('sub'))}, {'kind': 'rename', 'oldUri': uri(here.path('kept.rs')), 'newUri': uri(outside.path('y.rs'))}):
            a2.apply_workspace_edit({'documentChanges': [change, {'textDocument': {'uri': uri(here.path('kept.rs'))}, 'edits': text('BAD')}]})
        check('refused steps stop the whole edit', outside.read('x.rs') == b'mine' and here.read('kept.rs') == b'kept.rs' and here.read('sub/new.rs') == b'mod x;')

        class Server:
            lang, name, dead, stopped = 'rust', 'fake', True, False
            versions = {}
        manager = a2.lsp = lsp.LspManager(a2)
        started = []
        manager.client = lambda lang, wait=0: started.append(lang) or manager.clients.setdefault(lang, Server())
        for _ in range(5):
            a2.lsp_crashed(manager.clients.setdefault('rust', Server()))
        check('a crashed server starts again, but not forever', len(started) == 3 and 'keeps stopping' in a2.status_text, (started, a2.status_text))
        a2.lsp = None
        app = App()
        c = lsp.LspClient(app, 'rust', d.root, ['false'])
        c.start()
        check('a server that exits at once is reported', pump(a, lambda: app.failed) and app.failed == 'false')
    a.lsp.clients.clear()
    a.lsp.missing.add('rust')
    real, lsp.install_command = lsp.install_command, lambda lang: 'install-it'
    ran = []
    a.run_in_terminal = ran.append
    try:
        a.install_language_server()
        check('the command is shown before it runs', 'install-it' in a.popups[-1].message and not ran)
        press(a, 'Install')
    finally:
        lsp.install_command = real
    check('installing a server', ran == ['install-it'] and 'rust' in a.lsp.expected)
    a.lsp.clients.clear()
    a.lsp = None


# ================================================================ clipboard over SSH, terminal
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


# ================================================================ containers
FAKE_DOCKER = r"""#!/bin/sh
# runs "in the container" on this computer and keeps a list of the commands
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  container) test -e "$FAKE_DOCKER_LOG.made"; exit ;;
  run) touch "$FAKE_DOCKER_LOG.made"; exit ;;
  rm) rm -f "$FAKE_DOCKER_LOG.made"; exit ;;
  compose) case "$*" in
      *version) ;;
      *config*) echo '{"services": {"db": {"image": "x"}, "app": {"ports": [{"target": 80, "published": "80"}]}}}' ;;
      *ps*) cat "$FAKE_DOCKER_LOG.up" 2>/dev/null ;;
      *up*) echo abc123 > "$FAKE_DOCKER_LOG.up" ;;
    esac; exit 0 ;;
  exec) shift ;;
  *) exit 0 ;;
esac
while :; do
  case "$1" in
    -i|-t|-it) shift ;;
    -w) cd "$2" || exit 1; shift 2 ;;
    -u) shift 2 ;;
    -e) export "$2"; shift 2 ;;
    *) break ;;
  esac
done
shift
export IN_CONTAINER=yes
exec setsid -w "$@"
"""


DEBUGGED = (('python', 'dbg.py', 'x = 1\ny = x + 1\nprint("end", y)\n', 2), ('c', 'dbg.c', '#include <stdio.h>\nint main(void) {\n    int y = 2;\n    printf("end %d\\n", y);\n    return 0;\n}\n', 3),
            ('javascript', 'dbg.js', 'const x = 1;\nconst y = x + 1;\nconsole.log("end", y);\n', 2),
            ('java', 'Dbg.java', 'public class Dbg {\n  public static void main(String[] a) {\n    int y = 2;\n    System.out.println("end " + y);\n  }\n}\n', 3))


def debug_in_container(a, d, text, langs=('python', 'c', 'javascript')):
    for lang, name, source, row in DEBUGGED:
        tool = {'c': 'gdb', 'javascript': 'node'}.get(lang)
        if lang not in langs or (tool and not shutil.which(tool) and not a.there_is(tool)):
            continue
        d.write(name, source.encode())
        a.refresh_index(force=True)
        a.open_file(d.path(name))
        a.breakpoints.clear()
        a.toggle_breakpoint(row)
        a.action_debug()
        pump(a, lambda: a.popups or a.debug and a.debug.suspended, 60)
        if a.popups and a.popups[-1].title == 'Debugger':           # gdb is installed on request
            press(a, 'Install It')
        ok = pump(a, lambda: a.debug and a.debug.suspended, 180)
        check('%s is debugged there' % lang, ok and a.debug.location == (d.path(name), row) and
              {v.name: v.value.strip() for v in a.debug.vars}.get('y') == '2', (a.status_text, a.debug and (a.debug.state, a.debug.location, [(v.name, v.value) for v in a.debug.vars]),
                                                                            text()[-900:], a.build_console.snapshot()[-6:] if getattr(a, 'build_console', None) else ''))
        if a.debug:
            a.debug.resume()
            check('%s: it ends there' % lang, pump(a, lambda: a.debug.state == 'terminated' and 'end 2' in text(), 30), (a.debug.state, text()))
    a.breakpoints.clear()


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


FAKE_PYTEST = b"""import runpy
def main(args):
    path, name = args[-1].split('::')
    runpy.run_path(path)[name]()
"""
FAKE_PYTEST_RUN = b"""import glob, os, runpy, sys, traceback
from xml.sax.saxutils import quoteattr
if __name__ == '__main__':
    out = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))
    cases = []
    for path in sorted(glob.glob('test_*.py')):
        for name, fn in runpy.run_path(path).items():
            if name.startswith('test_') and callable(fn):
                try:
                    fn()
                    cases.append('<testcase classname="%s" name="%s"/>' % (path[:-3], name))
                except Exception:
                    cases.append('<testcase classname="%s" name="%s"><failure message=%s/></testcase>' % (path[:-3], name, quoteattr(traceback.format_exc())))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, 'w').write('<testsuite>%s</testsuite>' % ''.join(cases))
"""
FAKE_JUNIT = {
    'org/junit/jupiter/api/Test.java': 'package org.junit.jupiter.api; import java.lang.annotation.*; @Retention(RetentionPolicy.RUNTIME) public @interface Test { }',
    'Launch.java': """public class Launch { public static void main(String[] a) throws Exception {
        String cp = "", sel = "";
        for (int i = 0; i < a.length; i++) { if (a[i].equals("--class-path")) cp = a[i + 1]; if (a[i].equals("--select-method")) sel = a[i + 1]; }
        java.util.List<java.net.URL> urls = new java.util.ArrayList<>();
        for (String p : cp.split(java.io.File.pathSeparator)) urls.add(new java.io.File(p).toURI().toURL());
        Class<?> c = new java.net.URLClassLoader(urls.toArray(new java.net.URL[0])).loadClass(sel.split("#")[0]);
        java.lang.reflect.Method m = c.getDeclaredMethod(sel.split("#")[1]); m.setAccessible(true);
        var k = c.getDeclaredConstructor(); k.setAccessible(true); m.invoke(k.newInstance()); } }""",
}


def junit_debug_test():
    import zipfile
    from tidea.javatools import javac_cmd
    lib, d = Dir(), Dir()
    for name, text in FAKE_JUNIT.items():
        lib.write(name, text.encode())
    r = subprocess.run(javac_cmd() + ['-nowarn', '-d', lib.path('out')] + [lib.path(n) for n in FAKE_JUNIT], capture_output=True, text=True)
    os.makedirs(d.path('lib'))
    with zipfile.ZipFile(d.path('lib/junit-platform-console-standalone.jar'), 'w') as z:
        z.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nMain-Class: Launch\n')
        for base, _, files in os.walk(lib.path('out')):
            for f in files:
                z.write(os.path.join(base, f), os.path.relpath(os.path.join(base, f), lib.path('out')).replace(os.sep, '/'))
    d.write('src/CalcTest.java', b'import org.junit.jupiter.api.Test;\npublic class CalcTest {\n    @Test\n    void one() { System.out.println("ONE"); }\n    @Test\n    void two() {\n'
            b'        int y = 2;\n        System.out.println("y=" + y);\n    }\n}\n')
    a = make_app(d.root, ['src/CalcTest.java'], services=True)
    a.refresh_index(force=True)
    a.toggle_breakpoint(7)
    a.buf.move_to(7, 0)
    a.action_debug()
    ok = pump(a, lambda: a.debug and a.debug.suspended, 90)
    check('java: one test stops at its breakpoint', ok and a.debug.location == (d.path('src/CalcTest.java'), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
          (r.stderr[-300:], a.status_text, a.run_console.snapshot()[-8:], a.build_console.snapshot()[-8:]))
    if a.debug:
        a.debug.resume()
        pump(a, lambda: a.debug.state == 'terminated', 30)
    a.stop_services()


POM = """<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion><groupId>t</groupId><artifactId>t</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.10.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>
"""
GRADLE = """plugins { id 'java' }
repositories { mavenCentral() }
dependencies { testImplementation 'org.junit.jupiter:junit-jupiter:5.10.2'
    testRuntimeOnly 'org.junit.platform:junit-platform-launcher' }
test { useJUnitPlatform() }
"""


def build_tool_debug_tests():
    for tool, name, text in (('mvn', 'pom.xml', POM), ('gradle', 'build.gradle', GRADLE)):
        if not os.environ.get('CI') or not shutil.which(tool) or sys.platform != 'linux':        # they download JUnit
            print('  skip  debugging a test with %s: not installed, or not on a CI machine' % tool)
            continue
        d = Dir()
        d.write(name, text.encode())
        path = 'src/test/java/CalcTest.java'
        d.write(path, b'import org.junit.jupiter.api.Test;\nclass CalcTest {\n    @Test\n    void one() { }\n    @Test\n    void two() {\n        int y = 2;\n'
                b'        System.out.println("y=" + y);\n    }\n}\n')
        a = make_app(d.root, [path], services=True)
        a.toggle_breakpoint(7)
        a.buf.move_to(7, 0)
        for pause in (20, 60, 120, 0):
            a.action_debug()
            ok = pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), 300) and a.debug.suspended
            if ok or not re.search('Too Many Requests|status code:? (429|50[0234])|Could not (transfer|GET|HEAD)|timed out', str(a.run_console.snapshot())):
                break
            print('  (Maven Central does not answer; trying again in %d s)' % pause, flush=True)
            time.sleep(pause)
        check('%s: one test stops at its breakpoint' % tool, ok and a.debug.location == (d.path(path), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
              (a.status_text, a.debug and (a.debug.state, a.debug.location), a.run_console.snapshot()[-15:]))
        if a.debug:
            a.debug.resume()
            check('%s: it ends' % tool, pump(a, lambda: a.debug.state == 'terminated', 90), a.debug.state)
        a.stop_services()


def test_debug_tests():
    junit_debug_test()
    build_tool_debug_tests()
    from tidea import languages, testdebug
    cases = [
        ('python', 'test_a.py', 'def test_one():\n    x = 1\n    assert x == 1\n\ndef test_two():\n    y = 2\n    assert y == 3\n', 6, ('y', '2'), languages.python_exe()),
        ('rust', 'src/lib.rs', 'pub fn f() -> i32 { 2 }\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one() { assert_eq!(super::f(), 2); }\n    #[test]\n'
         '    fn two() {\n        let y = super::f();\n        assert_eq!(y, 3);\n    }\n}\n', 8, ('y', '2'), languages.cargo() and shutil.which('gdb') and os.name != 'nt'),
        ('go', 'a_test.go', 'package a\n\nimport "testing"\n\nfunc TestOne(t *testing.T) {}\n\nfunc TestTwo(t *testing.T) {\n\ty := 2\n\tif y != 3 {\n\t\tt.Fail()\n\t}\n}\n', 8, ('y', '2'),
         languages.go_exe() and shutil.which('gdb') and os.name != 'nt'),
        ('javascript', 'a.test.js', "const test = require('node:test');\ntest('one', () => {});\ntest('the two', () => {\n  const y = 2;\n  if (y !== 3) throw new Error('no');\n});\n", 4, ('y', '2'),
         languages.node_exe() and languages.node_version(languages.node_exe()) >= (20, 0)),
    ]
    for lang, name, text, row, var, ready in cases:
        if not ready:
            print('  skip  debugging a test: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text.encode())
        real_pytest = lang == 'python' and subprocess.run([languages.python_exe(), '-c', 'import pytest'], capture_output=True).returncode == 0
        if lang == 'python' and not real_pytest:
            d.write('pytest.py', FAKE_PYTEST)
        if lang == 'python':
            print('  (%s pytest)' % ('real' if real_pytest else 'a stand-in for'))
        if lang == 'rust':
            d.write('Cargo.toml', b'[package]\nname = "t"\nversion = "0.1.0"\nedition = "2021"\n')
        if lang == 'go':
            d.write('go.mod', b'module a\n\ngo 1.18\n')
        a = make_app(d.root, [name])
        a.toggle_breakpoint(row)
        a.buf.move_to(row, 0)
        check('%s: the caret is in a test' % lang, testdebug.test_around(a.buf, row) is not None and (lang == 'python' or testdebug.test_around(a.buf, len(a.buf.lines) - 1) is None))
        a.action_debug()
        ok = pump(a, lambda: a.debug and a.debug.suspended, 120)
        check('%s: one test stops at its breakpoint' % lang, ok and a.debug.location == (d.path(name), row),
              (a.status_text, a.debug and a.debug.location, a.run_console.snapshot()[-12:], a.lists['Build'][-5:]))
        check('%s: its variables' % lang, ok and {v.name: v.value.strip() for v in a.debug.vars}.get(var[0]) == var[1], ok and [(v.name, v.value) for v in a.debug.vars])
        if a.debug:
            a.debug.resume()
            if lang == 'python' and not real_pytest and pump(a, lambda: a.debug.suspended, 10):         # the failed assertion; the real pytest catches it
                a.debug.resume()
            check('%s: it ends' % lang, pump(a, lambda: a.debug.state == 'terminated', 40), a.debug.state)
        shown = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('%s: the other test does not run' % lang, lang == 'javascript' or not re.search(r'test_?one|\bone\b', shown, re.I), shown)
        a.stop_services()
    d = Dir()
    d.write('a_test.go', b'package a\n\nfunc TestHere(t *testing.T) {\n}\n')
    a = make_app(d.root)
    check('tests of Go are found from the Tests window', a.test_open(('test', 'a', 'TestHere', 'failed', '', '')) and a.buf.row == 2)


def snapshot_tests():
    from tidea import opencode
    d = Dir()
    gone = d.write('gone.txt', b'precious')
    a = make_app(d.root)
    before = opencode.Snapshot(a.project)
    before.scan()
    real = a.project.walk_files

    def walk(*args, **kw):              # the file disappears between listing the folder and reading it
        found = real(*args, **kw)
        os.remove(gone)
        return found
    a.project.walk_files = walk
    before.scan(until=time.time() - 0.5)
    check('a file deleted during the scan can be restored', before.before(gone) == b'precious', before.before(gone))


FAKE_SSH = r"""#!/bin/sh
# the "server" is another folder of this computer; sshfs is replaced by copying before and after
tty=no
while :; do case "$1" in -o) shift 2 ;; -q) shift ;; -tt) tty=yes; shift ;; *) break ;; esac; done
echo "$*" >> "$FAKE_SSH_LOG"
cp -au "$FAKE_MOUNT/." "$FAKE_SERVER/" 2>/dev/null
export IN_SSH=yes HOME="$FAKE_HOME"
[ $tty = yes ] && exec script -qec "$2" /dev/null
setsid -w sh -c "$2"
rc=$?
cp -au "$FAKE_SERVER/." "$FAKE_MOUNT/" 2>/dev/null
exit $rc
"""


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

def big_file_tests():
    from tidea.bigfile import BigBuffer, UserMessage, tokenize_log

    def wait(cond, secs=30):
        end = time.time() + secs
        while time.time() < end:
            a._big_tick = 0
            a.process_queue()
            a.periodic()
            if cond():
                return True
            time.sleep(0.03)
        return False

    def act(fn, *args):
        try:
            fn(*args)
        except UserMessage as e:
            a.status(str(e), error=True)
    d = Dir()
    n = 400000
    d.write('app.log', b''.join(b'2026-12-05 10:00:%02d %s [w-%d] request %d\n' % (i % 60, b'ERROR' if i % 1000 == 7 else b'INFO', i % 4, i) for i in range(n)))
    a = make_app(d.root)
    t = time.time()
    b = a.open_file(d.path('app.log'))
    check('a file over 8 MB opens', isinstance(b, BigBuffer) and time.time() - t < 1, type(b))
    check('its lines are counted', wait(lambda: b.loading >= 1) and len(b.lines) == n + 1 and b.lines[n - 1].endswith('request %d' % (n - 1)), len(b.lines))
    t = time.time()
    keys(a, 'C-End')
    shown = screen_text(a)
    check('the end is shown at once', time.time() - t < 0.5 and 'request %d' % (n - 1) in shown and str(n) in shown)
    act(keys, a, 'x')
    check('typing changes nothing and says why', not b.modified and 'read-only' in a.status_text and os.path.getsize(d.path('app.log')) > 8 << 20, a.status_text)
    check('the status bar says read-only', 'read-only' in screen_text(a).split('\n')[-1])
    keys(a, 'C-Home', 'C-f')
    typed(a, 'request 250007')
    check('find goes to a match far away', wait(lambda: b.row == 250007) and b.sel() == ((250007, 32), (250007, 46)), (b.row, b.sel()))
    a.findbar.find.set('ERROR')
    a.focus = 'editor'
    b.move_to(250007, 21)
    a.find_next(1)
    check('Find Next', wait(lambda: b.row == 251007), b.row)
    a.find_next(-1)
    check('Find Previous', wait(lambda: b.row == 250007), b.row)
    b.move_to(n - 5, 0)
    a.find_next(1)
    check('Find Next goes on from the start', wait(lambda: b.row == 7), b.row)
    b.move_to(300000, 0)
    b.set_filter('', level='error')
    check('only errors are shown', wait(lambda: b.filter_done) and len(b.lines) == n // 1000 and all('ERROR' in b.lines[i] for i in range(len(b.lines))), len(b.lines))
    check('their numbers are those of the file', b.number(0) == 8 and b.number(1) == 1008 and b.number(b.row) == 300008, (b.number(0), b.number(b.row)))
    check('the gutter shows them', ' 300008 ' in screen_text(a))
    b.set_filter('w-2', level='error')
    check('text and level together', wait(lambda: b.filter_done) and len(b.lines) == 0 + max(1, sum(1 for i in range(7, n, 1000) if i % 4 == 2)), len(b.lines))
    b.set_filter('nothing like this')
    check('no line matches', wait(lambda: b.filter_done) and len(b.lines) == 1 and b.lines[0] == '' and b.number(0) == 0)
    screen_text(a)
    b.set_filter('', level='all')
    check('all lines again, at the same place', len(b.lines) == n + 1 and b.number(b.row) == 300008, b.number(b.row))
    a.close_tab(a.cur)

    # following the end of a log
    log = d.write('server.log', b''.join(b'2026-12-05 10:00:00 INFO start %d\n' % i for i in range(50)))
    b = a.open_file(log)
    check('a small log is an ordinary file with colours', not getattr(b, 'big', False) and b.syntax == 'log' and
          [k for _, _, k in b.hl.tokens(0)] == ['log_time', 'log_info'], b.hl.tokens(0))
    a.toggle_follow()
    b = a.buf
    check('Follow turns it into the log view', getattr(b, 'big', False) and b.follow and wait(lambda: b.loading >= 1) and b.row == 50, (type(b), b.row))
    with open(log, 'ab') as f:
        f.write(b'2026-12-05 ERROR boom\n2026-12-05 INFO after\n')
    check('added lines are shown and followed', wait(lambda: len(b.lines) == 53) and b.row == 52 and b.lines[50] == '2026-12-05 ERROR boom', (len(b.lines), b.row))
    keys(a, 'C-Home')
    with open(log, 'ab') as f:
        f.write(b'more\n')
    check('scrolled up: the view stays', wait(lambda: len(b.lines) == 54) and b.row == 0)
    keys(a, 'C-End')
    with open(log, 'ab') as f:
        f.write(b'half a li')
    check('a line still being written', wait(lambda: len(b.lines) == 54 and b.lines[53] == 'half a li') and b.row == 53, (b.lines[len(b.lines) - 1], b.row))
    with open(log, 'ab') as f:
        f.write(b'ne\n')
    check('then complete', wait(lambda: len(b.lines) == 55 and b.lines[53] == 'half a line'), [b.lines[i] for i in range(50, len(b.lines))])
    b.set_filter('', level='error')
    wait(lambda: b.filter_done)
    keys(a, 'C-End')
    with open(log, 'ab') as f:
        f.write(b'x INFO no\nx ERROR yes\n')
    check('a filter takes in added lines', wait(lambda: len(b.lines) == 2) and b.lines[1] == 'x ERROR yes' and b.row == 1, [b.lines[i] for i in range(len(b.lines))])
    b.set_filter('', level='all')
    os.replace(d.write('new.log', b'rotated 1\n'), log)
    check('a rotated log is read again', wait(lambda: b.lines[0] == 'rotated 1' and len(b.lines) == 2) and 'read again' in a.status_text, (b.lines[0], a.status_text))
    os.remove(log)
    check('a deleted log is reported', wait(lambda: 'deleted' in a.status_text), a.status_text)
    d.write('server.log', b'back\n')
    check('and read when it is back', wait(lambda: b.lines[0] == 'back'), b.lines[0])
    keys(a, 'C-Home')
    b.anchor = (0, 0)
    b.col = 4
    a.copy()
    check('copying from the view', a.clipboard.text == 'back' if hasattr(a.clipboard, 'text') else True)
    a.close_tab(a.cur)

    # the output of a command
    b = a.open_stream([sys.executable, '-c', 'import time\nfor i in range(5):\n    print("2026 INFO tick", i, flush=True); time.sleep(0.05)\ntime.sleep(60)'], 'ticks')
    check('the output of a command is followed', wait(lambda: len(b.lines) == 6 and b.row == 5) and b.name == 'ticks' and 'ticks' in screen_text(a).split('\n')[1],
          [b.lines[i] for i in range(len(b.lines))])
    proc, path = b.stream.proc, b.path
    a.close_tab(a.cur)
    check('closing it ends the command and removes the copy', proc.poll() is not None and not os.path.exists(path))
    b = a.open_stream([sys.executable, '-c', 'import sys; print("x"); sys.exit("no such container")'], 'failing')
    check('a command that fails says why', wait(lambda: 'no such container' in a.status_text), a.status_text)
    a.close_tab(a.cur)

    # odd files
    d.write('one.log', b'x' * (12 << 20))
    b = a.open_file(d.path('one.log'))
    check('one giant line is shown cut', wait(lambda: b.loading >= 1) and len(b.lines) == 1 and 'more' in b.lines[0] and len(b.lines[0]) < 30000 and 'xxx' in screen_text(a))
    a.close_tab(a.cur)
    d.write('bin.dat', b'\0' * (9 << 20))
    check('a big binary file is not opened', a.open_file(d.path('bin.dat')) is None and 'binary' in a.status_text)
    d.write('ansi.log', b'\x1b[31mERROR\x1b[0m red\tand\x07bell\n' + b'y' * (9 << 20))
    b = a.open_file(d.path('ansi.log'))
    check('colour codes of terminals are hidden', wait(lambda: b.loading >= 1) and b.lines[0] == 'ERROR red\tand·bell', b.lines[0])
    check('log colours', [k for _, _, k in tokenize_log('Dec  5 10:00:01 host app[1]: level=warn x')[0]] == ['log_time', 'log_warn'])
    a.close_tab(a.cur)

FAKE_DOCKER_PS = "#!/usr/bin/env python3\nimport sys, json, time, os, subprocess\na = sys.argv[1:]\nlog = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calls.log')\nopen(log, 'a').write(' '.join(a) + '\\n')\nstate = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state.json')\nst = json.load(open(state)) if os.path.exists(state) else {'web': 'running', 'db': 'running', 'old': 'exited'}\ndef save(): json.dump(st, open(state, 'w'))\nC = {'web': ('nginx:1.27', 'shop', 'web', '0.0.0.0:8080->80/tcp, 0.0.0.0:5005->5005/tcp'), 'db': ('postgres:16', 'shop', 'db', ''), 'old': ('alpine', '', '', '')}\nif a[:2] == ['ps', '-a']:\n    for n, (img, proj, svc, ports) in C.items():\n        if n not in st: continue\n        up = st[n] == 'running'\n        labels = 'com.docker.compose.project=%s,com.docker.compose.service=%s' % (proj, svc) if proj else ''\n        print(json.dumps({'ID': n[:3] + '123', 'Names': 'shop-%s-1' % n if proj else n, 'Image': img, 'State': st[n], 'Status': 'Up 3 hours' if up else 'Exited (0) 2 days ago',\n                          'Ports': ports if up else '', 'Labels': labels}))\nelif a[0] == 'logs' or (a[0] == 'compose' and 'logs' in a):\n    for i in range(3):\n        print('2026-12-05 10:00:0%d INFO hello %d' % (i, i), flush=True)\n    print('2026-12-05 10:00:09 ERROR on stderr', file=sys.stderr, flush=True)\n    time.sleep(120)\nelif a[0] in ('stop', 'start', 'restart', 'rm'):\n    key = {'web123': 'web', 'db123': 'db', 'old123': 'old'}.get(a[-1], a[-1])\n    if key not in st: print('Error: No such container: %s' % a[-1], file=sys.stderr); sys.exit(1)\n    if a[0] == 'rm': del st[key]\n    else: st[key] = 'exited' if a[0] == 'stop' else 'running'\n    save(); print(a[-1])\nelif a[0] == 'exec':\n    os.execvp('sh', ['sh'])\nelif a[0] == 'inspect':\n    print('172.17.0.5 ')\nelif a[0] == 'compose':\n    print('compose ran', ' '.join(a), flush=True)\nelif a[0] == 'stats':\n    print(json.dumps({'Name': 'shop-web-1', 'ID': 'web123', 'CPUPerc': '12.50%', 'MemUsage': '48.2MiB / 7.6GiB'}))\nelif a[0] == 'images':\n    imgs = st.get('images', ['nginx:1.27', 'postgres:16'])\n    for i in imgs: print(json.dumps({'Repository': i.split(':')[0], 'Tag': i.split(':')[1], 'ID': 'sha256:' + str(abs(hash(i)))[:12], 'Size': '187MB', 'CreatedSince': '2 weeks ago'}))\nelif a[0] == 'rmi':\n    imgs = st.get('images', ['nginx:1.27', 'postgres:16'])\n    imgs.remove(a[1]); st['images'] = imgs; save(); print('Untagged:', a[1])\nelif a[:2] == ['volume', 'ls']:\n    for v in st.get('volumes', ['shop_data', 'cache']): print(json.dumps({'Name': v, 'Driver': 'local'}))\nelif a[:2] == ['volume', 'rm']:\n    vs = st.get('volumes', ['shop_data', 'cache']); vs.remove(a[2]); st['volumes'] = vs; save(); print(a[2])\nelif a[:2] == ['network', 'ls']:\n    for n in ('bridge', 'host', 'shop_default'): print(json.dumps({'Name': n, 'Driver': 'bridge', 'ID': n[:4] + 'abcdef01'}))\nelif a[:2] == ['network', 'rm']:\n    print('Error response from daemon: %s is a pre-defined network and cannot be removed' % a[2], file=sys.stderr); sys.exit(1)\nelif a[0] == 'run':\n    st['made'] = a; save(); print('f00dcafe1234')\n"
FAKE_KUBECTL = '#!/usr/bin/env python3\nimport sys, json, time, os, socket\na = sys.argv[1:]\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), \'calls.log\'), \'a\').write(\'kubectl \' + \' \'.join(a) + \'\\n\')\nif a[:2] == [\'config\', \'current-context\']:\n    print(\'kind-dev\')\nelif a[:2] == [\'get\', \'pods\']:\n    pod = lambda n, phase, ready, rc, waiting=None: {\'metadata\': {\'name\': n, \'namespace\': \'default\'}, \'spec\': {\'containers\': [{\'name\': \'app\'}]},\n        \'status\': {\'phase\': phase, \'containerStatuses\': [{\'name\': \'app\', \'ready\': ready, \'restartCount\': rc, \'state\': {\'waiting\': {\'reason\': waiting}} if waiting else {\'running\': {}}}]}}\n    print(json.dumps({\'items\': [pod(\'api-7d9f\', \'Running\', True, 0), pod(\'worker-1\', \'Running\', False, 7, \'CrashLoopBackOff\')]}))\nelif a[0] == \'logs\':\n    print(\'api line 1\', flush=True); time.sleep(120)\nelif a[0] == \'port-forward\':\n    local, inner = a[-1].split(\':\')\n    s = socket.socket(); s.bind((\'127.0.0.1\', int(local or 0))); s.listen(1)\n    print(\'Forwarding from 127.0.0.1:%d -> %s\' % (s.getsockname()[1], inner), flush=True)\n    time.sleep(120)\nelif a[0] == \'delete\':\n    print(\'pod "%s" deleted\' % a[2])\nelif a[0] == \'exec\':\n    os.execvp(\'sh\', [\'sh\'])\nelif a[:2] == [\'top\', \'pods\']:\n    print(\'api-7d9f   3m   41Mi\')\n'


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

REC_C = b"""#include <stdio.h>
int total = 0;
int add(int a, int b) {
    int s = a + b;
    total += s;
    return s;
}
int main(void) {
    int x = 1;
    for (int i = 0; i < 3; i++) {
        x = add(x, i);
    }
    printf("x=%d total=%d\\n", x, total);
    return 0;
}
"""


def debugger_more_tests():
    """Restart Frame (Java, Python, Node.js, gdb in a recording), memory watchpoints and going back with gdb."""
    from tidea import languages
    from tidea.javatools import java_bin

    def st(a):
        s = a.debug
        return (s.state, s.location and s.location[1] + 1, s.reason, s.desc) if s else None

    def values(a):
        return {v.name: v.value for v in a.debug.vars}

    def stopped(a, secs=30):
        return pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), secs) and a.debug.suspended
    progs = [('java', 'src/Main.java', b'public class Main {\n    static int calls = 0;\n    static int twice(int v) {\n        calls++;\n        int r = v * 2;\n'
              b'        return r;\n    }\n    public static void main(String[] args) {\n        int a = twice(21);\n        System.out.println("a=" + a + " calls=" + calls);\n    }\n}\n',
              5, 3, java_bin()),
             ('python', 'p.py', b'def twice(v):\n    r = v * 2\n    r += 1\n    return r\n\nprint(twice(20))\n', 2, 1, languages.python_exe()),
             ('javascript', 'n.js', b'let calls = 0;\nfunction twice(v) {\n  calls++;\n  const r = v * 2;\n  return r;\n}\nconsole.log(twice(21), calls);\n', 4, 2,
              languages.node_exe())]
    for lang, name, text, row, start, ready in progs:
        if not ready:
            print('  skip  Restart Frame: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text)
        a = make_app(d.root, [name], services=lang == 'java')
        try:
            if lang == 'java':
                pump(a, lambda: a.intel and a.intel.loaded, 60)
            a.toggle_breakpoint(row)
            a.action_debug()
            ok = stopped(a, 90)
            check('%s: stops in the function' % lang, ok and st(a)[1] == row + 1, (st(a), a.status_text))
            if not ok:
                continue
            a.toggle_breakpoint(row)
            a.debug.select_frame(len(a.debug.frames) - 1)
            a.restart_frame_action()
            check('%s: the outermost frame is not started again, and it says why' % lang, a.debug.suspended and 'again' in a.status_text, a.status_text)
            a.debug.select_frame(0)
            a.restart_frame_action()
            ok = stopped(a)
            check('%s: Restart Frame goes to the start of the function' % lang, ok and st(a)[1] == start + 1 and a.debug.frames[0].name.startswith('twice'),
                  (st(a), [f.name for f in a.debug.frames]))
            if lang == 'java':
                check('java: its arguments are those of the call', values(a).get('v') == '21' and 'r' not in values(a), values(a))
            a.debug.resume()
            pump(a, lambda: a.debug.state == 'terminated', 30)
            out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
            if lang == 'java':
                check('java: the method ran twice', 'a=42 calls=2' in out, out[-300:])
            elif lang == 'python':
                check('python: the function ran on from its start', '41' in out, out[-300:])
        finally:
            a.stop_services()
    if not sys.platform.startswith('linux') or not shutil.which('gdb') or not shutil.which('gcc'):
        print('  skip  recording with gdb: Linux, gdb and gcc are needed')
        return
    d = Dir()
    d.write('rec.c', REC_C)
    a = make_app(d.root, ['rec.c'])
    try:
        a.toggle_breakpoint(4)
        a.action_debug()
        check('gdb: stops in add', stopped(a, 90) and st(a)[1] == 5, (st(a), a.status_text, a.lists['Build'][-3:]))
        a.restart_frame_action()
        check('gdb: Restart Frame needs a recording, and says so', a.debug.suspended and 'Record from Here' in a.status_text, a.status_text)
        a.toggle_breakpoint(4)
        a.debug.add_watchpoint('total', 'write')
        a.debug.resume()
        check('gdb: a watchpoint stops where the value changes', stopped(a) and st(a)[1] == 6 and st(a)[3] == 'total changes: 0 → 1', st(a))
        a.debug.resume()
        check('gdb: and again', stopped(a) and st(a)[3] == 'total changes: 1 → 3', st(a))
        a.watch_memory_dialog()
        items = a.popups[-1].items
        check('gdb: the watchpoints are listed', [i.label for i in items] == ['New Watchpoint…', 'total'], [i.label for i in items])
        a.popups[-1].on_select(items[1])
        a.popups.clear()
        check('gdb: and removed', not a.debug.watchpoints)
        a.record_action()
        check('gdb: Record from Here', a.debug.reversible and 'Recorded from here' in a.status_text, a.status_text)
        a.debug.step('over')                                # recorded from line 6 of the second call: on to line 7
        check('gdb: a recorded step', stopped(a) and st(a)[1] == 7, st(a))
        a.focus, a.bottom_tab, a.debug.pane = 'bottom', 'Debug', 'vars'
        keys(a, 'b')
        check('gdb: b steps back', stopped(a) and st(a)[1] == 6 and '⏺' in screen_text(a), st(a))
        a.step_back('out')
        check('gdb: a call before the recording cannot be reached', stopped(a) and 'start of the recording' in st(a)[3], st(a))
        for kind in ('out', 'over', 'over', 'into', 'over'):           # the third call of add, line 5
            a.debug.step(kind)
            stopped(a)
        check('gdb: on to the third call', st(a)[1] == 5 and values(a).get('b') == '2', (st(a), values(a)))
        a.step_back('out')
        check('gdb: Step Back Out goes to the call', stopped(a) and st(a)[1] == 11 and values(a).get('i') == '2', (st(a), values(a)))
        a.debug.step('into')
        stopped(a)
        a.debug.step('over')
        stopped(a)
        a.restart_frame_action()
        check('gdb: Restart Frame in the recording', stopped(a) and st(a)[1] == 4 and a.debug.frames[0].name.startswith('add'), (st(a), a.status_text))
        keys(a, 'B')
        check('gdb: B continues back to the start of the recording', stopped(a) and 'start of the recording' in st(a)[3] and st(a)[1] == 6, st(a))
        a.debug.resume()
        check('gdb: forwards again to where the recording ends', stopped(a) and 'recording ends' in st(a)[3], st(a))
        a.debug.resume()
        if stopped(a):
            check('gdb: before the end it says so', 'about to end' in st(a)[3], st(a))
            a.debug.resume()
        check('gdb: the recorded program ends', pump(a, lambda: a.debug.state == 'terminated', 20), st(a))
        out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('gdb: with the right result', 'x=4 total=7' in out, out[-300:])
    finally:
        a.stop_services()
    rr_test()


def rr_test():
    from tidea.debugmore import rr_ready
    why = rr_ready()
    if why is None:
        r = subprocess.run(['rr', 'record', '-o', os.path.join(HOME, 'rr-check'), 'true'], capture_output=True, text=True)
        if r.returncode:
            why = 'rr cannot record on this machine: %s' % (r.stderr.strip().splitlines() or ['?'])[-1]
    if why:
        print('  skip  %s' % why)
        return
    d = Dir()
    d.write('rec.c', REC_C)
    a = make_app(d.root, ['rec.c'])

    def st():
        s = a.debug
        return (s.state, s.location and s.location[1] + 1, s.reason, s.desc) if s else None

    def stopped(secs=60):
        return pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), secs) and a.debug.suspended
    try:
        a.toggle_breakpoint(4)
        a.debug_with_rr()
        check('rr: the recording is replayed and stops at the breakpoint', stopped(120) and st()[1] == 5 and a.debug.reversible,
              (st(), a.status_text, ''.join(t for line in a.run_console.snapshot() for _, t in line)[-500:]))
        out = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('rr: the program ran while it was recorded', 'x=4 total=7' in out, out[-400:])
        a.debug.resume()
        check('rr: the next call', stopped() and st()[1] == 5 and {v.name: v.value for v in a.debug.vars}.get('b') == '1', st())
        a.step_back('continue')
        check('rr: back to the first call', stopped() and st()[1] == 5 and {v.name: v.value for v in a.debug.vars}.get('b') == '0', st())
        a.toggle_breakpoint(4)
        a.debug.resume()
        check('rr: the end of the recording', stopped() and 'end of the recording' in st()[3], st())
        a.step_back('over')
        check('rr: and back from there', stopped(), st())
    finally:
        a.stop_services()

def python_new_code_tests():
    """Ctrl+F9 while a Python program is debugged: the changed functions get their new code; a breakpoint set while it runs."""
    from tidea import languages
    if not languages.python_exe():
        print('  skip  no Python')
        return
    d = Dir()
    d.write('loop.py', b'import time\nimport helper\n\ndef value():\n    return 1\n\nclass K:\n    def m(self):\n        return "k1"\n\n'
                       b'for i in range(4000):\n    print("v", value(), helper.h(), K().m(), flush=True)\n    time.sleep(0.05)\n')
    d.write('helper.py', b'def h():\n    return "a"\n')
    a = make_app(d.root, ['helper.py', 'loop.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.action_debug()
        check('python: it runs under the debugger', pump(a, lambda: 'v 1 a k1' in text(), 30), (a.status_text, text()[-300:]))
        a.toggle_breakpoint(4)
        check('python: a breakpoint set while it runs (none before)', pump(a, lambda: a.debug.suspended, 15) and a.debug.location == (d.path('loop.py'), 4),
              (a.debug.state, a.debug.location))
        a.toggle_breakpoint(4)
        a.debug.resume()
        b = a.open_file(d.path('loop.py'))
        b.lines[4], b.lines[8] = '    return 2', '        return "k2"'
        b.touch()
        h = a.open_file(d.path('helper.py'))
        h.lines[1] = '    return "b"'
        h.touch()
        a.action_build()
        check('python: Ctrl+F9 puts the new code in', pump(a, lambda: 'new code' in a.status_text, 15) and '3 functions' in a.status_text, a.status_text)
        check('python: the program runs it, also in the script itself', pump(a, lambda: 'v 2 b k2' in text(), 15), text()[-200:])
        a.action_build()
        check('python: nothing changed', pump(a, lambda: 'this code already' in a.status_text, 10), a.status_text)
        b.lines[4] = '    return (2'
        b.touch()
        a.action_build()
        check('python: a syntax error is reported, the old code stays', pump(a, lambda: 'not replaced' in a.status_text, 10) and 'SyntaxError' in a.status_text, a.status_text)
        b.lines[4:5] = ['    return 3', '', 'def extra():', '    return "x"']
        b.touch()
        a.action_build()
        check('python: a new function is added', pump(a, lambda: 'new: extra' in a.status_text, 10), a.status_text)
        check('python: and it goes on', pump(a, lambda: 'v 3 b k2' in text(), 15), text()[-200:])
    finally:
        if a.debug and a.debug.active:
            a.action_stop()
            pump(a, lambda: not a.debug.active, 10)
        a.stop_services()

def java_monitor_tests():
    """Run → Java Threads and Memory…: a thread dump that finds a deadlock, the memory by class."""
    from tidea import javamon
    from tidea.javatools import java_bin, javac_cmd
    if not javamon.jcmd_path() or not java_bin():
        print('  skip  jcmd is not installed')
        return
    d = Dir()
    d.write('src/Dead.java', b"""public class Dead {
    static final Object A = new Object(), B = new Object();
    public static void main(String[] args) throws Exception {
        Thread t1 = new Thread(() -> { synchronized (A) { pause(); synchronized (B) { } } }, "first");
        Thread t2 = new Thread(() -> { synchronized (B) { pause(); synchronized (A) { } } }, "second");
        t1.start(); t2.start();
        System.out.println("started");
        t1.join();
    }
    static void pause() { try { Thread.sleep(300); } catch (InterruptedException e) { } }
}
""")
    subprocess.run(javac_cmd() + ['-d', d.path('cls'), d.path('src/Dead.java')], check=True)
    proc = subprocess.Popen([java_bin(), '-cp', d.path('cls'), 'Dead'], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    a = make_app(d.root, ['src/Dead.java'])
    try:
        proc.stdout.readline()
        time.sleep(1)
        a.java_monitor_dialog()
        check('java monitor: the program is listed', pump(a, lambda: a.popups, 30) and any(i.value['pid'] == proc.pid for i in a.popups[-1].items),
              a.popups and [i.detail for i in a.popups[-1].items])
        a.popups.clear()
        a.java_monitor(proc.pid, 'Thread.print -l', 'threads')
        check('java monitor: the deadlock is found and shown', pump(a, lambda: 'Deadlock' in a.status_text, 30) and
              a.buf.lines[a.buf.row].startswith('Found one Java-level deadlock') and 'threads of' in a.buf.name, (a.status_text, a.buf.name))
        text = '\n'.join(a.buf.lines[i] for i in range(len(a.buf.lines)))
        check('java monitor: with both threads', '"first"' in text and '"second"' in text)
        path = a.buf.path
        a.close_tab(a.cur)
        check('java monitor: the dump is gone with its tab', not os.path.exists(path))
        a.java_monitor(proc.pid, 'GC.class_histogram', 'memory')
        check('java monitor: memory by class', pump(a, lambda: 'Memory by class' in a.status_text, 30) and
              any('java.lang.String' in a.buf.lines[i] for i in range(min(40, len(a.buf.lines)))), a.status_text)
        proc.kill()
        proc.wait()
        a.java_monitor(proc.pid, 'Thread.print -l', 'threads')
        check('java monitor: a program that has ended', pump(a, lambda: 'did not answer' in a.status_text, 30), a.status_text)
    finally:
        if proc.poll() is None:
            proc.kill()
        a.stop_services()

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


class PtyClient:
    """A program in a terminal of its own (Linux, macOS), as a user would start it."""

    def __init__(self, argv, env, rows=30, cols=110):
        import fcntl
        import pty
        import termios
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
        self.out = b''
    def pump(self, secs=0.3):
        import select
        end = time.time() + secs
        while time.time() < end:
            if select.select([self.fd], [], [], 0.1)[0]:
                try: self.out += os.read(self.fd, 65536)
                except OSError: return False
        return True
    def text(self):
        return re.sub(r'\x1b\[[0-9;?<>]*[A-Za-z~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]', '', self.out.decode('utf-8', 'replace'))
    def wait_for(self, s, secs=20):
        end = time.time() + secs
        while time.time() < end:
            if s in self.text(): return True
            if not self.pump(0.3): break
        return s in self.text()
    def send(self, b): os.write(self.fd, b)
    def clear(self): self.out = b''
    def close(self, hangup=True):
        import signal
        if hangup:
            try: os.kill(self.pid, signal.SIGHUP)
            except OSError: pass
        try: os.close(self.fd)
        except OSError: pass
        try: os.waitpid(self.pid, 0)
        except OSError: pass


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
    env = dict(os.environ, SSH_CONNECTION='10.0.0.1 5000 10.0.0.2 22', TERM='xterm-256color', PYTHONPATH=root)
    env.pop('TIDEA_SESSION', None)
    py = sys.executable
    owner = guest = other = None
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
        owner.send(b'\x1bf')                         # File
        owner.pump(1)
        owner.send(b'\x1b[A\x1b[A')                  # Up wraps to Exit, Up again: Guests May Type
        owner.pump(0.5)
        check('guests: the owner\'s menu offers it', 'Guests May Type' in owner.text())
        owner.send(b'\r')

        def typing():
            owner.pump(0.2)
            try:
                with open(sock[:-5] + '.guests', encoding='utf-8') as f:
                    return json.load(f).get('typing')
            except (OSError, ValueError):
                return False
        check('guests: the session lets them type', pump_until(typing, 15))
        guest.clear()
        guest.send(b'WWW')
        check('guests: when the owner lets him, he types', guest.wait_for('WWW', 10) and owner.wait_for('WWW', 10), owner.text()[-300:])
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

def spell_helper_crash_tests():
    """A spell checker that ends (a crash of the one of Windows, for example) turns spelling off for its language; the IDE goes on."""
    from tidea import spell
    real = spell.checker_command
    spell.checker_command = lambda lang: [sys.executable, '-c', 'import sys; print("@(#) banner", flush=True); sys.stdin.readline(); sys.exit(3)']
    try:
        c = spell.Checker('en')
        try:
            c.check('word')
            ended = False
        except OSError:
            ended = True
        check('a spell checker that ends says so', ended)
        sp = spell.Speller()
        done = []
        sp.ask(['first', 'second'], lambda: done.append(1))
        end = time.time() + 10
        while 'en' not in sp.missing and time.time() < end:
            time.sleep(0.05)
        check('and its language is left unchecked', 'en' in sp.missing and sp.result('second') in (None, 'unknown'), (sp.missing, sp.result('second')))
        sp.close() if hasattr(sp, 'close') else None
    finally:
        spell.checker_command = real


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



def pump_until(cond, secs):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()

def spelling_tests():
    from tidea import spell
    langs = spell.available()
    if 'en' not in langs:
        print('  skip  spelling: no hunspell or aspell with an English dictionary')
        return
    d = Dir()
    d.write('a.py', '# This is teh first comment about recieving data\nteh_value = parseJson("hello wrold")  # see http://exmaple.com/pathh\n'
                    'class Reciever:\n    pass\nx = Reciever()  # Reciever is the name of a class\nprint("Привет мир, каторый")\n'.encode())
    d.write('notes.md', b'# Notes\n\nThis paragrph has `codee` in it.\n\n```\nfoo = barr\n```\n')
    a = make_app(d.root, ['a.py'])
    b = a.buf

    def marks(buf, rows):
        for i in rows:
            a.spell_marks(buf, i)
        pump(a, lambda: not a.speller.pending, 15)
        a.__dict__.pop('_spell_memo', None)
        return [[buf.lines[i][s:e] for s, e in a.spell_marks(buf, i)] for i in rows]
    try:
        got = marks(b, range(6))
        check('spelling: comments and strings are checked', got[0] == ['teh', 'recieving'] and got[1] == ['wrold'], got)
        check('spelling: names, addresses and code are not', got[2:5] == [[], [], []] and 'parseJson' not in str(got) and 'exmaple' not in str(got), got)
        if 'ru' in langs:
            check('spelling: Russian too', got[5] == ['каторый'], got[5])
        else:
            print('  skip  spelling in Russian: no Russian dictionary')
        m = a.open_file(d.path('notes.md'))
        got = marks(m, range(len(m.lines)))
        check('spelling: Markdown, but not its code', got[2] == ['paragrph'] and not any(got[5]), got)
        a.open_file(d.path('a.py'))
        b.move_to(0, 11)
        a.quick_fix()
        check('spelling: Alt+Enter offers corrections', a.popups and a.popups[-1].items[0].label == 'the', a.popups and [i.label for i in a.popups[-1].items[:3]])
        a.popups[-1].on_select(a.popups[-1].items[0])
        a.popups.clear()
        check('spelling: and corrects', b.lines[0].startswith('# This is the first'), b.lines[0])
        b.move_to(0, b.lines[0].index('recieving') + 2)
        a.quick_fix()
        a.popups[-1].on_select(next(i for i in a.popups[-1].items if i.value[0] == 'add'))
        a.popups.clear()
        check('spelling: a word of yours is kept', marks(b, [0]) == [[]], marks(b, [0]))
        check('spelling: a commit message with a mistake', [w for w, _ in a.misspelled_text('Fix teh parser')] == ['teh'] and
              a.misspelled_text('Fix the parser') == [])
        a.toggle_spell()
        check('spelling: it can be turned off', marks(b, [1]) == [[]])
        a.toggle_spell()
    finally:
        a.stop_services()

def commit_spelling_tests():
    """The spelling of a commit message is checked in the background: the screen does not wait for the checker."""
    import threading
    d = Dir()
    repo = d.path('repo')
    os.makedirs(repo)

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false'] + list(args), cwd=repo,
                              capture_output=True, text=True, check=True).stdout
    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 't')
    git('config', 'user.email', 't@t')
    git('config', 'commit.gpgsign', 'false')
    d.write('repo/.gitignore', b'.tidea\n')
    d.write('repo/a.py', b'x = 1\n')
    git('add', '.')
    git('commit', '-q', '-m', 'first')
    a = make_app(repo, ['a.py'])
    a.resync_terminal = lambda: None

    class SlowSpeller:
        """Answers after 0.6 s; 'teh' and 'wrogn' are wrong."""
        def __init__(self):
            self.known, self.asked = {}, []

        def result(self, w):
            return self.known.get(w, 'unknown')

        def ask(self, words, done):
            self.asked.append(list(words))

            def work():
                time.sleep(0.6)
                for w in words:
                    self.known[w] = {'teh': ['the'], 'wrogn': ['wrong']}.get(w)
                done()
            threading.Thread(target=work, daemon=True).start()

        def close(self):
            pass
    a.__dict__['_speller'] = sp = SlowSpeller()
    a.__dict__['_user_words'] = (time.time() + 3600, set())

    def dialog(msg):
        a.git_refresh()
        a.git_checked = {p for _, p in a.git_items}
        a.git_commit_dialog()
        pop = a.popups[-1]
        pop.msg.set(msg) if hasattr(pop.msg, 'set') else setattr(pop.msg, 'text', msg)
        return pop
    try:
        d.write('repo/a.py', b'x = 2\n')
        pop = dialog('Fix teh parser')
        t0 = time.time()
        pop._commit(push=False)
        took = time.time() - t0
        check('commit spelling: the screen does not wait for the checker', took < 0.3 and pop.spelling and not pop.done, (took, pop.note))
        check('commit spelling: it says it is checking', 'spelling' in pop.note.lower(), pop.note)
        pop._commit(push=False)
        check('commit spelling: Commit again while checking does nothing', not pop.done and git('log', '-1', '--format=%s').strip() == 'first')
        pump(a, lambda: not pop.spelling, 5)
        check('commit spelling: the mistake stops the commit once', not pop.done and 'teh (the)' in pop.note and
              git('log', '-1', '--format=%s').strip() == 'first', pop.note)
        pop._commit(push=False)
        pump(a, lambda: pop.done, 3)
        check('commit spelling: committing again commits it', pop.done and git('log', '-1', '--format=%s').strip() == 'Fix teh parser', pop.note)
        a.popups.clear()

        d.write('repo/a.py', b'x = 3\n')
        pop = dialog('A wrogn word')
        pop._commit(push=False)
        a.popups.remove(pop)                                    # Esc while the words are checked
        pump(a, lambda: not pop.spelling, 5)
        pump(a, lambda: False, 0.3)
        check('commit spelling: a dialog closed meanwhile commits nothing', not pop.done and git('log', '-1', '--format=%s').strip() == 'Fix teh parser')

        pop = dialog('Change the number')
        pop._commit(push=False)
        pump(a, lambda: pop.done, 5)
        check('commit spelling: a right message is committed when it is checked', pop.done and git('log', '-1', '--format=%s').strip() == 'Change the number', pop.note)
        a.popups.clear()

        d.write('repo/a.py', b'x = 4\n')
        n = len(sp.asked)
        pop = dialog('Change the number')
        pop._commit(push=False)
        check('commit spelling: known words commit at once', pop.done and len(sp.asked) == n, pop.note)
        a.popups.clear()

        from tidea import updater
        st = updater.settings()
        st['ai_review_commit'] = True
        updater.save_settings(st)
        answers = []
        a.ai_oneshot = lambda prompt, on_done, timeout=240, place=None: answers.append(on_done)
        d.write('repo/a.py', b'x = 5\n')
        pop = dialog('Change the number')                     # words known already: the review starts at once
        pop._commit(push=False)
        a.popups.remove(pop)                                    # Esc while the assistant reviews
        answers and answers[0]('[]', None)
        pump(a, lambda: False, 0.3)
        check('AI review: a dialog closed meanwhile commits nothing', answers and not pop.done and
              git('log', '-1', '--format=%s').strip() == 'Change the number' and 'x = 5' not in git('show', '--stat', 'HEAD'), len(answers))
    finally:
        from tidea import updater
        st = updater.settings()
        st.pop('ai_review_commit', None)
        updater.save_settings(st)
        a.stop_services()


def ai_effort_tests():
    """How hard the assistant thinks, chosen for each place where the IDE asks it."""
    from tidea import assistants, updater
    from tidea.claude import ClaudeChat
    from tidea.opencode import OpenCodeChat
    from tidea.cliassistant import make
    st = {'ai_effort': {'chat': 'minimal', 'complete': 'low', 'edit': 'xhigh', 'review': 'max', 'commit_message': 'nonsense'}}
    got = [assistants.effort(st, p, ClaudeChat) for p in ('chat', 'complete', 'edit', 'review', 'commit_message', 'other')]
    check('effort: Claude, a level it lacks becomes the nearest weaker one (or its weakest)', got == ['low', 'low', 'xhigh', 'max', '', ''], got)
    got = [assistants.effort(st, p, OpenCodeChat) for p in ('chat', 'edit', 'review')]
    check('effort: OpenCode', got == ['minimal', 'high', 'max'], got)
    check('effort: none chosen, or an assistant without levels: its default', assistants.effort({}, 'chat', ClaudeChat) == '' and
          assistants.effort(st, 'review', make({'name': 'Plain', 'command': ['plain']})) == '')
    check('effort: the arguments', ClaudeChat.effort_args('high') == ['--effort', 'high'] and OpenCodeChat.effort_args('max') == ['--variant', 'max'] and
          ClaudeChat.effort_args('') == [])
    codex = make({'name': 'Codex', 'command': ['codex', 'exec', '{prompt}'], 'effort': ['-c', 'model_reasoning_effort={effort}']})
    check('effort: an assistant of assistants.json', codex.efforts == ('low', 'medium', 'high') and
          codex.effort_args('high') == ['-c', 'model_reasoning_effort=high'] and assistants.effort(st, 'review', codex) == 'high',
          (codex.efforts, codex.effort_args('high')))

    a = make_app(tempfile.mkdtemp(dir=HOME))
    saved = updater.settings()
    try:
        a.ai_effort_dialog()
        dlg = a.popups.pop()
        check('effort dialog: a field for every place, "default" at first', len(dlg.fields) == len(assistants.PLACES) and
              all(f.value == 'default' for f in dlg.fields), [f.value for f in dlg.fields])
        check('effort dialog: says which levels the assistant knows', 'xhigh' in dlg.hint and 'Claude Code' in dlg.hint, dlg.hint)
        vals = ['high', 'low', 'default', 'medium', 'max']
        dlg.on_ok(vals)
        check('effort dialog: saved', updater.settings().get('ai_effort') == {'chat': 'high', 'complete': 'low', 'commit_message': 'medium', 'review': 'max'},
              updater.settings().get('ai_effort'))
        a.ai_effort_dialog()
        dlg = a.popups.pop()
        check('effort dialog: shows what was chosen', [f.value for f in dlg.fields] == vals, [f.value for f in dlg.fields])
        check('effort: the menu has it', any(it and it[0] == 'AI Effort…' for t, items in a.menus_base() if t == 'File' for it in items))

        chat = ClaudeChat(a)
        cmd = chat.command('claude')
        check('effort: the chat of Claude asks with it', cmd[cmd.index('--effort') + 1] == 'high' if '--effort' in cmd else False, cmd)
        oc = OpenCodeChat(a).command('opencode')
        check('effort: the chat of OpenCode asks with it', '--variant' in oc and oc[oc.index('--variant') + 1] == 'high', oc)

        asked = []
        keep = ClaudeChat.ask_once
        ClaudeChat.ask_once = staticmethod(lambda prompt, cwd, on_done, timeout=240, **kw: asked.append(kw))
        try:
            a.ai_oneshot('q', lambda t, e: None, place='review')
            a.ai_oneshot('q', lambda t, e: None, place='edit')
            a.ai_oneshot('q', lambda t, e: None, place='complete')
        finally:
            ClaudeChat.ask_once = keep
        check('effort: one question asks with the level of its place (none for a default)', asked == [{'effort': 'max'}, {}, {'effort': 'low'}], asked)

        from harness import ROOT
        src = {}
        for n in ('extras.py', 'features.py', 'more.py', 'aireview.py'):
            with open(os.path.join(ROOT, 'tidea', n), encoding='utf-8') as f:
                src[n] = f.read()
        calls = re.findall(r"ai_oneshot\([^\n]*place='(\w+)'", ''.join(src.values()))
        check('effort: every question of the IDE says its place', sorted(set(calls)) == sorted(p for p, _ in assistants.PLACES if p != 'chat') and
              not re.search(r"ai_oneshot\((?![^\n]*place=)", ''.join(src.values())), calls)
    finally:
        updater.save_settings(saved)
        a.stop_services()


def structure_tests():
    """The parts of App: none hides a method of another, the hooks run every part, errors go on the log once."""
    import inspect
    import re
    from tidea import app as app_module, errlog, hooks
    owners = {}
    for k in app_module.App.__mro__:
        for n, v in vars(k).items():
            if inspect.isfunction(v) and not (n.startswith('__') and n.endswith('__')) and n not in hooks.NAMES:
                owners.setdefault(n, []).append(k)
    hidden = ['%s.%s hides %s' % (ks[i].__name__, n, ks[i + 1].__name__) for n, ks in owners.items() for i in range(len(ks) - 1)
              if not re.search(r'super\(\)\s*\.\s*%s\b' % n, inspect.getsource(ks[i]))]
    check('no part of App hides a method of another (it would never run)', not hidden, hidden)
    chained = [k.__name__ for n in ('menus_base', 'stop_services') for k in owners.get(n, []) if k.__name__ != 'ActionsMixin']
    check('parts add menus and stop services through hooks, not by overriding', not chained, chained)

    calls = []

    class Base:
        def on_x(self):
            calls.append('base')

    class Broken(Base):
        def on_x(self):
            raise RuntimeError('broken part')

    class Top(Broken):
        def on_x(self):
            calls.append('top')
    log = errlog.path()
    before = os.path.getsize(log) if os.path.exists(log) else 0
    hooks.call_all(Top(), 'on_x')
    check('hooks: a part that fails does not stop the others', calls == ['top', 'base'], calls)
    del calls[:]
    hooks.call_all(Top(), 'on_x', base_first=True)
    check('hooks: base first', calls == ['base', 'top'], calls)
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: the failed part is noted once', text.count('RuntimeError: broken part') == 1 and 'Ignored while on_x' in text, text)

    for _ in range(3):
        try:
            {}['missing']
        except KeyError:
            errlog.note()
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: the same error at the same place once', text.count("KeyError: 'missing'") == 1, text)
    try:
        raise ValueError('other kind')
    except ValueError:
        errlog.note()
    errlog.note()                                   # outside an except block: nothing
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: another error is noted', text.count('ValueError: other kind') == 1, text)

    menus = [('File', [('Open', '', None), None, ('Exit', '', None)])]
    hooks.menu_add(menus, 'File', 'Open', [('A', '', None)])
    hooks.menu_add(menus, 'File', 'Exit', [('B', '', None)], before=True)
    hooks.menu_add(menus, 'File', 'Gone', [('C', '', None)])
    got = [it and it[0] for it in menus[0][1]]
    check('menu_add: after, before, at the end when the neighbour is gone', got == ['Open', 'A', None, 'B', 'Exit', 'C'], got)
    check('menu_add: no such menu', hooks.menu_add(menus, 'Nope', 'Open', [('D', '', None)]) is False)

    a = make_app(tempfile.mkdtemp(dir=HOME), services=True)
    stopped = []
    from tidea import spell
    keep = spell.SpellMixin.on_stop_services

    def failing(self):
        stopped.append('spell')
        raise OSError('cannot close')
    spell.SpellMixin.on_stop_services = failing
    try:
        a.stop_services()
    finally:
        spell.SpellMixin.on_stop_services = keep
    check('stop_services: a part that fails, the IDE still stops its own services', stopped == ['spell'] and a.lsp is None and a.intel is None, stopped)


def assistant_registry_tests():
    """More assistants without code: assistants.json lists a program that answers (and edits files)."""
    from tidea import assistants, updater
    from tidea.cliassistant import config_path
    d = Dir()
    d.write('a.py', b'x = 1\n')
    bot = d.write('bot.py', b"""import sys, os
q = sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read()
print('Echo:', q.split(chr(10))[0])
if 'edit' in q:
    open('a.py', 'w').write('x = 2\\n')
""")
    a = make_app(d.root, ['a.py'])
    a.resync_terminal = lambda: None
    old_setting = updater.settings().get('assistant')
    try:
        check('assistants: Claude Code and OpenCode come with the IDE', assistants.NAMES[:2] == ['Claude', 'OpenCode'], assistants.NAMES)
        a.edit_assistants()
        check('assistants: AI Assistants… opens the file with an example', a.buf.path == os.path.realpath(config_path()) and 'Gemini' in a.buf.text())
        a.buf.set_text(json.dumps([{'name': 'Echo', 'product': 'Echo Bot', 'command': [sys.executable, bot, '{prompt}'], 'edits': True, 'icon': '◎'},
                                   {'name': 'broken'}]))
        a.save_buffer(a.buf)
        check('assistants: saved, the new one is there (a broken entry is left out)', 'Echo' in assistants.NAMES and 'broken' not in assistants.NAMES and
              'Echo' in a.status_text, (assistants.NAMES, a.status_text))
        a.settings_dialog()
        dialog = a.popups.pop()
        field = next(f for f in dialog.fields if f.label.startswith('AI assistant'))
        check('assistants: it can be chosen in Settings', 'Echo Bot' in field.choices and field.choices[-1].endswith('Echo Bot'), field.choices)
        field.choice = field.choices.index('Echo Bot')
        err = dialog.on_ok([f.value for f in dialog.fields])
        check('assistants: chosen', not err and a.ai_tabs() == ('Echo',) and 'Echo' in a.visible_bottom_tabs(), (err, a.ai_tabs()))
        labels = [it[0] for _, items in a.menus() for it in items if it]
        check('assistants: the menus name it', 'Ask Echo…' in labels, [x for x in labels if 'Ask' in x])
        a.open_file(d.path('a.py'))
        a.ask_claude('please edit the file')
        ch = a.claude_chat()
        check('assistants: it answers in its window', pump(a, lambda: not ch.busy and any(e[0] == 'assistant' for e in ch.snapshot()), 20) and
              'Echo: please edit the file' in str(ch.snapshot()), ch.snapshot())
        check('assistants: its edits are shown and offered for review', pump(a, lambda: d.read('a.py').replace(b'\r\n', b'\n') == b'x = 2\n' and a.buf.lines[0] == 'x = 2', 10) and
              ('Echo' in a.status_text or a.popups or any(os.path.realpath(p) == os.path.realpath(d.path('a.py')) for p in getattr(ch, 'preimages', {}))),
              (a.status_text, a.popups and a.popups[-1].title, list(getattr(ch, 'preimages', {}))))     # the status may already say it was reloaded
        a.popups.clear()
        got = []
        a.ai_oneshot('one question', lambda t, e: got.append((t, e)))
        check('assistants: one question without a chat', pump(a, lambda: got, 15) and 'Echo: one question' in got[0][0], got)
        check('assistants: a tab icon of its own', '◎ Echo' in screen_text(a) or a.bottom_tab != 'Echo')
    finally:
        updater.save_settings({**updater.settings(), 'assistant': old_setting or 'claude'})
        try:
            os.remove(config_path())
        except OSError:
            pass
        assistants.reload()
        a.stop_services()

def hover_tests():
    """What the mouse is over is highlighted: menus, buttons, rows of the tree; not the text of the editor."""
    from tidea import term as cur
    from tidea.widgets import ConfirmDialog
    d = Dir()
    d.write('a.py', b'print(1)\n' * 30)
    a = make_app(d.root, ['a.py'])

    def hover(y, x):
        a.handle_mouse(cur.Mouse(x, y, cur.HOVER))
        check_dirty = a.dirty
        a.draw()
        return check_dirty

    def bgs(y, x1, x2):
        return {a.screen.cells[y][i][1][1] for i in range(x1, x2)}
    a.draw()
    row = ''.join(c[0] for c in a.screen.cells[0])
    x = row.index('Edit')
    check('hover: moving the mouse redraws', hover(0, x + 1))
    check('hover: a menu of the menu bar', bgs(0, x, x + 4) == {'hover_bg'}, bgs(0, x, x + 4))
    hover(0, 0)
    check('hover: and back', 'hover_bg' not in bgs(0, x, x + 4))
    py, px, ph, pw = a.r_project
    hover(py + 1 + len(a.tree_nodes) - 1, px + 3)
    check('hover: a row of the project tree', bgs(py + len(a.tree_nodes), px, px + pw) == {'hover_bg'})
    ty, tx, th, tw = a.text_rect
    hover(ty + 3, tx + 4)
    check('hover: not the text of the editor', 'hover_bg' not in bgs(ty + 3, tx, tx + tw))
    a.open_menu(1)
    a.draw()
    y0, x0, h, w = a.popups[-1].rect
    hover(y0 + 2, x0 + 4)
    check('hover: in a menu the mouse chooses the item', a.popups[-1].sel == 1 and bgs(y0 + 2, x0 + 1, x0 + w - 1) == {'popup_sel'})
    a.popups.clear()
    a.popups.append(ConfirmDialog('Q', 'Sure?', [('Yes', None), ('No', None)]))
    a.draw()
    dlg = a.popups[-1]
    b1, b2 = dlg.btn_pos[1]
    hover(dlg.rect[0] + dlg.rect[2] - 2, b1 + 1)
    check('hover: a button of a dialog', bgs(dlg.rect[0] + dlg.rect[2] - 2, b1, b2) == {'hover_bg'})
    a.popups.clear()
    a.stop_services()

FAKE_SSH_COPY = """import os, sys
args = sys.argv[1:]
i = 0
while i < len(args) and args[i].startswith('-'):
    i += 2 if args[i] in ('-o', '-p', '-i', '-F', '-l') else 1
os.execvp('sh', ['sh', '-c', ' '.join(args[i + 1:])])
"""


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

def json_log_tests():
    """A log written as JSON: a table, filters by a field, errors over time."""
    import threading
    from tidea.bigfile import LineIndex
    d = Dir()
    rows = []
    for i in range(3000):
        lv = 'error' if i % 97 == 0 else 'warn' if i % 41 == 0 else 'info'
        rows.append(json.dumps({'time': '2026-12-05T10:%02d:%02dZ' % (i // 60 % 60, i % 60), 'level': lv, 'msg': 'request %d done' % i,
                                'user_id': i % 50, 'route': '/api/%d' % (i % 3), 'extra': {'ms': i % 900}}))
    d.write('app.log', ('\n'.join(rows) + '\nTraceback (most recent call last):\n  File "x.py", line 1\n').encode())
    ix = LineIndex(d.path('app.log'))
    scans = [threading.Thread(target=ix.scan) for _ in range(4)]
    for t in scans:
        t.start()
    for t in scans:
        t.join()
    check('logs: lines counted once when scans meet', ix.lines == 3003, ix.lines)
    a = make_app(d.root, ['app.log'])
    try:
        a.toggle_table()
        b = a.buf
        check('logs: a JSON log as a table', b.table and b.table.columns[:2] == ['time', 'level'] and b.table.columns[-1] == 'msg', b.table and b.table.columns)
        screen = screen_text(a)
        check('logs: a header and aligned columns', 'TIME' in screen and 'USER_ID' in screen and '│ info  │' in screen and '│   3001  Traceback' in screen)
        a.filter_lines_dialog()
        typed(a, 'user_id=42')
        keys(a, 'Enter')
        check('logs: field=value', pump(a, lambda: b.filter_done, 10) and len(b.lines.shown) == 60 and '│ 42 ' in b.lines[0], len(b.lines.shown))
        for query, n in (('level!=info', sum(1 for i in range(3000) if i % 97 == 0 or i % 41 == 0)), ('route~api/2', 1000), ('extra.ms=899', 3)):
            b.set_filter(query)
            check('logs: %s' % query, pump(a, lambda: b.filter_done, 10) and len(b.lines.shown) == n, len(b.lines.shown))
        b.set_filter('', level='all')
        a.errors_over_time()
        check('logs: errors over time', pump(a, lambda: a.popups, 20) and 'Errors over Time' in a.popups[-1].title and
              sum(int(re.search(r'(\d+) errors', i.detail).group(1)) for i in a.popups[-1].items if 'errors' in i.detail) == 31, a.status_text)
        a.popups[-1].on_select(next(i for i in a.popups[-1].items if i.value is not None))
        a.popups.clear()
        check('logs: Enter goes to the first of a moment', b.row == 0, b.row)
        a.open_find(False)
        a.findbar.find.set('request 1500 ')
        a.focus = 'editor'
        a.find_next(1)
        check('logs: find marks the text in the table', pump(a, lambda: b.row == 1500, 10) and
              b.lines[b.row][b.sel()[0][1]:b.sel()[1][1]] == 'request 1500 ', b.sel())
        a.toggle_table()
        check('logs: and back to the text', b.lines[0].startswith('{"time"') and b.header is None)
        d.write('plain.log', b'2026-12-05 INFO user_id=42 hello\n' * 20)
        a.open_file(d.path('plain.log'))
        a.toggle_table()
        check('logs: a log that is no JSON stays text', 'not written as JSON' in a.status_text, a.status_text)
        a.buf.set_filter('user_id=42')
        check('logs: key=value in an ordinary log is text', pump(a, lambda: a.buf.filter_done, 10) and len(a.buf.lines.shown) == 20)
    finally:
        a.stop_services()

LOGPOINT_PROGRAMS = {
    'python': ('p.py', b'def sq(v):\n    return v * v\n\ndef add(a, b):\n    return a + b\n\ntotal = 0\nfor i in range(3):\n    total = add(sq(i), sq(2))\nprint("total", total)\n', 8),
    'javascript': ('n.js', b'function sq(v) { return v * v; }\nfunction add(a, b) {\n  return a + b;\n}\nlet total = 0;\nfor (let i = 0; i < 3; i++) {\n'
                   b'  total = add(sq(i), sq(2));\n}\nconsole.log("total", total);\n', 6),
    'c': ('c.c', b'#include <stdio.h>\nint sq(int v) { return v * v; }\nint add(int a, int b) {\n    return a + b;\n}\nint main(void) {\n    int total = 0;\n'
          b'    for (int i = 0; i < 3; i++) {\n        total = add(sq(i), sq(2));\n    }\n    printf("total %d\\n", total);\n    return 0;\n}\n', 8),
    'java': ('src/Main.java', b'public class Main {\n    static int sq(int v) { return v * v; }\n    static int add(int a, int b) {\n        return a + b;\n    }\n'
             b'    public static void main(String[] args) {\n        int total = 0;\n        for (int i = 0; i < 3; i++) {\n            total = add(sq(i), sq(2));\n'
             b'        }\n        System.out.println("total " + total);\n    }\n}\n', 8),
}


def logpoint_tests():
    """Breakpoints that only log (the debugger prints and goes on), and Smart Step Into (which call of the line)."""
    from tidea import languages
    from tidea.javatools import java_bin
    ready = {'python': languages.python_exe(), 'javascript': languages.node_exe(), 'java': java_bin(),
             'c': shutil.which('gdb') and shutil.which('gcc') and sys.platform.startswith('linux')}
    for lang, (name, text, row) in LOGPOINT_PROGRAMS.items():
        if not ready[lang]:
            print('  skip  logpoints: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text)
        a = make_app(d.root, [name], services=lang == 'java')
        path = d.path(name)

        def text_():
            return ''.join(t for line in a.run_console.snapshot() for _, t in line)
        try:
            if lang == 'java':
                pump(a, lambda: a.intel and a.intel.loaded, 60)
            a.toggle_breakpoint(row)
            a._bp_props()[(path, row)] = {'pass': 0, 'log': 'i * 10', 'suspend': False, 'enabled': True}
            a.action_debug()
            ended = pump(a, lambda: a.debug and a.debug.state == 'terminated' and text_().count('i * 10 = ') >= 3, 90)
            check('%s: a logpoint prints and does not stop' % lang, ended and all('i * 10 = %d' % v in text_() for v in (0, 10, 20)) and 'total' in text_(),
                  text_()[-400:])
            a._bp_props().clear()
            a.action_debug()
            pump(a, lambda: a.debug and a.debug.suspended, 90)
            check('%s: the calls of the line' % lang, a.calls_on_line() == ['add', 'sq'], a.calls_on_line())
            a.debug.smart_step('add')
            ok = pump(a, lambda: a.debug.suspended and a.debug.frames and a.debug.function_of(a.debug.frames[0]) == 'add', 30)
            check('%s: Smart Step Into goes past sq into add' % lang, ok and {v.name: v.value for v in a.debug.vars}.get('b') == '4',
                  (a.debug.frames and a.debug.frames[0].name, [(v.name, v.value) for v in a.debug.vars]))
            a.action_stop()
            pump(a, lambda: a.debug.state == 'terminated', 20)
        finally:
            a.stop_services()


def multi_debug_tests():
    """Two programs under the debugger at once, and a Python program started by the debugged one."""
    from tidea import languages
    if not languages.python_exe():
        print('  skip  several programs: no Python')
        return
    d = Dir()
    d.write('server.py', b'import time\nfor i in range(200):\n    time.sleep(0.05)\n    if i == 80:\n        print("server at", i, flush=True)\n')
    d.write('client.py', b'x = 5\ny = x * 2\nprint("client", y)\n')
    d.write('parent.py', b'import subprocess, sys\nr = subprocess.run([sys.executable, "child.py", "7"])\nprint("child said", r.returncode, flush=True)\n')
    d.write('child.py', b'import sys\nn = int(sys.argv[1])\nm = n * 3\nprint("child", m, flush=True)\nsys.exit(m)\n')
    a = make_app(d.root, ['server.py'])
    try:
        a.toggle_breakpoint(4)                                  # server: print, after a while
        a.action_debug()
        pump(a, lambda: False, 1.0)                              # it runs (a Python program says 'starting' until it stops)
        server = a.debug
        a.open_file(d.path('client.py'))
        a.toggle_breakpoint(1)
        a.action_debug()
        ok = pump(a, lambda: a.debug is not server and a.debug and a.debug.suspended, 30)
        check('the second program is debugged and the first goes on', ok and server.active and len(a.live_sessions()) == 2,
              [(a.session_name(s), s.state) for s in a.debug_sessions])
        check('the client stopped at its breakpoint', ok and a.debug.location == (d.path('client.py'), 1), a.debug and a.debug.location)
        client = a.debug
        ok = pump(a, lambda: a.debug is server and server.suspended, 30)
        check('the server stopping at its breakpoint is shown', ok and server.location == (d.path('server.py'), 4) and client.suspended,
              (a.session_name(a.debug), server.location))
        a.show_bottom('Debug', focus=False)
        check('the Debug window shows both programs', ok and 'server.py' in screen_text(a) and 'client.py' in screen_text(a), screen_text(a)[-600:])
        a.switch_debug(client)
        a.debug_command('resume')
        ok = pump(a, lambda: not client.active, 20)
        check('the client ends; the server is the one debugged', ok and a.debug is server and server.active, a.debug and a.session_name(a.debug))
        a.debug_command('resume')
        ok = pump(a, lambda: not server.active, 30)
        check('the server ends too', ok and not a.live_sessions())
        # a child Python process
        a.breakpoints.clear()
        a.open_file(d.path('child.py'))
        a.toggle_breakpoint(3)
        a.open_file(d.path('parent.py'))
        a.action_debug()
        ok = pump(a, lambda: a.debug and a.debug.suspended, 30)
        check('a child Python process stops at its breakpoint', ok and a.debug.location == (d.path('child.py'), 3)
              and {v.name: v.value for v in a.debug.vars}.get('m') == '21', a.debug and (a.debug.location, a.session_name(a.debug)))
        check('it is a session of its own', ok and 'child.py [' in a.session_name(a.debug) and len(a.live_sessions()) == 2,
              [(a.session_name(s), s.state) for s in a.debug_sessions])
        a.debug_command('resume')
        out = lambda: ''.join(t for line in a.run_console.snapshot() for _, t in line)
        ok = pump(a, lambda: not a.live_sessions() and 'child said 21' in out(), 30)
        check('the child and its parent end', ok, out()[-300:])
    finally:
        a.stop_services()


def live_profile_tests():
    """Profiling a program that runs already: Java through jcmd, Python 3.14 through sys.remote_exec (its sampler also in this process)."""
    import harness
    from tidea import livedebug
    from tidea.javatools import java_bin, javac_cmd
    d = Dir()
    a = make_app(d.root)
    busy_py = d.write('busy.py', b'import time\ndef crunch(n):\n    return sum(i * i for i in range(n))\ndef hoard():\n    return [str(i) * 20 for i in range(20000)]\n'
                      b'keep = []\nend = time.time() + 90\nwhile time.time() < end:\n    crunch(200000)\n    keep = hoard()\n')
    out = d.path('samples.json')
    proc = subprocess.Popen([sys.executable, '-c', 'import sys, runpy; sys.path.insert(0, sys.argv[3]); from tidea import liveprofile; '
                             'liveprofile.run_sampler_here(sys.argv[1], 1.5); runpy.run_path(sys.argv[2])', out, busy_py, harness.ROOT])
    try:
        ok = pump(a, lambda: os.path.exists(out), 30)
    finally:
        proc.kill()
        proc.wait()
    a.show_python_samples(out)
    pump(a, lambda: a.lists.get('Profiler'), 5)
    text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
    check('Python: the sampler finds where the time goes', ok and any('crunch()' in t for t in text) and any('hoard()' in t for t in text), text[:6])
    check('Python: and where memory is allocated', any('Memory allocated' in t for t in text) and any('busy.py:5' in t for t in text), text)
    target = next((t for cells, t in a.lists['Profiler'] if t and 'crunch' in ''.join(c[0] for c in cells)), None)
    check('Python: a row leads to the function', target == (busy_py, 1, 0), target)
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            allowed = f.read().strip() == '0'
    except OSError:
        allowed = sys.platform != 'linux'
    py314 = os.environ.get('TIDEA_PY314') or shutil.which('python3.14') or shutil.which('python3.15') or (sys.executable if sys.version_info >= (3, 14) else None)
    if py314 and (livedebug.python_version(py314) or (0,)) >= (3, 14) and allowed and sys.platform != 'darwin':
        a.lists['Profiler'] = []
        proc = subprocess.Popen([py314, busy_py], stdin=subprocess.DEVNULL)
        try:
            pump(a, lambda: False, 1.0)
            a.profile_process({'lang': 'python', 'pid': proc.pid, 'exe': py314}, 2, True)
            ok = pump(a, lambda: a.lists.get('Profiler'), 60)
            text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
            check('Python 3.14: a running program is profiled', ok and any('crunch()' in t for t in text), (a.status_text, text[:5]))
            check('Python 3.14: it goes on running', proc.poll() is None)
        finally:
            proc.kill()
            proc.wait()
    else:
        print('  skip  profiling a running Python 3.14: none here, or the system does not allow it')
    if not java_bin():
        print('  skip  profiling a running Java program: no JDK')
        return
    src = d.write('src/Busy.java', b'import java.util.*;\npublic class Busy {\n    static List<String> keep = new ArrayList<>();\n'
                  b'    static long work(int n) {\n        long s = 0;\n        for (int i = 0; i < n; i++) { s += Integer.toString(i).hashCode(); }\n        return s;\n    }\n'
                  b'    public static void main(String[] args) throws Exception {\n        long end = System.currentTimeMillis() + 90000;\n'
                  b'        while (System.currentTimeMillis() < end) {\n            work(200000);\n            keep.add(new String(new char[1000]));\n'
                  b'            if (keep.size() > 5000) keep.clear();\n        }\n    }\n}\n')
    subprocess.run(javac_cmd() + ['-g', '-d', d.path('cls'), src], check=True)
    a.project.refresh_index()
    proc = subprocess.Popen([java_bin(), '-cp', d.path('cls'), 'Busy'], stdin=subprocess.DEVNULL)
    a.lists['Profiler'] = []
    try:
        pump(a, lambda: False, 1.5)
        found = a.processes()
        how = next((h for _, h in found if h['pid'] == proc.pid), None)
        check('Java: the running program is found', how and how['lang'] == 'java', found)
        a.profile_process(how or {'lang': 'java', 'pid': proc.pid}, 3, True)
        ok = pump(a, lambda: a.lists.get('Profiler'), 90)
        text = [''.join(c[0] for c in cells) for cells, _ in a.lists.get('Profiler', [])]
        check('Java: CPU samples of the running program', ok and any('Busy.work' in t for t in text), (a.status_text, text[:5]))
        target = next((t for cells, t in a.lists['Profiler'] if t and 'Busy.work' in ''.join(c[0] for c in cells)), None)
        check('Java: a row leads to the line', target == (src, 5, 0), target)
        check('Java: and its allocations, placed in the project', any('Memory allocated' in t for t in text) and any('in Busy.work' in t or 'in Busy.main' in t for t in text),
              text)
        check('Java: it goes on running', proc.poll() is None)
    finally:
        proc.kill()
        proc.wait()


def notebook_vars_tests():
    """The variables of the kernel of a notebook, and the viewer of tables: sorted, filtered, scrolled a page at a time."""
    from tidea import languages
    from tidea.nbvars import TableViewer
    py = languages.python_exe()
    if not py:
        print('  skip  notebook variables: no Python')
        return
    has_pandas = subprocess.run([py, '-c', 'import pandas'], capture_output=True).returncode == 0
    other = '/usr/bin/python3'
    if not has_pandas and os.path.exists(other) and subprocess.run([other, '-c', 'import pandas'], capture_output=True).returncode == 0:
        languages.set_python(other)                     # the Python of the system has pandas (CI installs python3-pandas)
        py, has_pandas = other, True
    cells = ['rows = [{"city": "c%d" % i, "people": (i * 37) % 1000, "big": i % 7 == 0} for i in range(1000)]\n',
             'name = "Ada"\nnumbers = list(range(12))\nimport math\ndef f(): pass\n']
    if has_pandas:
        cells.append('import pandas as pd\ndf = pd.DataFrame(rows)\n')
    nb = {'cells': [{'cell_type': 'code', 'execution_count': None, 'id': 'c%d' % i, 'metadata': {}, 'outputs': [], 'source': [c]} for i, c in enumerate(cells)],
          'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}}, 'nbformat': 4, 'nbformat_minor': 5}
    d = Dir()
    d.write('v.ipynb', json.dumps(nb).encode())
    a = make_app(d.root, ['v.ipynb'])
    try:
        a.notebook_variables()
        check('before a cell has run it says so', 'Run a cell' in a.status_text, a.status_text)
        a.run_cells('all')
        k = a.kernels.get(a.buf.uid)
        pump(a, lambda: k and not k.busy and not k.waiting, 60)
        a.notebook_variables()
        ok = pump(a, lambda: len(a.lists.get('Variables', [])) > 2, 20)
        text = screen_text(a)
        names = [t['name'] for _, t in a.lists.get('Variables', []) if t]
        check('the variables of the kernel are listed', ok and {'rows', 'name', 'numbers'} <= set(names) and 'math' not in names and 'f' not in names, names)
        check('with their type and size', 'list' in text and '1000 items' in text and "'Ada'" in text, text[-1200:])
        a.list_sel['Variables'] = next(i for i, (_, t) in enumerate(a.lists['Variables']) if t and t['name'] == 'name')
        a.list_open('Variables')
        check('a value that is not a table says so', 'not a table' in a.status_text)
        a.list_sel['Variables'] = next(i for i, (_, t) in enumerate(a.lists['Variables']) if t and t['name'] == 'rows')
        a.list_open('Variables')
        v = a.popups[-1] if a.popups else None
        check('a table opens in the viewer', isinstance(v, TableViewer) and pump(a, lambda: v.columns, 20) and v.columns == ['city', 'people', 'big'] and v.total == 1000,
              v and (v.columns, v.total, v.error))
        check('it shows its rows', 'c999' not in screen_text(a) and 'c1 ' in screen_text(a) and '1000 rows' in screen_text(a), screen_text(a)[:800])
        keys(a, 'C-End')
        check('scrolling to the end asks for that page', pump(a, lambda: 'c999' in screen_text(a), 20), screen_text(a)[-800:])
        keys(a, 'Right')
        keys(a, 's')
        pump(a, lambda: v.asked is None and v.start == 0, 20)
        keys(a, 'C-Home')
        pump(a, lambda: False, 0.3)
        check('sorted by a column', v.rows and v.rows[0][2] == '0' and int(v.rows[1][2]) <= int(v.rows[2][2]), v.rows[:3])
        keys(a, 's')
        pump(a, lambda: v.asked is None, 20)
        check('and the other way', v.desc and v.rows[0][2] == '999', v.rows[:2])
        keys(a, '/')
        typed(a, 'big=true')
        keys(a, 'Enter')
        check('filtered by column=value', pump(a, lambda: v.asked is None and v.shown == 143, 20) and all(r[3] == 'True' for r in v.rows) and '143 of 1000 rows' in screen_text(a),
              (v.shown, v.rows[:2]))
        keys(a, 'Esc')
        check('Esc closes it', not any(isinstance(p, TableViewer) for p in a.popups))
        a.run_cells('all')
        pump(a, lambda: not k.busy and not k.waiting, 60)
        a.show_bottom('Variables', focus=True)
        if has_pandas:
            a.notebook_variables()
            pump(a, lambda: any(t and t['name'] == 'df' for _, t in a.lists.get('Variables', [])), 20)
            check('a DataFrame is listed with its shape', '1000 × 3' in screen_text(a), screen_text(a)[-1200:])
            a.view_table('df')
            v = a.popups[-1]
            check('a DataFrame opens in the viewer', pump(a, lambda: v.columns, 20) and v.columns == ['city', 'people', 'big'] and v.total == 1000, (v.columns, v.error))
            v.sort, v.desc = 1, True
            v.ask(0)
            check('and is sorted by the kernel', pump(a, lambda: v.asked is None, 20) and v.rows[0][2] == '999', v.rows[:2])
            a.popups.clear()
        else:
            print('  skip  the DataFrame viewer: no pandas for %s' % py)
    finally:
        a.stop_services()
        languages.set_python('')


def ai_review_tests():
    """The AI review before a commit: off unless it is turned on; when on, the commit waits and the lines are marked."""
    from tidea import updater
    d = Dir()
    repo = os.path.join(d.root, 'repo')
    os.makedirs(repo)

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false'] + list(args), cwd=repo,
                              capture_output=True, text=True, check=True).stdout
    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 't')
    git('config', 'user.email', 't@t')
    git('config', 'commit.gpgsign', 'false')
    d.write('repo/.gitignore', b'.tidea\n')
    d.write('repo/calc.py', b'def average(xs):\n    return sum(xs) / len(xs)\n')
    git('add', '.')
    git('commit', '-q', '-m', 'first')
    a = make_app(repo, ['calc.py'])
    a.resync_terminal = lambda: None
    asked = []
    answer = ['[{"file": "calc.py", "line": 3, "message": "divides by zero when xs is empty"}, {"file": "b/new.py", "line": 1, "message": "print left from debugging"}]']

    def oneshot(prompt, on_done, timeout=240, place=None):
        asked.append(prompt)
        a.post(lambda: on_done(answer[0], None))
    a.ai_oneshot = oneshot
    try:
        check('the review is off by default', not updater.settings().get('ai_review_commit') and not a.ai_review_on())
        a.settings_dialog()
        dialog = a.popups.pop()
        field = next(f for f in dialog.fields if 'reviews the changes before a commit' in f.label)
        check('Settings offer it, off', field.value == 'off')
        d.write('repo/calc.py', b'def average(xs):\n    total = sum(xs)\n    return total / len(xs)\n')
        d.write('repo/new.py', b'print("here")\nx = 1\n')
        a.buf.reload() if hasattr(a.buf, 'reload') else None

        def settle(pop):
            """The spelling of the message is checked in the background first (slow with hunspell on macOS), then the review."""
            pump(a, lambda: not getattr(pop, 'spelling', False) and not getattr(pop, 'reviewing', False), 20)
            pump(a, lambda: False, 0.2)

        def commit(msg):
            a.git_refresh()
            a.git_checked = {p for _, p in a.git_items}
            a.git_commit_dialog()
            pop = a.popups[-1]
            pop.msg.set(msg) if hasattr(pop.msg, 'set') else setattr(pop.msg, 'text', msg)
            pop._commit(push=False)
            settle(pop)
            return pop
        pop = commit('off: no review')
        check('off: it commits without asking', pop.done and not asked and 'off: no review' in git('log', '-1', '--format=%s'), (asked, pop.note))
        d.write('repo/calc.py', b'def average(xs):\n    total = sum(xs)\n    return total / len(xs)  # mean\n')
        d.write('repo/new2.py', b'debug_here = True\\n')
        field.choice = 1
        err = dialog.on_ok([f.value for f in dialog.fields])
        check('turned on in Settings', not err and a.ai_review_on(), err)
        pop = commit('second')
        check('on: the assistant is asked about the diff', asked and 'calc.py' in asked[-1] and '+++ b/new2.py' in asked[-1] and '+debug_here' in asked[-1] and '# mean' in asked[-1], asked[-1:])
        check('on: the commit waits', not pop.done and 'first' != git('log', '-1', '--format=%s') and 'second' not in git('log', '-1', '--format=%s'))
        check('on: it says what it found', '2 possible bugs' in pop.note, pop.note)
        calc = os.path.realpath(os.path.join(repo, 'calc.py'))
        marks = [x for x in a.diagnostics.get(calc, []) if x.code == 'ai-review']
        check('the line is marked in the editor', marks and marks[0].row == 2 and 'divides by zero' in marks[0].message and
              any(x.code == 'ai-review' for x in a.buf.diags), [(x.row, x.message) for x in marks])
        check('and in the Problems window', any('divides by zero' in ''.join(c[0] for c in cells) for cells, _ in a.lists.get('Problems', [])))
        a.set_diagnostics([], 1)
        check('the marks stay after an analysis', any(x.code == 'ai-review' for x in a.diagnostics.get(calc, [])))
        pop._commit(push=False)
        settle(pop)
        check('committing again commits anyway', pop.done and git('log', '-1', '--format=%s').strip() == 'second' and len(asked) == 1, pop.note)
        a.open_file(calc)
        a.buf.move_to(0, 0)
        a.buf.insert_text('# top\n') if hasattr(a.buf, 'insert_text') else a.buf.set_text('# top\n' + a.buf.text())
        a.ai_marks_apply()
        marks = [x for x in a.diagnostics.get(calc, []) if x.code == 'ai-review']
        check('a mark follows its line', marks and marks[0].row == 3, [(x.row, x.message) for x in marks])
        a.clear_ai_marks()
        check('the marks can be cleared', not any(x.code == 'ai-review' for ds in a.diagnostics.values() for x in ds))
        a.buf.set_text(a.buf.text().replace('# top\n', ''))
        a.save_buffer(a.buf)
        d.write('repo/calc.py', b'def average(xs):\n    return sum(xs) / max(1, len(xs))\n')
        answer[0] = '[]'
        pop = commit('third')
        check('nothing found: it commits', pop.done and git('log', '-1', '--format=%s').strip() == 'third' and len(asked) == 2, pop.note)
        d.write('repo/calc.py', b'x = 2\n')
        answer[0] = 'I think it looks fine overall.'
        pop = commit('fourth')
        check('an answer that is not understood: it says so and waits', not pop.done and 'not understood' in pop.note, pop.note)
    finally:
        s = updater.settings()
        s.pop('ai_review_commit', None)
        updater.save_settings(s)


def show_ignored_errors():
    """The errors the IDE went on after during the tests (errlog.note): each could be a feature that did nothing."""
    from tidea import errlog
    try:
        with open(errlog.path(), encoding='utf-8') as f:
            entries = f.read().split('\n\n')
    except OSError:
        return
    ignored = [e.strip() for e in entries if ' Ignored' in e.split('\n', 1)[0] and 'editor_tests.py' not in e]   # not the ones the tests make
    if ignored:
        print('Errors the IDE went on after (%s):' % errlog.path())
        for e in ignored:
            lines = e.split('\n')
            print('  %s\n      %s' % (lines[0][20:], lines[-1]))


def main():
    for title, fn in (('Files on disk', format_tests), ('Changes by other programs', conflict_tests), ('Crash recovery', recovery_tests),
                      ('Project-wide edits', project_edit_tests), ('Git and encodings', git_encoding_tests), ('Undo', undo_tests), ('JSON, YAML, TOML, CSS, HTML', markup_tests), ('Vim mode', vim_tests),
                      ('Interactive rebase', rebase_tests), ('Speed', speed_tests), ('Big projects', index_tests), ('Program output and terminal', output_tests), ('Settings', settings_tests), ('Project panel', project_panel_tests), ('Moving files', move_tests), ('Indentation and .editorconfig', editorconfig_tests), ('Cloning', clone_tests), ('Trusted projects', trust_tests), ('Tests on save', tests_on_save_tests), ('Running programs', live_debug_tests), ('SQL', sql_tests), ('Worktrees and bisect', worktree_tests), ('Notebooks', notebook_tests), ('Debugging notebooks', notebook_debug_tests), ('Kernels of Jupyter', jupyter_kernel_tests), ('Several folders', folder_tests), ('Big files and logs', big_file_tests), ('Logs in JSON', json_log_tests), ('Containers window', containers_window_tests), ('Restart Frame, watchpoints, recording', debugger_more_tests), ('Logpoints and Smart Step Into', logpoint_tests), ('Several programs under the debugger', multi_debug_tests), ('Profiling a running program', live_profile_tests), ('Notebook variables and tables', notebook_vars_tests), ('AI review before a commit', ai_review_tests), ('New code in a Python program', python_new_code_tests), ('Java threads and memory', java_monitor_tests), ('Sessions over SSH', session_tests), ('Guests in a session', session_guest_tests), ('Windows: sessions and spelling', windows_session_tests), ('A spell checker that ends', spell_helper_crash_tests), ('Spelling', spelling_tests), ('More AI assistants', assistant_registry_tests), ('Parts of the IDE', structure_tests), ('Spelling of commit messages', commit_spelling_tests), ('AI effort', ai_effort_tests), ('Mouse hover', hover_tests), ('Remote projects without sshfs', remote_copy_tests), ('Databases', database_tests), ('Search everywhere', search_tests),
                      ('Assembly', assembly_editor_tests), ('Debugger connections', connection_tests), ('Compilers', toolchain_tests),
                      ('AI assistants', assistant_tests), ('Language servers', server_tests), ('Clipboard and terminal', terminal_tests), ('Containers', container_tests), ('Projects on a server', ssh_tests), ('Docker', real_container_test), ('Containers window with Docker', real_containers_window_test), ('Debugging one test', test_debug_tests), ('Files before the edits of OpenCode', snapshot_tests),
                      ('Russian', lambda: translation_tests.run(check))):
        print(title)
        try:
            fn()
        except Exception:               # the other tests still say something
            traceback.print_exc(file=sys.stdout)
            check('%s: no exception' % title, False)
    show_ignored_errors()
    shutil.rmtree(HOME, ignore_errors=True)
    print('\n%s' % ('EDITOR TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
