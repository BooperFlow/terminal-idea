"""Runs the cells of a notebook for Terminal IDEA (under the user's python3; stdlib only).

JSON lines: {"id", "code"} on stdin -> events {"event": "stream"|"result"|"display"|"error"|"input"|"done", "id", …} on stdout.
"""
import ast
import base64
import builtins
import importlib.machinery
import io
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import traceback

IN, OUT = os.fdopen(os.dup(0), encoding='utf-8'), os.fdopen(os.dup(1), 'w', encoding='utf-8')
NAMES = {'__name__': '__main__', '__builtins__': builtins, 'In': [''], 'Out': {}}
now = {'id': None, 'n': 0}


SEND_LOCK = threading.Lock()


def _clear_bdb_breakpoints():
    """bdb.Breakpoint.clearBreakpoints(), which Python 3.9 and older do not have."""
    import bdb
    clear = getattr(bdb.Breakpoint, 'clearBreakpoints', None)
    if clear is not None:
        clear()
    else:
        bdb.Breakpoint.next, bdb.Breakpoint.bplist, bdb.Breakpoint.bpbynumber = 1, {}, [None]


def send(event, **kw):
    line = json.dumps(dict(kw, event=event, id=now['id']), default=str) + '\n'
    with SEND_LOCK:                     # the reader thread answers questions about variables too
        OUT.write(line)
        OUT.flush()


class Stream(io.TextIOBase):
    encoding = 'utf-8'

    def __init__(self, name):
        self.name = name

    def writable(self):
        return True

    def write(self, text):
        if text:
            send('stream', name=self.name, text=str(text))
        return len(text)


MESSAGES = None      # lines of the IDE, read by a thread: a cell can be interrupted while it runs, also on Windows


def read_messages():
    import _thread
    for line in IN:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get('interrupt'):
            _thread.interrupt_main()                # KeyboardInterrupt in the cell, as Ctrl+C would
        elif m.get('inspect'):
            inspect(m)                              # answered at once, also while a cell runs
        else:
            MESSAGES.put(m)
    MESSAGES.put(None)


def next_message():
    while True:
        try:
            return MESSAGES.get(timeout=0.2)        # a timeout: the wait can be interrupted
        except queue.Empty:
            continue


HIDDEN = {'In', 'Out', 'display', 'exit', 'quit', 'get_ipython'}


def is_table(v):
    t = type(v)
    mod = t.__module__ or ''
    if mod.startswith('pandas') and t.__name__ in ('DataFrame', 'Series'):
        return True
    if mod.startswith('polars') and t.__name__ == 'DataFrame':
        return True
    if mod.startswith('numpy') and t.__name__ == 'ndarray':
        return getattr(v, 'ndim', 0) in (1, 2)
    return isinstance(v, list) and len(v) > 0 and all(isinstance(r, (dict, list, tuple)) for r in v[:50])


def summary(v):
    """The size of a value: 1000 × 3, 12 items…"""
    shape = getattr(v, 'shape', None)
    if isinstance(shape, tuple) and shape and all(isinstance(n, int) for n in shape):
        return ' × '.join(str(n) for n in shape)
    if isinstance(v, (str, bytes, list, tuple, dict, set, frozenset)):
        return '%d items' % len(v) if not isinstance(v, (str, bytes)) else '%d chars' % len(v)
    return ''


def short_repr(v):
    import reprlib
    if is_table(v) and not isinstance(v, list):
        cols = getattr(v, 'columns', None)
        return 'columns: ' + ', '.join(str(c) for c in list(cols)[:12]) if cols is not None else ''
    r = reprlib.Repr()
    r.maxstring, r.maxother, r.maxlist, r.maxdict = 80, 80, 8, 6
    try:
        return r.repr(v).replace('\n', ' ')[:160]
    except Exception as e:  # noqa: BLE001 - a broken __repr__
        return '<%s>' % type(e).__name__


def variables():
    import types
    rows = []
    for name, v in list(NAMES.items()):
        if name.startswith('_') or name in HIDDEN or isinstance(v, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type)):
            continue
        rows.append([name, type(v).__name__, summary(v), short_repr(v), is_table(v)])
    return sorted(rows, key=lambda r: r[0].lower())


TABLE_CACHE = {}


def table_rows(v):
    """-> (columns, rows as lists, labels of the rows) of any table."""
    t = type(v)
    mod = t.__module__ or ''
    if mod.startswith('polars'):
        v = v.to_pandas()
        mod = 'pandas'
        t = type(v)
    if mod.startswith('pandas'):
        if t.__name__ == 'Series':
            v = v.to_frame()
        cols = [str(c) for c in v.columns]
        return cols, v.values.tolist(), [str(i) for i in v.index]
    if mod.startswith('numpy'):
        data = v.tolist()
        if v.ndim == 1:
            data = [[x] for x in data]
        return [str(i) for i in range(len(data[0]) if data else 0)], data, [str(i) for i in range(len(data))]
    if v and isinstance(v[0], dict):
        cols = []
        for r in v[:1000]:
            for k in r:
                if k not in cols:
                    cols.append(k)
        return [str(c) for c in cols], [[r.get(c) for c in cols] if isinstance(r, dict) else list(r) for r in v], [str(i) for i in range(len(v))]
    width = max(len(r) for r in v)
    return [str(i) for i in range(width)], [list(r) + [None] * (width - len(r)) for r in v], [str(i) for i in range(len(v))]


def sort_key(x):
    """Numbers before text, missing values last."""
    if x is None or x != x:                     # None and NaN
        return (2, 0, '')
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return (0, x, '')
    return (1, 0, str(x))


def table_page(m):
    name = m['name']
    v = NAMES.get(name)
    if v is None or not is_table(v):
        return {'error': '%s is not a table' % name}
    key = (name, id(v), m.get('sort'), bool(m.get('desc')), m.get('filter') or '')
    view = TABLE_CACHE.get('view') if TABLE_CACHE.get('key') == key else None
    if view is None:
        cols, rows, labels = table_rows(v)
        order = list(range(len(rows)))
        text = (m.get('filter') or '').strip().lower()
        if text:
            col, _, want = text.partition('=')
            if want and col.strip() in [c.lower() for c in cols]:      # column=value
                ci = [c.lower() for c in cols].index(col.strip())
                order = [i for i in order if str(rows[i][ci]).lower() == want.strip()]
            else:
                order = [i for i in order if text in labels[i].lower() or any(text in str(x).lower() for x in rows[i])]
        s = m.get('sort')
        if s is not None and 0 <= s < len(cols):
            order.sort(key=lambda i: sort_key(rows[i][s]), reverse=bool(m.get('desc')))
        view = (cols, rows, labels, order)
        TABLE_CACHE.update(key=key, view=view)
    cols, rows, labels, order = view
    start, count = max(0, int(m.get('start', 0))), max(1, min(500, int(m.get('count', 50))))
    page = [[labels[i]] + ['' if x is None else str(x)[:80] for x in rows[i]] for i in order[start:start + count]]
    return {'columns': cols, 'rows': page, 'start': start, 'shown': len(order), 'total': len(rows)}


def inspect(m):
    q = m.get('q')
    try:
        if m['inspect'] == 'vars':
            send('vars', q=q, rows=variables())
        else:
            send('table', q=q, **table_page(m))
    except Exception as e:  # noqa: BLE001 - told to the IDE
        send('table', q=q, error='%s: %s' % (type(e).__name__, e))


def ask(prompt=''):
    send('input', prompt=str(prompt))
    m = next_message()
    if m is None:
        raise EOFError
    answer = m.get('answer')
    if answer is None:
        raise KeyboardInterrupt
    send('stream', name='stdout', text='%s%s\n' % (prompt, answer))
    return answer


def data_of(value):
    """What a value looks like, as in Jupyter: {mime type: data}"""
    res = {'text/plain': repr(value)}
    for method, mime in (('_repr_html_', 'text/html'), ('_repr_png_', 'image/png')):
        try:
            got = getattr(value, method)() if not isinstance(value, type) else None
        except Exception:  # noqa: BLE001 - the text is enough
            got = None
        if isinstance(got, bytes):
            got = base64.b64encode(got).decode()
        if isinstance(got, str):
            res[mime] = got
    return res


def display(*values, **_):
    for v in values:
        send('display', data=data_of(v))


def figures():
    """Pictures of matplotlib belong to the cell that has drawn them."""
    plt = sys.modules.get('matplotlib.pyplot')
    for n in plt.get_fignums() if plt else ():
        f, b = plt.figure(n), io.BytesIO()
        f.savefig(b, format='png', bbox_inches='tight')
        send('display', data={'text/plain': repr(f), 'image/png': base64.b64encode(b.getvalue()).decode()})
        plt.close(f)


class Backend:
    """The module tidea_matplotlib: draws with Agg, and show() puts the pictures under the cell."""

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        return importlib.machinery.ModuleSpec(name, cls) if name == 'tidea_matplotlib' else None

    @staticmethod
    def create_module(spec):
        return None

    @staticmethod
    def exec_module(module):
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        os.environ.pop('MPLBACKEND', None)              # programs started by the cells have no such module
        module.FigureCanvas, module.show = FigureCanvasAgg, lambda *a, **k: figures()


def shell(line):
    p = subprocess.Popen(line, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         env={k: v for k, v in os.environ.items() if k != 'MPLBACKEND'})
    for raw in p.stdout:
        sys.stdout.write(raw.decode('utf-8', 'replace').replace('\r\n', '\n'))
    p.wait()


def magic(line):
    """%pip, %cd… : the few that people use in scripts."""
    name, _, rest = line.lstrip('%').partition(' ')
    if name == 'pip':
        shell('%s -m pip %s' % (shlex.quote(sys.executable), rest))
    elif name == 'cd':
        os.chdir(os.path.expanduser(rest.strip() or '~'))
    elif name == 'pwd':
        print(os.getcwd())
    elif name == 'time':
        t = time.time()
        run(rest)
        print('Wall time: %.3f s' % (time.time() - t))
    elif name not in ('matplotlib', 'load_ext', 'autoreload', 'config'):
        raise ValueError('%%%s needs Jupyter: the IDE does not know this command' % name)


def translate(code):
    """Lines with ! and % become calls; only where a statement can begin."""
    lines = code.split('\n')
    if lines[0].startswith('%%'):
        name, rest = lines[0][2:].partition(' ')[0], '\n'.join(lines[1:])
        if name == 'time':
            return '__tidea_magic__(%r)' % ('%time ' + rest)
        if name in ('bash', 'sh'):
            return '__tidea_shell__(%r)' % rest
        raise ValueError('%%%%%s needs Jupyter: the IDE does not know this command' % name)
    try:
        ast.parse(code)
        return code
    except SyntaxError:
        pass
    res = []
    for line in lines:
        m = re.match(r'(\s*)([!%])(?=[A-Za-z./~])(.*)', line)
        res.append('%s__tidea_%s__(%r)' % (m.group(1), 'shell' if m.group(2) == '!' else 'magic', m.group(3)) if m else line)
    return '\n'.join(res)


def run(code, name='<cell>'):
    """Like a module, but the value of the last expression is returned."""
    tree = ast.parse(code, name)
    last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) and not code.rstrip().endswith(';') else None
    exec(compile(tree, name, 'exec'), NAMES)
    return eval(compile(ast.Expression(last.value), name, 'eval'), NAMES) if last else None


def run_debug(code, m):
    """The cell under the debugger of the IDE: its lines are those of the notebook, so breakpoints and steps are shown there."""
    import importlib.util
    import linecache
    import socket
    path, first, text = m['path'], int(m['first']), m['text']
    spec = importlib.util.spec_from_file_location('tidea_pydebug', m['helper'])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _clear_bdb_breakpoints()                        # bdb keeps them for every debugger of the process
    sock = socket.create_connection(('127.0.0.1', int(m['debug'])), timeout=30)
    sock.settimeout(None)
    dbg = mod.Debugger(sock.makefile('r', encoding='utf-8'), sock.makefile('w', encoding='utf-8'))
    lines = [line + '\n' for line in text.split('\n')]
    for name in {path, os.path.normcase(os.path.abspath(path))}:        # bdb looks it up as it spells paths (lower case on Windows)
        linecache.cache[name] = (len(text), None, lines, name)              # the notebook as the editor shows it
    tree = ast.parse(code, path)
    ast.increment_lineno(tree, first - 1)
    last = tree.body and isinstance(tree.body[-1], ast.Expr) and not code.rstrip().endswith(';')
    if last:
        e = tree.body.pop()
        tree.body.append(ast.copy_location(ast.Assign(targets=[ast.Name('__tidea_last__', ast.Store())], value=e.value), e))
        ast.fix_missing_locations(tree)
    dbg.send({'event': 'started'})
    dbg.started.wait(30)
    try:
        dbg.run(compile(tree, path, 'exec'), NAMES)
        if getattr(dbg, 'stopped_by_ide', False):
            sys.stdout.write('(stopped in the debugger)\n')
    finally:
        dbg.clear_all_breaks()
        _clear_bdb_breakpoints()
        sys.settrace(None)
        threading.settrace(None)
        try:
            dbg.send({'event': 'terminated', 'code': 0})
        except (OSError, ValueError):
            pass
        sock.close()
    return NAMES.pop('__tidea_last__', None) if last else None


def cell(code, debug=None):
    now['n'] += 1
    n, name = now['n'], '<cell %d>' % now['n']
    NAMES['In'].append(code)
    import linecache
    ok = True
    try:
        code = translate(code)
        linecache.cache[name] = (len(code), None, code.splitlines(True), name)
        value = run(code, name) if debug is None else run_debug(code, debug)
        if value is not None:
            NAMES['_'] = NAMES['Out'][n] = value
            send('result', data=data_of(value), n=n)
        figures()
    except (Exception, KeyboardInterrupt, SystemExit) as e:  # noqa: BLE001 - the cell has failed, not the notebook
        ok = False
        tb = e.__traceback__
        while tb and tb.tb_frame.f_code.co_filename == __file__:
            tb = tb.tb_next
        send('error', ename=type(e).__name__, evalue=str(e), traceback=''.join(traceback.format_exception(type(e), e, tb)).rstrip().split('\n'))
    return ok, n


def main():
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)                       # what C code prints must not disturb the messages
    sys.stdout, sys.stderr = Stream('stdout'), Stream('stderr')
    builtins.input = ask
    NAMES.update(display=display, __tidea_magic__=magic, __tidea_shell__=shell)
    sys.meta_path.append(Backend)
    os.environ['MPLBACKEND'] = 'module://tidea_matplotlib'
    sys.path[0] = ''
    global MESSAGES
    MESSAGES = queue.Queue()
    threading.Thread(target=read_messages, daemon=True).start()
    while True:
        try:
            m = next_message()
            if m is None:
                return
            if 'code' not in m:
                continue
            now['id'] = m['id']
            ok, n = cell(m['code'], m if m.get('debug') else None)
            send('done', ok=ok, n=n)
        except KeyboardInterrupt:       # between two cells
            continue


if __name__ == '__main__':
    main()
