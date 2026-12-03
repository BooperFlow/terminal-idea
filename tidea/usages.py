"""Usage information: project-wide identifier counts, unused declarations, occurrences of the symbol at the caret."""
import os
import re
from collections import Counter

from . import javaparse, lombok
from .highlight import tokenize, tokenize_line, NORMAL
from .languages import lang_of, EXTS

IDENT_KINDS = ('ident', 'call', 'method_decl', 'constant', 'field', 'self')
# never "unused": entry points, framework callbacks, overrides of common library methods
ENTRY_POINTS = {'main', '_start', '_main', 'WinMain', 'run', '__init__', 'toString', 'equals', 'hashCode', 'compareTo', 'compare', 'actionPerformed',
                'paint', 'paintComponent', 'init', 'start', 'stop', 'close', 'setUp', 'tearDown', 'call', 'get', 'accept',
                'apply', 'test', 'iterator', 'clone', 'finalize', 'readObject', 'writeObject'}
_NAME = re.compile(r'(?<![\w$.])(?:[^\W\d]|\$)[\w$]*')
UNUSED_DIAG = re.compile(r'imported but unused|assigned to but never used|redefinition of unused|unused variable|'
                         r'defined but not used|unused parameter|unused function|declared .*but never referenced|'
                         r'set but not used|is never used')


_file_counts = {}        # path -> (mtime, size, Counter): only changed files are read again


def count_tokens(text, lang, counter, lexer=tokenize):
    state = NORMAL
    for line in text.split('\n'):
        toks, state = lexer(line, state, lang)
        for s, e, k in toks:
            if k in IDENT_KINDS:
                counter[line[s:e]] += 1


def project_counts(project, open_texts, limit=1500):
    """name -> number of occurrences as an identifier in the project's sources."""
    counter = Counter()
    exts = EXTS['java'] + EXTS['c'] + EXTS['cpp'] + EXTS['python'] + EXTS['rust'] + EXTS['asm']
    seen = set()
    for path, text in open_texts.items():
        lang = lang_of(path, project.config.get('lang'))
        if lang:
            count_tokens(text, lang, counter)
            seen.add(path)
    for f in project.walk_files(None, exts, limit=limit):
        if f in seen:
            continue
        try:
            st = os.stat(f)
            if st.st_size > 2 * 1024 * 1024:
                continue
            hit = _file_counts.get(f)
            if hit is None or hit[:2] != (st.st_mtime_ns, st.st_size):
                counts = Counter()
                with open(f, encoding='utf-8', errors='replace') as fh:
                    # tokenize_line: the lexer's memory is for the lines on the screen
                    count_tokens(fh.read(), lang_of(f, project.config.get('lang')) or 'java', counts, tokenize_line)
                hit = _file_counts[f] = (st.st_mtime_ns, st.st_size, counts)
            counter.update(hit[2])
        except OSError:
            continue
    return counter


def _is_override(lines, row):
    for r in range(row - 1, max(-1, row - 4), -1):
        t = lines[r].strip()
        if not t:
            continue
        if t.startswith('@'):
            return True
        return False
    return False


def unused_spans(buf, counts, diags):
    """[(row, start, end)] to draw faded: unused functions/methods/fields/locals/imports in this buffer."""
    lang = buf.lang
    lines = buf.lines
    spans = []
    file_counts = Counter()
    count_tokens('\n'.join(lines), lang or 'java', file_counts)

    def project_count(name):
        return max(counts.get(name, 0), file_counts.get(name, 0)) if counts else file_counts.get(name, 0)
    # declarations of functions / methods (lexer marks their names as method_decl)
    for row, line in enumerate(lines):
        for s, e, k in buf.hl.tokens(row):
            if k != 'method_decl':
                continue
            name = line[s:e]
            if name in ENTRY_POINTS or name.startswith('__') or name.startswith('test'):
                continue
            if lang == 'python':
                prev = line[:s].rstrip()
                if not prev.endswith('def'):
                    continue          # class names: skip
                if _is_override(lines, row):
                    continue         # decorated (routes, properties, …)
            elif _is_override(lines, row):
                continue
            if project_count(name) <= 1:
                spans.append((row, s, e))
    if lang == 'java':
        info = javaparse.parse('\n'.join(lines), os.path.basename(buf.path or 'Main.java')[:-5] or 'Main')
        cleaned = info.cleaned
        # unused imports
        body = '\n'.join(l for i, l in enumerate(cleaned.split('\n')) if not l.strip().startswith(('import ', 'package ')))
        used = set(re.findall(r'(?:[^\W\d]|\$)[\w$]*', body))
        for imp, static, row in info.imports:
            simple = imp.rsplit('.', 1)[-1]
            if simple != '*' and simple not in used and row < len(lines):
                spans.append((row, 0, len(lines[row])))
        # private fields used nowhere else in the file
        for t in info.all_types():
            for m in t.members:
                if m.kind == 'field' and 'private' in m.mods and file_counts.get(m.name, 0) <= 1 \
                        and not lombok.uses_field(t, m, info):
                    spans.append((m.line, m.col, m.col + len(m.name)))
            # local variables declared but never read again inside their method
            for m in t.members:
                if m.kind not in ('method', 'ctor') or m.open is None or m.close is None:
                    continue
                text = cleaned[m.open:m.close]
                uses = Counter(_NAME.findall(text))
                for d in re.finditer(r'(?:[\w$>\]]\s+)((?:[^\W\d]|\$)[\w$]*)\s*(?==[^=]|;)', text):
                    nm = d.group(1)
                    if nm in ('return', 'new', 'else') or uses[nm] > 1:
                        continue
                    off = m.open + d.start(1)
                    r, c = info.pos(off)
                    spans.append((r, c, c + len(nm)))
    # compiler / pyflakes "unused" warnings
    for d in diags:
        if not d.is_error and (d.code == 'unnecessary' or UNUSED_DIAG.search(d.message)) and 0 <= d.row < len(lines):
            spans.append((d.row, d.col, d.col + max(1, d.length)))
    return spans


def occurrences(buf, name):
    """Rows and columns where name appears as an identifier in buf."""
    out = []
    for row, line in enumerate(buf.lines):
        if name not in line:
            continue
        for s, e, k in buf.hl.tokens(row):
            if k in IDENT_KINDS and e - s == len(name) and line[s:e] == name:
                out.append((row, s, e))
    return out
