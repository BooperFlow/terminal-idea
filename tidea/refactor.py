"""Text refactorings that work without a language server: Extract Variable / Method, Inline Variable,
Change Signature, plus helpers shared with inlay hints (call and argument parsing).

Everything here is pure (lists of lines in, lists of lines out) so it can be tested without the UI.
Lexing reuses the syntax highlighter, so strings and comments are never touched.
"""
import re

from .highlight import tokenize

BRACE_LANGS = ('java', 'c', 'cpp', 'rust', 'go', 'javascript', 'typescript', 'kotlin')
CONTROL = frozenset('if for while switch catch else do try synchronized return match loop when foreach elif with'.split())
KEYWORDS = frozenset('''abstract assert boolean break byte case catch char class const continue default do double else enum
extends final finally float for goto if implements import instanceof int interface long native new package private
protected public return short static strictfp super switch synchronized this throw throws transient try void volatile
while var record yield true false null and as async await def del elif except from global in is lambda nonlocal not or
pass raise with None True False self let mut fn impl pub use mod struct trait match loop crate Self where unsafe dyn
func go defer chan map range type select fallthrough function typeof delete instanceof undefined val fun when object
companion sizeof unsigned signed auto register extern typedef union inline constexpr nullptr template typename
namespace using operator virtual override delete'''.split())
IDENT_KINDS = ('ident', 'call', 'field', 'constant', 'self', 'method_decl')


# ---------------------------------------------------------------- lexing
def tokens(lines, lang):
    """[(row, start, end, kind)] for all lines (strings/comments are single tokens)."""
    out = []
    state = 0
    for r, line in enumerate(lines):
        toks, state = tokenize(line, state, lang)
        for s, e, k in toks:
            out.append((r, s, e, k))
    return out


def code_mask(line, toks):
    """The line with strings and comments blanked out (same length)."""
    chars = list(line)
    for s, e, k in toks:
        if k in ('string', 'comment', 'doc', 'escape'):
            for i in range(s, min(e, len(chars))):
                chars[i] = ' '
    return ''.join(chars)


def masked_lines(lines, lang):
    res, state = [], 0
    for line in lines:
        toks, state = tokenize(line, state, lang)
        res.append(code_mask(line, toks))
    return res


def indent_of(line):
    return line[:len(line) - len(line.lstrip())]


def unit_indent(lines):
    for l in lines:
        if l.startswith('\t'):
            return '\t'
    sizes = sorted({len(indent_of(l)) for l in lines if l.strip() and indent_of(l)})
    return ' ' * (sizes[0] if sizes and sizes[0] in (2, 4, 8) else 4)


# ---------------------------------------------------------------- blocks and statements
def block_end(masked, row, lang):
    """Last row of the block that opens on row (brace languages) or of the indented suite (Python)."""
    if lang == 'python':
        ind = len(indent_of(masked[row]))
        end = row
        for r in range(row + 1, len(masked)):
            if not masked[r].strip():
                continue
            if len(indent_of(masked[r])) <= ind:
                break
            end = r
        return end
    depth, opened = 0, False
    for r in range(row, len(masked)):
        for c in masked[r]:
            if c == '{':
                depth += 1
                opened = True
            elif c == '}':
                depth -= 1
                if opened and depth == 0:
                    return r
    return len(masked) - 1


_FUNC_HEAD = {
    'python': re.compile(r'^\s*(?:async\s+)?def\s+(\w+)\s*\('),
    'rust': re.compile(r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+|async\s+|unsafe\s+|extern\s+"[^"]*"\s+)*fn\s+(\w+)'),
    'go': re.compile(r'^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*[\[(]'),
    'kotlin': re.compile(r'^\s*(?:[\w@]+\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\('),
    'javascript': re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*(\w+)|(?:static\s+|async\s+|get\s+|set\s+)*(\w+)\s*\([^;]*\)\s*\{|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)'),
}
_FUNC_HEAD['typescript'] = re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+)*(?:function\s*\*?\s*(\w+)|(\w+)\s*(?:<[^>]*>)?\s*\([^;]*\)\s*(?::\s*[^{=]+)?\{|(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*(?::\s*[^=]+)?=>)')
_C_LIKE_HEAD = re.compile(r'^\s*(?!(?:return|else|if|for|while|switch|catch|do|try|new|throw|case|synchronized)\b)'
                          r'[\w<>\[\],.?:*&~\s@]*?\b(\w+)\s*\([^;]*$')


def function_name(line, lang):
    rx = _FUNC_HEAD.get(lang)
    if rx is not None:
        m = rx.match(line)
        if m:
            return next((g for g in m.groups() if g), None)
        return None
    m = _C_LIKE_HEAD.match(line)
    if m and m.group(1) not in CONTROL and m.group(1) not in KEYWORDS:
        return m.group(1)
    return None


def enclosing_function(lines, row, lang, masked=None):
    """(header_row, body_start_row, end_row, name) of the function around row, or None."""
    masked = masked or masked_lines(lines, lang)
    for h in range(min(row, len(lines) - 1), max(-1, row - 3000), -1):
        name = function_name(masked[h], lang)
        if not name:
            continue
        if lang == 'python':
            end = block_end(masked, h, lang)
            if end >= row:
                return h, h + 1, end, name
            continue
        # the body starts at the first '{' (the header may span a few lines)
        b = h
        while b < len(masked) and b < h + 8 and '{' not in masked[b] and ';' not in masked[b]:
            b += 1
        if b >= len(masked) or '{' not in masked[b]:
            continue
        end = block_end(masked, b, lang)
        if end >= row and (row > b or (row == b and h == b)):
            return h, b + 1, end, name
    return None


def statement_start(lines, row, lang, masked=None):
    """First row of the statement that contains row."""
    masked = masked or masked_lines(lines, lang)
    r = row
    while r > 0:
        prev = masked[r - 1].rstrip()
        if not prev:
            break
        if lang == 'python':
            depth = sum(prev.count(c) for c in '([{') - sum(prev.count(c) for c in ')]}')
            if prev.endswith('\\') or depth > 0:
                r -= 1
                continue
            break
        if prev.endswith((';', '{', '}', ':')) or prev.lstrip().startswith(('@', '#')):
            break
        if lang in ('go', 'kotlin', 'javascript', 'typescript', 'rust') and not prev.endswith((',', '(', '+', '-', '*', '/', '&&', '||', '.', '=', '?')):
            break
        r -= 1
    return r


# ---------------------------------------------------------------- argument lists
def matching_paren(text, i):
    """Index of the ')' matching the '(' at text[i] (text must be masked), or -1."""
    depth = 0
    pairs = {'(': ')', '[': ']', '{': '}'}
    stack = []
    for j in range(i, len(text)):
        c = text[j]
        if c in pairs:
            stack.append(pairs[c])
            depth += 1
        elif c in ')]}':
            if not stack or stack[-1] != c:
                return -1
            stack.pop()
            if not stack:
                return j
    return -1


def split_top_level(text, masked=None, sep=','):
    """Split text at top-level separators; returns [(start, end)] spans (masked text guides the split)."""
    masked = masked if masked is not None else text
    spans, depth, start = [], 0, 0
    angle = 0
    for i, c in enumerate(masked):
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
        elif c == sep and depth == 0 and angle <= 0:
            spans.append((start, i))
            start = i + 1
    spans.append((start, len(text)))
    if len(spans) == 1 and not text.strip():
        return []
    return spans


def split_params(text):
    """Parameter list text -> [param source strings] (top-level commas only)."""
    return [text[s:e].strip() for s, e in split_top_level(text) if text[s:e].strip()]


def param_name(p, lang):
    """Name of a declared parameter ('int x', 'x: i32', 'x int', 'x=3', '*args', 'final String... names')."""
    p = p.strip()
    if not p:
        return ''
    p = re.sub(r'@\w+(?:\([^)]*\))?\s*', '', p)
    if lang in ('python',):
        p = p.split('=')[0].split(':')[0].strip().lstrip('*')
        return p
    if lang in ('rust', 'kotlin', 'typescript', 'javascript'):
        p = p.split('=')[0]
        head = p.split(':')[0].strip()
        head = re.sub(r'^(?:mut|val|var|readonly|public|private|protected|vararg|ref)\s+', '', head).strip()
        head = head.lstrip('&').lstrip('.').strip()
        m = re.search(r'(\w+)\??$', head)
        return m.group(1) if m else head
    if lang == 'go':
        return p.split()[0] if p.split() else p
    p = p.split('=')[0].strip()
    p = re.sub(r'\[\s*\d*\s*\]$', '', p).strip()
    m = re.search(r'(\w+)\s*$', p)
    return m.group(1) if m else p


def param_type(p, lang):
    p = re.sub(r'@\w+(?:\([^)]*\))?\s*', '', p.strip())
    name = param_name(p, lang)
    if lang in ('rust', 'kotlin', 'typescript', 'python') and ':' in p:
        return p.split(':', 1)[1].split('=')[0].strip()
    if lang == 'go':
        parts = p.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ''
    if lang in ('java', 'c', 'cpp'):
        i = p.rfind(name)
        return re.sub(r'^\s*final\s+', '', p[:i]).strip() if i > 0 else ''
    return ''


# ---------------------------------------------------------------- declarations
_PRIMS = frozenset('int long short byte char boolean float double void unsigned signed bool size_t auto var String'.split())


def local_declarations(lines, masked, r1, r2, lang):
    """{name: type} of variables declared in rows r1..r2 (params included when the header is in range)."""
    decls = {}
    for r in range(r1, min(r2 + 1, len(lines))):
        m_line = masked[r]
        line = lines[r]
        name = function_name(m_line, lang)
        if name:
            i = m_line.find('(', m_line.find(name) + len(name)) if name in m_line else m_line.find('(')
            if i >= 0:
                j = matching_paren(m_line, i)
                if j > i:
                    inner = line[i + 1:j]
                    for s, e in split_top_level(inner, m_line[i + 1:j]):
                        p = inner[s:e]
                        n = param_name(p, lang)
                        if n and n not in ('self', 'this'):
                            decls[n] = param_type(p, lang)
        if lang == 'python':
            for m in re.finditer(r'^\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s*(?::\s*([^=]+))?=(?!=)', m_line):
                for n in m.group(1).split(','):
                    decls.setdefault(n.strip(), (m.group(2) or '').strip())
            for m in re.finditer(r'\bfor\s+([\w\s,]+?)\s+in\b', m_line):
                for n in m.group(1).split(','):
                    decls.setdefault(n.strip(), '')
            for m in re.finditer(r'\bas\s+(\w+)', m_line):
                decls.setdefault(m.group(1), '')
        elif lang == 'rust':
            for m in re.finditer(r'\blet\s+(?:mut\s+)?(\w+)\s*(?::\s*([^=;]+))?', m_line):
                decls.setdefault(m.group(1), (m.group(2) or '').strip() or _rust_literal_type(line[m.end():]))
            for m in re.finditer(r'\bfor\s+(\w+)\s+in\b', m_line):
                decls.setdefault(m.group(1), '')
        elif lang == 'go':
            for m in re.finditer(r'\b(\w+(?:\s*,\s*\w+)*)\s*:=', m_line):
                for n in m.group(1).split(','):
                    decls.setdefault(n.strip(), '')
            for m in re.finditer(r'\bvar\s+(\w+)\s+([^=\n]+?)\s*(?:=|$)', m_line):
                decls.setdefault(m.group(1), m.group(2).strip())
        elif lang in ('javascript', 'typescript', 'kotlin'):
            for m in re.finditer(r'\b(?:let|const|var|val)\s+(\w+)\s*(?::\s*([^=;]+))?', m_line):
                decls.setdefault(m.group(1), (m.group(2) or '').strip())
            for m in re.finditer(r'\bfor\s*\(\s*(?:val|var|let|const)?\s*(\w+)\s+(?:in|of)\b', m_line):
                decls.setdefault(m.group(1), '')
        else:
            for m in re.finditer(r'(?:^|[(;,{]|\bfinal\s)\s*((?:[A-Za-z_][\w.]*(?:\s*<[^;=()]*>)?(?:\s*\[\s*\])*[\s*&]+)+?)([A-Za-z_]\w*)\s*(?=[=;,:)\[]|$)', m_line):
                typ, name = m.group(1).strip(), m.group(2)
                first = typ.split()[0] if typ.split() else ''
                if first in CONTROL or first in ('return', 'new', 'throw', 'case', 'else', 'goto', 'delete', 'import', 'package'):
                    continue
                if name in KEYWORDS and name not in ('var',):
                    continue
                if first in KEYWORDS and first not in _PRIMS and first not in ('final', 'const', 'static', 'struct', 'unsigned', 'signed', 'long', 'short'):
                    continue
                decls.setdefault(name, re.sub(r'^(?:final|static)\s+', '', typ).strip())
    return decls


def _rust_literal_type(rest):
    rest = rest.strip().lstrip('=').strip()
    if re.match(r'^-?\d+\.\d', rest):
        return 'f64'
    if re.match(r'^-?\d+', rest):
        return 'i32'
    if rest.startswith('"'):
        return '&str'
    if rest.startswith(('String::', 'format!')) or '.to_string()' in rest.split(';')[0]:
        return 'String'
    if rest.startswith(('true', 'false')):
        return 'bool'
    return ''


def literal_type(expr, lang):
    e = expr.strip()
    num_int = re.fullmatch(r'-?\d+[lLuU]*', e)
    num_f = re.fullmatch(r'-?\d+\.\d*(?:[eE][+-]?\d+)?[fFdD]?', e)
    if lang == 'c':
        if num_int:
            return 'long' if e[-1:] in 'lL' else 'int'
        if num_f:
            return 'float' if e[-1:] in 'fF' else 'double'
        if e.startswith('"'):
            return 'const char *'
        if e.startswith("'"):
            return 'char'
        if re.search(r'[<>]=?|==|!=|&&|\|\|', e):
            return 'int'
        return '__auto_type'
    if lang == 'java':
        if num_int:
            return 'long' if e[-1:] in 'lL' else 'int'
        if num_f:
            return 'float' if e[-1:] in 'fF' else 'double'
        if e.startswith('"'):
            return 'String'
        if e.startswith("'"):
            return 'char'
        if e in ('true', 'false') or re.search(r'[<>]=?|==|!=|&&|\|\|', e):
            return 'boolean'
        m = re.match(r'new\s+([\w.]+(?:<[^>]*>)?)\s*\(', e)
        if m:
            return m.group(1)
        return ''
    return ''


def declaration(lang, name, expr, typ=''):
    """Source text of a local variable declaration."""
    if lang == 'python':
        return '%s = %s' % (name, expr)
    if lang == 'rust':
        return 'let %s = %s;' % (name, expr)
    if lang == 'go':
        return '%s := %s' % (name, expr)
    if lang in ('javascript', 'typescript'):
        return 'const %s = %s;' % (name, expr)
    if lang == 'kotlin':
        return 'val %s = %s' % (name, expr)
    if lang == 'cpp':
        return '%s %s = %s;' % (typ or 'auto', name, expr)
    if lang == 'c':
        t = typ or literal_type(expr, 'c')
        sep = '' if t.endswith('*') else ' '
        return '%s%s%s = %s;' % (t, sep, name, expr)
    return '%s %s = %s;' % (typ or literal_type(expr, 'java') or 'var', name, expr)


def suggest_name(expr, taken=()):
    """IntelliJ-style variable name for an expression."""
    e = expr.strip()
    m = re.search(r'(?:\.|^)(?:get|is|to|as|read|create|new|find|compute|calc)?([A-Z]?\w*?)\s*\([^()]*\)\s*$', e)
    base = ''
    if m and m.group(1):
        base = m.group(1)
    else:
        m = re.match(r'new\s+([\w.]+)', e)
        if m:
            base = m.group(1).rsplit('.', 1)[-1]
        elif e.startswith(('"', "'")):
            base = 'text'
        elif re.fullmatch(r'-?\d+', e):
            base = 'number' if len(e) > 1 else 'i'
        elif re.fullmatch(r'-?\d*\.\d+', e):
            base = 'value'
        else:
            words = re.findall(r'[A-Za-z_]\w*', e)
            base = words[-1] if words else 'value'
    base = re.sub(r'\W', '', base) or 'value'
    base = base[0].lower() + base[1:]
    if base in KEYWORDS or not base:
        base = 'value'
    name, i = base, 2
    while name in taken:
        name = '%s%d' % (base, i)
        i += 1
    return name


# ---------------------------------------------------------------- Extract Variable
def occurrences(lines, masked, expr, r1, r2):
    """[(row, col)] of expr on token boundaries in rows r1..r2 (code only)."""
    res = []
    target = expr.strip()
    if not target:
        return res
    for r in range(r1, min(r2 + 1, len(lines))):
        line = lines[r]
        start = 0
        while True:
            i = line.find(target, start)
            if i < 0:
                break
            e = i + len(target)
            ok_bounds = (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == '_') or not (target[0].isalnum() or target[0] == '_')) and \
                (e >= len(line) or not (line[e].isalnum() or line[e] == '_') or not (target[-1].isalnum() or target[-1] == '_'))
            # the occurrence must be code: its first and last characters are not blanked out
            in_code = masked[r][i] == line[i] and masked[r][e - 1] == line[e - 1]
            if ok_bounds and in_code and not (i > 0 and line[i - 1] == '.'):
                res.append((r, i))
            start = i + 1
    return res


def extract_variable(lines, lang, row, c1, c2, name, replace_all=True, typ=''):
    """Returns (new_lines, (decl_row, name_col), count) or an error string."""
    if row >= len(lines):
        return 'Nothing selected'
    expr = lines[row][c1:c2]
    if not expr.strip():
        return 'Select an expression first'
    lead = len(expr) - len(expr.lstrip())
    c1 += lead
    expr = expr.strip()
    c2 = c1 + len(expr)
    masked = masked_lines(lines, lang)
    ms = masked[row][c1:c2]
    if ms.count('(') != ms.count(')') or ms.count('[') != ms.count(']') or ms.count('{') != ms.count('}'):
        return 'The selection is not a complete expression'
    if ';' in ms or re.search(r'(?<![=!<>+\-*/%&|^])=(?!=)', ms) or re.match(r'\s*(?:return|let|var|val|const|if|for|while)\b', ms):
        return 'Select an expression (not a statement or an assignment)'
    fn = enclosing_function(lines, row, lang, masked)
    lo, hi = (fn[1], fn[2]) if fn else (0, len(lines) - 1)
    occ = occurrences(lines, masked, expr, lo, hi) if replace_all else [(row, c1)]
    if (row, c1) not in occ:
        occ.append((row, c1))
    occ.sort()
    if not replace_all:
        occ = [(row, c1)]
    first_row = occ[0][0]
    ins = statement_start(lines, first_row, lang, masked)
    ind = indent_of(lines[ins])
    new = list(lines)
    # replace right-to-left on each line
    for r, c in sorted(occ, reverse=True):
        new[r] = new[r][:c] + name + new[r][c + len(expr):]
    decl = ind + declaration(lang, name, expr, typ)
    new.insert(ins, decl)
    col = decl.find(name, len(ind))
    return new, (ins, col), len(occ)


# ---------------------------------------------------------------- Inline Variable
def _decl_rx(lang, name):
    n = re.escape(name)
    if lang == 'python':
        return re.compile(r'^(\s*)%s\s*(?::[^=]+)?=(?!=)\s*(.+?)\s*$' % n)
    if lang == 'rust':
        return re.compile(r'^(\s*)let\s+(?:mut\s+)?%s\s*(?::[^=]+)?=\s*(.+?)\s*;\s*$' % n)
    if lang == 'go':
        return re.compile(r'^(\s*)(?:%s\s*:=|var\s+%s\b[^=]*=)\s*(.+?)\s*$' % (n, n))
    if lang in ('javascript', 'typescript'):
        return re.compile(r'^(\s*)(?:const|let|var)\s+%s\s*(?::[^=]+)?=\s*(.+?)\s*;?\s*$' % n)
    if lang == 'kotlin':
        return re.compile(r'^(\s*)(?:val|var)\s+%s\s*(?::[^=]+)?=\s*(.+?)\s*$' % n)
    return re.compile(r'^(\s*)(?:final\s+|const\s+|static\s+)*[\w<>\[\],.?\s*&:]*?\b%s\s*=\s*(.+?)\s*;\s*$' % n)


def _needs_parens(expr):
    e = expr.strip()
    if re.fullmatch(r'[\w.$]+(\s*\([^()]*\))?(\.[\w$]+(\s*\([^()]*\))?)*', e) or re.fullmatch(r'"[^"]*"|\'[^\']*\'|-?[\d.]+\w*', e):
        return False
    if e.startswith('(') and matching_paren(e, 0) == len(e) - 1:
        return False
    return bool(re.search(r'[-+*/%<>=!&|?:^]| and | or | if ', e))


def identifier_at(line, col):
    for m in re.finditer(r'[A-Za-z_Ѐ-ӿ][\wЀ-ӿ]*', line):
        if m.start() <= col <= m.end():
            return m.group(), m.start()
    return None, None


def inline_variable(lines, lang, row, col):
    """Inline the local variable at (row, col). Returns (new_lines, count) or an error string."""
    name, _ = identifier_at(lines[row], col)
    if not name:
        return 'Put the caret on a variable'
    masked = masked_lines(lines, lang)
    fn = enclosing_function(lines, row, lang, masked)
    lo, hi = (fn[1], fn[2]) if fn else (0, len(lines) - 1)
    rx = _decl_rx(lang, name)
    decl_row, expr = None, None
    for r in range(row, lo - 1, -1):
        m = rx.match(lines[r])
        if m and masked[r].strip():
            decl_row, expr = r, m.group(2)
            break
    if decl_row is None:
        return "Cannot find a single-line declaration of '%s' with an initializer" % name
    if lang == 'python' and fn is None and indent_of(lines[decl_row]):
        pass
    # writes after the declaration make inlining unsafe
    assign = re.compile(r'(?<![\w.$])%s\s*(?:[-+*/%%&|^]|<<|>>)?=(?!=)|(?<![\w.$])%s\s*(?:\+\+|--)|(?:\+\+|--)\s*%s\b' %
                        ((re.escape(name),) * 3))
    end = hi
    if lang == 'python':
        end = block_end(masked, fn[0], lang) if fn else len(lines) - 1
    uses = []
    for r in range(decl_row + 1, end + 1):
        if assign.search(masked[r]):
            return "'%s' is assigned again at line %d — cannot inline" % (name, r + 1)
        for m in re.finditer(r'(?<![\w.$])%s(?![\w$])' % re.escape(name), masked[r]):
            if lang in ('java', 'kotlin', 'c', 'cpp') and masked[r][m.end():].lstrip().startswith('('):
                continue        # a method with the same name, not the variable
            if lang == 'python' and masked[r][m.end():].lstrip().startswith('=') and not masked[r][m.end():].lstrip().startswith('=='):
                continue
            uses.append((r, m.start()))
    rep = '(%s)' % expr if _needs_parens(expr) else expr
    new = list(lines)
    for r, c in sorted(uses, reverse=True):
        new[r] = new[r][:c] + rep + new[r][c + len(name):]
    del new[decl_row]
    return new, len(uses)


# ---------------------------------------------------------------- Extract Method
_ASSIGN_TARGET = re.compile(r'(?<![\w.$])([A-Za-z_]\w*)\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)|(?<![\w.$])([A-Za-z_]\w*)\s*(?:\+\+|--)|(?:\+\+|--)\s*([A-Za-z_]\w*)')


def _idents(masked_rows):
    seen = []
    for text in masked_rows:
        for m in re.finditer(r'(?<![\w.$])(?<!::)([A-Za-z_Ѐ-ӿ][\wЀ-ӿ]*)', text):
            n = m.group(1)
            if n not in KEYWORDS and n not in seen:
                seen.append(n)
    return seen


def _reindent(rows, old_ind, new_ind):
    out = []
    for l in rows:
        if not l.strip():
            out.append('')
        elif l.startswith(old_ind):
            out.append(new_ind + l[len(old_ind):])
        else:
            out.append(new_ind + l.lstrip())
    return out


def extract_method(lines, lang, r1, r2, name):
    """Move rows r1..r2 into a new function. Returns (new_lines, (row, col) of the new name) or an error string."""
    while r1 < r2 and not lines[r1].strip():
        r1 += 1
    while r2 > r1 and not lines[r2].strip():
        r2 -= 1
    masked = masked_lines(lines, lang)
    fn = enclosing_function(lines, r1, lang, masked)
    if not fn:
        return 'Select statements inside a function or method'
    h, body, end, fname = fn
    if r1 < body or r2 >= end + (1 if lang == 'python' else 0):
        return 'Select whole statements inside one function body'
    sel = masked[r1:r2 + 1]
    if lang != 'python':
        bal = sum(l.count('{') - l.count('}') for l in sel)
        if bal != 0:
            return 'The selection must contain whole blocks ({ and } balanced)'
    for l in sel:
        if re.search(r'(?<![\w$])(return|break|continue|yield)(?![\w$])', l):
            return 'The selection contains return/break/continue — extract a smaller piece'
    before = local_declarations(lines, masked, h, r1 - 1, lang)
    inside = local_declarations(lines, masked, r1, r2, lang)
    used = _idents(sel)
    after_used = set(_idents(masked[r2 + 1:end + 1]))
    params = [n for n in used if n in before and n not in ('self', 'this')]
    written = []
    for l in sel:
        for m in _ASSIGN_TARGET.finditer(l):
            n = m.group(1) or m.group(2) or m.group(3)
            if n not in written:
                written.append(n)
    outs = [n for n in written if (n in before or n in inside) and n in after_used]
    outs += [n for n in inside if n in after_used and n not in outs]
    multi_ok = lang in ('python', 'rust', 'go', 'javascript', 'typescript')
    if len(outs) > 1 and not multi_ok:
        return 'The code changes %d variables that are used later (%s) — a method can return only one' % (len(outs), ', '.join(outs))
    typed = lang in ('java', 'c', 'cpp', 'rust', 'go', 'kotlin', 'typescript')

    def tp(n):
        t = before.get(n) or inside.get(n) or ''
        if t in ('var', 'auto', '__auto_type', ''):
            return {'java': 'Object', 'c': 'int', 'cpp': 'auto', 'rust': '_', 'go': 'any', 'kotlin': 'Any', 'typescript': 'any'}.get(lang, '')
        return t
    unit = unit_indent(lines)
    head_line = lines[h]
    head_ind = indent_of(head_line)
    body_ind = head_ind + unit
    sel_ind = indent_of(lines[r1])
    body_rows = _reindent(lines[r1:r2 + 1], sel_ind, body_ind)
    is_static = bool(re.search(r'\bstatic\b', masked[h]))
    is_method = False
    self_name = None
    if lang == 'python':
        m = re.search(r'\(\s*(self|cls)\b', head_line)
        if m and head_ind:
            is_method, self_name = True, m.group(1)
    elif lang in ('javascript', 'typescript') and head_ind and not re.match(r'\s*(?:export\s+)?(?:async\s+)?function\b', head_line) \
            and not re.match(r'\s*(?:const|let|var)\b', head_line):
        is_method = True
    elif lang == 'kotlin' and head_ind:
        is_method = True
    # declared-inside outputs need a declaration at the call site
    ret = ''
    decl_outs = [n for n in outs if n in inside and n not in before]
    if outs:
        if len(outs) == 1:
            ret = tp(outs[0])
        elif lang == 'rust':
            ret = '(%s)' % ', '.join(tp(n) for n in outs)
        elif lang == 'go':
            ret = '(%s)' % ', '.join(tp(n) for n in outs)
    plist = []
    for n in params:
        t = tp(n)
        if lang in ('java', 'c', 'cpp'):
            plist.append('%s %s' % (t, n) if not t.endswith('*') else '%s%s' % (t, n))
        elif lang == 'rust':
            plist.append('%s%s: %s' % ('mut ' if n in written else '', n, t))
        elif lang in ('kotlin', 'typescript'):
            plist.append('%s: %s' % (n, t))
        elif lang == 'go':
            plist.append('%s %s' % (n, t))
        else:
            plist.append(n)
    if lang == 'python' and is_method:
        plist.insert(0, self_name)
    ps = ', '.join(plist)
    if lang == 'python':
        header = '%sdef %s(%s):' % (head_ind, name, ps)
        footer = []
        if outs:
            footer = [body_ind + 'return ' + ', '.join(outs)]
        func = [header] + body_rows + footer
    else:
        if lang == 'java':
            header = '%sprivate %s%s %s(%s) {' % (head_ind, 'static ' if is_static else '', ret or 'void', name, ps)
        elif lang in ('c', 'cpp'):
            header = '%sstatic %s %s(%s) {' % (head_ind, ret or 'void', name, ps or ('void' if lang == 'c' else ''))
        elif lang == 'rust':
            header = '%sfn %s(%s)%s {' % (head_ind, name, ps, (' -> ' + ret) if ret else '')
        elif lang == 'go':
            header = '%sfunc %s(%s)%s {' % (head_ind, name, ps, (' ' + ret) if ret else '')
        elif lang == 'kotlin':
            header = '%sprivate fun %s(%s)%s {' % (head_ind, name, ps, (': ' + ret) if ret else '')
        elif lang == 'typescript':
            header = '%s%s%s(%s)%s {' % (head_ind, '' if is_method else 'function ', name, ps, (': ' + ret) if ret and len(outs) == 1 else '')
        else:
            header = '%s%s%s(%s) {' % (head_ind, '' if is_method else 'function ', name, ps)
        footer = []
        if outs:
            if lang == 'rust':
                footer = [body_ind + (outs[0] if len(outs) == 1 else '(%s)' % ', '.join(outs))]
            elif lang == 'go':
                footer = [body_ind + 'return ' + ', '.join(outs)]
            elif lang in ('javascript', 'typescript') and len(outs) > 1:
                footer = [body_ind + 'return [%s];' % ', '.join(outs)]
            else:
                footer = [body_ind + 'return %s;' % outs[0]]
        func = [header] + body_rows + footer + [head_ind + '}']
    # the call
    args = ', '.join(params)
    callee = name
    if lang == 'python' and is_method:
        callee = '%s.%s' % (self_name, name)
    elif lang in ('javascript', 'typescript') and is_method:
        callee = 'this.' + name
    call = '%s(%s)' % (callee, args)
    semi = '' if lang in ('python', 'go', 'kotlin') else ';'
    if not outs:
        call_line = call + semi
    elif len(outs) == 1:
        n = outs[0]
        if n in decl_outs:
            if lang == 'python':
                call_line = '%s = %s' % (n, call)
            elif lang == 'rust':
                call_line = 'let %s = %s;' % (n, call)
            elif lang == 'go':
                call_line = '%s := %s' % (n, call)
            elif lang in ('javascript', 'typescript'):
                call_line = 'let %s = %s;' % (n, call)
            elif lang == 'kotlin':
                call_line = 'var %s = %s' % (n, call)
            else:
                call_line = '%s %s = %s;' % (tp(n), n, call)
        else:
            call_line = '%s = %s%s' % (n, call, semi)
    else:
        if lang == 'python':
            call_line = '%s = %s' % (', '.join(outs), call)
        elif lang == 'rust':
            if decl_outs:
                call_line = 'let (%s) = %s;' % (', '.join(('mut ' + n) if n not in decl_outs else n for n in outs), call)
            else:
                call_line = '(%s) = %s;' % (', '.join(outs), call)
        elif lang == 'go':
            call_line = '%s %s %s' % (', '.join(outs), ':=' if decl_outs else '=', call)
        else:
            call_line = ('let [%s] = %s;' if decl_outs else '[%s] = %s;') % (', '.join(outs), call)
    new = list(lines)
    new[r1:r2 + 1] = [sel_ind + call_line]
    delta = 1 - (r2 - r1 + 1)
    end2 = end + delta
    if lang in ('c', 'cpp'):
        ins = statement_start(new, h, lang)
        while ins > 0 and new[ins - 1].strip().startswith(('//', '/*', '*', '@')):
            ins -= 1
        new[ins:ins] = func + ['']
        return new, (ins, func[0].find(name + '('))
    ins = end2 + 1
    gap = ['', ''] if lang == 'python' and not head_ind else ['']
    new[ins:ins] = gap + func
    return new, (ins + len(gap), func[0].find(name + '('))


# ---------------------------------------------------------------- calls and Change Signature
def find_calls(text, masked, name):
    """[(name_start, open_paren, close_paren)] of calls name(...) in a whole text."""
    res = []
    for m in re.finditer(r'(?<![\w$])%s\s*\(' % re.escape(name), masked):
        o = m.end() - 1
        c = matching_paren(masked, o)
        if c > o:
            res.append((m.start(), o, c))
    return res


def masked_text(text, lang):
    return '\n'.join(masked_lines(text.split('\n'), lang))


_DECL_PREFIX = re.compile(r'(?:\bdef|\bfn|\bfunc|\bfun|\bfunction|[\w>\]*&]\s)\s*$')


def is_declaration_call(masked, start):
    """True when name( at start is a declaration (def f(, void f(, fn f( …), not a call."""
    before = masked[max(0, start - 60):start]
    line_before = before.split('\n')[-1]
    if re.search(r'\b(?:return|new|else|throw|await|yield|case|in|of|not|and|or|is)\s*$', line_before):
        return False
    if not line_before.strip():
        return False
    return bool(_DECL_PREFIX.search(line_before)) and not re.search(r'[=(,+\-*/!&|?:]\s*$', line_before)


def change_signature_text(text, lang, old_name, new_name, old_params, new_params, defaults, decl_pos=None):
    """Rewrite one file: the declaration at decl_pos (offset of the name) and every call of old_name.

    old_params / new_params: lists of parameter source strings; defaults: {param_name: value for new ones}.
    Returns (new_text, number_of_calls_changed).
    """
    masked = masked_text(text, lang)
    old_names = [param_name(p, lang) for p in old_params]
    new_names = [param_name(p, lang) for p in new_params]
    edits = []
    count = 0
    for start, o, c in find_calls(text, masked, old_name):
        if decl_pos is not None and start == decl_pos:
            edits.append((start, c + 1, new_name + '(' + ', '.join(p.strip() for p in new_params) + ')'))
            continue
        if is_declaration_call(masked, start):
            continue
        inner, inner_m = text[o + 1:c], masked[o + 1:c]
        args = [inner[s:e].strip() for s, e in split_top_level(inner, inner_m)]
        if lang == 'python' or lang == 'kotlin':
            positional = [a for a in args if not re.match(r'^\w+\s*=(?!=)', a)]
            keywords = {re.match(r'^(\w+)', a).group(1): a for a in args if re.match(r'^\w+\s*=(?!=)', a)}
        else:
            positional, keywords = args, {}
        if len(positional) + len(keywords) != len([p for p in old_params if p.strip()]) and not keywords:
            continue        # another overload or a different function with the same name
        new_args = []
        for n in new_names:
            if n in keywords:
                new_args.append(keywords[n])
            elif n in old_names and old_names.index(n) < len(positional):
                new_args.append(positional[old_names.index(n)])
            elif n in defaults:
                new_args.append(defaults[n])
            elif n in old_names:
                continue
            else:
                new_args.append('TODO_' + n)
        edits.append((start, c + 1, new_name + '(' + ', '.join(new_args) + ')'))
        count += 1
    for s, e, rep in sorted(edits, reverse=True):
        text = text[:s] + rep + text[e:]
    return text, count


def declaration_at(lines, row, lang):
    """(name, decl_offset_in_text, params[list of str]) of the function declared on/around row."""
    masked = masked_lines(lines, lang)
    fn = None
    if function_name(masked[row], lang):
        fn = (row,)
    else:
        f = enclosing_function(lines, row, lang, masked)
        if f:
            fn = (f[0],)
    if not fn:
        return None
    h = fn[0]
    name = function_name(masked[h], lang)
    joined = '\n'.join(lines)
    mjoined = '\n'.join(masked)
    line_off = sum(len(l) + 1 for l in lines[:h])
    m = re.compile(r'(?<![\w$])%s\s*\(' % re.escape(name)).search(mjoined, line_off)
    if not m:
        return None
    o = m.end() - 1
    c = matching_paren(mjoined, o)
    if c < 0:
        return None
    inner, inner_m = joined[o + 1:c], mjoined[o + 1:c]
    params = [inner[s:e].strip() for s, e in split_top_level(inner, inner_m)]
    params = [p for p in params if p and p not in ('self', 'cls', '&self', '&mut self', 'mut self')] if lang in ('python', 'rust') else params
    return name, m.start(), params


def function_params_index(lines, lang):
    """{function name: [param names]} for functions declared in these lines (single-line headers)."""
    res = {}
    masked = masked_lines(lines, lang)
    for r, ml in enumerate(masked):
        name = function_name(ml, lang) if '(' in ml else None
        if not name:
            continue
        i = ml.find('(', ml.find(name) + len(name))
        if i < 0:
            continue
        j = matching_paren(ml, i)
        if j < 0:
            continue
        inner = lines[r][i + 1:j]
        names = [param_name(inner[s:e], lang) for s, e in split_top_level(inner, ml[i + 1:j])]
        names = [n for n in names if n and n not in ('self', 'cls', 'this')]
        if name in res and len(res[name] or ()) != len(names):
            res[name] = None        # overloaded: ambiguous
        else:
            res.setdefault(name, names)
    return {k: v for k, v in res.items() if v is not None}
