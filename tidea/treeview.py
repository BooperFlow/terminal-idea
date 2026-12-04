"""The project tree: copying and moving files, colours of Git, following the editor."""
import os
import re
import shutil
import threading
import time

from . import textfile, updater
from .actutil import IDENT_RE
from .moving import Move, inside
from .util import rel
from .widgets import Field, InputDialog

GIT_COLOURS = {'M': 'blue', 'R': 'blue', 'T': 'blue', 'A': 'green', 'C': 'green', '?': 'green', 'U': 'red'}


class TreeMixin:
    tree_clip = None              # (path, cut) of Ctrl+C and Ctrl+X
    tree_git = {}                 # {path: colour}
    tree_git_next = 0
    tree_git_busy = False
    followed = None

    # ================================================================ following the editor
    def select_path(self, path):
        """Show a file of the project in the tree."""
        if not any(inside(path, r) for r in self.project.roots()):
            return
        self.project.reveal(path)
        self.tree_nodes = self.project.tree()
        for i, n in enumerate(self.tree_nodes):
            if n.path == path:
                self.tree_sel = i
                break

    def follow_editor(self):
        path = self.buf.path if self.buf else None
        if self.focus == 'project' or path == self.followed:
            return
        self.followed = path
        if path and updater.settings().get('tree_follow', True):
            self.select_path(path)

    # ================================================================ colours of Git
    def tree_git_tick(self):
        g = getattr(self, 'git', None)
        now = time.time()
        if self.tree_git_busy or now < self.tree_git_next or not self.show_project:
            return
        folders = list(self.project.folders)
        if not g or not (g.available or folders):
            self.tree_git = {}
            return
        self.tree_git_busy = True
        root = self.project.root

        def work():
            try:
                colours = self.folder_colours(folders, git_colours(g.status()[1], root) if g.available else {})
            except Exception:  # noqa: BLE001 - only colours
                colours = {}
            self.post(lambda: done(colours))

        def done(colours):
            self.tree_git_busy = False
            idle = now - getattr(self, 'last_activity', now) > 60
            self.tree_git_next = time.time() + max(30 if idle else 3, 20 * (time.time() - now))       # big repositories are asked less often
            if self.git is g and colours != self.tree_git:
                self.tree_git, self.dirty = colours, True
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ copying and moving
    def tree_copy(self, path, cut=False):
        if path in self.project.roots():
            self.status('The project folder itself cannot be copied here', error=True)
            return
        self.tree_clip = (path, cut)
        self.clipboard.set(path)
        self.status(('Cut %s: Ctrl+V moves it to the selected folder' if cut else 'Copied %s: Ctrl+V puts it into the selected folder') % rel(path, self.project.root))

    def tree_paste(self):
        path, cut = self.tree_clip or (None, False)
        if not path or not os.path.lexists(path):
            self.status('Nothing to paste: Ctrl+C or Ctrl+X on a file first')
            return
        dst = os.path.join(self.selected_dir(), os.path.basename(path))
        if cut:
            if dst != path:
                error = self.move_file(path, dst)
                if error:
                    self.status(error, error=True)
                    return
            self.tree_clip = None
        elif os.path.lexists(dst):
            self.copy_dialog(path, dst)
        else:
            error = self.copy_file(path, dst)
            if error:
                self.status(error, error=True)

    def copy_dialog(self, path, dst):
        """The name is taken: ask for another one."""
        stem, ext = os.path.splitext(os.path.basename(path)) if not os.path.isdir(path) else (os.path.basename(path), '')
        n = 2
        while os.path.lexists(os.path.join(os.path.dirname(dst), '%s%d%s' % (stem, n, ext))):
            n += 1

        def ok(vals):
            name = vals[0].strip()
            if not good_name(name):
                return 'Invalid name'
            return self.copy_file(path, os.path.join(os.path.dirname(dst), name))
        self.popups.append(InputDialog('Copy', [Field('New name:', '%s%d%s' % (stem, n, ext))], ok, width=56))

    def move_dialog(self, path):
        if path in self.project.roots():
            return

        def ok(vals):
            folder = os.path.normpath(os.path.join(self.project.root, os.path.expanduser(vals[0].strip() or '.')))
            if not inside(folder, self.project.root):
                return 'Choose a folder of the project'
            return self.move_file(path, os.path.join(folder, os.path.basename(path)))
        self.popups.append(InputDialog('Move %s' % os.path.basename(path), [Field('To the folder:', rel(os.path.dirname(path), self.project.root))], ok, width=64,
                                       hint='Packages, imports and includes are corrected. A new folder is created.'))

    def _text_of(self, path):
        b = next((b for b in self.buffers if b.path == path), None)
        return b.text() if b else textfile.read(path)[0]

    def copy_file(self, src, dst):
        """Copy a file or folder; what is wrong as text, or None."""
        if os.path.lexists(dst):
            return 'Already exists'
        if inside(dst, src):
            return 'A folder cannot be put into itself'
        if not self._save_inside(src):
            return 'Not saved: %s' % os.path.basename(src)
        self.project.refresh_index({b.path: b for b in self.buffers if b.is_java and b.path})
        move = Move(self.project, src, dst, self._text_of, copy=True)
        try:
            changes = move.changes()
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isdir(src) and not os.path.islink(src):
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst, follow_symlinks=False)
            old, new = (os.path.splitext(os.path.basename(p))[0] for p in (src, dst))
            if src.endswith('.java') and dst.endswith('.java') and old != new and IDENT_RE.match(new):
                from .fixes import rename_tokens
                changes[src] = '\n'.join(rename_tokens(changes.get(src, self._text_of(src)).split('\n'), old, new)[0])
            for path, text in changes.items():
                textfile.rewrite(move.new(path), text)
        except (OSError, shutil.Error) as e:
            return str(e)
        self._after_move(dst, 'Copied %s' % rel(dst, self.project.root), move)
        if os.path.isfile(dst):
            self.open_file(dst, focus=False)
        return None

    def move_file(self, src, dst):
        """Move or rename a file or folder and correct the sources; what is wrong as text, or None."""
        if src == dst:
            return None
        if os.path.lexists(dst) and not (os.path.exists(dst) and os.path.samefile(src, dst)):       # only the case changes (macOS, Windows)
            return 'Already exists'
        if inside(dst, src):
            return 'A folder cannot be put into itself'
        did = not src.endswith(('.java', '.py')) and os.path.isfile(src) and self.will_rename_file(src, dst)
        if not self._save_inside(src):
            return 'Not saved: %s' % os.path.basename(src)
        self.project.refresh_index({b.path: b for b in self.buffers if b.is_java and b.path})
        move = Move(self.project, src, dst, self._text_of)
        try:
            changes = move.changes(did)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
        except (OSError, shutil.Error) as e:
            return str(e)
        self._paths_changed(move)
        failed = [p for p, text in changes.items() if not self._replace_text(move.new(p), text)]
        self._after_move(dst, 'Moved to %s' % rel(dst, self.project.root), move)
        if failed:
            self.status('Cannot edit %s' % ', '.join(os.path.basename(p) for p in failed), error=True)
        return None

    def _save_inside(self, src):
        return all([self.save_buffer(b) for b in self.buffers if b.path and b.modified and inside(b.path, src)])

    def _replace_text(self, path, text):
        b = next((b for b in self.buffers if b.path == path), None)
        try:
            if b is None:
                self.history.record(path, textfile.read(path)[0], 'before moving files')
                textfile.rewrite(path, text)
                return True
            saved = not b.modified
            b.snapshot('edit')
            b.lines = text.split('\n')
            b.changed(0)
            b.clamp()
            return self.save_buffer(b) if saved else True
        except OSError:
            return False

    def _paths_changed(self, move):
        """Everything that remembers files by their path."""
        for b in self.buffers:
            if b.path:
                b.path = move.new(b.path)
        for d in (self.breakpoints, self._bm()):
            for p in [p for p in d if inside(p, move.src)]:
                d[move.new(p)] = d.pop(p)
        props = self._bp_props()
        for p, row in [k for k in props if inside(k[0], move.src)]:
            props[move.new(p), row] = props.pop((p, row))
        for p in [p for p in self.diagnostics if inside(p, move.src)]:
            del self.diagnostics[p]
        self.recent_files = [move.new(p) for p in self.recent_files]
        self.project.expanded = {move.new(p) for p in self.project.expanded}
        self.followed = move.new(self.followed) if self.followed else None

    def _after_move(self, dst, message, move):
        self.project.invalidate_tree()
        self.refresh_index(force=True)
        self.tree_git_next = 0
        if self.analyzer:
            self.analyzer.schedule(0.2)
        self.select_path(dst)
        if move.broken:
            f, name = move.broken[0]
            self.status('%s; correct %s in %s yourself (%d such places)' % (message, name, os.path.basename(f), len(move.broken)), error=True)
        else:
            self.status(message)


def good_name(name):
    return bool(name) and name not in ('.', '..') and not re.search(r'[/\\\0]', name)


def git_colours(items, root):
    """Changed files and the folders they are in -> colours."""
    res = {}
    for xy, path in items:
        code = 'U' if 'U' in xy or xy in ('AA', 'DD') else '?' if xy == '??' else xy[1] if xy[1] != ' ' and xy[0] != 'A' else xy[0]
        colour = GIT_COLOURS.get(code)
        if colour and inside(path, root):
            res[path] = colour
        d = os.path.dirname(path)
        while d != root and inside(d, root):
            if res.get(d) != 'red':
                res[d] = 'red' if colour == 'red' else 'blue'
            d = os.path.dirname(d)
    return res
