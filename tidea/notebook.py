"""Jupyter notebooks: the cells are edited as Python text with "# %%" lines, and run in one Python that stays alive."""
import base64
import difflib
import json
import os
import re
import signal
import subprocess
import threading
import uuid

from . import debugplace, textfile
from .buffer import Buffer, _ids
from .languages import python_exe
from .osdep import WINDOWS, kill_tree, popen_group_kwargs
from .util import clip
from .widgets import Field, InputDialog, TextViewer

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nbkernel_helper.py')
MARK = re.compile(r'# %%(?: \[(markdown|raw)\])?\s*$')
MAGIC = re.compile(r'(\s*)((?:%{1,2}[A-Za-z]|!\S).*)$')
HIDDEN = re.compile(r'(\s*)# (\\*)((?:%{1,2}[A-Za-z]|!\S).*)$')
ANSI = re.compile(r'\x1b\[[\d;]*[A-Za-z]')


# ====================================================================== cells <-> text
def joined(x):
    return ''.join(x) if isinstance(x, list) else str(x or '')


def to_lines(kind, source):
    if kind != 'code':
        return ['# ' + line if line else '#' for line in source.split('\n')]
    res = []
    for line in source.split('\n'):
        m = HIDDEN.match(line)
        if m:                                   # a comment that looks like a hidden command
            line = '%s# \\%s%s' % m.groups()
        elif MAGIC.match(line):                 # commands of Jupyter are no Python
            line = re.sub(r'^(\s*)', r'\1# ', line, count=1)
        res.append(re.sub(r'^# (\\*)%%(?=\s*$| \[)', r'# \\\1%%', line))
    return res


def from_lines(kind, lines):
    if kind != 'code':
        return '\n'.join(re.sub(r'^# ?', '', line, count=1) for line in lines)
    res = []
    for line in lines:
        m = HIDDEN.match(line)
        if m:
            line = '%s# %s%s' % (m.group(1), m.group(2)[1:], m.group(3)) if m.group(2) else m.group(1) + m.group(3)
        res.append(re.sub(r'^# \\(\\*)%%(?=\s*$| \[)', r'# \1%%', line))
    return '\n'.join(res)


def parse_cells(lines):
    """-> [(kind, source, first row, last row)]; text before the first mark is a cell too."""
    starts = [i for i, line in enumerate(lines) if line.startswith('# %%') and MARK.match(line)]
    if not starts or any(line.strip() for line in lines[:starts[0]]):
        starts.insert(0, -1)
    res = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(lines)
        kind = (MARK.match(lines[start]).group(1) if start >= 0 else None) or 'code'
        body = lines[start + 1:end]
        if body and not body[-1]:
            body = body[:-1]                    # the empty line between cells
        res.append((kind, from_lines(kind, body), max(start, 0), end - 1))
    return res


def read_notebook(data):
    """The notebook as JSON, or None when the IDE should show the file as it is."""
    if not data.strip():
        return {'cells': [], 'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}}, 'nbformat': 4, 'nbformat_minor': 5}
    try:
        nb = json.loads(data.decode('utf-8-sig'))
        spec = nb.get('metadata') or {}
        lang = (spec.get('kernelspec') or {}).get('language') or (spec.get('language_info') or {}).get('name') or 'python'
        if nb.get('nbformat') != 4 or lang.lower() not in ('python', 'python3', 'ipython') or not all(c['cell_type'] in ('code', 'markdown', 'raw') for c in nb['cells']):
            return None
        return nb
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def notebook_text(nb):
    lines = []
    for c in nb['cells']:
        kind = c['cell_type']
        lines += ['# %%' + ('' if kind == 'code' else ' [%s]' % kind)] + to_lines(kind, joined(c.get('source'))) + ['']
    return '\n'.join(lines or ['# %%', '', ''])


def shown_text(path, data, text):
    """What the editor shows for these bytes: cells for notebooks, otherwise the text."""
    nb = read_notebook(data) if path.lower().endswith('.ipynb') else None
    return notebook_text(nb) if nb else text


def file_text(path, data=None):
    """The text of a file that is not open, as the editor would show it; raises OSError."""
    if data is None:
        with open(path, 'rb') as f:
            data = f.read()
    return shown_text(path, data, textfile.parse(data)[0])


def rewrite(path, text):
    """textfile.rewrite for a text from file_text."""
    b = Buffer.load(path)
    if not isinstance(b, NotebookBuffer):
        textfile.rewrite(path, text)
        return
    b.set_text(text)
    b.save()


class NotebookBuffer(Buffer):
    md_preview = True                           # the results are beside the cells

    def __init__(self, path, nb, raw):
        self.nb, self.synced, self.seen = nb, None, {}
        self.style(raw)
        super().__init__(path, notebook_text(nb), raw=raw)

    def style(self, raw):
        m = re.search(rb'\n([ \t]+)"', raw)
        self.json_indent = (m.group(1).decode() if m else ' ')
        self.json_end = '\n' if not raw or raw.endswith(b'\n') else ''
        self.json_ascii = raw.isascii() and b'\\u' in raw

    @property
    def lang(self):
        return 'python'

    @property
    def syntax(self):
        return None

    def decode(self, data):
        nb = read_notebook(data)
        if nb is None:
            raise OSError('not a notebook any more')
        self.nb, self.synced = nb, None
        self.style(data)
        return notebook_text(nb), textfile.Format()

    def encode(self):
        self.cells()
        text = json.dumps(self.nb, indent=self.json_indent, ensure_ascii=self.json_ascii) + self.json_end
        return text.encode('utf-8'), 'utf-8'

    def tidy(self):
        """Text and commands of Jupyter get their "# ", so the file looks the same when it is opened again."""
        super().tidy()
        lines = list(self.lines)
        for kind, _, first, last in parse_cells(lines):
            first += bool(MARK.match(lines[first]))
            for i in range(first, last + 1):
                if lines[i] or kind != 'code' and i < last:
                    lines[i] = to_lines(kind, from_lines(kind, [lines[i]]))[0]
        if lines != self.lines:
            if self.row < len(lines):
                self.col = max(0, self.col + len(lines[self.row]) - len(self.lines[self.row]))
            self.lines = lines
            self.version += 1
            self.hl.invalidate(0)

    def cells(self):
        """[(cell as JSON, first row, last row)]: the text decides, results and settings of the cells stay with them."""
        if self.synced and self.synced[0] == self.version:
            return self.synced[1]
        now = parse_cells(self.lines)
        old = self.nb['cells']
        keys = [(c['cell_type'], joined(c.get('source'))) for c in old]
        new = [(kind, source) for kind, source, _, _ in now]
        self.seen.update(zip(keys, old))
        res = [None] * len(new)
        for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, keys, new, autojunk=False).get_opcodes():
            for i in range(b1, b2):
                j = a1 + i - b1
                if tag == 'equal' or tag == 'replace' and j < a2 and keys[j][0] == new[i][0] and (a2 - a1 == b2 - b1 or i == b1):
                    res[i] = old[j]
        used = {id(c) for c in res if c}
        for i, (kind, source) in enumerate(new):
            c = res[i]
            if c is None:
                c = self.seen.get((kind, source))                   # back again (undo)
                if c is None or id(c) in used:
                    c = {'cell_type': kind, 'metadata': {}, 'source': []}
                    if self.nb.get('nbformat_minor', 0) >= 5:
                        c['id'] = uuid.uuid4().hex[:8]
                    if kind == 'code':
                        c.update(execution_count=None, outputs=[])
                used.add(id(c))
            if joined(c.get('source')) != source:
                c['source'] = source.splitlines(True)
            res[i] = c
        self.nb['cells'] = res
        self.synced = (self.version, [(c, first, last) for c, (_, _, first, last) in zip(res, now)])
        return self.synced[1]

    def cell_at(self, row):
        found = self.cells()
        return next((i for i, (_, first, last) in enumerate(found) if first <= row <= last), len(found) - 1)


# ====================================================================== results
def output_text(out):
    """The lines of a result."""
    kind = out.get('output_type')
    if kind == 'stream':
        text = joined(out.get('text'))
    elif kind == 'error':
        text = '\n'.join(out.get('traceback') or ['%s: %s' % (out.get('ename'), out.get('evalue'))])
    else:
        text = joined((out.get('data') or {}).get('text/plain'))
    return ANSI.sub('', text).rstrip('\n').split('\n')


def picture(out):
    data = (out.get('data') or {}).get('image/png')
    return base64.b64decode(joined(data)) if data else None


def add_output(cell, m):
    outs = cell.setdefault('outputs', [])
    e = m['event']
    if e == 'stream':
        if outs and outs[-1].get('output_type') == 'stream' and outs[-1].get('name') == m['name']:
            text = joined(outs[-1]['text']) + m['text']
            outs[-1]['text'] = text[-200000:].splitlines(True)
        else:
            outs.append({'name': m['name'], 'output_type': 'stream', 'text': m['text'].splitlines(True)})
    elif e == 'error':
        outs.append({'ename': m['ename'], 'evalue': m['evalue'], 'output_type': 'error', 'traceback': m['traceback']})
    else:
        data = {k: v if k == 'image/png' else v.splitlines(True) for k, v in m['data'].items()}
        out = {'data': data, 'metadata': {}, 'output_type': 'execute_result' if e == 'result' else 'display_data'}
        if e == 'result':
            out['execution_count'] = m['n']
        outs.append(out)


class Kernel:
    """The Python behind a notebook."""

    def __init__(self, app, b):
        self.app, self.b = app, b
        self.waiting, self.running = [], None                       # cells
        self.mark = '/tmp/.tidea-%s' % uuid.uuid4().hex[:12]
        folder = os.path.dirname(b.path)
        self.there = bool(app.container or app.remote())
        if self.there:
            debugplace.copy(app, [HELPER])
            cmd = app.place_command(['python3', '-u', debugplace.FOLDER + '/' + os.path.basename(HELPER)], folder, None, self.mark)
        else:
            cmd = [python_exe(), '-u', HELPER]
        self.proc = subprocess.Popen(cmd, cwd=None if self.there else folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=dict(os.environ, PYTHONIOENCODING='utf-8'), **popen_group_kwargs())
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._errors, daemon=True).start()

    @property
    def busy(self):
        return self.running is not None

    def _read(self):
        for raw in self.proc.stdout:
            try:
                m = json.loads(raw.decode('utf-8', 'replace'))
            except ValueError:
                continue
            self.app.post(lambda m=m: self.event(m))
        self.proc.wait()
        self.app.post(self.ended)

    def _errors(self):
        for raw in self.proc.stderr:
            text = raw.decode('utf-8', 'replace')
            self.app.post(lambda text=text: self.running and self.event({'event': 'stream', 'name': 'stderr', 'text': text}))

    def send(self, **kw):
        try:
            self.proc.stdin.write((json.dumps(kw) + '\n').encode())
            self.proc.stdin.flush()
        except OSError:
            pass

    def run(self, cell):
        if cell is self.running or any(c is cell for c in self.waiting):
            return
        self.waiting.append(cell)
        self.next()

    def next(self):
        if self.running is None and self.waiting:
            cell = self.running = self.waiting.pop(0)
            cell['outputs'], cell['execution_count'] = [], None
            self.send(id=1, code=joined(cell.get('source')))

    def event(self, m):
        cell = self.running
        if cell is None:
            return
        if m['event'] == 'done':
            cell['execution_count'], self.running = m['n'], None
            if not m['ok']:
                self.waiting = []
                self.app.status('The cell has failed', error=True)
            elif not self.waiting:
                self.app.status('The cell has run')
            self.next()
        elif m['event'] == 'input':
            self.app.popups.append(Question(m['prompt'], lambda text: self.send(answer=text)))
        else:
            add_output(cell, m)
        self.b.change_id = next(_ids)                # the results are saved with the notebook
        self.b.results = getattr(self.b, 'results', 0) + 1
        self.app.dirty = True

    def ended(self):
        if self.running is not None:
            add_output(self.running, {'event': 'stream', 'name': 'stderr', 'text': 'Python has ended\n'})
            self.b.results = getattr(self.b, 'results', 0) + 1
        self.running, self.waiting = None, []
        if self.app.kernels.get(self.b.uid) is self:
            del self.app.kernels[self.b.uid]
        self.app.dirty = True

    def interrupt(self):
        self.waiting = []
        if self.there:
            subprocess.Popen(self.app.place_command(['sh', '-c', 'kill -INT $(cat %s)' % self.mark], None), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif WINDOWS:
            self.stop()                             # a console program cannot be interrupted alone
        else:
            self.proc.send_signal(signal.SIGINT)

    def stop(self):
        if self.there:
            from .containers import KILL
            subprocess.Popen(self.app.place_command(['sh', '-c', KILL % self.mark], None), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        kill_tree(self.proc, force=True)


class Question(InputDialog):
    """input() in a cell; Esc interrupts it."""

    def __init__(self, prompt, answer):
        self.answer = answer
        super().__init__('The notebook asks', [Field(prompt or '>', '')], lambda vals: answer(vals[0]), width=72)

    def key(self, app, k):
        if k == 'Esc':
            self.answer(None)
        return super().key(app, k)


class NotebookMixin:
    @property
    def kernels(self):
        return self.__dict__.setdefault('_kernels', {})

    def notebook(self):
        b = self.buf
        if isinstance(b, NotebookBuffer):
            return b
        self.status('Open a notebook (.ipynb) first')
        return None

    def action_run(self, debug=False):
        if isinstance(self.buf, NotebookBuffer):
            if debug:
                self.status('Notebooks have no debugger')
            else:
                self.run_cells('one')
            return None
        return super().action_run(debug)

    def action_debug(self):
        if isinstance(self.buf, NotebookBuffer):
            self.action_run(debug=True)
            return None
        return super().action_debug()

    def toggle_breakpoint(self, row=None, b=None):
        if isinstance(b or self.buf, NotebookBuffer):
            self.status('Notebooks have no debugger')
            return None
        return super().toggle_breakpoint(row, b)

    def run_cells(self, which):
        """which: one, next (and go to the next cell), all"""
        b = self.notebook()
        if not b or self.ask_container(lambda: self.run_cells(which)):
            return
        cells = b.cells()
        at = b.cell_at(b.row)
        chosen = [c for c, _, _ in (cells if which == 'all' else cells[at:at + 1]) if c['cell_type'] == 'code' and joined(c.get('source')).strip()]
        if which == 'next':
            if at + 1 == len(cells):
                self.new_cell()
            else:
                b.move_to(cells[at + 1][1] + 1, 0)
                self.follow_caret = True
        if not chosen:
            return
        k = self.kernels.get(b.uid)
        if k is None:
            try:
                k = self.kernels[b.uid] = Kernel(self, b)
            except (OSError, TypeError, debugplace.DebugError) as e:
                self.status('Python did not start: %s' % e, error=True)
                return
        self.status('Running…')
        for c in chosen:
            k.run(c)

    def new_cell(self):
        b = self.notebook()
        if b:
            last = b.cells()[b.cell_at(b.row)][2]
            b.snapshot('edit')
            lines = b.lines[:last + 1]
            if lines[-1]:
                lines.append('')
            row = len(lines) + 1
            b.lines = lines + ['# %%', '', ''] + b.lines[last + 1:]
            b.changed(0)
            b.move_to(row, 0)
            self.follow_caret = True

    def restart_notebook(self):
        b = self.notebook()
        k = b and self.kernels.pop(b.uid, None)
        if k:
            k.stop()
        if b:
            self.status('The next cell starts a new Python: the variables are gone')

    def clear_results(self):
        b = self.notebook()
        if b:
            for c, _, _ in b.cells():
                if c['cell_type'] == 'code':
                    c['outputs'], c['execution_count'] = [], None
            b.change_id = next(_ids)
            b.results = getattr(b, 'results', 0) + 1

    def show_result(self, cell=None):
        """The whole result of a cell; a picture opens as a picture."""
        b = self.notebook()
        if not b:
            return
        cell = cell or b.cells()[b.cell_at(b.row)][0]
        outs = cell.get('outputs') or []
        pictures = [p for p in map(picture, outs) if p]
        if pictures:
            path = os.path.join(self.project.root, 'out', 'notebook', '%s-%s.png' % (os.path.splitext(b.name)[0], cell.get('execution_count') or 0))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            textfile.write_bytes(path, pictures[-1])
            self.open_file(path)
        elif outs:
            self.popups.append(TextViewer('Result', [line for o in outs for line in output_text(o)], width=120))
        else:
            self.status('This cell has no result')

    def action_stop(self):
        b = self.buf
        k = self.kernels.get(b.uid) if b else None
        if k and k.busy:
            k.interrupt()
            self.status('Stopping…')
            return None
        return super().action_stop()

    def stop_notebooks(self, keep=()):
        for uid, k in list(self.kernels.items()):
            if uid not in keep:
                del self.kernels[uid]
                k.stop()

    def stop_services(self):
        self.stop_notebooks()
        return super().stop_services()

    def restart_services(self):
        kernels, self.__dict__['_kernels'] = self.kernels, {}            # new settings do not end the notebooks
        try:
            return super().restart_services()
        finally:
            self.__dict__['_kernels'] = kernels

    def autosave_tick(self):
        if self.kernels:
            self.stop_notebooks({b.uid for b in self.buffers})           # closed tabs
        super().autosave_tick()

    # ================================================================ the results beside the cells
    def toggle_md_preview(self):
        if isinstance(self.buf, NotebookBuffer):
            self.buf.md_preview = not self.buf.md_preview
            return None
        return super().toggle_md_preview()

    def result_rows(self, b, w):
        """[(text, colour, cell)]"""
        key = (b.version, getattr(b, 'results', 0), w)
        if getattr(b, '_results_cache', (None,))[0] != key:
            rows = []
            k = self.kernels.get(b.uid)
            for c, first, _ in b.cells():
                wait = k and (c is k.running or any(c is x for x in k.waiting))
                if c['cell_type'] != 'code' or not (c.get('outputs') or wait or c.get('execution_count')):
                    continue
                title = next((x for x in joined(c.get('source')).split('\n') if x.strip()), '')
                rows.append(('[%s] %s' % ('*' if wait else c.get('execution_count') or ' ', title), 'accent', c))
                for o in c.get('outputs') or []:
                    if picture(o):
                        rows.append(('▣ Picture — click opens it', 'method_decl', c))
                        continue
                    lines = output_text(o)
                    colour = 'red' if o.get('output_type') == 'error' else 'yellow' if o.get('name') == 'stderr' else 'fg'
                    for line in lines[:60] if o.get('output_type') != 'error' else lines[-30:]:
                        line = line.expandtabs(4)
                        rows += [(line[i:i + w], colour, c) for i in range(0, max(1, min(len(line), w * 4)), w)]
                    if len(lines) > 60 and o.get('output_type') != 'error':
                        rows.append(('… %d lines more: click shows them' % (len(lines) - 60), 'dim', c))
                rows.append(('', 'fg', c))
            b._results_cache = (key, rows)
        return b._results_cache[1]

    def draw_md_preview(self, rect, b):
        if not isinstance(b, NotebookBuffer):
            return super().draw_md_preview(rect, b)
        t = self.theme
        y0, x0, h, w = rect
        self.put(y0, x0, ' ' * w, t.attr('fg', 'tab_bg'))
        self.put(y0, x0 + 1, clip('≡ Results — F5 runs the cell', w - 2), t.attr('bright', 'tab_bg', 'b'))
        rows = self.result_rows(b, max(10, w - 3))
        cells = b.cells()
        at = b.cell_at(b.row)
        above = {id(c) for c, _, _ in cells[:at]}
        start = next((i for i, r in enumerate(rows) if id(r[2]) not in above), len(rows))
        start = max(0, min(start, len(rows) - (h - 1)))
        for i in range(h - 1):
            text, colour, cell = rows[start + i] if start + i < len(rows) else ('', 'fg', None)
            here = cell is not None and cell is cells[at][0]
            self.put(y0 + 1 + i, x0, ' ' * w, t.attr('fg', 'panel_bg'))
            if here:
                self.put(y0 + 1 + i, x0, '▎', t.attr('accent', 'panel_bg'))
            self.put(y0 + 1 + i, x0 + 2, text, t.attr(colour, 'panel_bg', 'b' if colour == 'accent' else ''), w=w - 3)
            if cell is not None:
                self.click.append((y0 + 1 + i, x0, x0 + w, lambda c=cell: self.show_result(c)))
        return None

    def menus_base(self):
        menus = super().menus_base()
        if isinstance(self.buf, NotebookBuffer):
            for title, items in menus:
                if title == 'Run':
                    items[0:0] = [('Run Cell', 'F5', lambda: self.run_cells('one')), ('Run Cell and Go On', 'Shift+Enter', lambda: self.run_cells('next')),
                                  ('Run All Cells', '', lambda: self.run_cells('all')), ('New Cell', '', self.new_cell), ('Show Result', '', self.show_result),
                                  ('Clear Results', '', self.clear_results), ('Restart Python', '', self.restart_notebook), None]
        return menus

    def extra_keys(self):
        keys = super().extra_keys()
        if isinstance(self.buf, NotebookBuffer):
            keys['S-Enter'] = lambda: self.run_cells('next')
        return keys
