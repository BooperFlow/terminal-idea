"""Completion in .sql files: the tables and columns of the connected database."""
import re
import threading

from .codeinsight import Item
from .markup import SQL_WORDS
from .tools import DB_ERRORS, db_run, sql_statement_at
from .util import fuzzy, is_ident_char

COLUMNS = {
    'sqlite': "SELECT m.name, p.name, p.type FROM sqlite_master m JOIN pragma_table_info(m.name) p WHERE m.type IN ('table','view') AND m.name NOT LIKE 'sqlite_%' ORDER BY m.name, p.cid",
    'postgres': "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema NOT IN ('pg_catalog','information_schema') ORDER BY table_name, ordinal_position",
    'mysql': 'SELECT table_name AS t, column_name AS c, data_type AS d FROM information_schema.columns WHERE table_schema = DATABASE() ORDER BY table_name, ordinal_position'}
NAME = r'(?:\w+\.)?(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|\w+)'
USED = re.compile(r'(?:\b(?:from|join|update|into|table)\s+|,\s*)(%s)(?:\s+(?:as\s+)?(\w+))?' % NAME, re.I)


def plain(name):
    """'shop."Tbl 1"' -> 'Tbl 1'"""
    return re.sub(r'^\w+\.(?=.)', '', name).strip('"`[]')


def tables_in(sql, schema):
    """Names and aliases in a statement -> the tables they stand for."""
    names = {t.lower(): t for t in schema}
    res = {}
    for m in USED.finditer(sql):
        table = names.get(plain(m.group(1)).lower())
        if table:
            res[table.lower()] = table
            if m.group(2) and m.group(2).upper() not in SQL_WORDS:
                res[m.group(2).lower()] = table
    return res


def quoted(name, kind):
    simple = re.fullmatch(r'[a-z_][a-z0-9_]*' if kind == 'postgres' else r'[A-Za-z_]\w*', name) and name.upper() not in SQL_WORDS
    mark = '`' if kind == 'mysql' else '"'
    return name if simple else mark + name.replace(mark, mark * 2) + mark


def suggest(lines, row, col, schema, kind, explicit=False):
    """-> (start column, items) or None"""
    before = lines[row][:col]
    prefix = re.search(r'\w*$', before).group()
    start = col - len(prefix)
    mark = before[start - 1] if start and before[start - 1] in '"`' else ''
    head = before[:start - len(mark)]
    owner = re.search(r'(%s)\.$' % NAME, head)
    if not prefix and not owner and not explicit and not mark:
        return None
    used = tables_in(sql_statement_at(lines, row), schema)
    context = ' '.join([x for x in lines[max(0, row - 3):row]] + [head])
    items = []

    def add(name, what, detail, prio):
        score = fuzzy(prefix, name) if prefix else 1
        if score:
            text = name + ('' if lines[row][col:col + 1] == mark else mark) if mark else quoted(name, kind)
            it = Item(name, what, '', detail, insert=text, prio=prio)
            it.score = score
            items.append(it)
    if owner:
        table = used.get(plain(owner.group(1)).lower()) or next((t for t in schema if t.lower() == plain(owner.group(1)).lower()), None)
        if table:
            for c, t in schema[table]:
                add(c, 'field', t.lower(), 0)
        else:
            for t in schema:                            # a schema: public.
                add(t, 'class', 'table', 0)
    else:
        only_tables = re.search(r'\b(from|join|update|into|table)\s+(?:[\w"`.]+(?:\s+\w+)?\s*,\s*)*$', context, re.I)
        if not only_tables:
            for table in dict.fromkeys(used.values()):
                for c, t in schema[table]:
                    if not any(i.label == c for i in items):
                        add(c, 'field', '%s · %s' % (table, t.lower()), 0)
            for alias, table in used.items():
                if alias != table.lower():
                    add(alias, 'var', table, 1)
        for t in schema:
            add(t, 'class', 'table', 0 if only_tables else 2)
        if not only_tables and not mark and prefix:
            for w in SQL_WORDS:
                if w.lower().startswith(prefix.lower()) and len(w) > len(prefix):
                    it = Item(w if prefix[0].isupper() else w.lower(), 'var', '', 'SQL', prio=3)
                    it.score = fuzzy(prefix, w) or 1
                    items.append(it)
    items.sort(key=lambda i: (i.label.lower()[:len(prefix)] != prefix.lower(), i.prio, -i.score if prefix else 0))
    items = [i for i in items if i.insert != prefix] if not explicit else items
    return (start, items[:200]) if items else None


class SqlMixin:
    def sql_schema(self, db):
        """{table: [(column, type)]}, or None while it is being read."""
        known = self.__dict__.setdefault('sql_schemas', {})
        key = (self.project.root, str(db))
        if key not in known:
            known[key] = None
            root = self.project.root

            def work():
                schema = {}
                try:
                    for t, c, kind in db_run(root, db, COLUMNS[db['kind']], 20000)[1]:
                        schema.setdefault(t, []).append((c, kind))
                except DB_ERRORS as e:
                    error = str(e)
                    self.post(lambda: self.status('%s: %s' % (db['name'], error), error=True))

                def done():
                    if key in known:
                        known[key] = schema
                    if getattr(self, 'sql_wanted', None) == (self.buf, self.buf and (self.buf.row, self.buf.col)):
                        self.trigger_completion(False)
                self.post(done)
            threading.Thread(target=work, daemon=True).start()
        return known[key]

    def db_query(self, sql, db=None, label=None):
        if re.search(r'\b(create|alter|drop|rename)\b', sql, re.I):         # the tables change
            self.post(lambda: setattr(self, 'sql_stale', True))
        return super().db_query(sql, db, label)

    def db_refresh(self):
        self.sql_schemas = {}
        return super().db_refresh()

    def after_typing(self, ch):
        b = self.buf
        if b and b.syntax == 'sql':
            if is_ident_char(ch) or ch in '."`':
                self.trigger_completion(False)
            else:
                self.completion = None
            return
        super().after_typing(ch)

    def trigger_completion(self, explicit):
        b = self.buf
        if not b or b.syntax != 'sql':
            return super().trigger_completion(explicit)
        if b.hl.kind_at(b.row, max(0, b.col - 1)) == 'comment':
            self.completion = None
            return None
        if getattr(self, 'sql_stale', False):
            self.sql_schemas, self.sql_stale = {}, False
        db = self.db_get()
        schema = self.sql_schema(db) if db else {}
        self.sql_wanted = (b, (b.row, b.col)) if schema is None else None
        res = suggest(b.lines, b.row, b.col, schema or {}, db['kind'] if db else 'sqlite', explicit)
        if not res and explicit:
            self.status('No suggestions')
        return self.show_completion(res)
