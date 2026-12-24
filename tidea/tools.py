"""Tool windows and integrations: HTTP client (.http files), databases (SQLite, PostgreSQL via psql),
Maven/Gradle tasks and libraries from Maven Central, remote projects over SSH (sshfs)."""
import hashlib
import csv
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import languages, textfile
from .project import CACHE_HOME, load_json, load_json_often, save_json
from .util import clip, rel, swidth
from .widgets import Field, InputDialog, ListItem, ListPopup
from . import errlog

HTTP_METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')
HTTP_LINE = re.compile(r'^\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)(?:\s+HTTP/[\d.]+)?\s*$')


# ====================================================================== HTTP client
def parse_http_file(lines):
    """[(start_row, method, url, headers[list of (k, v)], body)] — requests separated by ### lines."""
    reqs, i, n = [], 0, len(lines)
    while i < n:
        m = HTTP_LINE.match(lines[i])
        if not m:
            i += 1
            continue
        start, method, url = i, m.group(1), m.group(2)
        i += 1
        while i < n and lines[i].lstrip().startswith(('?', '&')) and not lines[i].strip().startswith('###'):
            url += lines[i].strip()
            i += 1
        headers = []
        while i < n and lines[i].strip() and not lines[i].startswith('###'):
            if ':' in lines[i] and not lines[i].lstrip().startswith('#'):
                k, v = lines[i].split(':', 1)
                headers.append((k.strip(), v.strip()))
            i += 1
        body = []
        if i < n and not lines[i].strip():
            i += 1
            while i < n and not lines[i].startswith('###') and not HTTP_LINE.match(lines[i]):
                body.append(lines[i])
                i += 1
        while body and not body[-1].strip():
            body.pop()
        reqs.append((start, method, url, headers, '\n'.join(body)))
    return reqs


def http_env(root, path):
    """{{variables}} from http-client.env.json (first environment, or "dev") next to the file or in the project."""
    for d in (os.path.dirname(path), root):
        p = os.path.join(d, 'http-client.env.json')
        data = load_json(p, None)
        if isinstance(data, dict) and data:
            env = data.get('dev') or next(iter(data.values()))
            private = load_json(os.path.join(d, 'http-client.private.env.json'), {})
            if isinstance(private, dict):
                env = dict(env, **(private.get('dev') or next(iter(private.values()), {}) if private else {}))
            return env if isinstance(env, dict) else {}
    return {}


def substitute(text, env):
    return re.sub(r'\{\{\s*([\w.-]+)\s*\}\}', lambda m: str(env.get(m.group(1), m.group(0))), text)


def do_request(method, url, headers, body, timeout=30):
    """Returns (status, reason, headers, body_text, ms) or raises OSError."""
    data = body.encode('utf-8') if body else None
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in headers:
        req.add_header(k, v)
    if data and not any(k.lower() == 'content-type' for k, _ in headers):
        req.add_header('Content-Type', 'application/json' if body.lstrip().startswith(('{', '[')) else 'text/plain; charset=utf-8')
    if not any(k.lower() == 'user-agent' for k, _ in headers):
        req.add_header('User-Agent', 'TerminalIDEA-HTTP-Client')
    t0 = time.time()
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        status, reason, hdrs, raw = r.status, r.reason, list(r.headers.items()), r.read()
    except urllib.error.HTTPError as e:
        status, reason, hdrs, raw = e.code, e.reason, list(e.headers.items()), e.read()
    ms = int((time.time() - t0) * 1000)
    ctype = dict((k.lower(), v) for k, v in hdrs).get('content-type', '')
    m = re.search(r'charset=([\w-]+)', ctype)
    text = raw.decode(m.group(1) if m else 'utf-8', 'replace')
    if 'json' in ctype or text.lstrip().startswith(('{', '[')):
        try:
            text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            pass
    return status, reason, hdrs, text, ms


# ====================================================================== databases
def sqlite_query(path, sql, limit=500):
    con = sqlite3.connect(path, timeout=5)
    try:
        cur = con.cursor()
        cur.execute(sql)
        if cur.description:
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(limit)
            return cols, [['NULL' if v is None else str(v) for v in r] for r in rows], ''
        con.commit()
        return [], [], '%d row(s) affected' % cur.rowcount
    finally:
        con.close()


def _client(cmd, env=None):
    r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=120, env=dict(os.environ, **(env or {})))
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode('utf-8', 'replace').strip()[-400:] or '%s: %d' % (os.path.basename(cmd[0]), r.returncode))
    return r.stdout.decode('utf-8', 'replace')


def psql_query(dsn, sql, limit=500):
    psql = shutil.which('psql')
    if not psql:
        raise RuntimeError('psql not found: sudo apt install postgresql-client')
    # -w: it must not ask for a password in the middle of the screen
    out = _client([psql, '-d', dsn, '-X', '-w', '--csv', '-P', 'null=NULL', '-v', 'ON_ERROR_STOP=1', '-c', sql], {'PGCONNECT_TIMEOUT': '10'})
    if not out.strip() or re.fullmatch(r'[A-Z][A-Z ]+(?: \d+)*\s*', out):            # "INSERT 0 1"
        return [], [], out.strip() or 'OK'
    rows = list(csv.reader(io.StringIO(out, newline='')))
    return rows[0], rows[1:limit + 1], ''


def mysql_query(url, sql, limit=500):
    """MySQL or MariaDB, with the client of either."""
    exe = shutil.which('mariadb') or shutil.which('mysql')
    if not exe:
        raise RuntimeError('mysql not found: sudo apt install default-mysql-client')
    u = urllib.parse.urlsplit(url)
    cmd = [exe, '--no-auto-rehash', '--connect-timeout=10', '--default-character-set=utf8mb4', '--xml']
    for option, value in (('host', u.hostname), ('port', u.port), ('user', u.username), ('database', u.path.strip('/'))):
        if value:
            cmd.append('--%s=%s' % (option, urllib.parse.unquote(str(value))))
    if re.match(r'\s*(insert|update|delete|replace)\b', sql, re.I):
        sql = sql.rstrip().rstrip(';') + '\n;SELECT ROW_COUNT() AS `rows affected`'
    out = _client(cmd + ['--execute=' + sql], {'MYSQL_PWD': urllib.parse.unquote(u.password)} if u.password else None)
    import xml.etree.ElementTree as ET
    out = re.sub(r'<\?xml.*?\?>|[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', lambda m: '' if m.group()[0] == '<' else '\ufffd', out)
    sets = ET.fromstring('<all>%s</all>' % out).findall('resultset')
    if not sets:
        return [], [], 'OK'
    rows = [[(f.get('name'), 'NULL' if any(k.endswith('}nil') for k in f.attrib) else f.text or '') for f in r] for r in sets[-1].findall('row')]
    if not rows:
        return [], [], '0 rows'
    return [n for n, _ in rows[0]], [[v for _, v in r] for r in rows[:limit]], ''


def db_run(root, db, sql, limit=500):
    """-> (columns, rows, message)"""
    if db['kind'] == 'sqlite':
        return sqlite_query(os.path.join(root, db['path']), sql, limit)
    return (mysql_query if db['kind'] == 'mysql' else psql_query)(db['dsn'], sql, limit)


DB_ERRORS = (sqlite3.Error, RuntimeError, OSError, ValueError, SyntaxError, subprocess.TimeoutExpired)
DB_TABLES = {
    'sqlite': "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name",
    'postgres': "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') ORDER BY 1",
    'mysql': "SELECT table_name AS n, table_type AS t FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY 1"}


def table_lines(cols, rows, maxw=40):
    if not cols:
        return []
    widths = [min(maxw, max([swidth(c)] + [swidth(r[i]) if i < len(r) else 0 for r in rows])) for i, c in enumerate(cols)]
    def fmt(vals):
        return ' │ '.join(clip(v.replace('\n', '⏎'), w).ljust(w + len(clip(v.replace('\n', '⏎'), w)) - swidth(clip(v.replace('\n', '⏎'), w)))
                          for v, w in zip(vals + [''] * (len(cols) - len(vals)), widths))
    return [fmt(cols), '─┼─'.join('─' * w for w in widths)] + [fmt(r) for r in rows]


def sql_statement_at(lines, row):
    """The SQL statement around row (statements end with ';' or are separated by blank lines)."""
    start = row
    while start > 0 and lines[start - 1].strip() and not lines[start - 1].rstrip().endswith(';'):
        start -= 1
    end = row
    while end < len(lines) - 1 and not lines[end].rstrip().endswith(';') and lines[end + 1].strip():
        end += 1
    return '\n'.join(lines[start:end + 1]).strip()


# ====================================================================== Maven Central
def central_search(q, rows=25):
    url = 'https://search.maven.org/solrsearch/select?' + urllib.parse.urlencode({'q': q, 'rows': rows, 'wt': 'json'})
    req = urllib.request.Request(url, headers={'User-Agent': 'TerminalIDEA'})
    with urllib.request.urlopen(req, timeout=20) as r:
        docs = json.loads(r.read().decode('utf-8')).get('response', {}).get('docs', [])
    return [(d.get('g'), d.get('a'), d.get('latestVersion') or d.get('v')) for d in docs if d.get('g') and d.get('a')]


def central_download(g, a, v, dest_dir):
    base = 'https://repo1.maven.org/maven2/%s/%s/%s/%s-%s.jar' % (g.replace('.', '/'), a, v, a, v)
    req = urllib.request.Request(base, headers={'User-Agent': 'TerminalIDEA'})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with urllib.request.urlopen(urllib.request.Request(base + '.sha1', headers={'User-Agent': 'TerminalIDEA'}), timeout=20) as r:
        sha1 = r.read().decode('ascii', 'replace').split()[0].strip().lower()
    if hashlib.sha1(data).hexdigest() != sha1:
        raise RuntimeError('checksum mismatch for %s' % base)
    os.makedirs(dest_dir, exist_ok=True)
    out = os.path.join(dest_dir, '%s-%s.jar' % (a, v))
    with open(out, 'wb') as f:
        f.write(data)
    return out


class ToolsMixin:
    # ================================================================ HTTP client
    def is_http_file(self, b):
        return bool(b and b.path and b.path.lower().endswith(('.http', '.rest')))

    def http_run_rows(self, b):
        return {r: ('http', r) for r, *_ in parse_http_file(b.lines)}

    def run_http_at(self, b, row):
        reqs = parse_http_file(b.lines)
        req = None
        for r in reqs:
            if r[0] <= row:
                req = r
        if req is None and reqs:          # caret on a comment / ### line above the first request
            req = reqs[0]
        if req is None:
            self.status('No request here: write e.g.  GET https://example.com', error=True)
            return
        env = http_env(self.project.root, b.path)
        start, method, url, headers, body = req
        url = substitute(url, env)
        headers = [(k, substitute(v, env)) for k, v in headers]
        body = substitute(body, env)
        if body.startswith('< '):
            p = os.path.join(os.path.dirname(b.path), body[2:].strip())
            try:
                body = open(p, encoding='utf-8').read()
            except OSError as e:
                self.status('Cannot read %s: %s' % (p, e), error=True)
                return
        from .javatools import Console
        con = self.http_console = Console()
        con.write('%s %s\n' % (method, url), 'sys')
        self.http_last = (b.path, row)
        self.show_bottom('HTTP', focus=False)
        self.status('%s %s…' % (method, url))

        def work():
            try:
                status, reason, hdrs, text, ms = do_request(method, url, headers, body)
            except (OSError, ValueError) as e:
                con.write('Request failed: %s\n' % e, 'err')
                self.post(lambda e=str(e): self.status('HTTP: %s' % e, error=True))
                return
            con.write('HTTP %d %s  (%d ms)\n' % (status, reason, ms), 'out' if status < 400 else 'err')
            for k, v in hdrs:
                con.write('%s: %s\n' % (k, v), 'sys')
            con.write('\n' + text + '\n', 'out')
            hist = os.path.join(self.project.cfg_dir, 'http-history')
            try:
                from .project import save_private
                save_private(os.path.join(hist, time.strftime('%Y%m%d-%H%M%S') + '.txt'),
                             ('%s %s\nHTTP %d %s\n\n%s\n' % (method, url, status, reason, text)).encode('utf-8'))
            except OSError:
                pass
            self.post(lambda: self.status('HTTP %d %s in %d ms' % (status, reason, ms), error=status >= 400))
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ databases
    def _db_file(self):
        return os.path.join(self.project.cfg_dir, 'databases.json')

    def databases(self):
        return [d for d in load_json_often(self._db_file(), []) if isinstance(d, dict) and
                all(isinstance(d.get(k), str) for k in ('name', 'kind', 'path' if d.get('kind') == 'sqlite' else 'dsn'))]

    def db_add(self):
        def ok(vals):
            name, kind, target = vals[0].strip(), vals[1], vals[2].strip()
            if not name or not target:
                return 'Name and file / connection string are required'
            if kind == 'SQLite file':
                p = os.path.join(self.project.root, os.path.expanduser(target))
                if not os.path.exists(p):
                    return 'File not found: %s' % target
                entry = {'name': name, 'kind': 'sqlite', 'path': os.path.relpath(p, self.project.root)}
            else:
                mysql = kind.startswith('MySQL')
                if mysql and not re.match(r'(mysql|mariadb)://.', target):
                    return 'Type an address like mysql://user@host/database'
                if not mysql and not shutil.which('psql'):
                    return 'psql not found: sudo apt install postgresql-client'
                if mysql and not (shutil.which('mariadb') or shutil.which('mysql')):
                    return 'mysql not found: sudo apt install default-mysql-client'
                entry = {'name': name, 'kind': 'mysql' if mysql else 'postgres', 'dsn': target}
            dbs = [d for d in self.databases() if d['name'] != name] + [entry]
            os.makedirs(self.project.cfg_dir, exist_ok=True)
            save_json(self._db_file(), dbs)
            self.db_current = name
            self.db_refresh()
            self.show_bottom('Database', focus=True)
        self.popups.append(InputDialog('Add Data Source', [Field('Name:', 'db'), Field('Kind:', choices=['SQLite file', 'PostgreSQL (psql)', 'MySQL or MariaDB']),
                                                           Field('SQLite file or address (postgresql://user@host/db, mysql://…):', '', path=True)],
                                       ok, width=80, hint='Saved in .tidea/databases.json (passwords: use ~/.pgpass or ~/.my.cnf)'))

    def db_get(self, name=None):
        dbs = self.databases()
        name = name or getattr(self, 'db_current', None)
        return next((d for d in dbs if d['name'] == name), dbs[0] if dbs else None)

    def db_query(self, sql, db=None, label=None):
        db = db or self.db_get()
        if not db:
            self.status('No data source: Database tool window → a: add one', error=True)
            self.db_add()
            return
        self.status('Running SQL on %s…' % db['name'])
        root = self.project.root

        def work():
            t0 = time.time()
            try:
                cols, rows, msg = db_run(root, db, sql)
                err = ''
            except DB_ERRORS as e:
                cols, rows, msg, err = [], [], '', str(e) or type(e).__name__
            ms = int((time.time() - t0) * 1000)

            def done():
                head = [([('◇ %s' % db['name'], 'accent', 'b'), ('  %s' % clip(' '.join((label or sql).split()), 90), 'dim', '')], None)]
                if err:
                    self.lists['Database'] = head + [([('✖ ' + err, 'red', '')], None)]
                    self.status('SQL error: %s' % err.splitlines()[0], error=True)
                elif cols:
                    tl = table_lines(cols, rows)
                    self.lists['Database'] = head + [([(tl[0], 'bright', 'b')], None), ([(tl[1], 'border', '')], None)] + \
                        [([(l, 'fg', '')], None) for l in tl[2:]]
                    self.status('%d row%s in %d ms' % (len(rows), '' if len(rows) == 1 else 's', ms))
                else:
                    self.lists['Database'] = head + [([(msg or 'OK', 'green', '')], None)]
                    self.status(msg or 'OK')
                self.list_sel['Database'] = 0
                self.show_bottom('Database', focus=False)
            self.post(done)
        threading.Thread(target=work, daemon=True).start()

    def db_refresh(self):
        db = self.db_get()
        rows = [([('Data sources: ', 'dim', '')] + [((' [%s] ' if d['name'] == (db or {}).get('name') else ' %s ') % d['name'], 'accent', 'b')
                                                   for d in self.databases()] +
                 [('   a: add · d: switch · Enter: open table · F5 in a .sql file runs the statement at the caret', 'dim', '')], None)]
        self.lists['Database'] = rows
        if not db:
            return
        root = self.project.root

        def work():                        # a server may take long to answer
            try:
                found = [([('  ▦ ', 'blue', ''), (t[0], 'fg', ''), ('  ' + t[1].lower(), 'dim', '')], ('dbtable', t[0])) for t in db_run(root, db, DB_TABLES[db['kind']])[1]]
            except DB_ERRORS as e:
                found = [([('✖ %s' % e, 'red', '')], None)]
            if db['kind'] == 'sqlite':
                rows.extend(found)
            else:
                self.post(lambda: self.lists.get('Database') is rows and rows.extend(found))
        if db['kind'] == 'sqlite':
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def database_key(self, k):
        items = self.lists.get('Database', [])
        sel = self.list_sel.get('Database', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'a':
            self.db_add()
        elif k == 'd':
            dbs = self.databases()
            if dbs:
                self.popups.append(ListPopup('Data Source', [ListItem(d['name'], d['kind'], d['name'], 'action') for d in dbs],
                                             lambda it: (setattr(self, 'db_current', it.value), self.db_refresh())))
        elif k in ('r', 'F5'):
            self.db_refresh()
        elif k == 'Enter' and target and target[0] == 'dbtable':
            name = target[1]
            mark = '`' if (self.db_get() or {}).get('kind') == 'mysql' else '"'
            q = mark + name.replace(mark, mark * 2) + mark
            self.db_query('SELECT * FROM %s LIMIT 200' % q, label='SELECT * FROM %s' % q)
        elif k == 'Esc' or k == 'Backspace':
            self.db_refresh()
        else:
            return False
        return True

    def run_sql_at_caret(self):
        b = self.buf
        if not b:
            return
        sql = b.sel_text() if b.sel() else sql_statement_at(b.lines, b.row)
        if not sql.strip():
            self.status('No SQL statement at the caret')
            return
        self.db_query(sql)

    # ================================================================ Maven / Gradle tasks and libraries
    def build_tool_tasks(self):
        from . import buildsys
        root = self.project.root
        tool = buildsys.detect(root)
        if tool not in ('maven', 'gradle'):
            self.status('Not a Maven or Gradle project — File > Add Library from Maven… adds jars to lib/')
            return
        exe = buildsys.tool(tool, root)
        if not exe:
            self.status('%s is not installed' % tool.capitalize(), error=True)
            return
        if tool == 'maven':
            tasks = [(t, d) for t, d in (('clean', 'remove target/'), ('validate', ''), ('compile', ''), ('test', 'run the tests'),
                                         ('package', 'build the jar'), ('verify', ''), ('install', 'into ~/.m2'),
                                         ('dependency:tree', 'show dependencies'), ('versions:display-dependency-updates', 'newer versions'),
                                         ('exec:java', 'run (exec-maven-plugin)'))]
            self._show_tasks(tool, exe, tasks)
            return
        self.status('Reading Gradle tasks…')

        def work():
            try:
                r = subprocess.run([exe, 'tasks', '--all', '-q', '--console=plain'], capture_output=True, text=True, cwd=root, timeout=300)
                tasks = [(m.group(1), m.group(2) or '') for m in re.finditer(r'^([\w:-]+)(?: - (.*))?$', r.stdout, re.M)
                         if not m.group(1).endswith('tasks') or m.group(2)]
            except (OSError, subprocess.TimeoutExpired):
                tasks = []
            tasks = tasks or [('build', ''), ('test', ''), ('clean', ''), ('run', ''), ('dependencies', '')]
            self.post(lambda: self._show_tasks(tool, exe, tasks))
        threading.Thread(target=work, daemon=True).start()

    def _show_tasks(self, tool, exe, tasks):
        items = [ListItem(t, d, t, 'run') for t, d in tasks]

        def pick(it):
            args = [exe, '-B', it.value] if tool == 'maven' else [exe, '--console=plain', it.value]
            self.save_all(quiet=True)
            self.stream_commands('%s %s' % (tool, it.value), [args], self.project.root,
                                 lambda rc, out, ms: self.status('%s %s: %s (%.1f s)' % (tool, it.value, 'OK' if rc == 0 else 'FAILED', ms / 1000.0),
                                                                 error=rc != 0))
        self.popups.append(ListPopup('%s tasks' % tool.capitalize(), items, pick, width=80))

    def add_library(self):
        def ok(vals):
            q = vals[0].strip()
            if not q:
                return 'Type a library name, e.g. gson or com.google.guava:guava'
            self.status('Searching Maven Central for %s…' % q)

            def work():
                try:
                    if ':' in q:
                        g, a = q.split(':', 1)[0], q.split(':')[1]
                        res = central_search('g:"%s" AND a:"%s"' % (g, a))
                    else:
                        res = central_search(q)
                except (OSError, ValueError) as e:
                    self.post(lambda e=str(e): self.status('Maven Central: %s' % e, error=True))
                    return
                self.post(lambda: self._pick_library(res))
            threading.Thread(target=work, daemon=True).start()
        self.popups.append(InputDialog('Add Library from Maven Central', [Field('Search (name or group:artifact):', '')], ok, width=70))

    def _pick_library(self, res):
        if not res:
            self.status('Nothing found on Maven Central')
            return
        from . import buildsys
        tool = buildsys.detect(self.project.root)

        def pick(it):
            g, a, v = it.value
            if tool == 'maven':
                self._add_maven_dep(g, a, v)
            elif tool == 'gradle':
                self._add_gradle_dep(g, a, v)
            else:
                def work():
                    try:
                        p = central_download(g, a, v, os.path.join(self.project.root, 'lib'))
                        self.post(lambda: (self.status('Downloaded %s (verified with SHA-1) — it is on the classpath now' % rel(p, self.project.root)),
                                           self.project.invalidate_tree(), self.restart_services()))
                    except (OSError, RuntimeError) as e:
                        self.post(lambda e=str(e): self.status('Download failed: %s' % e, error=True))
                threading.Thread(target=work, daemon=True).start()
        items = [ListItem('%s:%s' % (g, a), v, (g, a, v), 'package') for g, a, v in res]
        where = {'maven': 'pom.xml', 'gradle': 'build.gradle'}.get(tool, 'lib/')
        self.popups.append(ListPopup('Add to %s' % where, items, pick, width=90))

    def _add_maven_dep(self, g, a, v):
        p = os.path.join(self.project.root, 'pom.xml')
        text = '\n'.join(self._file_lines(p))
        dep = '        <dependency>\n            <groupId>%s</groupId>\n            <artifactId>%s</artifactId>\n            <version>%s</version>\n        </dependency>\n' % (g, a, v)
        if '<dependencies>' in text:
            i = text.index('<dependencies>') + len('<dependencies>\n')
            text = text[:i] + dep + text[i:]
        else:
            i = text.rindex('</project>')
            text = text[:i] + '    <dependencies>\n' + dep + '    </dependencies>\n' + text[i:]
        self._write_build_file(p, text, '%s:%s:%s' % (g, a, v))

    def _add_gradle_dep(self, g, a, v):
        for fn in ('build.gradle.kts', 'build.gradle'):
            p = os.path.join(self.project.root, fn)
            if os.path.exists(p):
                break
        text = '\n'.join(self._file_lines(p))
        line = ('    implementation("%s:%s:%s")\n' if p.endswith('.kts') else "    implementation '%s:%s:%s'\n") % (g, a, v)
        m = re.search(r'^dependencies\s*\{\s*\n', text, re.M)
        text = text[:m.end()] + line + text[m.end():] if m else text + '\ndependencies {\n' + line + '}\n'
        self._write_build_file(p, text, '%s:%s:%s' % (g, a, v))

    def _write_build_file(self, p, text, coord):
        b = next((x for x in self.buffers if x.path == os.path.realpath(p)), None)
        if b is not None:
            b.snapshot('edit')
            b.lines = text.split('\n')
            b.changed(0)
            if not self.save_buffer(b):
                return
        else:
            textfile.rewrite(p, text)
        self.status('Added %s to %s — reloading the classpath' % (coord, os.path.basename(p)))
        if hasattr(self, 'load_tool_classpath'):
            try:
                from . import buildsys
                self.load_tool_classpath(buildsys.detect(self.project.root))
            except Exception:  # noqa: BLE001
                errlog.note()

    # ================================================================ remote projects over SSH
    def open_remote_dialog(self):
        ways = ['copied here and kept in step (only ssh is needed)', 'mounted with sshfs']

        def ok(vals):
            target = vals[0].strip()
            m = re.match(r'^([\w.@-]+):(/.*)$', target)
            if not m:
                return 'Use user@host:/absolute/path'
            host, path = m.group(1), m.group(2)
            if vals[1] == ways[0]:
                if not shutil.which('ssh'):
                    return 'ssh is needed: install OpenSSH'
                self.open_remote_copy(host, path)
                return None
            if not shutil.which('sshfs'):
                return 'sshfs is needed to mount the remote folder: sudo apt install sshfs'
            mount = os.path.join(CACHE_HOME, 'remote', re.sub(r'[^\w.-]', '_', host + path))
            os.makedirs(mount, exist_ok=True)
            self.status('Connecting to %s…' % host)

            def work():
                error = ''
                if not os.path.ismount(mount):
                    try:
                        r = subprocess.run(['sshfs', '%s:%s' % (host, path), mount, '-o', 'reconnect,ServerAliveInterval=15,BatchMode=yes'],
                                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, start_new_session=True)
                        error = (r.stderr.strip()[-120:] or 'sshfs: %d' % r.returncode) if r.returncode else ''
                    except (OSError, subprocess.TimeoutExpired) as e:
                        error = str(e)
                self.post(lambda: self.status('Not connected: log in without a password first (ssh-copy-id %s). %s' % (host, error), error=True) if error
                          else self.open_remote(host, path, mount))
            threading.Thread(target=work, daemon=True).start()
        self.popups.append(InputDialog('Open Remote Project (SSH)', [Field('user@host:/path/to/project:', ''), Field('Files:', choices=ways)], ok, width=80,
                                       hint='Run, builds, tests and the Terminal execute on the server through ssh'))

    def open_remote(self, host, path, mount, sync=False):
        self.open_project(mount)
        if self.project is None or self.project.root != os.path.realpath(mount):
            return                          # unsaved files: the other project stays open
        self.project.config['remote'] = dict({'host': host, 'path': path, 'mount': mount}, **({'sync': True} if sync else {}))
        self.project.save_config()
        languages.elsewhere = True
        self.learn_java()
        self.status('Remote project %s:%s — programs run on %s over ssh' % (host, path, host))

    def remote(self):
        r = self.project.config.get('remote') if self.project else None
        if r and r.get('sync'):                 # a copy kept in step (remotesync.py)
            return r if os.path.isdir(r.get('mount', '')) else None
        return r if r and os.path.ismount(r.get('mount', '')) else None

    def remote_command(self, r, cmd, cwd, env, mark=None, tty=False):
        """The command line that runs cmd on the server (paths in the mount become paths there)."""
        mounts = sorted({r['mount'], os.path.realpath(r['mount'])}, key=len, reverse=True)

        def there(s):
            for m in mounts:
                s = s.replace(m, r['path'].rstrip('/') or '/')
            return s
        line = 'cd %s && %sexec %s%s' % (shlex.quote(there(cwd or r['mount'])), 'echo $$ > %s && ' % mark if mark else '',
                                         'env %s ' % ' '.join(shlex.quote('%s=%s' % (k, there(v))) for k, v in env.items()) if env else '',
                                         ' '.join(shlex.quote(there(a)) for a in cmd))
        if r.get('sync'):               # a copy: folders made here for the output (out/build) are made there too
            dirs = sorted({os.path.dirname(a) for a in cmd if isinstance(a, str) and any(a.startswith(m + os.sep) for m in mounts)
                           and os.path.isdir(os.path.dirname(a))})
            if dirs:
                line = 'mkdir -p %s 2>/dev/null; %s' % (' '.join(shlex.quote(there(d)) for d in dirs), line)
        from .remotesync import ssh_options
        if r.get('sync') and hasattr(self, 'sync_before_command'):
            self.sync_before_command(r)         # what you have saved is there before it runs
        return ['ssh'] + ssh_options() + (['-q', '-tt'] if tty else []) + [r['host'], 'exec sh -lc ' + shlex.quote(line)]        # a login shell knows cargo, go, node…

    def unmount_remote(self):
        r = self.remote()
        if r and not r.get('sync'):
            tool = shutil.which('fusermount3') or shutil.which('fusermount') or shutil.which('umount')
            if tool:
                subprocess.run([tool, '-u', r['mount']] if 'fusermount' in tool else [tool, r['mount']], capture_output=True)
