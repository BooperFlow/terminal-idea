"""Code generation & transformations: snippets, postfix templates, Generate, imports, reformat, surround."""
import re

from . import javaparse
from .buffer import indent_of
from .editorconfig import indented
from .highlight import KEYWORDS, PRIMITIVES, TEXTBLOCK, COMMENT, DOC
from .javaparse import split_top


def insert_snippet(buf, row, c1, c2, body, snapshot=True):
    """Replace buf[row][c1:c2] with body (multi-line, re-indented). $END$ marks the caret."""
    ind = indent_of(buf.lines[row])
    parts = indented(body, buf.indent).split('\n')
    text = parts[0] + ''.join('\n' + (ind + p if p else '') for p in parts[1:])
    pos = text.find('$END$')
    text = text.replace('$END$', '')
    if snapshot:
        buf.snapshot('edit')
    buf.anchor = None
    buf.delete_range((row, c1), (row, c2))
    buf.insert(text)
    if pos >= 0:
        pre = text[:pos]
        if '\n' in pre:
            buf.row = row + pre.count('\n')
            buf.col = len(pre.rsplit('\n', 1)[1])
        else:
            buf.row, buf.col = row, c1 + len(pre)
    buf.clamp()


def lower_camel(name):
    name = re.sub(r'<.*', '', name).strip('[]. ')
    if not name:
        return 'value'
    if name.isupper():
        name = name.lower()
    n = name[0].lower() + name[1:]
    if n in KEYWORDS:
        n += '1'
    return n


def suggest_var_name(expr, tref):
    m = re.search(r'(?:\bget|\bis)?((?:[^\W\d]|\$)[\w$]*)\s*\([^()]*\)\s*$', expr)
    if tref is not None and tref.name not in PRIMITIVES:
        base = lower_camel(tref.simple)
        if tref.dims:
            base = base + 's' if not base.endswith('s') else base
        if base not in ('object',):
            return base
    if m:
        n = m.group(1)
        if expr.rstrip().endswith(')') and re.search(r'\b(get|is)[A-Z]', expr):
            return lower_camel(n)
        return lower_camel(n)
    m = re.search(r'((?:[^\W\d]|\$)[\w$]*)\s*$', expr)
    return lower_camel(m.group(1)) + 'Value' if m else 'value'


def element_name(coll_name):
    n = coll_name
    if n.endswith('ies'):
        return n[:-3] + 'y'
    if n.endswith('s') and len(n) > 1:
        return n[:-1]
    return 'item'


def postfix_body(name, expr, tref, coll_name):
    tdisp = tref.display() if tref is not None and tref.name != 'java.lang.Object' else 'var'
    if tref is not None and tref.static:
        tdisp = 'var'
    elem = tref.element() if tref is not None else None
    edisp = elem.display() if elem is not None else 'var'
    if edisp and edisp in ('Object',) and elem is not None and elem.name == 'java.lang.Object':
        edisp = 'var'
    item = element_name(coll_name)
    size = expr + ('.length' if tref is not None and tref.dims else '.size()' if tref is not None and tref.name not in PRIMITIVES else '')
    blk = ' {\n    $END$\n}'
    table = {
        'var': '%s %s = %s;$END$' % (tdisp, suggest_var_name(expr, tref), expr),
        'sout': 'System.out.println(%s);$END$' % expr,
        'serr': 'System.err.println(%s);$END$' % expr,
        'for': 'for (%s %s : %s)%s' % (edisp, item, expr, blk),
        'iter': 'for (%s %s : %s)%s' % (edisp, item, expr, blk),
        'fori': 'for (int i = 0; i < %s; i++)%s' % (size, blk),
        'forr': 'for (int i = %s - 1; i >= 0; i--)%s' % (size, blk),
        'if': 'if (%s)%s' % (expr, blk),
        'else': 'if (!%s)%s' % (expr, blk),
        'not': '!%s$END$' % expr,
        'nn': 'if (%s != null)%s' % (expr, blk),
        'notnull': 'if (%s != null)%s' % (expr, blk),
        'null': 'if (%s == null)%s' % (expr, blk),
        'return': 'return %s;$END$' % expr,
        'par': '(%s)$END$' % expr,
        'while': 'while (%s)%s' % (expr, blk),
        'throw': 'throw %s;$END$' % expr,
        'try': 'try {\n    %s;\n} catch (Exception e) {\n    $END$throw new RuntimeException(e);\n}' % expr,
        'cast': '(($END$) %s)' % expr,
        'new': 'new %s($END$)' % expr,
        'opt': 'Optional.ofNullable(%s)$END$' % expr,
        'stream': 'Arrays.stream(%s)$END$' % expr,
    }
    imports = {'opt': 'java.util.Optional', 'stream': 'java.util.Arrays'}
    return table.get(name), imports.get(name)


# ---------------- imports ----------------
def add_import(buf, fqcn, finfo=None):
    finfo = finfo or javaparse.parse(buf.text())
    fqcn = fqcn.replace('$', '.')
    pkg, _, simple = fqcn.rpartition('.')
    if not pkg or pkg == 'java.lang' or pkg == finfo.package:
        return False
    for imp, static, _ in finfo.imports:
        if not static and (imp == fqcn or imp == pkg + '.*'):
            return False
    for t in finfo.all_types():
        if t.name == simple:
            return False
    imports = [(imp, static, row) for imp, static, row in finfo.imports]
    line = 'import %s;' % fqcn
    if imports:
        normal = [(imp, row) for imp, st, row in imports if not st]
        row = None
        for imp, r in normal:
            if imp > fqcn:
                row = r
                break
        if row is None:
            row = (normal[-1][1] + 1) if normal else imports[0][2]
        new_lines = [line]
    else:
        m = re.search(r'^\s*package\s+[\w.]+\s*;', finfo.cleaned, re.M)
        if m:
            row = finfo.pos(m.end())[0] + 1
            new_lines = ['', line]
            if row < len(buf.lines) and buf.lines[row].strip():
                new_lines.append('')
        else:
            row = 0
            new_lines = [line, '']
    buf.lines[row:row] = new_lines
    if buf.row >= row:
        buf.row += len(new_lines)
    if buf.anchor and buf.anchor[0] >= row:
        buf.anchor = (buf.anchor[0] + len(new_lines), buf.anchor[1])
    buf.changed(row)
    return True


def optimize_imports(buf):
    finfo = javaparse.parse(buf.text())
    if not finfo.imports:
        return 0
    rows = [r for _, _, r in finfo.imports]
    r1, r2 = min(rows), max(rows)
    cleaned_lines = finfo.cleaned.split('\n')
    body = '\n'.join(l for i, l in enumerate(cleaned_lines) if not (r1 <= i <= r2) and not l.strip().startswith('package'))
    used = set(re.findall(r'(?:[^\W\d]|\$)[\w$]*', body))
    keep_n, keep_s, seen = [], [], set()
    for imp, static, _ in finfo.imports:
        key = (imp, static)
        if key in seen:
            continue
        seen.add(key)
        simple = imp.rsplit('.', 1)[-1]
        if simple == '*' or simple in used:
            (keep_s if static else keep_n).append(imp)
    keep_n.sort()
    keep_s.sort()
    block = ['import %s;' % i for i in keep_n]
    if keep_s:
        if block:
            block.append('')
        block += ['import static %s;' % i for i in keep_s]
    removed = len(seen) - len(keep_n) - len(keep_s)
    old = buf.lines[r1:r2 + 1]
    if old == block:
        return -1
    buf.snapshot('edit')
    buf.lines[r1:r2 + 1] = block
    if not block and 0 < r1 < len(buf.lines) and not buf.lines[r1].strip() and not buf.lines[r1 - 1].strip():
        del buf.lines[r1]
    if buf.row > r2:
        buf.row += len(block) - (r2 - r1 + 1)
    buf.changed(r1)
    buf.clamp()
    return removed


# ---------------- reformat ----------------
def reformat(buf, r1=0, r2=None):
    if r2 is None:
        r2 = len(buf.lines) - 1
    cleaned = javaparse.clean(buf.text()).split('\n')
    stack = []
    paren = 0
    prev_code = ''
    changed = False
    out = list(buf.lines)
    unit = buf.indent
    for i, line in enumerate(buf.lines):
        st = buf.hl.state_at(i)
        cl = cleaned[i] if i < len(cleaned) else ''
        stripped = line.strip()
        cs = cl.strip()
        new = line
        if st == TEXTBLOCK:
            pass
        elif st in (COMMENT, DOC):
            new = (unit * len(stack) + (' ' if stripped.startswith('*') else '') + stripped) if stripped else ''
        else:
            closers = len(re.match(r'^[}\s]*', cs).group().replace(' ', '')) if cs.startswith('}') else 0
            eff = stack[:max(0, len(stack) - closers)]
            depth = len(eff)
            extra = 0
            if eff and eff[-1]['switch'] and closers == 0:
                if re.match(r'(case\b|default\b)', cs):
                    extra = 0
                elif eff[-1]['colon']:
                    extra = 1
            cont = False
            if cs and not cs.startswith('{') and closers == 0:
                if paren > 0 or cs.startswith(('.', '&&', '||', '?', ': ', '+ ', '- ', '* ', '/ ')):
                    cont = True
                elif prev_code.endswith(('=', '&&', '||', '+', '->', '?')) and not prev_code.endswith(('==', '!=', '<=', '>=')):
                    cont = True
            if stripped:
                new = unit * (depth + extra) + (unit * 2 if cont else '') + stripped
            else:
                new = ''
        if r1 <= i <= r2 and new != line:
            out[i] = new
            changed = True
        # advance state
        if st != TEXTBLOCK:
            for pos, ch in enumerate(cl):
                if ch == '{':
                    is_sw = bool(re.search(r'\bswitch\b', cl[:pos])) or (not cl[:pos].strip() and re.search(r'\bswitch\b', prev_code) is not None and '{' not in prev_code)
                    stack.append({'switch': is_sw, 'colon': False, 'paren': paren})
                    paren = 0
                elif ch == '}':
                    if stack:
                        paren = stack.pop()['paren']
                elif ch == '(':
                    paren += 1
                elif ch == ')':
                    paren = max(0, paren - 1)
            if stack and stack[-1]['switch']:
                if re.match(r'^(case\b.*|default)\s*:\s*$', cs) or re.match(r'^(case\b|default\b)[^>]*:\s*\S', cs) and '->' not in cs:
                    stack[-1]['colon'] = True
                elif re.match(r'^(case\b|default\b).*->', cs):
                    stack[-1]['colon'] = False
            if cs:
                prev_code = cs
    if changed:
        buf.snapshot('edit')
        old_line = buf.lines[buf.row]
        buf.lines = out
        buf.col = max(0, buf.col + len(out[buf.row]) - len(old_line))
        buf.changed(0)
        buf.clamp()
    return changed


# ---------------- Generate ----------------
def cap(name):
    return name[:1].upper() + name[1:]


def gen_constructor(t, fields):
    params = ', '.join('%s %s' % (f.type, f.name) for f in fields)
    body = ''.join('\n    this.%s = %s;' % (f.name, f.name) for f in fields)
    return 'public %s(%s) {%s\n}' % (t.name, params, body)


def gen_getter(f):
    pre = 'is' if f.type == 'boolean' else 'get'
    return 'public %s %s%s() {\n    return %s;\n}' % (f.type, pre, cap(f.name), f.name)


def gen_setter(f):
    return 'public void set%s(%s %s) {\n    this.%s = %s;\n}' % (cap(f.name), f.type, f.name, f.name, f.name)


def gen_tostring(t, fields):
    if not fields:
        return '@Override\npublic String toString() {\n    return "%s{}";\n}' % t.name
    parts = []
    for i, f in enumerate(fields):
        sep = '' if i == 0 else ', '
        if f.type == 'String':
            parts.append('"%s%s=\'" + %s + \'\\\'\' +' % (sep, f.name, f.name))
        elif f.type.endswith('[]'):
            parts.append('"%s%s=" + java.util.Arrays.toString(%s) +' % (sep, f.name, f.name))
        else:
            parts.append('"%s%s=" + %s +' % (sep, f.name, f.name))
    body = '    return "%s{" +\n' % t.name + ''.join('            %s\n' % p for p in parts) + "            '}';"
    return '@Override\npublic String toString() {\n%s\n}' % body


def gen_equals_hashcode(t, fields):
    var = lower_camel(t.name)
    if var == 'o':
        var = 'that'
    conds = []
    for f in fields:
        if f.type in ('int', 'long', 'short', 'byte', 'char', 'boolean'):
            conds.append('%s == %s.%s' % (f.name, var, f.name))
        elif f.type in ('double', 'float'):
            conds.append('%s.compare(%s, %s.%s) == 0' % (cap(f.type), f.name, var, f.name))
        elif f.type.endswith('[]'):
            conds.append('java.util.Arrays.equals(%s, %s.%s)' % (f.name, var, f.name))
        else:
            conds.append('Objects.equals(%s, %s.%s)' % (f.name, var, f.name))
    cond = ' && '.join(conds) if conds else 'true'
    eq = ('@Override\npublic boolean equals(Object o) {\n'
          '    if (o == null || getClass() != o.getClass()) return false;\n'
          '    %s %s = (%s) o;\n'
          '    return %s;\n}') % (t.name, var, t.name, cond)
    hashed = ', '.join(f.name for f in fields if not f.type.endswith('[]'))
    hc = '@Override\npublic int hashCode() {\n    return Objects.hash(%s);\n}' % hashed
    return eq + '\n\n' + hc


def member_insert_row(buf, finfo, t):
    off = finfo.offset(buf.row, buf.col)
    m = finfo.member_at(off)
    if m is not None and m.close is not None:
        return finfo.pos(m.close)[0] + 1
    if t.open < off <= (t.close or off):
        open_row = finfo.pos(t.open)[0]
        close_row = finfo.pos(t.close)[0] if t.close is not None else len(buf.lines) - 1
        if open_row < buf.row <= close_row:
            return buf.row
    return finfo.pos(t.close)[0] if t.close is not None else len(buf.lines)


def insert_member(buf, finfo, t, text, row=None):
    if row is None:
        row = member_insert_row(buf, finfo, t)
    cls_row = t.line
    ind = indent_of(buf.lines[cls_row]) + buf.indent
    lines = [(ind + l) if l else '' for l in indented(text, buf.indent).split('\n')]
    replace = 0
    if row < len(buf.lines) and not buf.lines[row].strip():
        replace = 1
    if row > 0 and buf.lines[row - 1].strip() and not buf.lines[row - 1].strip().endswith('{'):
        lines.insert(0, '')
    if row < len(buf.lines) and buf.lines[row].strip() and not buf.lines[row].strip().startswith('}') or \
            (replace and row + 1 < len(buf.lines) and buf.lines[row + 1].strip() and not buf.lines[row + 1].strip().startswith('}')):
        lines.append('')
    buf.snapshot('edit')
    buf.lines[row:row + replace] = lines
    buf.anchor = None
    first = next((i for i, l in enumerate(lines) if l.strip()), 0)
    buf.row = row + first
    buf.col = len(lines[first]) if lines else 0
    buf.changed(row)
    buf.clamp()


# ---------------- surround ----------------
SURROUND = [
    ('if', 'if ($END$) {', '}'),
    ('if / else', 'if ($END$) {', '} else {\n}'),
    ('while', 'while ($END$) {', '}'),
    ('do / while', 'do {', '} while ($END$);'),
    ('for', 'for (int i = 0; i < $END$; i++) {', '}'),
    ('for each', 'for (var item : $END$) {', '}'),
    ('try / catch', 'try {', '} catch (Exception e) {\n    $END$throw new RuntimeException(e);\n}'),
    ('try / finally', 'try {', '} finally {\n    $END$\n}'),
    ('try / catch / finally', 'try {', '} catch (Exception e) {\n    $END$throw new RuntimeException(e);\n} finally {\n}'),
    ('synchronized', 'synchronized ($END$) {', '}'),
    ('Runnable', 'Runnable r = () -> {', '};$END$'),
    ('{ }', '{', '}$END$'),
]


def surround(buf, header, footer):
    r1, r2 = buf.sel_rows()
    block = buf.lines[r1:r2 + 1]
    nonblank = [l for l in block if l.strip()]
    ind = min((indent_of(l) for l in nonblank), key=len) if nonblank else indent_of(block[0])
    new = [ind + header] + [(buf.indent + l) if l.strip() else l for l in block] + [ind + f for f in indented(footer, buf.indent).split('\n')]
    caret = None
    for i, l in enumerate(new):
        if '$END$' in l:
            caret = (r1 + i, l.index('$END$'))
            new[i] = l.replace('$END$', '')
    buf.snapshot('edit')
    buf.lines[r1:r2 + 1] = new
    buf.anchor = None
    if caret:
        buf.row, buf.col = caret
    else:
        buf.row, buf.col = r1 + 1, len(new[1]) if len(new) > 1 else 0
    buf.changed(r1)
    buf.clamp()


def add_throws(buf, finfo, member, exc):
    """Add `throws exc` to the method declaration."""
    if member is None or member.open is None:
        return False
    hdr_start = member.off
    hdr = finfo.cleaned[hdr_start:member.open]
    m = re.search(r'\bthrows\b([^{]*)$', hdr)
    if m:
        ins_off = hdr_start + len(hdr.rstrip())
        text = ', ' + exc
    else:
        close = hdr.rfind(')')
        ins_off = hdr_start + close + 1
        text = ' throws ' + exc
    r, c = finfo.pos(ins_off)
    buf.snapshot('edit')
    buf.lines[r] = buf.lines[r][:c] + text + buf.lines[r][c:]
    if buf.row == r and buf.col >= c:
        buf.col += len(text)
    buf.changed(r)
    return True


def surround_try_catch(buf, row, exc):
    simple = exc.rsplit('.', 1)[-1]
    line = buf.lines[row]
    ind = indent_of(line)
    new = [ind + 'try {', buf.indent + line, ind + '} catch (%s e) {' % simple,
           ind + buf.indent + 'throw new RuntimeException(e);', ind + '}']
    buf.snapshot('edit')
    buf.lines[row:row + 1] = new
    buf.row, buf.col = row + 1, len(new[1])
    buf.anchor = None
    buf.changed(row)


def new_class_source(package, name, kind):
    head = 'package %s;\n\n' % package if package else ''
    if kind == 'Interface':
        body = 'public interface %s {\n}\n' % name
    elif kind == 'Enum':
        body = 'public enum %s {\n}\n' % name
    elif kind == 'Record':
        body = 'public record %s() {\n}\n' % name
    elif kind == 'Annotation':
        body = 'public @interface %s {\n}\n' % name
    elif kind == 'Karel program':
        head += 'import stanford.karel.*;\n\n'
        body = ('public class %s extends SuperKarel {\n    public void run() {\n        \n    }\n}\n') % name
    elif kind == 'Main class':
        body = ('public class %s {\n    public static void main(String[] args) {\n        \n    }\n}\n') % name
    else:
        body = 'public class %s {\n}\n' % name
    return head + body


def finfo_row_after(info, member):
    return info.pos(member.close)[0] + 1


def finfo_row_close(info, t):
    return info.pos(t.close)[0] if t.close is not None else None
