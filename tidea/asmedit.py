"""Editing assembly: formatting (the machine code stays the same) and extracting lines into a procedure."""
import re

from . import asm

INDENT = '    '
_OUTER = re.compile(r'(section|segment|global|extern|common|default|bits|use16|use32|use64|org|cpu|\[|%|#)', re.I)
_DATA = re.compile(r'([^\W\d][\w$.]*:?)\s+((?:times\s+\S+\s+)?(?:d[bwdqtoy]|res[bwdqto]|equ|\.(?:asci[iz]|string|byte|word|short|long|int|quad|zero|space|skip)))\b(?!\s*:)\s*(.*)$', re.I)


def _states(lines, gas):
    """Lexer state at the start of every line, and after the last one."""
    res = [0]
    for line in lines:
        res.append(asm.tokenize(line, res[-1], gas)[1])
    return res


def _split_comment(line, gas):
    """-> (code without trailing blanks, comment)"""
    for s, _, kind in asm.tokenize(line, 0, gas)[0]:
        if kind == 'comment':
            return line[:s].rstrip(), line[s:].rstrip()
    return line.rstrip(), ''


def _spaces(code, gas):
    """One blank between words and after the commas that separate operands; strings stay as they are."""
    out, depth, i = [], 0, 0
    strings = {s: e for s, e, kind in asm.tokenize(code, 0, gas)[0] if kind == 'string'}
    while i < len(code):
        if i in strings:
            out.append(code[i:strings[i]])
            i = strings[i]
            continue
        c = code[i]
        depth += (c in '([{') - (c in ')]}')
        if c.isspace():
            if out and out[-1] != ' ':
                out.append(' ')
        elif c == ',' and depth <= 0:
            if out and out[-1] == ' ':
                out.pop()
            out.append(', ')
            while i + 1 < len(code) and code[i + 1].isspace():
                i += 1
        else:
            out.append(c)
        i += 1
    return ''.join(out).strip()


def _code(line, gas):
    """The formatted code of a line without its comment."""
    text = line.strip()
    outer = not line[:1].isspace()
    if re.match(r'\.?[^\W\d][\w$.]*\s*:(?!:)', text) or re.match(r'\d+:', text) and gas:
        label, rest = re.match(r'([^:]*?)\s*:(.*)$', text, re.S).groups()
        rest = _spaces(rest, gas)
        return label + ':' + (' ' + rest if rest else '')
    if _DATA.match(text) and not re.match(r'(times|d[bwdqtoy]|res[bwdqto])\b', text, re.I):
        return _spaces(text, gas)
    if outer and (_OUTER.match(text) or gas and text[0] == '.'):
        return _spaces(text, gas)
    word = re.match(r'[\w.]+', text)
    known = word and word.group().lower() in asm.INSTRUCTIONS | {'times', 'align', 'db', 'dw', 'dd', 'dq'}
    if outer and not known:                        # a macro call, or a label without a colon
        return _spaces(text, gas)
    return INDENT + _spaces(text, gas)


def reformat(lines, gas):
    """The same lines with tidy blanks: labels at the margin, instructions indented, data and comments in columns."""
    states = _states(lines, gas)
    res, comments, fixed = [], [], []
    for i, line in enumerate(lines):
        keep = states[i] or states[i + 1] or line.rstrip().endswith('\\') or i and lines[i - 1].rstrip().endswith('\\') or \
            gas and ('/*' in line or ';' in line and not (asm.ARM or asm.MAC))
        code, comment = (line, '') if keep else _split_comment(line, gas)
        if not keep:
            if code.strip():
                code = _code(code, gas)
            elif comment:
                code, comment = (INDENT if line[:1].isspace() else '') + comment, ''
            else:
                code = ''
        res.append(code)
        comments.append(comment)
        fixed.append(bool(keep))
    i = 0
    while i < len(res):                            # data definitions below each other: one column for the directives
        j = i
        found = []
        while j < len(res) and not fixed[j] and _DATA.match(res[j]) and not res[j].startswith(INDENT):
            found.append(_DATA.match(res[j]).groups())
            j += 1
        if len(found) > 1:
            w = max(len(n) for n, _, _ in found)
            if w <= 24:
                res[i:j] = [('%s %s %s' % (n.ljust(w), d, rest)).rstrip() for n, d, rest in found]
        i = max(j, i + 1)
    i = 0
    while i < len(res):                            # comments behind neighbouring lines: one column
        j = i
        while j < len(res) and comments[j]:
            j += 1
        if j > i:
            w = max([len(c) for c in res[i:j] if len(c) <= 44] or [0])
            res[i:j] = ['%s  %s' % (c.ljust(w), t) for c, t in zip(res[i:j], comments[i:j])]
        i = max(j, i + 1)
    return res


# ======================================================================== extract a procedure
_JUMP = re.compile(r'\s*(?:[^\W\d][\w$]*\s*:\s*)?(?:j[a-z]+|loop[a-z]*)\s+(?:short\s+|near\s+)?(\*?[.\w$%\[(]+)', re.I)
_END = re.compile(r'\s*(?:[.\w$]+:\s*)?(?:retq?|retn|jmp|iretq?|hlt|ud2|syscall|int)\b', re.I)
_STACK = re.compile(r'(?<![\w$])%?[re]?sp\b|(?<!\w)(?:enter|leave|retq?|retn|iretq?|pushf\w*|popf\w*)\b', re.I)
_LABEL = re.compile(r'\s*(\.?[^\W\d][\w$]*|\d+)\s*:(?!:)')


def extract(lines, r1, r2, name, gas):
    """Move lines r1..r2 into a new procedure -> (new lines, row of the call, row of the procedure), or a text saying why not."""
    if asm.ARM or any(re.match(r'\s*(stp|ldp|adrp|ldr|bl)\b', x) for x in lines):
        return 'Extracting a procedure works for x86 assembly'
    if not re.fullmatch(r'[A-Za-z_]\w*', name) or name.lower() in asm.WORDS | asm.REGISTERS:
        return 'Not a valid name'
    states = _states(lines, gas)
    code = [('' if states[i] else _split_comment(x, gas)[0]) for i, x in enumerate(lines)]
    body = code[r1:r2 + 1]
    if any(states[i] for i in (r1, r2 + 1)) or not any(x.strip() for x in body):
        return 'Select the instructions to extract first'
    if any(re.search(r'(?<![\w$.])%s(?![\w$])' % re.escape(name), x) for x in code):
        return 'The name %s is already used' % name
    labels, depth = set(), 0
    for x in body:
        m = _LABEL.match(x)
        rest = x[m.end():] if m else x
        if m:
            if not gas and m.group(1)[0] != '.':
                return 'The selection contains the label %s: select only instructions and local labels' % m.group(1)
            labels.add(m.group(1))
        word = re.match(r'\s*([%.\w]+)', rest)
        word = word.group(1).lower() if word else ''
        if word and word not in asm.INSTRUCTIONS:
            return 'Only instructions can be extracted, not “%s”' % word
        if word.startswith('push'):
            depth += 1
        elif word.startswith('pop') and word != 'popcnt':
            depth -= 1
        if depth < 0 or _STACK.search(rest):
            return 'The selection uses the stack of this procedure'
    if depth:
        return 'The selection pushes values that are popped elsewhere'
    for x in body:
        m = _JUMP.match(x)
        if m:
            to = m.group(1)
            if (to[:-1] if re.fullmatch(r'\d+[bf]', to) else to) not in labels:
                return 'The selection jumps out to %s' % to
    outside = code[:r1] + code[r2 + 1:]
    for label in labels:
        use = r'(?<![\w$.])%s[bf](?!\w)' % label if label.isdigit() else r'(?<![\w$])%s(?![\w$])' % re.escape(label)
        if any(re.search(use, x) for x in outside):
            return 'The label %s in the selection is used outside of it' % label
    # after the end of this procedure: a place that is never reached from above
    at = None
    for i in range(r2 + 1, len(lines) + 1):
        nxt = next((x for x in code[i:] if x.strip()), '')
        m = _LABEL.match(nxt)
        if i > r2 + 1 and _END.match(code[i - 1]) and (not nxt or m and m.group(1)[0] != '.' and not m.group(1).isdigit()
                                                      or re.match(r'\s*\[?\s*(section|segment)\b|\s*\.(section|data|bss|text)\b', nxt, re.I)):
            at = i
            break
    if at is None:
        return 'No place for the procedure: this one has no end (ret or jmp)'
    before, after = [], []
    if any(re.search(r'(?<!\w)callq?\b', x, re.I) for x in body):
        # the stack has to stay aligned for the called functions; lea keeps the flags
        bits32 = any(asm._BITS32.match(x) for x in lines)
        reg, size = ('esp', 12) if bits32 else ('rsp', 40 if asm.WINDOWS else 8)
        att = gas and not any('.intel_syntax' in x for x in lines)
        form = INDENT + ('lea %%d(%%%%%s), %%%%%s' % (reg, reg) if att else 'lea %s, [%s%%+d]' % (reg, reg))
        before, after = [form % -size], [form % size]
    moved = [name + ':'] + before + lines[r1:r2 + 1] + after + [INDENT + 'ret']
    call = INDENT + 'call ' + name
    return lines[:r1] + [call] + lines[r2 + 1:at] + [''] + moved + lines[at:], r1, at - (r2 - r1) + 1
