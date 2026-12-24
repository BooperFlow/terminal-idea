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
from .debugger import DebugError, PythonBackend
from .languages import python_exe
from .osdep import WINDOWS, kill_tree, popen_group_kwargs
from .util import clip
from .widgets import Field, InputDialog, ListItem, ListPopup, TextViewer

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nbkernel_helper.py')
MARK = re.compile(r'# %%(?: \[(markdown|raw)\])?\s*$')          # of Python; mark_re() for the others
MAGIC = re.compile(r'(\s*)((?:%{1,2}[A-Za-z]|!\S).*)$')
HIDDEN = re.compile(r'(\s*)# (\\*)((?:%{1,2}[A-Za-z]|!\S).*)$')
ANSI = re.compile(r'\x1b\[[\d;]*[A-Za-z]')


# ====================================================================== cells <-> text
# the text of other languages marks cells with their own comment: "// %%" in Kotlin, "-- %%" in SQL…
PREFIXES = {'python': '#', 'r': '#', 'julia': '#', 'ruby': '#', 'bash': '#', 'sh': '#', 'perl': '#', 'powershell': '#', 'nim': '#', 'elixir': '#',
            'kotlin': '//', 'scala': '//', 'java': '//', 'javascript': '//', 'typescript': '//', 'c++': '//', 'cpp': '//', 'c': '//', 'go': '//',
            'rust': '//', 'csharp': '//', 'c#': '//', 'f#': '//', 'swift': '//', 'dart': '//', 'groovy': '//', 'sql': '--', 'lua': '--', 'haskell': '--',
            'matlab': '%', 'octave': '%', 'erlang': '%', 'prolog': '%', 'scheme': ';', 'clojure': ';', 'racket': ';', 'common-lisp': ';'}
_MARKS = {}


def prefix_of(lang):
    return PREFIXES.get((lang or 'python').lower(), '#')


def mark_re(p='#'):
    if p not in _MARKS:
        _MARKS[p] = re.compile(re.escape(p) + r' %%(?: \[(markdown|raw)\])?\s*$')
    return _MARKS[p]


def joined(x):
    return ''.join(x) if isinstance(x, list) else str(x or '')


def to_lines(kind, source, p='#'):
    if kind != 'code':
        return [p + ' ' + line if line else p for line in source.split('\n')]
    res = []
    for line in source.split('\n'):
        if p == '#':                                # the commands of IPython are written as comments in Python
            m = HIDDEN.match(line)
            if m:                                   # a comment that looks like a hidden command
                line = '%s# \\%s%s' % m.groups()
            elif MAGIC.match(line):                 # commands of Jupyter are no Python
                line = re.sub(r'^(\s*)', r'\1# ', line, count=1)
        res.append(re.sub(r'^%s (\\*)%%%%(?=\s*$| \[)' % re.escape(p), lambda m: '%s \\%s%%%%' % (p, m.group(1)), line))
    return res


def from_lines(kind, lines, p='#'):
    if kind != 'code':
        return '\n'.join(re.sub(r'^%s ?' % re.escape(p), '', line, count=1) for line in lines)
    res = []
    for line in lines:
        if p == '#':
            m = HIDDEN.match(line)
            if m:
                line = '%s# %s%s' % (m.group(1), m.group(2)[1:], m.group(3)) if m.group(2) else m.group(1) + m.group(3)
        res.append(re.sub(r'^%s \\(\\*)%%%%(?=\s*$| \[)' % re.escape(p), lambda m: '%s %s%%%%' % (p, m.group(1)), line))
    return '\n'.join(res)


def parse_cells(lines, p='#'):
    """-> [(kind, source, first row, last row)]; text before the first mark is a cell too."""
    mark = mark_re(p)
    head = p + ' %%'
    starts = [i for i, line in enumerate(lines) if line.startswith(head) and mark.match(line)]
    if not starts or any(line.strip() for line in lines[:starts[0]]):
        starts.insert(0, -1)
    res = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(lines)
        kind = (mark.match(lines[start]).group(1) if start >= 0 else None) or 'code'
        body = lines[start + 1:end]
        if body and not body[-1]:
            body = body[:-1]                    # the empty line between cells
        res.append((kind, from_lines(kind, body, p), max(start, 0), end - 1))
    return res


def read_notebook(data):
    """The notebook as JSON, or None when the IDE should show the file as it is."""
    if not data.strip():
        return {'cells': [], 'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}}, 'nbformat': 4, 'nbformat_minor': 5}
    try:
        nb = json.loads(data.decode('utf-8-sig'))
        return nb if nb.get('nbformat') == 4 and _is_dict(nb.get('metadata')) and all(map(_good_cell, nb['cells'])) else None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _is_dict(x):
    return x is None or isinstance(x, dict)


def _is_text(x):
    return x is None or isinstance(x, str) or isinstance(x, list) and all(isinstance(line, str) for line in x)


def _good_cell(c):
    """Is everything the IDE reads of a cell of the kind the format of notebooks says?"""
    if c['cell_type'] not in ('code', 'markdown', 'raw') or not _is_text(c.get('source')) or not _is_dict(c.get('metadata')):
        return False
    if c['cell_type'] != 'code':
        return True
    for out in c.get('outputs', []):
        data = out.get('data')
        if not _is_dict(data) or not all(_is_text((data or {}).get(k)) for k in ('text/plain', 'text/html', 'image/png')) or not (
                _is_text(out.get('text')) and _is_text(out.get('traceback'))):
            return False
    return True


def notebook_lang(nb):
    """The language of a notebook: python, r, julia, kotlin…"""
    meta = nb.get('metadata') or {}
    names = [part.get(key) for part, key in ((meta.get('kernelspec'), 'language'), (meta.get('language_info'), 'name')) if isinstance(part, dict)]
    lang = next((n for n in names if n and isinstance(n, str)), 'python').lower()
    return 'python' if lang in ('python3', 'ipython', 'ipython3') else lang


def notebook_text(nb):
    p = prefix_of(notebook_lang(nb))
    lines = []
    for c in nb['cells']:
        kind = c['cell_type']
        lines += [p + ' %%' + ('' if kind == 'code' else ' [%s]' % kind)] + to_lines(kind, joined(c.get('source')), p) + ['']
    return '\n'.join(lines or [p + ' %%', '', ''])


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

    @property
    def language(self):
        return notebook_lang(self.nb)

    @property
    def prefix(self):
        return prefix_of(self.language)

    @property
    def comment_prefix(self):
        return self.prefix

    def style(self, raw):
        m = re.search(rb'\n([ \t]+)"', raw)
        self.json_indent = (m.group(1).decode() if m else ' ')
        self.json_end = '\n' if not raw or raw.endswith(b'\n') else ''
        self.json_ascii = raw.isascii() and b'\\u' in raw

    @property
    def lang(self):
        return 'python' if self.language == 'python' else None     # the checks of the IDE are for Python only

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
        try:
            return text.encode('utf-8'), 'utf-8'
        except UnicodeEncodeError:              # half of a character, "\\ud83d" in the file: only JSON can hold it
            return (json.dumps(self.nb, indent=self.json_indent) + self.json_end).encode('ascii'), 'utf-8'

    def tidy(self):
        """Text and commands of Jupyter get their "# ", so the file looks the same when it is opened again."""
        super().tidy()
        lines = list(self.lines)
        p = self.prefix
        for kind, _, first, last in parse_cells(lines, p):
            first += bool(mark_re(p).match(lines[first]))
            for i in range(first, last + 1):
                if lines[i] or kind != 'code' and i < last:
                    lines[i] = to_lines(kind, from_lines(kind, [lines[i]], p), p)[0]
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
        now = parse_cells(self.lines, self.prefix)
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
    try:
        return base64.b64decode(joined(data)) if data else None
    except ValueError:                          # not base64
        return None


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

    def run(self, cell, debug=None, done=None):
        """debug: how the cell reaches the debugger of the IDE; done() when it has run."""
        if cell is self.running or any(c is cell for c in self.waiting):
            return
        self.extra[id(cell)] = (debug, done)
        self.waiting.append(cell)
        self.next()

    @property
    def extra(self):
        return self.__dict__.setdefault('_extra', {})

    def next(self):
        if self.running is None and self.waiting:
            cell = self.running = self.waiting.pop(0)
            cell['outputs'], cell['execution_count'] = [], None
            debug, _ = self.extra.get(id(cell), (None, None))
            self.send(id=1, code=joined(cell.get('source')), **(debug or {}))

    def event(self, m):
        if m.get('event') in ('vars', 'table'):            # answers about variables, not output of the cell
            if hasattr(self.app, 'kernel_answer'):
                self.app.kernel_answer(self, m)
            return
        cell = self.running
        if cell is None:
            return
        if m['event'] == 'done':
            cell['execution_count'], self.running = m['n'], None
            _, done = self.extra.pop(id(cell), (None, None))
            if done:
                done()
            if hasattr(self.app, 'cell_done'):
                self.app.cell_done(self)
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
        for _, done in list(self.extra.values()):
            if done:
                done()
        self.extra.clear()
        if self.running is not None:
            add_output(self.running, {'event': 'stream', 'name': 'stderr', 'text': '%s has ended\n' % getattr(self, 'name', 'Python')})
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
            self.send(interrupt=True)               # the helper raises KeyboardInterrupt in the cell
            started = self.running

            def check():                            # a cell busy in C code does not notice it: then Python is ended
                import time
                time.sleep(5)
                if self.running is started and started is not None and self.proc.poll() is None:
                    self.app.post(lambda: self.app.status('The cell did not stop: Python is ended, its variables are gone', error=True))
                    self.stop()
            threading.Thread(target=check, daemon=True).start()
        else:
            self.proc.send_signal(signal.SIGINT)

    def stop(self):
        if self.there:
            from .containers import KILL
            subprocess.Popen(self.app.place_command(['sh', '-c', KILL % self.mark], None), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        kill_tree(self.proc, force=True)


class ForeignKernel(Kernel):
    """A kernel of Jupyter (R, Julia, Kotlin…) behind a notebook."""

    def __init__(self, app, b, spec):
        from .jupyter import JupyterKernel
        self.app, self.b, self.spec = app, b, spec
        self.waiting, self.running = [], None
        self.there = False
        self.name = spec.get('display_name') or spec['name']
        self.jk = JupyterKernel(app, b, spec, os.path.dirname(b.path), lambda m: app.post(lambda: self.event(m)), lambda: app.post(self.ended))
        self.proc = self.jk.proc

    def send(self, **kw):
        if 'code' in kw:
            self.jk.execute(kw['code'])
        elif 'answer' in kw:
            self.jk.answer(kw['answer'])
        elif kw.get('interrupt'):
            self.jk.interrupt()

    def interrupt(self):
        self.waiting = []
        self.jk.interrupt()

    def stop(self, wait=False):
        self.jk.stop(wait)

    def ended(self):
        if self.running is not None and not self.jk.stopping:
            said = ''.join(self.jk.output[-8:]).strip()
            if said:                                    # why it has ended, as far as it said
                add_output(self.running, {'event': 'stream', 'name': 'stderr', 'text': said + '\n'})
            self.app.status('%s has ended' % self.name, error=True)
        super().ended()


class CellProgram:
    """A cell under the debugger, as the IDE sees a program: Stop ends the cell, the variables of the notebook stay."""

    def __init__(self, app, console, kernel, backend, on_exit):
        self.app, self.console, self.kernel, self.backend, self.on_exit = app, console, kernel, backend, on_exit
        self.exit_code = None

    @property
    def alive(self):
        return self.exit_code is None

    def finished(self, code):
        if self.exit_code is None:
            self.exit_code = code
            self.app.post(lambda: self.on_exit(self))

    def send(self, text):
        pass

    def close_stdin(self):
        pass

    def stop(self):
        if not self.alive:
            return
        s = self.backend.session
        if s and s.suspended:
            try:
                self.backend._req('stop', timeout=3)
                return
            except Exception:  # noqa: BLE001 - not connected: interrupt it
                pass
        self.kernel.interrupt()


class NotebookDebug(PythonBackend):
    """The debugger of a cell: the notebook's breakpoints are those of its lines."""

    def __init__(self, app, rc, b):
        super().__init__(app, rc)
        self.b = b

    def _event(self, m):
        if m.get('event') == 'terminated':
            return
        if m.get('event') == 'started':
            def boot():
                try:
                    for (path, row), cond in self.app.all_breakpoints('python') + [((self.b.path, r), c) for r, c in sorted(self.app.breakpoints.get(self.b.path, {}).items())]:
                        self._req('bp', path=path, line=row + 1, cond=cond or '')
                    self._req('excbp', on=False, names=[])         # an error in the cell is shown beside it
                    self._req('run')
                except DebugError as ex:
                    self.session.on_error(str(ex))
            threading.Thread(target=boot, daemon=True).start()
            return
        super()._event(m)

    def stop(self):
        if self.program:
            self.program.stop()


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
                self.debug_cell()
            else:
                self.run_cells('one')
            return None
        return super().action_run(debug)

    def kernel_of(self, b):
        k = self.kernels.get(b.uid)
        if k is None:
            try:
                k = self.kernels[b.uid] = self.new_kernel(b)
            except (OSError, TypeError, debugplace.DebugError) as e:
                self.status('The kernel did not start: %s' % e, error=True)
                return None
        return k

    def new_kernel(self, b):
        """Python runs in the IDE's own kernel; other languages (or a Python chosen in Notebook Kernel…) in a kernel of Jupyter."""
        spec = getattr(b, 'jupyter_spec', None)
        if b.language == 'python' and spec is None:
            return Kernel(self, b)
        from .jupyter import INSTALL, spec_for
        spec = spec or spec_for(b.nb.get('metadata'))
        if spec is None:
            raise OSError('no Jupyter kernel for %s is installed: %s' % (b.language, INSTALL.get(b.language, 'install one for Jupyter')))
        return ForeignKernel(self, b, spec)

    def kernel_dialog(self):
        """The kernel of the notebook: the IDE's Python or one that Jupyter has installed."""
        b = self.notebook()
        if not b:
            return
        from .jupyter import kernelspecs
        specs = kernelspecs()
        items = [ListItem('Python (the IDE runs it)', 'no Jupyter needed; the debugger works', None, 'run')]
        items += [ListItem(s.get('display_name') or name, '%s · %s' % (s.get('language') or '?', s['dir']), s, 'run') for name, s in sorted(specs.items())]
        if not specs:
            items.append(ListItem('No kernels of Jupyter are installed', 'R: IRkernel · Julia: IJulia · Kotlin: kotlin-jupyter-kernel', False, 'action'))

        def pick(it):
            if it.value is False:
                return
            spec = it.value
            b.cells()
            meta = b.nb.setdefault('metadata', {})
            if spec is None:
                meta['kernelspec'] = {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}
            else:
                meta['kernelspec'] = {'display_name': spec.get('display_name') or spec['name'], 'language': spec.get('language') or '', 'name': spec['name']}
            meta.setdefault('language_info', {})['name'] = meta['kernelspec']['language']
            b.jupyter_spec = spec
            old = self.kernels.pop(b.uid, None)
            if old:
                old.stop()
            text = notebook_text(b.nb)                 # the marks of cells are comments of the language
            if text != b.text():
                b.snapshot('edit')
                b.lines = text.split('\n')
                b.changed(0)
                b.clamp()
            b.touch()
            self.status('The notebook runs in %s from its next cell' % it.label)
        self.popups.append(ListPopup('Notebook Kernel', items, pick, width=96))

    def debug_cell(self):
        """The cell at the caret under the debugger: breakpoints in the notebook stop it, F8 and F7 step through it."""
        b = self.notebook()
        if not b or self.ask_container(self.debug_cell):
            return
        cells = b.cells()
        c, first, _ = cells[b.cell_at(b.row)]
        if c['cell_type'] != 'code' or not joined(c.get('source')).strip():
            self.status('Put the caret in a cell with code')
            return
        if b.language != 'python' or getattr(b, 'jupyter_spec', None):
            self.status('The debugger works with the IDE\'s own Python kernel (Notebook Kernel…)', error=True)
            return
        k = self.kernel_of(b)
        if k is None:
            return
        if k.there:
            self.status('Cells are debugged in a notebook on this computer, not in a container or on a server', error=True)
            return
        if k.busy:
            self.status('Wait until the cell that runs has ended', error=True)
            return
        if self.debug and self.debug.active:
            self.debug.stop()
        import socket
        from .debugger import DebugSession
        from .javatools import Console
        console = Console()
        self.run_console, self.run_input, self.run_scroll = console, '', 0
        console.write('Debugging a cell of %s; its output is beside the cell\n' % b.name, 'sys')
        backend = NotebookDebug(self, {'name': b.name, 'lang': 'python', 'file': b.path}, b)
        session = self.debug = DebugSession(self, backend)
        session.pane = 'console'
        program = backend.program = self.run_session = CellProgram(self, console, k, backend,
                                                                    lambda p: self.debug is session and session.on_terminated(None))
        srv = socket.socket()
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        srv.settimeout(30)

        def accept():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            finally:
                srv.close()
            conn.settimeout(None)
            backend.wfile = conn.makefile('w', encoding='utf-8')
            backend._read(conn.makefile('r', encoding='utf-8'))
        threading.Thread(target=accept, daemon=True).start()
        source_row = first + (1 if mark_re(b.prefix).match(b.lines[first]) else 0)
        from .debugger import PythonBackend
        k.run(c, debug={'debug': srv.getsockname()[1], 'path': b.path, 'first': source_row + 1, 'text': b.text(), 'helper': PythonBackend.HELPER},
              done=lambda: program.finished(0))
        self.show_bottom('Debug', focus=False)
        self.status('Debugging the cell — F8 step over, F7 step into, F9 resume, Ctrl+F2 stop')

    def action_debug(self):
        if isinstance(self.buf, NotebookBuffer):
            self.action_run(debug=True)
            return None
        return super().action_debug()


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
                k = self.kernels[b.uid] = self.new_kernel(b)
            except (OSError, TypeError, debugplace.DebugError) as e:
                self.status('The kernel did not start: %s' % e, error=True)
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
            b.lines = lines + [b.prefix + ' %%', '', ''] + b.lines[last + 1:]
            b.changed(0)
            b.move_to(row, 0)
            self.follow_caret = True

    def restart_notebook(self):
        b = self.notebook()
        k = b and self.kernels.pop(b.uid, None)
        if k:
            k.stop()
        if b:
            self.status('The next cell starts a new kernel: the variables are gone')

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

    def export_html(self):
        """The notebook with its results as one HTML page next to it."""
        b = self.notebook()
        if not b:
            return
        from .nbhtml import page
        b.cells()
        path = os.path.splitext(b.path)[0] + '.html'
        try:
            textfile.write_bytes(path, page(b.nb, os.path.splitext(b.name)[0]).encode('utf-8'))
        except OSError as e:
            self.status('Not saved: %s' % e, error=True)
            return
        self.status('Saved %s: it opens in a browser' % os.path.basename(path))
        if hasattr(self, 'refresh_tree'):
            self.refresh_tree()

    def action_stop(self):
        if self.debug and self.debug.active and isinstance(self.debug.backend, NotebookDebug):
            self.debug.stop()
            return None
        b = self.buf
        k = self.kernels.get(b.uid) if b else None
        if k and k.busy:
            k.interrupt()
            self.status('Stopping…')
            return None
        return super().action_stop()

    def stop_notebooks(self, keep=(), wait=False):
        for uid, k in list(self.kernels.items()):
            if uid not in keep:
                del self.kernels[uid]
                k.stop(wait) if isinstance(k, ForeignKernel) else k.stop()

    def on_stop_services(self):
        self.stop_notebooks(wait=True)             # the IDE ends: no kernel is left running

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

    def add_menus(self, menus):
        if isinstance(self.buf, NotebookBuffer):
            for title, items in menus:
                if title == 'Run':
                    items[0:0] = [('Run Cell', 'F5', lambda: self.run_cells('one')), ('Run Cell and Go On', 'Shift+Enter', lambda: self.run_cells('next')),
                                  ('Run All Cells', '', lambda: self.run_cells('all')), ('New Cell', '', self.new_cell), ('Show Result', '', self.show_result),
                                  ('Clear Results', '', self.clear_results), ('Restart Python' if self.buf.language == 'python' and not getattr(self.buf, 'jupyter_spec', None) else 'Restart Kernel', '', self.restart_notebook),
                                  ('Export to HTML', '', self.export_html), ('Notebook Kernel…', '', self.kernel_dialog), None]

    def extra_keys(self):
        keys = super().extra_keys()
        if isinstance(self.buf, NotebookBuffer):
            keys['S-Enter'] = lambda: self.run_cells('next')
        return keys
