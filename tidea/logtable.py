"""Logs written as JSON, one object a line: shown as a table, filtered by a field (user_id=42), and their errors counted over time."""
import datetime
import json
import re

from .util import to_int

TIME_KEYS = ('time', 'timestamp', '@timestamp', 'ts', 't', 'date', 'datetime', 'asctime')
LEVEL_KEYS = ('level', 'severity', 'lvl', 'log.level', 'loglevel', 'levelname', 'status')
MESSAGE_KEYS = ('msg', 'message', 'event', 'text', 'log')
FIELD_QUERY = re.compile(r'^\s*([\w.@-]+)\s*(=|!=|~)\s*(.*?)\s*$')
LEADING_TIME = re.compile(r'\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)')


def parse(line):
    """The object of a line of a JSON log, or None."""
    line = line.strip()
    if not line.startswith('{'):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def is_json_log(lines):
    """Most of the first lines are JSON objects."""
    sample = [line for line in lines if line.strip()][:50]
    return bool(sample) and sum(1 for line in sample if parse(line) is not None) >= max(1, len(sample) * 3 // 4)


def get(obj, key):
    """A field, also a nested one: http.status"""
    if key in obj:
        return obj[key]
    cur = obj
    for part in key.split('.'):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def text_of(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return str(value)


class Table:
    """The columns of a JSON log: time, level, the fields most lines have, the message; other fields at the end as key=value."""

    def __init__(self, lines):
        objs = [o for o in (parse(line) for line in lines[:400]) if o is not None]
        counts = {}
        for o in objs:
            for k in o:
                counts[k] = counts.get(k, 0) + 1
        keys = set(counts)
        self.time = next((k for k in TIME_KEYS if k in keys), None)
        self.level = next((k for k in LEVEL_KEYS if k in keys), None)
        self.message = next((k for k in MESSAGE_KEYS if k in keys), None)
        special = {self.time, self.level, self.message}
        common = [k for k, n in sorted(counts.items(), key=lambda kv: -kv[1]) if k not in special and n >= len(objs) * 0.6]
        self.middle = common[:3]
        self.columns = [k for k in [self.time, self.level] + self.middle + [self.message] if k]
        self.widths = {}
        for k in self.columns:
            w = max([len(k)] + [len(text_of(o.get(k))) for o in objs[:200]])
            self.widths[k] = min(w, 60 if k == self.message else 30)

    def header(self):
        return ' │ '.join(k.upper().ljust(self.widths[k]) if k != self.columns[-1] else k.upper() for k in self.columns) + ' │ …'

    def row(self, line):
        obj = parse(line)
        if obj is None:
            return line                                 # not JSON (a stack trace): as it is
        cells = []
        for k in self.columns:
            v = text_of(obj.get(k)).replace('\n', '⏎')
            cells.append(v.ljust(self.widths[k]) if k != self.columns[-1] else v)
        rest = ' '.join('%s=%s' % (k, text_of(v).replace('\n', '⏎')) for k, v in obj.items() if k not in self.columns)
        return ' │ '.join(cells) + (' │ ' + rest if rest else '')


def field_filter(text):
    """'user_id=42', 'level!=info', 'msg~timeout' -> (key, op, value), or None for a filter by text."""
    m = FIELD_QUERY.match(text or '')
    if not m or ' ' in m.group(1):
        return None
    return m.group(1), m.group(2), m.group(3).strip('"\'')


def matches(obj, key, op, value):
    if obj is None:
        return False
    got = text_of(get(obj, key))
    if op == '=':
        return got == value or got.lower() == value.lower()
    if op == '!=':
        return got != value and got.lower() != value.lower()
    return value.lower() in got.lower()


def parse_time(value):
    """Seconds since 1970 of a time as logs write it (ISO 8601, with a space, numbers of seconds or milliseconds), or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    text = str(value).strip()
    if re.fullmatch(r'\d{9,13}(\.\d+)?', text):
        v = float(text)
        return v / 1000 if v > 1e11 else v
    text = text.replace(',', '.').replace(' ', 'T', 1)
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    text = re.sub(r'([+-]\d\d)(\d\d)$', r'\1:\2', text)
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def time_of(line, table=None):
    obj = parse(line) if table is not None and table.time else None
    if obj is not None:
        return parse_time(obj.get(table.time))
    m = LEADING_TIME.search(line[:60])
    return parse_time(m.group(1)) if m else None


def severity(line, table=None):
    """'error', 'warn' or None."""
    from .bigfile import LEVELS
    if table is not None and table.level:
        obj = parse(line)
        if obj is not None:
            lv = text_of(obj.get(table.level)).lower()
            if lv in ('error', 'err', 'fatal', 'critical', 'crit', 'panic', 'emerg', 'alert', 'severe') or to_int(lv, 0) >= 500:
                return 'error'
            if lv in ('warn', 'warning') or 400 <= to_int(lv, 0) < 500:
                return 'warn'
            return None
    if LEVELS['error'].search(line):
        return 'error'
    if LEVELS['warn'].search(line):
        return 'warn'
    return None


def buckets(items, count=30):
    """items: [(seconds, kind, line)] -> [(start, end, errors, warnings, first line)] in about count equal steps of time."""
    if not items:
        return []
    lo, hi = min(t for t, _, _ in items), max(t for t, _, _ in items)
    span = max(hi - lo, 1.0)
    step = nice_step(span / count)
    start = lo - lo % step
    res = {}
    for t, kind, line in items:
        i = int((t - start) // step)
        b = res.setdefault(i, [start + i * step, start + (i + 1) * step, 0, 0, line])
        b[2 if kind == 'error' else 3] += 1
        b[4] = min(b[4], line)
    return [tuple(res[i]) if i in res else (start + i * step, start + (i + 1) * step, 0, 0, None) for i in range(max(res) + 1)]


def nice_step(raw):
    for s in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800):
        if s >= raw:
            return float(s)
    return float(int(raw // 86400 + 1) * 86400)


def bar(n, top, width=30):
    if not n:
        return ''
    full = n * width / max(1, top)
    return '█' * int(full) + ('▌' if full - int(full) >= 0.5 else '') or '▏'
