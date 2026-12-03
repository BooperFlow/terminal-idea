"""Claude in the IDE: chat window, edits and their review."""
import os
import shlex
import subprocess

from . import textfile
from .util import rel
from .widgets import ConfirmDialog, ListItem, ListPopup


class AssistantMixin:
    # ================================================================ Claude
    def claude_chat(self):
        if self.claude is None:
            from .claude import ClaudeChat
            self.claude = ClaudeChat(self)
        return self.claude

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
                    jb, '--enable-preview ' if p.preview else '', p.run_classpath().replace(p.root + os.sep, ''), main))
        parts.append('</ide_context>')
        return '\n'.join(parts)

    def ask_claude(self, prompt=None):
        ch = self.claude_chat()
        self.show_bottom('Claude', focus=True)
        if prompt:
            self.claude_send(prompt)

    def claude_send(self, prompt):
        ch = self.claude_chat()
        if ch.mode != 'ask':
            self.save_all(quiet=True)      # Claude edits the files on disk

        def done():
            if ch.mode != 'ask':
                self.claude_project_changed()
                if ch.preimages:
                    self.claude_review_offer(dict(ch.preimages))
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
            self.status('Claude mode: ' + desc[nxt])
        if nxt == 'full':
            self.popups.append(ConfirmDialog('Full access for Claude',
                                             'In Full mode Claude may run any shell command (install packages, delete files, '
                                             'use the network) without asking, in %s and beyond.\nEnable it?' % (
                                                 self.project.root if self.project else '~'),
                                             [('Enable Full', apply), ('Cancel', lambda: setattr(ch, 'mode', 'ask') or
                                                                       self.status('Claude mode: ' + desc['ask']))],
                                             default=1, danger=True))
            return
        apply()

    def claude_file_changed(self, path):
        """Claude edited/created a file: show it live in the editor and mark the changed lines."""
        import difflib
        path = os.path.realpath(path)
        if not os.path.isfile(path):
            self.claude_project_changed()
            return
        b = next((x for x in self.buffers if x.path == path), None)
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
        self.status('✦ Claude edited %s' % rel(path, self.project.root if self.project else '/'))
        self.claude_project_changed()

    def claude_project_changed(self):
        self.check_external_changes()
        if self.project:
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.3)

    def claude_sessions_popup(self):
        from .claude import project_sessions, ago
        cwd = self.project.root if self.project else os.path.expanduser('~')
        sessions = project_sessions(cwd)
        if not sessions:
            self.status('No Claude Code conversations in this project yet (start one with `claude` here, or just ask in the Claude window)')
            return
        items = [ListItem(s['title'], '', s, 'bulb', right=ago(s['mtime'])) for s in sessions]
        ch = self.claude_chat()

        def pick(it):
            ch.attach(it.value)
            self.show_bottom('Claude', focus=True)
        self.popups.append(ListPopup('Continue a Claude Code conversation', items, pick, width=96))

    def claude_fullscreen(self, resume=None):
        """Hand the terminal over to the interactive Claude Code UI, then come back."""
        from .claude import find_claude, INSTALL_HINT
        exe = find_claude()
        if not exe:
            self.status(INSTALL_HINT, error=True)
            return
        if self.project:
            self.save_all(quiet=True)
        cwd = self.project.root if self.project else os.path.expanduser('~')
        self.term.suspend()
        print('\nClaude Code in %s — exit it (Ctrl+D or /exit) to return to Terminal IDEA.\n' % cwd, flush=True)
        env = dict(os.environ)
        env.pop('ANTHROPIC_API_KEY', None)
        try:
            subprocess.call([exe] + (['--resume', resume] if resume else []), cwd=cwd, env=env)
        except OSError as e:
            print('Cannot start Claude Code: %s' % e)
        finally:
            self.term.resume()
            self.resync_terminal()
            self.check_external_changes()
            if self.project:
                self.project.invalidate_tree()
                self.refresh_index(force=True)
            if self.analyzer:
                self.analyzer.schedule(0.2)

    # ================================================================ Claude review
    def claude_review_offer(self, preimages):
        """preimages: {path: bytes before Claude's first edit, None for a new file}"""
        changed = {}
        self.claude_originals = {}
        for path, old in preimages.items():
            try:
                new = open(path, 'rb').read() if os.path.exists(path) else None
            except OSError:
                continue
            if new != old:
                texts = [None if x is None else textfile.parse(x)[0] for x in (old, new)]
                changed[path] = tuple(texts)
                self.claude_originals[path] = old
                if old is not None:
                    self.history.record(path, texts[0], 'before Claude')
        if not changed:
            return
        self.claude_changes = changed

        def revert_all():
            for p in list(changed):
                self.claude_revert(p)
        self.popups.append(ConfirmDialog('Claude changed %d file%s' % (len(changed), '' if len(changed) == 1 else 's'),
                                         '\n'.join(rel(p, self.project.root) for p in list(changed)[:8]),
                                         [('Review', self.claude_review), ('Keep All', None), ('Revert All', revert_all)]))

    def claude_review(self):
        from .diffview import DiffPopup, diff_stats
        changed = getattr(self, 'claude_changes', {})
        if not changed:
            self.status('No pending Claude changes')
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
                self.claude_review()
            self.popups.append(DiffPopup('Claude\'s change — %s' % it.label, old or '', new or '', 'before Claude', 'after',
                                         buttons=[('Keep', 'k', keep), ('Revert', 'r', lambda: (self.claude_revert(it.value), self.claude_review()))],
                                         on_jump=lambda r: self.open_file(it.value, r, 0)))
        self.popups.append(ListPopup('Review Claude\'s changes', items, pick, width=80))

    def claude_revert(self, path):
        self.claude_changes.pop(path, None)
        old = self.claude_originals.get(path)
        try:
            if old is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                textfile.write_bytes(path, old)
        except OSError as e:
            self.status('Cannot revert %s: %s' % (path, e), error=True)
            return
        b = next((x for x in self.buffers if x.path == path), None)
        if b is not None:
            if os.path.exists(path):
                b.reload()
            else:
                self.close_tab(self.buffers.index(b), force=True)
        self.claude_project_changed()
        self.status('Reverted Claude\'s change in %s' % rel(path, self.project.root))
