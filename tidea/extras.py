"""Structure tool window, semantic highlighting, GitHub pull requests, commit graph, Claude extras (fix all
problems, generate tests, optional completions while typing), settings export/import/sync, plugins, images,
distraction-free and presentation modes."""
import base64
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import zipfile

from .lsp import from_units, line_at
from .project import CONFIG_HOME, forget_json
from .util import clip, pad, rel, swidth, vcol
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, Popup, TextViewer, draw_box

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg', '.ico')


# ====================================================================== images
def image_size(path):
    try:
        with open(path, 'rb') as f:
            head = f.read(64 * 1024)
    except OSError:
        return None
    if head[:8] == b'\x89PNG\r\n\x1a\n' and len(head) >= 24:
        return struct.unpack('>II', head[16:24])
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return struct.unpack('<HH', head[6:10])
    if head[:2] == b'BM' and len(head) >= 26:
        w, h = struct.unpack('<ii', head[18:26])
        return w, abs(h)
    if head[:2] == b'\xff\xd8':
        i = 2
        while i + 9 < len(head):
            if head[i] != 0xFF:
                i += 1
                continue
            marker = head[i + 1]
            ln = struct.unpack('>H', head[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack('>HH', head[i + 5:i + 9])
                return w, h
            i += 2 + ln
    if path.lower().endswith('.svg'):
        m = re.search(rb'<svg[^>]*?width="([\d.]+)[^"]*"[^>]*?height="([\d.]+)', head)
        if m:
            return int(float(m.group(1))), int(float(m.group(2)))
    return None


def graphics_protocol():
    """'kitty', 'iterm' or None, from the environment of the terminal we run in."""
    env = os.environ
    if env.get('TIDEA_IMAGES') == 'off':
        return None
    if env.get('KITTY_WINDOW_ID') or 'kitty' in env.get('TERM', '') or env.get('TERM_PROGRAM') in ('ghostty',):
        return 'kitty'
    if env.get('TERM_PROGRAM') in ('iTerm.app', 'WezTerm') or env.get('LC_TERMINAL') == 'iTerm2' or env.get('WEZTERM_PANE'):
        return 'iterm'
    return None


def png_bytes(path):
    """PNG data for the kitty protocol (converts other formats with rsvg-convert / ImageMagick when available)."""
    low = path.lower()
    try:
        if low.endswith('.png'):
            return open(path, 'rb').read()
        if low.endswith('.svg') and shutil.which('rsvg-convert'):
            return subprocess.run(['rsvg-convert', '-f', 'png', path], capture_output=True, timeout=20).stdout or None
        conv = shutil.which('magick') or shutil.which('convert')
        if conv:
            return subprocess.run([conv, path + '[0]', 'png:-'], capture_output=True, timeout=20).stdout or None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


class ImagePopup(Popup):
    translate = False

    def __init__(self, path):
        self.path = path
        self.size = image_size(path)
        self.proto = graphics_protocol()
        self.sent = None
        self.rect = (0, 0, 0, 0)

    def key(self, app, k):
        if k in ('Esc', 'q', 'Enter'):
            self.close(app)
        return True

    def close(self, app):
        self.done = True
        if self.proto == 'kitty':
            app.term.write('\x1b_Ga=d,d=A,q=2\x1b\\')
        app.screen.invalidate()
        app.dirty = True

    def mouse(self, app, y, x, bstate):
        from . import term
        if bstate & term.BUTTON1_PRESSED:
            self.close(app)
        return True

    def draw(self, app):
        t = app.theme
        w, h = app.W - 4, app.H - 2
        y, x = 1, 2
        self.rect = (y, x, h, w)
        size = '%d×%d px' % self.size if self.size else 'unknown size'
        draw_box(app, y, x, h, w, '%s — %s, %d KB' % (os.path.basename(self.path), size, max(1, os.path.getsize(self.path) // 1024)))
        if not self.proto:
            msg = ['This terminal cannot show images.', '',
                   'Images are shown in kitty, Ghostty, WezTerm and iTerm2.', 'Path: ' + self.path]
            for i, l in enumerate(msg):
                app.put(y + 2 + i, x + 3, clip(l, w - 6), t.attr('dim' if i else 'fg', 'popup_bg'))
        app.put(y + h - 1, x + 2, ' Esc close ', t.attr('dim', 'popup_bg'))
        return None

    def after_flush(self, app):
        """Write the image over the box (graphics escape sequences, outside the cell renderer)."""
        if not self.proto:
            return
        y, x, h, w = self.rect
        key = (self.rect, app.W, app.H)
        if self.sent == key:
            return
        self.sent = key
        cols, rows = w - 4, h - 3
        if self.size:
            iw, ih = self.size
            # terminal cells are about twice as tall as wide
            scale = min(cols / max(1, iw / 8.0), rows / max(1, ih / 16.0), 1.0 if iw < cols * 8 else 99)
            cols = max(1, min(cols, int(iw / 8.0 * scale)))
            rows = max(1, min(rows, int(ih / 16.0 * scale)))
        out = '\x1b7\x1b[%d;%dH' % (y + 2, x + 3)
        if self.proto == 'kitty':
            data = png_bytes(self.path)
            if not data:
                return
            b64 = base64.b64encode(data).decode()
            chunks = [b64[i:i + 4096] for i in range(0, len(b64), 4096)]
            for i, ch in enumerate(chunks):
                more = 1 if i < len(chunks) - 1 else 0
                ctl = ('a=T,f=100,q=2,c=%d,r=%d,' % (cols, rows)) if i == 0 else ''
                out += '\x1b_G%sm=%d;%s\x1b\\' % (ctl, more, ch)
        else:
            data = open(self.path, 'rb').read()
            out += '\x1b]1337;File=inline=1;size=%d;width=%d;height=%d;preserveAspectRatio=1:%s\x07' % (
                len(data), cols, rows, base64.b64encode(data).decode())
        app.term.write(out + '\x1b8')


# ====================================================================== diff text viewer (PRs)
class PatchViewer(Popup):
    """Unified diff with colors; Enter on a line calls on_line(path, new_line_no)."""
    translate = False

    def __init__(self, title, text, on_line=None):
        self.title, self.on_line = title, on_line
        self.lines = text.split('\n')
        self.sel = 0
        self.top = 0

    def _target(self, i):
        path, new_no = None, None
        for j in range(0, i + 1):
            l = self.lines[j]
            if l.startswith('+++ '):
                path = l[6:] if l.startswith('+++ b/') else l[4:]
            elif l.startswith('@@'):
                m = re.search(r'\+(\d+)', l)
                new_no = int(m.group(1)) - 1 if m else None
            elif new_no is not None and not l.startswith('-') and not l.startswith('diff ') and not l.startswith('index '):
                new_no += 1
        return path, new_no

    def key(self, app, k):
        page = max(1, app.H - 6)
        if k in ('Esc', 'q'):
            self.done = True
        elif k == 'Up':
            self.sel = max(0, self.sel - 1)
        elif k == 'Down':
            self.sel = min(len(self.lines) - 1, self.sel + 1)
        elif k == 'PgUp':
            self.sel = max(0, self.sel - page)
        elif k in ('PgDn', ' '):
            self.sel = min(len(self.lines) - 1, self.sel + page)
        elif k == 'n':
            self.sel = next((i for i in range(self.sel + 1, len(self.lines)) if self.lines[i].startswith('diff ')), self.sel)
        elif k == 'Enter' and self.on_line:
            path, no = self._target(self.sel)
            if path and no:
                self.on_line(path, no)
        return True

    def draw(self, app):
        t = app.theme
        w, h = app.W - 2, app.H - 2
        y, x = 1, 1
        draw_box(app, y, x, h, w, self.title)
        body = h - 3
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + body:
            self.top = self.sel - body + 1
        for i in range(body):
            idx = self.top + i
            if idx >= len(self.lines):
                break
            l = self.lines[idx]
            bg = 'diff_add_bg' if l.startswith('+') and not l.startswith('+++') else 'diff_del_bg' if l.startswith('-') and not l.startswith('---') else 'popup_bg'
            fg = 'accent' if l.startswith('@@') else 'bright' if l.startswith(('diff ', '+++', '---')) else 'fg'
            if idx == self.sel:
                bg = 'popup_sel'
            app.put(y + 1 + i, x + 1, pad(clip(' ' + l.replace('\t', '    '), w - 2), w - 2), t.attr(fg, bg))
        app.put(y + h - 2, x + 2, clip('↑↓ PgUp/PgDn · n next file · Enter comment on this line · Esc', w - 4), t.attr('dim', 'popup_bg'))
        return None


SEMANTIC_STYLE = {
    'property': ('constant', ''), 'enumMember': ('constant', 'i'), 'macro': ('annotation', ''), 'namespace': ('fg', ''),
    'parameter': ('fg', ''), 'typeParameter': ('escape', ''), 'decorator': ('annotation', ''), 'label': ('annotation', ''),
}


class ExtrasMixin:
    # ================================================================ Structure tool window
    def toggle_structure(self):
        self.show_structure = not getattr(self, 'show_structure', False)

    def structure_items(self, b):
        self.request_outline(b)
        key = (b.uid, b.version, b.outline and b.outline[0])
        cache = getattr(self, '_struct_cache', None)
        if cache and cache[0] == key:
            return cache[1]
        saved = (self.status_text, self.status_err, self.status_time, list(self.popups))
        items = []
        try:
            self.file_structure(wait=0)
            if len(self.popups) > len(saved[3]) and isinstance(self.popups[-1], ListPopup):
                items = [it for it in self.popups[-1].items if not it.sep]
        except Exception:  # noqa: BLE001
            items = []
        self.popups = saved[3]
        self.status_text, self.status_err, self.status_time = saved[:3]
        self._struct_cache = (key, items)
        return items

    def draw_structure(self, rect):
        t = self.theme
        y0, x0, h, w = rect
        for r in range(h):
            self.put(y0 + r, x0, ' ' * w, t.attr('panel_fg', 'panel_bg'))
            self.put(y0 + r, x0 - 1, '│', t.attr('border', 'panel_bg'))
        from .i18n import tr
        self.put(y0, x0, pad(' ' + tr('Structure'), w), t.attr('bright', 'panel_bg', 'b'))
        b = self.buf
        if not b or not b.lang:
            return
        items = self.structure_items(b)
        cur = None
        for i, it in enumerate(items):
            if isinstance(it.value, tuple) and it.value[0] <= b.row:
                cur = i
        top = max(0, (cur or 0) - (h - 2) // 2)
        from .widgets import ICONS
        for i in range(h - 1):
            idx = top + i
            if idx >= len(items):
                break
            it = items[idx]
            yy = y0 + 1 + i
            bg = 'panel_sel_inactive' if idx == cur else 'panel_bg'
            self.put(yy, x0, ' ' * w, t.attr('fg', bg))
            ch, col = ICONS.get(it.icon, ('•', 'fg'))
            label = it.label
            ind = len(label) - len(label.lstrip())
            self.put(yy, x0 + 1 + ind, ch, t.attr(col, bg, 'b'))
            self.put(yy, x0 + 3 + ind, clip(label.strip(), w - 4 - ind), t.attr('white' if idx == cur else 'panel_fg', bg))
            self.click.append((yy, x0, x0 + w, lambda v=it.value: (self.nav_push(), self.buf.move_to(*v), setattr(self, 'follow_caret', True))))

    # ================================================================ semantic highlighting
    def semantic_spans(self, b, li):
        ent = getattr(b, '_sem', None)
        if not ent or ent[0] != b.version:
            return ()
        return ent[1].get(li, ())

    def request_semantic(self, b):
        lsp = getattr(self, 'lsp', None)
        if not b or not b.path or not b.lang or not lsp or not lsp.active(b.lang) or not self.view_opt('semantic'):
            return
        c = lsp.clients.get(b.lang)
        prov = c.capabilities.get('semanticTokensProvider') if c else None
        if not prov or not (prov.get('full') if isinstance(prov, dict) else False):
            return
        ent = getattr(b, '_sem', None)
        if (ent and ent[0] == b.version) or getattr(b, '_sem_pending', False) or time.time() - getattr(b, '_last_edit_time', 0) < 0.6:
            return
        b._sem_pending = True
        legend = prov.get('legend', {})
        types, mods = legend.get('tokenTypes', []), legend.get('tokenModifiers', [])
        version, text, path = b.version, b.text(), b.path

        def work():
            spans = {}
            try:
                from .lsp import path_to_uri
                c.sync(path, text)
                res = c.request('textDocument/semanticTokens/full', {'textDocument': {'uri': path_to_uri(path)}}, timeout=8) or {}
                data = res.get('data', [])
                lines = text.split('\n')
                line = col = 0
                for i in range(0, len(data) - 4, 5):
                    dl, dc, ln, tt, tm = data[i:i + 5]
                    line += dl
                    col = col + dc if dl == 0 else dc
                    name = types[tt] if tt < len(types) else ''
                    mset = {mods[k] for k in range(len(mods)) if tm >> k & 1}
                    st = SEMANTIC_STYLE.get(name)
                    if 'static' in mset and name in ('property', 'method', 'function', 'variable'):
                        st = ('constant' if name in ('property', 'variable') else 'fg', 'i')
                    if 'declaration' in mset and name in ('method', 'function'):
                        st = ('method_decl', '')
                    if 'deprecated' in mset:
                        st = (st[0] if st else 'fg', 'f')
                    if st:
                        row = line_at(lines, line)
                        spans.setdefault(line, []).append((from_units(row, col), from_units(row, col + ln), st))
            except Exception:  # noqa: BLE001
                spans = None

            def done():
                b._sem_pending = False
                if spans is not None and b.version == version:
                    b._sem = (version, spans)
                    self.dirty = True
            self.post(done)
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ LSP: auto-imports from completion, file renames
    def accept_completion(self, item, replace_word=False):
        super().accept_completion(item, replace_word)
        lsp = getattr(item, 'lsp', None)
        b = self.buf
        if not lsp or not b:
            return
        client, raw = lsp
        extra = raw.get('additionalTextEdits')
        if not extra and isinstance(client.capabilities.get('completionProvider'), dict) and \
                client.capabilities['completionProvider'].get('resolveProvider'):
            try:
                extra = (client.request('completionItem/resolve', raw, timeout=2) or {}).get('additionalTextEdits')
            except Exception:  # noqa: BLE001
                extra = None
        if extra:
            from .lsp import _edits, apply_text_edits
            edits = _edits(extra)
            shift = sum(e[4].count('\n') - (e[2] - e[0]) for e in edits if e[2] < b.row)
            b.lines = apply_text_edits(list(b.lines), edits)
            b.changed(0)
            b.row += shift
            b.clamp()
            self.status('Added: %s' % ' '.join(e[4].strip() for e in edits)[:80])

    def will_rename_file(self, old, new):
        """Let the language server update imports / references (workspace/willRenameFiles); True when it did."""
        lsp = getattr(self, 'lsp', None)
        if not lsp:
            return False
        from .lsp import path_to_uri
        from .languages import lang_of
        c = lsp.clients.get(lang_of(new))
        if not c or not (c.capabilities.get('workspace', {}).get('fileOperations', {}) or {}).get('willRename'):
            return False
        try:
            ed = c.request('workspace/willRenameFiles', {'files': [{'oldUri': path_to_uri(old), 'newUri': path_to_uri(new)}]}, timeout=10)
            if ed:
                n = self.apply_workspace_edit(ed)
                self.status('Updated references in %d file%s' % (n, '' if n == 1 else 's'))
                return n > 0
        except Exception:  # noqa: BLE001
            pass
        return False

    # ================================================================ GitHub pull requests
    def _gh(self, args, timeout=60):
        gh = shutil.which('gh')
        if not gh:
            return 127, '', 'GitHub CLI not found: sudo apt install gh (then gh auth login)'
        try:
            r = subprocess.run([gh] + args, capture_output=True, stdin=subprocess.DEVNULL, cwd=self.project.root, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, '', str(e)
        return r.returncode, r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')

    def _gh_then(self, args, then, timeout=60):
        """Ask GitHub in the background; then(out) is called when it has answered, an error is shown."""
        self.status('GitHub…')
        project = self.project

        def work():
            rc, out, err = self._gh(args, timeout)

            def done():
                if project is not self.project:
                    return
                if rc != 0:
                    self.status('gh: %s' % (err.strip().splitlines() or ['failed'])[-1], error=True)
                    return
                self.status('')
                then(out)
            self.post(done)
        threading.Thread(target=work, daemon=True).start()

    def pull_requests(self):
        def show(out):
            prs = json.loads(out or '[]')
            if not prs:
                self.status('No open pull requests')
                return
            items = [ListItem('#%d  %s' % (p['number'], p['title']), '%s · %s%s' % ((p.get('author') or {}).get('login', ''), p['headRefName'],
                                                                                 ' · draft' if p.get('isDraft') else ''),
                              p['number'], 'file', right=(p.get('reviewDecision') or '').replace('_', ' ').lower()) for p in prs]
            self.popups.append(ListPopup('Pull Requests', items, lambda it: self.pr_actions(it.value), width=110))
        self._gh_then(['pr', 'list', '--state', 'open', '--limit', '50', '--json', 'number,title,author,headRefName,isDraft,reviewDecision'], show)

    def pr_actions(self, n):
        acts = [ListItem('View description and comments', '', 'view', 'action'), ListItem('Show changes (diff)', 'Enter on a line comments it', 'diff', 'action'),
                ListItem('Check out the branch', '', 'checkout', 'run'), ListItem('Comment…', '', 'comment', 'action'),
                ListItem('Approve', '', 'approve', 'bulb'), ListItem('Request changes…', '', 'changes', 'error'),
                ListItem('Open in the browser', '', 'web', 'action')]

        def act(it):
            v = it.value
            if v == 'view':
                self._gh_then(['pr', 'view', str(n), '--comments'],
                              lambda out: self.popups.append(TextViewer('Pull request #%d' % n, out.split('\n'), width=110)))
            elif v == 'diff':
                self._gh_then(['pr', 'diff', str(n), '--color=never'], lambda out: self.popups.append(
                    PatchViewer('Pull request #%d — changes' % n, out, on_line=lambda p, line: self.pr_line_comment(n, p, line))))
            elif v == 'checkout':
                self.save_all(quiet=True)

                def switched(out):
                    self.status('Checked out pull request #%d' % n)
                    self.check_external_changes()
                    self.git_refresh()
                self._gh_then(['pr', 'checkout', str(n)], switched, timeout=180)
            elif v in ('comment', 'changes'):
                def ok(vals):
                    body = vals[0].strip()
                    if not body:
                        return 'Write something'
                    args = ['pr', 'comment', str(n), '--body', body] if v == 'comment' else ['pr', 'review', str(n), '--request-changes', '--body', body]
                    rc, out, err = self._gh(args)
                    if rc != 0:
                        return err.strip()[-200:]
                    self.status('Posted to #%d' % n)
                self.popups.append(InputDialog('Pull request #%d' % n, [Field('Comment:' if v == 'comment' else 'What should change?', '')], ok, width=90))
            elif v == 'approve':
                self._gh_then(['pr', 'review', str(n), '--approve'], lambda out: self.status('Approved #%d' % n))
            elif v == 'web':
                self._gh_then(['pr', 'view', str(n), '--web'], lambda out: None)
        self.popups.append(ListPopup('Pull request #%d' % n, acts, act, filterable=False, width=70))

    def pr_line_comment(self, n, path, line):
        def ok(vals):
            body = vals[0].strip()
            if not body:
                return 'Write a comment'
            rc, out, err = self._gh(['pr', 'view', str(n), '--json', 'headRefOid'])
            if rc != 0:
                return err.strip()[-200:]
            sha = json.loads(out).get('headRefOid')
            rc, out, err = self._gh(['api', 'repos/{owner}/{repo}/pulls/%d/comments' % n, '-f', 'body=' + body, '-f', 'commit_id=' + sha,
                                     '-f', 'path=' + path, '-F', 'line=%d' % line, '-f', 'side=RIGHT'])
            if rc != 0:
                return (err or out).strip()[-200:]
            self.status('Comment added to %s:%d' % (path, line))
        self.popups.append(InputDialog('Comment on %s:%d (#%d)' % (path, line, n), [Field('Comment:', '')], ok, width=90))

    # ================================================================ commit graph
    def git_graph(self):
        g = self.git_ok()
        if not g:
            return
        rc, out, _ = g.run(['log', '--graph', '--all', '--decorate=short', '--date=short', '--color=never', '-n', '400',
                            '--format=%h %d %s  · %an %ad'])
        items = []
        for line in out.split('\n'):
            m = re.search(r'\b([0-9a-f]{7,12})\b', line)
            items.append(ListItem(line, '', m.group(1) if m and re.match(r'^[\s*|/\\_.-]*\*', line) else None, None))
        if not items:
            self.status('No commits yet')
            return

        def pick(it):
            sha = it.value
            if not sha:
                return
            acts = [ListItem('Show commit', '', 'show', 'file'), ListItem('Cherry-pick into the current branch', '', 'cherry', 'action'),
                    ListItem('Revert this commit', '', 'revert', 'error'), ListItem('Check out (detached)', '', 'checkout', 'run'),
                    ListItem('New branch from here…', '', 'branch', 'action'), ListItem('Copy hash', '', 'copy', 'action')]

            def act(a):
                v = a.value
                self.save_all(quiet=True)
                if v == 'show':
                    rc2, o2, _ = g.run(['show', '--stat', '-p', '--color=never', sha])
                    self.popups.append(PatchViewer('Commit %s' % sha, o2))
                    return
                if v == 'copy':
                    self.clipboard.set(sha)
                    self.status('Copied %s' % sha)
                    return
                if v == 'branch':
                    def ok(vals):
                        rc3, o3, e3 = g.run(['checkout', '-b', vals[0].strip(), sha])
                        if rc3 != 0:
                            return e3.strip()[-200:]
                        self.git_refresh()
                    self.popups.append(InputDialog('New branch at %s' % sha, [Field('Branch name:', '')], ok, width=60))
                    return
                args = {'cherry': ['cherry-pick', sha], 'revert': ['revert', '--no-edit', sha], 'checkout': ['checkout', sha]}[v]
                rc3, o3, e3 = g.run(args, timeout=120)
                text = (o3 + e3).strip()
                if rc3 != 0 and 'CONFLICT' in text:
                    self.status('Conflicts — resolve them (Git > Resolve Conflicts…)', error=True)
                    self.check_external_changes()
                    self.resolve_conflicts()
                    return
                self.status(('%s %s' % ({'cherry': 'Cherry-picked', 'revert': 'Reverted', 'checkout': 'Checked out'}[v], sha)) if rc3 == 0
                            else text.splitlines()[-1][:200], error=rc3 != 0)
                self.check_external_changes()
                self.git_refresh()
            self.popups.append(ListPopup('Commit %s' % sha, acts, act, filterable=False, width=60))
        self.popups.append(ListPopup('Git Log (all branches)', items, pick, width=min(160, self.W - 4)))

    # ================================================================ Claude: fix all problems, tests, completions
    def claude_fix_all(self):
        errs = [d for ds in self.diagnostics.values() for d in ds if d.is_error][:60]
        if not errs:
            self.status('No errors to fix')
            return
        ch = self.claude_chat()
        if ch.mode == 'ask':
            ch.mode = 'code'
        root = self.project.root
        listing = '\n'.join('%s:%d:%d: %s' % (rel(d.path, root), d.row + 1, d.col + 1, d.message.split('\n')[0]) for d in errs)
        self.ask_claude('Fix all of these compiler errors in the project files, keeping the intended behaviour. '
                        'Build afterwards to check.\n\n' + listing)

    def claude_generate_tests(self):
        b = self.buf
        if not b or not b.path:
            return
        from . import refactor, buildsys
        fn = refactor.enclosing_function(b.lines, b.row, b.lang) if b.lang else None
        what = ('the function %s' % fn[3]) if fn else 'this file'
        fw = buildsys.detect_tests(self.project, b.lang) or {'java': 'JUnit 5', 'python': 'pytest', 'rust': 'cargo test', 'go': 'go test',
                                                             'javascript': 'node:test', 'typescript': 'node:test', 'c': 'a small test main',
                                                             'cpp': 'a small test main', 'kotlin': 'kotlin.test'}.get(b.lang, 'the usual framework')
        ch = self.claude_chat()
        if ch.mode == 'ask':
            ch.mode = 'code'
        self.ask_claude('Write unit tests for %s in %s with %s, following this project\'s layout for tests. Cover normal cases, '
                        'edge cases and errors. Then run the tests.' % (what, rel(b.path, self.project.root), fw))

    def ghost_tick(self):
        """Optional (Settings): Claude suggests the rest of the line/block after a pause in typing; Tab accepts."""
        from . import updater
        if not updater.settings().get('claude_completions', False):
            return
        b = self.buf
        if not b or not b.lang or self.focus != 'editor' or self.popups or self.completion or b.sel():
            return
        g = getattr(self, 'ghost', None)
        if g and (g.get('pending') or (g['buf'] is b and g['version'] == b.version)):
            return
        if time.time() - getattr(b, '_last_edit_time', 0) < 1.5 or time.time() - getattr(b, '_last_edit_time', 0) > 6:
            return
        line = b.lines[b.row]
        if b.col != len(line) or not line.strip():
            return
        before = '\n'.join(b.lines[max(0, b.row - 80):b.row] + [line])
        after = '\n'.join(b.lines[b.row + 1:b.row + 30])
        self.ghost = {'buf': b, 'version': b.version, 'row': b.row, 'col': b.col, 'text': '', 'pending': True}
        g = self.ghost
        prompt = ('Continue the code at <CURSOR>. Answer with ONLY the text to insert there (at most 6 lines), no explanation, '
                  'no code fences. If nothing sensible, answer with nothing.\nFile: %s\n%s<CURSOR>\n%s') % (b.name, before, after)

        def done(text, err):
            g['pending'] = False
            if err or g is not getattr(self, 'ghost', None):
                return
            text = re.sub(r'^```\w*\n|```$', '', text.strip('\n')).rstrip()
            if b.version == g['version'] and text:
                g['text'] = text
                self.dirty = True
        self.ai_oneshot(prompt, done, timeout=60)

    def ghost_text(self, b):
        g = getattr(self, 'ghost', None)
        if g and g['buf'] is b and g['version'] == b.version and g['text'] and (b.row, b.col) == (g['row'], g['col']):
            return g['text']
        return None

    def accept_ghost(self):
        b = self.buf
        text = self.ghost_text(b) if b else None
        if not text:
            return False
        b.snapshot('edit')
        b.insert(text)
        self.ghost = None
        return True

    # ================================================================ settings export / import / sync
    SETTINGS_FILES = ('settings.json', 'keymap.json')

    def _settings_payload(self):
        files = {}
        for n in self.SETTINGS_FILES:
            p = os.path.join(CONFIG_HOME, n)
            if os.path.exists(p):
                files[n] = p
        pd = os.path.join(CONFIG_HOME, 'plugins')
        if os.path.isdir(pd):
            for n in os.listdir(pd):
                if n.endswith('.py'):
                    files['plugins/' + n] = os.path.join(pd, n)
        return files

    def export_settings(self):
        def ok(vals):
            dest = os.path.expanduser(vals[0].strip())
            if not dest.endswith('.zip'):
                dest += '.zip'
            with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as z:
                for name, p in self._settings_payload().items():
                    z.write(p, name)
            self.status('Settings exported to %s' % dest)
        self.popups.append(InputDialog('Export Settings', [Field('File:', '~/terminal-idea-settings.zip', path=True)], ok, width=70,
                                       hint='Theme, interface language, keymap, options and plugins'))

    def import_settings(self):
        def ok(vals):
            src = os.path.expanduser(vals[0].strip())
            if not os.path.isfile(src):
                return 'File not found'
            with zipfile.ZipFile(src) as z:
                for name in z.namelist():
                    if name in self.SETTINGS_FILES or (name.startswith('plugins/') and name.endswith('.py') and '..' not in name):
                        target = os.path.join(CONFIG_HOME, name)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with z.open(name) as fsrc, open(target, 'wb') as fdst:
                            fdst.write(fsrc.read())
            self._settings_applied()
            self.status('Settings imported from %s' % src)
        self.popups.append(InputDialog('Import Settings', [Field('File:', '~/terminal-idea-settings.zip', path=True)], ok, width=70))

    def _settings_applied(self):
        from . import updater, i18n
        i18n._lang = None
        forget_json()
        self._keymap_cache = None
        self.set_theme(updater.settings().get('theme', 'Darcula'))
        self.load_plugins()

    def settings_repo_dialog(self):
        from . import updater
        st = updater.settings()

        def ok(vals):
            url = vals[0].strip()
            st2 = updater.settings()
            st2['settings_repo'] = url
            updater.save_settings(st2)
            if url:
                self.sync_settings(first=True)
        self.popups.append(InputDialog('Settings Repository', [Field('Git repository URL (empty = off):', st.get('settings_repo', ''))], ok, width=80,
                                       hint='Settings are pulled when the IDE starts and pushed when you sync (Help > Sync Settings Now)'))

    def sync_settings(self, first=False, quiet=False):
        from . import updater
        url = updater.settings().get('settings_repo')
        git = shutil.which('git')
        if not url or not git:
            if not quiet:
                self.status('Set a settings repository first (File > Settings Repository…)')
            return
        repo = os.path.join(CONFIG_HOME, 'settings-repo')

        def run(args, cwd=repo):
            return subprocess.run([git] + args, cwd=cwd, capture_output=True, text=True, timeout=120,
                                  env=dict(os.environ, GIT_TERMINAL_PROMPT='0'))

        def work():
            try:
                if os.path.isdir(os.path.join(repo, '.git')) and run(['remote', 'get-url', 'origin']).stdout.strip() != url:
                    shutil.rmtree(repo, ignore_errors=True)       # the repository URL was changed: start over
                if not os.path.isdir(os.path.join(repo, '.git')):
                    r = run(['clone', url, repo], cwd=CONFIG_HOME)
                    if r.returncode != 0:
                        raise RuntimeError(r.stderr.strip()[-200:])
                else:
                    run(['pull', '--rebase', '--autostash'])
                pulled = False
                for name in self.SETTINGS_FILES:
                    src = os.path.join(repo, name)
                    if os.path.exists(src) and (first or quiet):
                        shutil.copy2(src, os.path.join(CONFIG_HOME, name))
                        pulled = True
                if not quiet:
                    for name, p in self._settings_payload().items():
                        target = os.path.join(repo, name)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        shutil.copy2(p, target)
                    run(['add', '-A'])
                    if run(['diff', '--cached', '--quiet']).returncode != 0:
                        run(['-c', 'user.name=Terminal IDEA', '-c', 'user.email=tidea@localhost', 'commit', '-m', 'Terminal IDEA settings'])
                        r = run(['push'])
                        if r.returncode != 0:
                            raise RuntimeError('push failed: ' + r.stderr.strip()[-160:])
                self.post(lambda: (self._settings_applied() if pulled else None,
                                   None if quiet else self.status('Settings synced with %s' % url)))
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
                self.post(lambda e=str(e): None if quiet else self.status('Settings sync: %s' % e, error=True))
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ plugins
    def load_plugins(self):
        self.plugins = []
        self.plugin_actions, self.plugin_keys, self.plugin_hooks, self.plugin_windows = [], {}, {}, {}
        d = os.path.join(CONFIG_HOME, 'plugins')
        if not os.path.isdir(d):
            return
        api = PluginAPI(self)
        for n in sorted(os.listdir(d)):
            if not n.endswith('.py'):
                continue
            try:
                spec = importlib.util.spec_from_file_location('tidea_plugin_' + n[:-3], os.path.join(d, n))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if hasattr(mod, 'register'):
                    api.current = n
                    mod.register(api)
                self.plugins.append((n, getattr(mod, '__doc__', '') or '', None))
            except Exception as e:  # noqa: BLE001
                self.log_error()
                self.plugins.append((n, '', str(e)))

    def plugin_event(self, name, *args):
        for fn in getattr(self, 'plugin_hooks', {}).get(name, []):
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                self.log_error()
                self.status('Plugin error (%s): %s' % (name, e), error=True)

    def plugins_popup(self):
        items = [ListItem(n, (doc.strip().split('\n')[0] if doc else '') if not err else 'error: ' + err, n, 'error' if err else 'action')
                 for n, doc, err in getattr(self, 'plugins', [])]
        items.append(ListItem('Open the plugins folder', os.path.join(CONFIG_HOME, 'plugins'), 'open', 'action'))
        items.append(ListItem('Reload plugins', '', 'reload', 'action'))
        items.append(ListItem('Create an example plugin', '', 'example', 'action'))

        def pick(it):
            d = os.path.join(CONFIG_HOME, 'plugins')
            if it.value == 'reload':
                self.load_plugins()
                self.status('Loaded %d plugin%s' % (len(self.plugins), '' if len(self.plugins) == 1 else 's'))
            elif it.value in ('open', 'example'):
                os.makedirs(d, exist_ok=True)
                p = os.path.join(d, 'example.py')
                if it.value == 'example' and not os.path.exists(p):
                    with open(p, 'w', encoding='utf-8') as f:
                        f.write(EXAMPLE_PLUGIN)
                self.open_file(p) if it.value == 'example' else self.open_in_terminal(d)
            else:
                self.open_file(os.path.join(d, it.value))
        self.popups.append(ListPopup('Plugins', items, pick, width=90))

    # ================================================================ distraction-free and presentation modes
    def toggle_zen(self, presentation=False):
        mode = 'presentation' if presentation else 'zen'
        self.view_mode = None if getattr(self, 'view_mode', None) == mode else mode
        if self.view_mode == 'presentation':
            self.status('Presentation mode — enlarge the font in your terminal (usually Ctrl+= or Ctrl+Shift+=); Alt+Shift+P exits')
        elif self.view_mode:
            self.status('Distraction-free mode — Alt+Shift+X exits')


class PluginAPI:
    """What a plugin's register(ide) receives."""

    def __init__(self, app):
        self.app = app
        self.current = ''

    def add_action(self, label, fn, menu='Tools', shortcut=''):
        self.app.plugin_actions.append((menu, label, fn, shortcut))
        if shortcut:
            from .actions import human_to_key
            k = human_to_key(shortcut)
            if k:
                self.app.plugin_keys[k] = fn

    def on(self, event, fn):
        """Events: 'save' (path), 'open' (path), 'run' (configuration name)."""
        self.app.plugin_hooks.setdefault(event, []).append(fn)

    def add_tool_window(self, name, lines, icon='▣'):
        """lines() -> list of strings shown in a bottom tool window named name."""
        self.app.plugin_windows[name] = (icon, lines)

    def status(self, text, error=False):
        self.app.status(text, error)

    @property
    def buffer(self):
        return self.app.buf

    @property
    def project_root(self):
        return self.app.project.root if self.app.project else None

    def run_in_terminal(self, command):
        self.app.show_bottom('Terminal', focus=True)
        self.app.post(lambda: self.app.terminal and self.app.terminal.write(command + '\r'))


EXAMPLE_PLUGIN = '''"""Example: word count of the current file, and a tool window with the TODO count."""


def register(ide):
    def count():
        b = ide.buffer
        if b:
            ide.status('%s: %d lines, %d words' % (b.name, len(b.lines), sum(len(l.split()) for l in b.lines)))
    ide.add_action('Count Words', count, menu='Tools', shortcut='Ctrl+Alt+W')
    ide.on('save', lambda path: None)          # called after every save with the file path
    ide.add_tool_window('Notes', lambda: ['Plugins live in ~/.config/terminal-idea/plugins', 'Edit me and use Tools > Reload plugins'])
'''


class WiringMixin:
    """Keys, menus and hooks of the extras (kept apart so the features above stay readable)."""

    def editor_key(self, k):
        if getattr(self, 'ghost', None) is not None:
            if k == 'Tab' and self.accept_ghost():
                return
            if not (isinstance(k, str) and k in ('FocusIn', 'FocusOut')):
                self.ghost = None
        return super().editor_key(k)

    def action_run(self, debug=False):
        b = self.buf
        if b and self.is_http_file(b) and not debug:
            self.run_http_at(b, b.row)
            return
        if b and (b.path or '').lower().endswith('.sql') and not debug:
            self.run_sql_at_caret()
            return
        return super().action_run(debug)

    def run_test_at(self, b, row, debug=False):
        if self.is_http_file(b):
            self.run_http_at(b, row)
            return
        return super().run_test_at(b, row, debug)

    def open_file(self, path, row=None, col=None, focus=True, push=True):
        if path.lower().endswith(IMAGE_EXTS) and os.path.isfile(path):
            self.popups.append(ImagePopup(path))
            return None
        b = super().open_file(path, row, col, focus, push)
        if b is not None and hasattr(self, 'plugin_event'):
            self.plugin_event('open', b.path)
        return b

    def run_config_now(self, rc, debug=False):
        self.plugin_event('run', rc.get('name', ''))
        return super().run_config_now(rc, debug)

    def menus_base(self):
        menus = super().menus_base()

        def add(menu, after, entries):
            for title, items in menus:
                if title == menu:
                    idx = next((i for i, it in enumerate(items) if it and it[0] == after), len(items) - 1)
                    items[idx + 1:idx + 1] = entries
                    return
        add('File', 'Recent Projects…', [('Open Remote Project (SSH)…', '', self.open_remote_dialog)])
        add('File', 'Keymap…', [('Export Settings…', '', self.export_settings), ('Import Settings…', '', self.import_settings),
                                ('Settings Repository…', '', self.settings_repo_dialog), ('Sync Settings Now', '', self.sync_settings),
                                ('Plugins…', '', self.plugins_popup)])
        add('View', 'Switch Editor Pane', [('Structure', 'Alt+7', self.toggle_structure),
                                           ('Distraction-Free Mode', 'Alt+Shift+X', self.toggle_zen),
                                           ('Presentation Mode', 'Alt+Shift+P', lambda: self.toggle_zen(True)),
                                           ('Semantic Highlighting', '', lambda: self.toggle_view_option('semantic'))])
        add('View', 'Git', [('HTTP Client', '', lambda: self.toggle_bottom('HTTP')), ('Database', '', lambda: self.toggle_bottom('Database'))])
        add('Build', 'Rebuild Project', [('Maven / Gradle Tasks…', '', self.build_tool_tasks),
                                         ('Add Library from Maven Central…', '', self.add_library)])
        add('Code', '✦ Edit with Claude…', [('✦ Fix All Problems with Claude', '', self.claude_fix_all),
                                             ('✦ Generate Tests with Claude', '', self.claude_generate_tests)])
        add('Git', 'Branches…', [('Pull Requests (GitHub)…', '', self.pull_requests), ('Log of All Branches…', '', self.git_graph),
                                 ('Name and E-mail for Commits…', '', self.git_identity_dialog)])
        add('Run', 'Run Tests', [('Run SQL Statement at Caret', '', self.run_sql_at_caret),
                                 ('Send HTTP Request at Caret', '', lambda: self.buf and self.run_http_at(self.buf, self.buf.row))])
        for menu, label, fn, shortcut in getattr(self, 'plugin_actions', []):
            target = menu if any(t == menu for t, _ in menus) else 'Help'
            add(target, None, [(label, shortcut, fn)])
        return menus
