"""AI assistants (Claude Code, OpenCode) in the IDE: chat windows, edits and their review."""
import os
import re
import shlex

from . import assistants, textfile, updater
from .i18n import trm
from .util import rel, shorten_home
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup

assistants.load()
AI_TABS = assistants.NAMES          # the tool windows of all assistants (see assistants.py)


def ai_text(text, name):
    """The interface texts are written for Claude; the same text for another assistant. Whole words only
    (ClaudeChat stays), and "a Claude Code" gets the article of the new name (an OpenCode, a Gemini)."""
    if name == 'Claude' or not text or text in AI_TABS:
        return text

    def article(m):
        a = 'an' if name[:1].lower() in 'aeiou' else 'a'
        return (a.capitalize() if m.group(1) == 'A' else a) + ' ' + name
    text = re.sub(r'\b(a|A) Claude Code\b', article, text)
    text = re.sub(r'\bClaude(?: Code)?\b', lambda m: name, text)
    return text.replace('`claude`', '`%s`' % name.lower())


def assistant_own_file(path):
    """A file of Claude Code itself (its memory, settings, transcripts in ~/.claude): no code of the user."""
    home = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.join(os.path.expanduser('~'), '.claude')
    real, home = os.path.realpath(path), os.path.realpath(home)
    return real == home or real.startswith(home + os.sep)


class AssistantMixin:
    ai_last = 'Claude'

    # ================================================================ which assistant
    def ai_tabs(self):
        """Tool windows of the assistants chosen in Settings."""
        return assistants.chosen(updater.settings())

    def ai_name(self):
        """The assistant that actions like "Ask Claude" use: the one in the tool window, else the last one used."""
        tabs = self.ai_tabs()
        return next((t for t in (self.bottom_tab, self.ai_last) if t in tabs), tabs[0])

    def ai_tab_check(self):
        """The tool window of an assistant that is switched off is not left open."""
        if self.bottom_tab in AI_TABS:
            self.bottom_tab = self.ai_name()

    def edit_assistants(self):
        """assistants.json: more assistants (any program that answers a prompt); they are there after it is saved."""
        from .cliassistant import config_path
        path = config_path()
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(assistants.EXAMPLE)
        self.open_file(path)
        self.status('Each entry is an assistant: "command" answers a prompt ({prompt}); save, then choose it in Settings')

    def ai_effort_dialog(self):
        """How hard the assistant thinks in each place where the IDE asks it: a weaker level answers sooner."""
        st = updater.settings()
        chosen = st.get('ai_effort') or {}
        names = ['default'] + list(assistants.LEVELS)
        fields = []
        for place, label in assistants.PLACES:
            f = Field(label + ':', choices=names)
            f.choice = names.index(chosen.get(place)) if chosen.get(place) in names else 0
            fields.append(f)
        known = ['%s: %s' % (c.product, ', '.join(c.efforts) if c.efforts else 'no levels')
                 for c in assistants.all_assistants() if c.name in self.ai_tabs()]

        def ok(vals):
            s = updater.settings()
            s['ai_effort'] = {place: v for (place, _), v in zip(assistants.PLACES, vals) if v != 'default'}
            if not s['ai_effort']:
                s.pop('ai_effort')
            updater.save_settings(s)
            self.status('AI effort is saved')
        self.popups.append(InputDialog('AI Effort', fields, ok, width=86, hint=trm('default: the assistant decides') + ' · ' + ' · '.join(known)))

    def ai(self, text, name=None):
        return ai_text(text, name or self.ai_name())

    def ai_untrusted_refusal(self, chat):
        """Why this assistant is not asked in this project (None: it may be): only trusted projects, except Claude, which
        then reads none of the project's settings, hooks and MCP servers."""
        p = self.project
        if p is None or p.trusted:
            return None
        if getattr(chat, 'safe_untrusted', False):
            import inspect
            try:
                if 'untrusted' in inspect.signature(chat.ask_once).parameters:
                    return None             # it can be told to read nothing of the project
            except (TypeError, ValueError):
                pass
        return trm('%s could run programs named in this project: trust it first (File > Trust This Project…)') % chat.product

    def ai_oneshot(self, prompt, on_done, timeout=240, place='chat'):
        """One question without a chat; on_done(text, error) runs on the interface thread. place: where it is asked
        (assistants.PLACES), for the effort chosen there."""
        chat = assistants.by_name(self.ai_name())
        refused = self.ai_untrusted_refusal(chat)
        if refused:
            self.post(lambda: on_done('', refused))
            return
        level = assistants.effort(updater.settings(), place, chat)
        more = {'effort': level} if level else {}       # assistants of plugins may not know effort
        if self.project and not self.project.trusted:
            more['untrusted'] = True                    # Claude: none of the project's settings, hooks, MCP servers
        chat.ask_once(prompt, self.project.root, lambda t, e: self.post(lambda: on_done(t, e)), timeout=timeout, **more)

    # ================================================================ Claude
    def claude_chat(self):
        """The chat of the current assistant."""
        name = self.ai_name()
        if name not in self.ai_chats:
            self.ai_chats[name] = assistants.by_name(name)(self)
        return self.ai_chats[name]

    def claude_context_label(self):
        b = self.buf
        if not b or not b.path:
            return ''
        s = b.sel()
        where = '%s:%d' % (b.name, b.row + 1)
        if s:
            where += ', %d lines selected' % (s[1][0] - s[0][0] + 1)
        return where

    def claude_context(self):
        """Text block describing what the user is looking at in the editor."""
        b = self.buf
        if not b or not b.path:
            return ''
        root = self.project.root if self.project else os.path.dirname(b.path)
        parts = ['<ide_context>', 'Project: %s' % root, 'Open file: %s (caret at line %d, column %d)' % (rel(b.path, root), b.row + 1, b.col + 1)]
        if self.java_version:
            parts.append('Java: %s%s' % (self.java_version, ' (preview features on)' if self.project and self.project.preview else ''))
        s = b.sel()
        lang = 'java' if b.is_java else ''
        if s:
            text = b.get_range(*s)
            if len(text) > 12000:
                text = text[:12000] + '\n… (truncated)'
            parts.append('Selected code (lines %d-%d):\n```%s\n%s\n```' % (s[0][0] + 1, s[1][0] + 1, lang, text))
        else:
            lo, hi = max(0, b.row - 15), min(len(b.lines), b.row + 16)
            parts.append('Code around the caret (lines %d-%d):\n```%s\n%s\n```' % (lo + 1, hi, lang, '\n'.join(b.lines[lo:hi])))
        here = [d for d in b.diags if abs(d.row - b.row) <= 3] or [d for d in b.diags if d.is_error][:5]
        if here:
            parts.append('Compiler messages:\n' + '\n'.join('- line %d: %s: %s' % (d.row + 1, d.severity.lower(), d.message.replace('\n', ' ')) for d in here[:8]))
        if b.modified:
            parts.append('(The file has unsaved changes; the code above is the current editor content.)')
        if self.project and b.lang == 'rust':
            from .languages import cargo_root, has_main
            cr = cargo_root(b.path, self.project.root) if b.path else None
            if cr:
                parts.append('Rust Cargo package at %s: build with `cargo build`, run with `cargo run`, test with `cargo test`.'
                             % (rel(cr, self.project.root) or '.'))
            elif has_main(b.text(), 'rust'):
                parts.append('Standalone Rust file: build with `rustc --edition 2021 -g -o out/build/%s %s`.'
                             % (os.path.splitext(b.name)[0], rel(b.path, self.project.root)))
        if self.project and b.lang in ('c', 'cpp', 'python'):
            from .languages import c_build_command, python_exe, has_main
            p = self.project
            if b.lang == 'python':
                parts.append('Run: %s -u %s   (working directory: the script folder)' % (python_exe() or 'python3', rel(b.path, p.root)))
            elif has_main(b.text(), b.lang):
                exe = os.path.join(p.root, 'out', 'build', os.path.splitext(b.name)[0])
                cmd = c_build_command(b.path, b.lang, exe, p.config)
                if cmd:
                    parts.append('Build: ' + ' '.join(shlex.quote(rel(c, p.root) if c.startswith(p.root) else c) for c in cmd))
                    parts.append('Run: ' + rel(exe, p.root))
        elif self.project:
            p = self.project
            cp = p.compile_classpath()
            if getattr(self, 'jdk', None):
                parts.append('JDK: Java %s at %s (its bin/ is first on PATH: plain `javac` and `java` use it)' % (
                    self.jdk['version'], self.jdk['home']))
            javac, jb = 'javac', 'java'
            flags = ' '.join(shlex.quote(f) for f in p.compile_flags().split())
            parts.append('Source roots: %s' % ', '.join(rel(r, p.root) for r in p.main_source_roots()))
            target = rel(b.path, p.root) if b.is_java else ' '.join(
                rel(f, p.root) for f in [x for _, x, _ in p.main_classes()][:1])
            parts.append('Build (javac finds the other sources via -sourcepath): %s -encoding UTF-8 %s-d %s -sourcepath %s%s %s' % (
                javac, flags + ' ' if flags else '', rel(p.out_dir, p.root),
                os.pathsep.join(rel(r, p.root) for r in p.main_source_roots()), ' -cp ' + cp if cp else '', target))
            main = self.current_file_main() or (p.run_config() or {}).get('main')
            if main:
                parts.append('Run: %s %s-cp %s %s   (GUI programs such as Karel open a window; add -Dkarel.headless=true to run them without one)' % (
                    jb, '--enable-preview ' if p.preview_works else '', p.run_classpath().replace(p.root + os.sep, ''), main))
        parts.append('</ide_context>')
        return '\n'.join(parts)

    def ask_claude(self, prompt=None):
        self.show_bottom(self.ai_name(), focus=True)
        if prompt:
            self.claude_send(prompt)

    def claude_send(self, prompt):
        ch = self.claude_chat()
        refused = self.ai_untrusted_refusal(ch)
        if refused:
            ch.add('error', refused)
            return
        if ch.mode != 'ask':
            self.save_all(quiet=True)      # Claude edits the files on disk

        def done():
            if ch.mode != 'ask':
                self.claude_project_changed()
                if ch.preimages:
                    self.claude_review_offer(dict(ch.preimages), ch.name)
        cwd = self.project.root if self.project else os.path.expanduser('~')
        jdk = self.jdk['home'] if getattr(self, 'jdk', None) else None
        ch.send(prompt, self.claude_context(), cwd, on_done=done, jdk_home=jdk)

    def claude_key(self, k):
        ch = self.claude_chat()
        page = max(1, self.r_bottom[2] - 3)
        if k == 'PgUp':
            ch.scroll += page
        elif k == 'PgDn':
            ch.scroll = max(0, ch.scroll - page)
        elif k in ('C-Up', 'M-Up', 'S-Up'):
            ch.scroll += 1
        elif k in ('C-Down', 'M-Down', 'S-Down'):
            ch.scroll = max(0, ch.scroll - 1)
        elif k == 'C-Home':
            ch.scroll = 10 ** 9
        elif k == 'C-End':
            ch.scroll = 0
        elif k == 'C-c' and ch.busy:
            ch.stop()
        elif k == 'Tab':
            self.cycle_claude_mode()
        elif ch.busy:
            return
        elif k == 'Enter':
            text = ch.input.strip()
            if text:
                ch.input = ''
                ch.input_pos = 0
                self.claude_send(text)
        elif k == 'Up' and not ch.input:
            last = [e[1] for e in ch.snapshot() if e[0] == 'user']
            if last:
                ch.input = last[-1]
                ch.input_pos = len(ch.input)
        else:
            from .util import edit_line
            r = edit_line(ch.input, getattr(ch, 'input_pos', len(ch.input)), k)
            if r is not None:
                ch.input, ch.input_pos = r

    def cycle_claude_mode(self):
        ch = self.claude_chat()
        nxt = ch.next_mode()
        desc = {'ask': 'Ask — Claude only reads the project',
                'code': 'Code — Claude edits project files and may run javac/java, ls, mkdir, git status/diff…',
                'full': 'Full — Claude may run ANY shell command and use the web'}

        def apply():
            ch.mode = nxt
            self.status(self.ai('Claude mode: %s', ch.name) % self.ai(desc[nxt], ch.name))
        if nxt == 'full':
            self.popups.append(ConfirmDialog(self.ai('Full access for Claude'),
                                             self.ai('In Full mode Claude may run any shell command (install packages, delete files, '
                                             'use the network) without asking, in %s and beyond.\nEnable it?') % (
                                                 self.project.root if self.project else '~'),
                                             [('Enable Full', apply), ('Cancel', lambda: setattr(ch, 'mode', 'ask') or
                                                                       self.status(self.ai('Claude mode: %s') % self.ai(desc['ask'])))],
                                             default=1, danger=True))
            return
        apply()

    def claude_file_changed(self, path, name='Claude'):
        """Claude edited/created a file: show it live in the editor and mark the changed lines."""
        import difflib
        from .moving import inside
        path = os.path.realpath(path)
        if assistant_own_file(path):
            return                                  # its memory and settings: not opened, not offered for review
        if not os.path.isfile(path):
            self.claude_project_changed()
            return
        b = next((x for x in self.buffers if x.path == path), None)
        p = self.project
        if b is None and not (p and any(inside(path, f) for f in [p.root] + list(getattr(p, 'folders', []) or []))):
            self.status(self.ai('✦ Claude edited %s (outside the project)', name) % shorten_home(path))
            return                                  # a file elsewhere is not opened by itself; it is in the review
        old = list(b.lines) if b else []
        if b is not None and not b.modified:
            b.reload()
        keep_focus = self.focus
        b = self.open_file(path, focus=False, push=False) or b
        self.focus = keep_focus
        if b is not None:
            marks = set()
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, b.lines, autojunk=False).get_opcodes():
                if op != 'equal':
                    marks.update(range(j1, max(j2, j1 + 1)))
            b.claude_marks, b.claude_marks_version = marks, b.version
            if marks:
                first = min(marks)
                th = self.text_rect[2] or 20
                if not (b.top <= first < b.top + th):
                    b.top = max(0, first - th // 3)
        self.status(self.ai('✦ Claude edited %s', name) % rel(path, self.project.root if self.project else '/'))
        self.claude_project_changed()

    def claude_project_changed(self):
        self.check_external_changes()
        if self.project:
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.3)

    def claude_sessions_popup(self):
        from .claude import ago
        ch = self.claude_chat()

        def pick(it):
            ch.attach(it.value)
            self.show_bottom(ch.name, focus=True)

        def show(sessions):
            if not sessions:
                self.status(self.ai('No Claude Code conversations in this project yet (start one with `claude` here, '
                                    'or just ask in the Claude window)', ch.name))
                return
            items = [ListItem(s['title'], '', s, 'bulb', right=ago(s['mtime'])) for s in sessions]
            self.popups.append(ListPopup(self.ai('Continue a Claude Code conversation', ch.name), items, pick, width=96))
        ch.load_sessions(self.project.root if self.project else os.path.expanduser('~'), show)

    def claude_fullscreen(self, resume=None):
        """The interactive assistant over the whole screen, in a terminal of the IDE: Alt+Shift+A goes back to the IDE while it
        goes on, and Alt+Shift+A again comes back to it. When it ends, the IDE is shown again."""
        ch = self.claude_chat()
        screens = self.__dict__.setdefault('ai_screens', {})
        sess = screens.get(ch.name)
        if sess is not None and sess.alive:
            self.zoomed = sess                  # back to the one that runs
            self.dirty = True
            return
        exe = ch.find()
        if not exe:
            self.status(ch.install_hint, error=True)
            return
        if sess is not None:
            sess.close()
        if self.project:
            self.save_all(quiet=True)
        cwd = self.project.root if self.project else os.path.expanduser('~')
        from .terminal import TerminalSession
        sess = TerminalSession(self, cwd, [exe] + ch.fullscreen_args(resume), ch.product, env=ch.environment('full'))
        try:
            sess.start(max(10, self.W), max(3, self.H - 1))
        except OSError as e:
            self.status('Cannot start %s: %s' % (ch.product, e), error=True)
            return
        sess.ai_name = ch.name
        screens[ch.name] = sess
        self.zoomed = sess
        self.dirty = True

    def leave_fullscreen(self, quiet=False):
        """Back to the IDE from the assistant in full screen (it goes on unless it has ended): what it changed is read."""
        sess, self.zoomed = self.zoomed, None
        self.dirty = True
        if sess is None:
            return
        self.check_external_changes()
        if self.project:
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.2)
        if not quiet:
            name = getattr(sess, 'label', '') or 'The assistant'
            self.status(('%s goes on: Alt+Shift+A shows it again' % name) if sess.alive else ('%s has ended' % name))

    def zoomed_key(self, k):
        """A key while the assistant is in full screen: all go to it, but Alt+Shift+A, which goes back to the IDE."""
        from .terminal import key_to_bytes
        from . import term as curses
        sess = self.zoomed
        if isinstance(k, curses.Mouse):
            return False                        # handle_mouse: the wheel scrolls, a drag selects
        if getattr(self, 'bsel', None) and k not in ('FocusIn', 'FocusOut'):
            copy = k in ('C-c', 'C-S-c', 'C-Insert', 'M-w')
            if copy:
                self.bsel_copy()                # Ctrl+C copies the selection instead of interrupting the assistant
            self.bsel = None
            if copy:
                return True
        if k == 'M-S-a':
            self.leave_fullscreen()
            return True
        if k in ('S-PgUp', 'S-PgDn'):
            sess.scroll = max(0, sess.scroll + (5 if k == 'S-PgUp' else -5))
            return True
        if k == 'Resize':
            return False
        data = key_to_bytes(k, sess.emu)
        if data is not None and sess.alive:
            sess.scroll = 0
            sess.write(data)
        return True

    def draw_zoomed(self):
        """The assistant over the whole screen, and a line that says how to go back."""
        sess = self.zoomed
        if not sess.alive:                      # it has ended: the IDE again
            self.leave_fullscreen()
            return None
        cursor = self.draw_session(sess, 0, -1, self.H - 1, self.W + 2, True, bg='bg')
        self.draw_bsel()
        t = self.theme
        self.put(self.H - 1, 0, ' ' * self.W, t.attr('panel_fg', 'status_bg'))
        self.put(self.H - 1, 1, trm('%s · Alt+Shift+A: back to the IDE (it goes on) · Alt+Shift+A again: back here') % (sess.label or ''),
                 t.attr('panel_fg', 'status_bg'), w=self.W - 2)
        return cursor

    def on_stop_services(self):
        for sess in self.__dict__.pop('ai_screens', {}).values():
            sess.close()
        self.zoomed = None

    # ================================================================ review of the edits
    def claude_review_offer(self, preimages, name='Claude'):
        """preimages: {path: bytes before the assistant's first edit, None for a new file}"""
        changed, originals = {}, {}
        for path, old in preimages.items():
            try:
                new = None
                if os.path.exists(path):
                    with open(path, 'rb') as f:
                        new = f.read()
            except OSError:
                continue
            if new != old:
                texts = [None if x is None else textfile.parse(x)[0] for x in (old, new)]
                changed[path] = tuple(texts)
                originals[path] = old
                if old is not None:
                    self.history.record(path, texts[0], 'before ' + name)
        if not changed:
            return
        # each dialog keeps its own review: another assistant may finish while it is open
        review = self.claude_pending = (name, changed, originals)

        def revert_all(confirmed=False):
            later = [p for p in list(changed) if self._after_assistant(p, review)[0]]
            if later and not confirmed:
                self.popups.append(ConfirmDialog(self.ai('Revert all of Claude\'s changes?', name),
                                                 self.ai('Changed after Claude (reverting undoes that too; Local History keeps it):', name) + '\n' +
                                                 '\n'.join(rel(p, self.project.root) for p in later[:8]),
                                                 [('Revert All Anyway', lambda: revert_all(True)), ('Cancel', None)], default=1))
                return
            for p in list(changed):
                self.claude_revert(p, review, True)
        self.popups.append(ConfirmDialog(self.ai('Claude changed %d file%s', name) % (len(changed), '' if len(changed) == 1 else 's'),
                                         '\n'.join(rel(p, self.project.root) for p in list(changed)[:8]),
                                         [('Review', lambda: self.claude_review(review)), ('Keep All', None), ('Revert All', revert_all)]))

    def claude_review(self, review=None):
        from .diffview import DiffPopup, diff_stats
        review = review or self.claude_pending
        name, changed, _ = review
        if not changed:
            self.status(self.ai('No pending Claude changes'))
            return
        items = []
        for p, (old, new) in changed.items():
            add, rem = diff_stats((old or '').split('\n'), (new or '').split('\n'))
            items.append(ListItem(rel(p, self.project.root), 'new file' if old is None else 'deleted' if new is None else '',
                                  p, 'file', right='+%d −%d' % (add, rem)))

        def pick(it):
            old, new = changed[it.value]

            def keep():
                changed.pop(it.value, None)
                self.claude_review(review)
            self.popups.append(DiffPopup(self.ai('Claude\'s change — %s', name) % it.label, old or '', new or '', 'before ' + name, 'after',
                                         buttons=[('Keep', 'k', keep),
                                                  ('Revert', 'r', lambda: (self.claude_revert(it.value, review), self.claude_review(review)))],
                                         on_jump=lambda r: self.open_file(it.value, r, 0)))
        self.popups.append(ListPopup(self.ai('Review Claude\'s changes', name), items, pick, width=80))

    def _after_assistant(self, path, review):
        """(changed since the assistant: bool, the text there is now or None): edits of the user that a revert would undo."""
        name, changed, originals = review
        b = next((x for x in self.buffers if x.path == path), None)
        now = None
        try:
            if b is not None and b.modified:
                now = b.text()
            elif os.path.exists(path):
                now = textfile.read(path)[0]
        except (OSError, ValueError):
            pass
        theirs = changed.get(path, (None, None))[1]
        return (b is not None and b.modified) or (now != theirs and not (now is None and theirs is None)), now

    def claude_revert(self, path, review=None, confirmed=False):
        """Put back the file as it was before the assistant. When it was changed since (on disk or in the editor), that is
        asked first; what it is now goes to Local History either way, and an open tab with unsaved text stays open."""
        review = review or self.claude_pending
        name, changed, originals = review
        if path not in originals:
            return
        later, now = self._after_assistant(path, review)
        if later and not confirmed:
            self.popups.append(ConfirmDialog(self.ai('Revert Claude\'s change?', name),
                                             self.ai('%s was changed after Claude: reverting undoes those changes too (Local History keeps them).', name)
                                             % rel(path, self.project.root),
                                             [('Revert Anyway', lambda: self.claude_revert(path, review, True)), ('Cancel', None)], default=1))
            return
        if now is not None:
            self.history.record(path, now, 'before revert of ' + name)
        changed.pop(path, None)
        old = originals[path]
        b = next((x for x in self.buffers if x.path == path), None)
        try:
            if old is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                textfile.write_bytes(path, old)
        except OSError as e:
            self.status('Cannot revert %s: %s' % (path, e), error=True)
            return
        if b is not None:
            if os.path.exists(path):
                b.reload()
            elif not b.modified:
                self.close_tab(self.buffers.index(b), force=True)
            else:
                self.status('%s is gone from the disk; its unsaved text stays in the tab' % os.path.basename(path))
        self.claude_project_changed()
        self.status(self.ai('Reverted Claude\'s change in %s', name) % rel(path, self.project.root))


class AssistantFileMixin:
    """assistants.json is read again when it is saved (this comes before the saving of the IDE in the order of classes)."""

    def save_buffer(self, b, overwrite=False, ask=True):
        ok = super().save_buffer(b, overwrite, ask)
        from .cliassistant import config_path
        if ok and b.path == os.path.realpath(config_path()):
            found = assistants.reload()
            self.ai_tab_check()
            self.status('AI assistants: %s' % ', '.join(assistants.NAMES) if found or assistants.NAMES else 'No assistants in the file')
        return ok
