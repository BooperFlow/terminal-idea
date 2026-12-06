"""Editor tests: Notebooks, SQL and databases."""
from common import (Buffer, Dir, check, dying_kernel_test, fake_kernel_test, ipykernel_test, json, keys, make_app, os, pump,
                    r_kernel_test, random, screen_text, shutil, subprocess, sys, typed)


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


def running(pid):
    """True when the process runs (a killed one that nobody has waited for yet, a zombie, does not); it is killed then."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    r = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
    if r.stdout.strip().startswith('Z') or not r.stdout.strip():
        return False
    try:
        os.kill(pid, 9)
    except OSError:
        pass
    return True


def kernel_exit_tests():
    """A Jupyter kernel that does not answer is not left running when the IDE ends, and its connection files go."""
    if os.name == 'nt':
        print('  skip  kernels left running: the stand-in uses signals of POSIX')
        return
    import glob
    import tempfile
    import time
    d = Dir()
    # the first start ends at once (the IDE starts it again, with a new connection file), the second does not answer
    d.write('k.py', b'import os, signal, sys, time\nif not os.path.exists(sys.argv[1] + ".once"):\n    open(sys.argv[1] + ".once", "w").close()\n'
                    b'    sys.exit(1)\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n'
                    b'open(sys.argv[1], "w").write(str(os.getpid()))\ntime.sleep(600)\n')
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), 'tidea-kernel-*.json')))
    script = ('import sys, time\nsys.path.insert(0, %r)\nfrom tidea.jupyter import JupyterKernel\n'
              'spec = {"name": "deaf", "dir": %r, "argv": [sys.executable, %r, %r]}\n'
              'k = JupyterKernel(None, None, spec, %r, lambda m: None, lambda: None)\n'
              'import os\nend = time.time() + 30\nwhile not os.path.exists(%r) and time.time() < end:\n    time.sleep(0.1)\n'
              'time.sleep(0.3)\nk.stop(wait=True)\n'
              % (root, d.root, d.path('k.py'), d.path('pid'), d.root, d.path('pid')))
    subprocess.run([sys.executable, '-c', script], timeout=60, capture_output=True)
    pid = int(d.read('pid') or b'0')
    alive = running(pid)
    check('kernels: one that does not answer is not left running when the IDE ends', pid and not alive, pid)
    left = set(glob.glob(os.path.join(tempfile.gettempdir(), 'tidea-kernel-*.json'))) - before
    check('kernels: no connection file of it is left, also of a start before', not left, sorted(left))
    # stopped at once, while the first start is ending: the IDE must not start it again after it was stopped
    os.remove(d.path('pid'))
    os.remove(d.path('pid.once'))
    script2 = script.replace('import os\nend = time.time() + 30', 'k.stop(wait=True)\nimport os\nend = time.time() + 3')
    subprocess.run([sys.executable, '-c', script2], timeout=60, capture_output=True)
    time.sleep(1)
    pid = int(d.read('pid') or b'0') if os.path.exists(d.path('pid')) else 0
    check('kernels: stopped while it starts again, none is left', not running(pid), pid)
