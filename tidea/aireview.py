"""An AI review of the changes before a commit (a setting, off unless it is turned on in Settings).

When it is on, Commit first asks the assistant about the diff. Possible bugs it finds are marked on their lines (warnings in
the editor and in the Problems window); the commit waits, and committing again commits anyway. With nothing found it commits.
"""
import hashlib
import json
import os
import re

from . import updater

PROMPT = ('Review this diff before it is committed. Report only likely bugs: wrong logic, a missed case, a crash, a leak, a race, '
          'a security hole, a debug leftover. Not style, not naming, not missing tests. Answer with a JSON array only, no prose and no '
          'code fences: [{"file": "path as in the diff", "line": number of the line in the new version, "message": "the problem, '
          'in one sentence"}]. Answer [] when there is nothing.\n\n')
CODE = 'ai-review'


def parse_findings(text):
    """The assistant's answer -> [(file, line, message)]; [] when it found nothing; None when the answer is not understood."""
    text = (text or '').strip()
    text = re.sub(r'^```\w*\s*|\s*```$', '', text)
    start, end = text.find('['), text.rfind(']')
    if start < 0 or end < start:
        return None
    try:
        items = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(items, list):
        return None
    res = []
    for it in items:
        if not isinstance(it, dict):
            continue
        f, line, msg = str(it.get('file') or '').strip(), it.get('line'), str(it.get('message') or '').strip()
        try:
            line = int(line)
        except (TypeError, ValueError):
            line = 0
        if f and msg:
            res.append((re.sub(r'^[ab]/', '', f), max(1, line), msg))
    return res


class AiReviewMixin:
    def ai_review_on(self):
        return bool(updater.settings().get('ai_review_commit', False))

    @property
    def ai_marks(self):
        """path -> [(row, text of the line, message)]"""
        return self.__dict__.setdefault('_ai_marks', {})

    def ai_review_diff(self, paths):
        g = self.git
        rels = [g.rel(p) for p in paths]
        rc, diff, _ = g.run(['diff', 'HEAD', '--no-color', '--'] + rels)
        if rc != 0 or not diff.strip():
            rc, diff, _ = g.run(['diff', '--no-color', '--'] + rels)
        new = []
        for xy, p in getattr(self, 'git_items', []):
            if p in paths and xy.strip() == '??':                    # new files are not in the diff yet
                lines = self._file_lines(p)[:400] if hasattr(self, '_file_lines') else []
                new.append('--- /dev/null\n+++ b/%s\n@@ -0,0 +1,%d @@\n%s' % (g.rel(p), len(lines), '\n'.join('+' + x for x in lines)))
        return diff + '\n'.join(new)

    def ai_review_before_commit(self, popup, paths, then):
        """then() when the commit may go on; else the findings are marked and the popup says so."""
        diff = self.ai_review_diff(paths)
        key = hashlib.sha1(diff.encode('utf-8', 'replace')).hexdigest()
        if getattr(popup, 'reviewed', None) == key or not diff.strip():
            then()                                                    # reviewed already: committing again commits anyway
            return
        popup.note = self.ai('✦ Claude is reviewing the changes before the commit…')
        popup.reviewing = True

        def done(text, err):
            popup.reviewing = False
            if popup not in self.popups:
                return                                                # the dialog was closed meanwhile: no commit
            popup.reviewed = key
            if err:
                popup.note = self.ai('Claude could not review it (%s); commit again to commit anyway') % err
                return
            found = parse_findings(text)
            if found is None:
                popup.note = self.ai('The review of Claude was not understood; commit again to commit anyway')
                return
            marked = self.ai_review_mark(found)
            if not marked:
                popup.note = ''
                self.status(self.ai('✦ Claude found no likely bugs'))
                then()
                return
            popup.note = self.ai('✦ Claude marked %d possible bugs (▲ in the code, Problems window); commit again to commit anyway') % marked
            popup.findings = found
        self.ai_oneshot(PROMPT + diff[:60000], done, timeout=300, place='review')

    def ai_review_mark(self, found):
        """Warnings on the lines; -> how many were placed."""
        root = self.project.root
        self.ai_marks.clear()
        n = 0
        for f, line, msg in found:
            path = os.path.realpath(os.path.join(root, f))
            if not path.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(path):
                continue
            lines = self._file_lines(path) if hasattr(self, '_file_lines') else []
            row = min(line, len(lines)) - 1 if lines else 0
            self.ai_marks.setdefault(path, []).append((max(0, row), lines[row] if 0 <= row < len(lines) else '', msg))
            n += 1
        self.ai_marks_apply()
        return n

    def ai_marks_apply(self, only=None):
        """The marks are put back after every analysis (it replaces the warnings of a file); a line that has moved is followed."""
        from .javatools import Diagnostic
        changed = False
        for path, marks in list(self.ai_marks.items()):
            if only is not None and path not in only:
                continue
            b = next((x for x in self.buffers if x.path == path), None)
            lines = list(b.lines) if b is not None else (self._file_lines(path) if hasattr(self, '_file_lines') else [])
            keep, diags = [], []
            for row, text, msg in marks:
                if text and not (0 <= row < len(lines) and lines[row] == text):
                    near = [r for r in range(max(0, row - 50), min(len(lines), row + 51)) if lines[r] == text]
                    if not near:
                        continue                                      # the line is gone: so is its mark
                    row = min(near, key=lambda r: abs(r - row))
                keep.append((row, text, msg))
                diags.append(Diagnostic('WARNING', path, row, 0, max(1, len(lines[row]) if row < len(lines) else 1), '✦ ' + msg, CODE))
            if keep:
                self.ai_marks[path] = keep
            else:
                del self.ai_marks[path]
            others = [d for d in self.diagnostics.get(path, []) if d.code != CODE]
            self.diagnostics[path] = others + diags
            if not self.diagnostics[path]:
                del self.diagnostics[path]
            if b is not None:
                b.diags = self.diagnostics.get(path, [])
            changed = True
        if changed:
            self.rebuild_problems()

    def clear_ai_marks(self):
        paths = list(self.ai_marks)
        self.ai_marks.clear()
        for path in paths:
            ds = [d for d in self.diagnostics.get(path, []) if d.code != CODE]
            if ds:
                self.diagnostics[path] = ds
            else:
                self.diagnostics.pop(path, None)
            for b in self.buffers:
                if b.path == path:
                    b.diags = ds
        self.rebuild_problems()
        self.status('The marks of the AI review are removed')

    # ---------- the marks survive the analysis of the code
    def set_diagnostics(self, diags, ms):
        super().set_diagnostics(diags, ms)
        if self.ai_marks:
            self.ai_marks_apply()

    def lsp_diagnostics(self, lang, path, items):
        super().lsp_diagnostics(lang, path, items)
        if self.ai_marks:
            self.ai_marks_apply({os.path.realpath(path)})

    def add_menus(self, menus):
        if self.ai_marks:
            for title, items in menus:
                if title == 'Git':
                    items.append(('Clear AI Review Marks', '', self.clear_ai_marks))
