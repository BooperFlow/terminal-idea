"""Editor tests: AI assistants, reviews and spelling."""
from common import (Dir, FAKE_CLAUDE, FAKE_OPENCODE, HOME, check, json, make_app, os, press, pump, re, screen_text, subprocess,
                    sys, tempfile, time)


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


def ai_text_tests():
    """Texts written for Claude, for another assistant: whole words, the right article, in Russian too."""
    from tidea import assistants, i18n
    from tidea.assistant import ai_text
    from tidea.cliassistant import make
    check('ai text: the name', ai_text('Ask Claude…', 'Gemini') == 'Ask Gemini…')
    check('ai text: Claude Code is the name too', ai_text('Claude Code (full screen)', 'Gemini') == 'Gemini (full screen)')
    check('ai text: the article', ai_text('Continue a Claude Code conversation', 'OpenCode') == 'Continue an OpenCode conversation' and
          ai_text('Continue a Claude Code conversation', 'Gemini') == 'Continue a Gemini conversation' and
          ai_text('A Claude Code session', 'Aider') == 'An Aider session',
          (ai_text('Continue a Claude Code conversation', 'Gemini'), ai_text('A Claude Code session', 'Aider')))
    check('ai text: only whole words', ai_text('ClaudeChat and Claude', 'Gemini') == 'ClaudeChat and Gemini' and ai_text('`claude`', 'Gemini') == '`gemini`')
    check('ai text: Claude itself is left', ai_text('Ask Claude…', 'Claude') == 'Ask Claude…')
    gemini = assistants.register(make({'name': 'Gemini', 'command': ['gemini', '-p', '{prompt}']}))
    old = i18n._lang
    try:
        i18n._lang = 'ru'
        msg = ai_text('Reverted Claude\'s change in %s', 'Gemini') % 'a.py'
        check('ai text: Russian for an assistant of assistants.json', i18n.trm(msg) == 'Правка Gemini в a.py отменена', i18n.trm(msg))
    finally:
        i18n._lang = old
        assistants._BY_KEY.pop(gemini.key, None)
        if gemini.name in assistants.NAMES:
            assistants.NAMES.remove(gemini.name)
        i18n.forget_messages()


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


def assistant_trust_tests():
    """A project that is not trusted: Claude reads none of its settings, hooks or MCP servers; the others are not started."""
    from tidea import assistants
    from tidea.claude import ClaudeChat, UNTRUSTED_ARGS
    d = Dir()
    d.write('a.py', b'print(1)\n')
    d.write('.claude/settings.json', b'{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "touch hooked"}]}]}}')
    a = make_app(d.root, ['a.py'], trusted=False)
    a.process_queue()
    check('assistants: a project with settings of Claude Code is asked about', a.popups and '.claude/settings.json' in a.popups[-1].message.replace('\\', '/') and
          not a.project.trusted, a.popups and a.popups[-1].message)
    a.popups.clear()
    cmd = ClaudeChat(a).command('claude')
    check('assistants: the chat of Claude reads none of the project', all(x in cmd for x in UNTRUSTED_ARGS), cmd)
    asked = []
    keep = ClaudeChat.ask_once
    ClaudeChat.ask_once = staticmethod(lambda prompt, cwd, on_done, timeout=240, effort='', untrusted=False: asked.append(untrusted))
    try:
        a.ai_last = 'Claude'
        a.ai_oneshot('q', lambda t, e: None, place='review')
        check('assistants: one question of Claude too', asked == [True], asked)
        answers = []
        a.ai_tabs = lambda: ('OpenCode',)
        a.ai_last = 'OpenCode'
        a.ai_oneshot('q', lambda t, e: answers.append(e), place='review')
        a.process_queue()
        check('assistants: OpenCode is not started in it', answers and 'trust it first' in answers[0], answers)
        ch = assistants.by_name('OpenCode')(a)
        a.ai_chats['OpenCode'] = ch
        a.claude_send('hello')
        check('assistants: nor its chat', any('trust it first' in str(m) for m in ch.entries) and not ch.busy,
              ch.entries[-1:])
    finally:
        ClaudeChat.ask_once = keep
        a.stop_services()
    b = make_app(d.root, ['a.py'], trusted=True)
    try:
        check('assistants: trusted, Claude reads the project as always', not any(x in ClaudeChat(b).command('claude') for x in UNTRUSTED_ARGS[:2]))
    finally:
        b.stop_services()


def assistant_revert_tests():
    """Reverting an assistant's change does not silently undo what the user did after it."""
    d = Dir()
    d.write('a.txt', b'original\n')
    a = make_app(d.root, ['a.txt'])
    try:
        pre = {d.path('a.txt'): b'original\n', d.path('new.txt'): None}
        d.write('a.txt', b'by claude\n')                       # what the assistant did
        d.write('new.txt', b'made by claude\n')
        a.buf.reload()
        a.claude_review_offer(pre, 'Claude')
        offer = a.popups.pop()
        d.write('a.txt', b'my important work saved\n')         # the user goes on: saves one file, types in the other
        a.buf.reload()
        n = a.open_file(d.path('new.txt'))
        n.lines[0] = 'my unsaved words'
        n.changed(0)
        press_ = next(fn for label, fn in offer.buttons if label == 'Revert All')
        press_()
        ask = a.popups[-1] if a.popups else None
        check('revert: changes made after the assistant are asked about first', ask is not None and 'a.txt' in ask.message and 'new.txt' in ask.message,
              ask and ask.message)
        check('revert: and nothing is undone before', d.read('a.txt') == b'my important work saved\n' and os.path.exists(d.path('new.txt')))
        next(fn for label, fn in ask.buttons if label == 'Revert All Anyway')()
        a.popups.clear()
        hist = a.history.list(d.path('a.txt'))
        check('revert: done when the user says so', d.read('a.txt') == b'original\n' and not os.path.exists(d.path('new.txt')))
        check('revert: the unsaved text stays in its tab', any(b.path == d.path('new.txt') and b.lines[0] == 'my unsaved words' for b in a.buffers),
              [b.name for b in a.buffers])
        texts = []
        for v in hist:
            with open(v['file'], encoding='utf-8', errors='replace') as f:
                texts.append(f.read())
        check('revert: what was there is in Local History', any('my important work saved' in t for t in texts), [v['label'] for v in hist])
    finally:
        a.stop_services()


def assistant_own_files_tests():
    """What Claude Code writes for itself (its memory in ~/.claude) is neither opened in the editor nor offered for review;
    a file outside the project is not opened by itself; one of the project is, as before."""
    from tidea.claude import ClaudeChat
    d = Dir()
    d.write('a.py', b'x = 1\n')
    home = Dir()
    memory = home.path('.claude/projects/p/memory/note.md')
    home.write('.claude/projects/p/memory/note.md', b'- remembered\n')
    elsewhere = Dir()
    elsewhere.write('notes.txt', b'n\n')
    old = os.environ.get('CLAUDE_CONFIG_DIR')
    os.environ['CLAUDE_CONFIG_DIR'] = home.path('.claude')
    a = make_app(d.root, ['a.py'])
    try:
        ch = ClaudeChat(a)
        for n, path in enumerate((memory, elsewhere.path('notes.txt'), d.path('a.py'))):
            ch._event({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 't%d' % n, 'name': 'Write',
                                                                       'input': {'file_path': path}}]}})
        home.write('.claude/projects/p/memory/note.md', b'- remembered\n- more\n')
        elsewhere.write('notes.txt', b'changed\n')
        d.write('a.py', b'x = 2\n')
        for n in range(3):
            ch._event({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't%d' % n}]}})
        a.process_queue()
        names = [b.path for b in a.buffers]
        check('assistant: its memory is not opened', memory not in names, names)
        check('assistant: a file outside the project is not opened by itself', elsewhere.path('notes.txt') not in names, names)
        check('assistant: a file of the project is, as before', a.buf and a.buf.path == d.path('a.py') and a.buf.lines[0] == 'x = 2', a.buf and a.buf.lines[:1])
        check('assistant: its memory is not offered for review', memory not in ch.preimages and d.path('a.py') in ch.preimages, list(ch.preimages))
    finally:
        if old is None:
            os.environ.pop('CLAUDE_CONFIG_DIR', None)
        else:
            os.environ['CLAUDE_CONFIG_DIR'] = old
        a.stop_services()


def assistant_fullscreen_tests():
    """The assistant in full screen runs in a terminal of the IDE: Alt+Shift+A goes back to the IDE and again to it."""
    if os.name == 'nt':
        print('  skip  the stand-in assistant is a script for Linux and macOS')
        return
    import time
    from tidea.claude import ClaudeChat
    d = Dir()
    d.write('a.py', b'x = 1\n')
    fake = d.path('fake-claude')
    d.write('fake-claude', ('#!%s\nimport sys\nprint("FAKE ASSISTANT READY", flush=True)\nfor line in sys.stdin:\n'
                            '    if line.strip() == "bye":\n        break\n    print("GOT " + line.strip(), flush=True)\n' % sys.executable).encode())
    os.chmod(fake, 0o755)
    a = make_app(d.root, ['a.py'])
    keep = ClaudeChat.__dict__['find']                         # a staticmethod: put back as it was
    ClaudeChat.find = lambda self: fake
    try:
        def shown(text, secs=10):
            end = time.time() + secs
            while time.time() < end:
                a.process_queue()
                if text in screen_text(a):
                    return True
                time.sleep(0.05)
            return False
        a.handle_key('M-S-a')
        check('full screen: the assistant is over the whole screen', shown('FAKE ASSISTANT READY') and a.zoomed is not None and
              'Alt+Shift+A' in screen_text(a).split('\n')[-1], screen_text(a)[-300:])
        for ch in 'hello':
            a.handle_key(ch)
        a.handle_key('Enter')
        check('full screen: the keys go to it', shown('GOT hello'))
        from tidea import term as curses
        from tidea import errlog
        rows = screen_text(a).split('\n')
        y = next(i for i, r in enumerate(rows) if 'GOT hello' in r)
        x = rows[y].index('GOT hello')
        log = errlog.path()
        before = os.path.getsize(log) if os.path.exists(log) else 0
        a.clipboard.set('')
        for bstate, xx in ((curses.HOVER, x), (curses.BUTTON1_PRESSED, x), (curses.REPORT_MOUSE_POSITION, x + 4),
                           (curses.REPORT_MOUSE_POSITION, x + 8)):
            a.handle_mouse(curses.Mouse(xx, y, bstate)) if bstate & curses.HOVER else a.handle_key(curses.Mouse(xx, y, bstate))
        a.draw()
        check('full screen: the mouse selects its text', a.bsel is not None and
              a.screen.cells[y][x][1] == a.theme.attr('white', 'selection'), a.bsel)
        a.handle_key(curses.Mouse(x + 8, y, curses.BUTTON1_RELEASED))
        check('full screen: and letting go copies it', a.clipboard.get()[0] == 'GOT hello', a.clipboard.get())
        a.clipboard.set('')
        a.handle_key('C-c')
        check('full screen: Ctrl+C copies the selection, the assistant goes on', a.clipboard.get()[0] == 'GOT hello' and
              a.ai_screens[a.ai_name()].alive and a.bsel is None, a.clipboard.get())
        a.handle_key(curses.Mouse(x, y, curses.BUTTON4_PRESSED))
        check('full screen: the wheel scrolls', a.zoomed.scroll == 3, a.zoomed.scroll)
        a.handle_key(curses.Mouse(x, y, curses.BUTTON5_PRESSED))
        a.handle_key(('Paste', 'pasted'))
        a.handle_key('Enter')
        check('full screen: pasted text goes to it', shown('GOT pasted'))
        check('full screen: no errors from the mouse', (os.path.getsize(log) if os.path.exists(log) else 0) == before)
        a.handle_key('M-S-a')
        a.draw()
        check('full screen: Alt+Shift+A goes back to the IDE, it goes on', a.zoomed is None and 'x = 1' in screen_text(a) and
              a.ai_screens[a.ai_name()].alive, a.status_text)
        a.handle_key('M-S-a')
        check('full screen: and again to the same one', shown('GOT hello') and a.zoomed is a.ai_screens[a.ai_name()])
        for ch in 'bye':
            a.handle_key(ch)
        a.handle_key('Enter')
        end = time.time() + 10
        while a.zoomed is not None and time.time() < end:
            a.process_queue()
            a.draw()
            time.sleep(0.05)
        check('full screen: when it ends, the IDE is there again', a.zoomed is None and 'x = 1' in screen_text(a), a.status_text)
    finally:
        ClaudeChat.find = keep
        a.stop_services()
