"""Assembly: NASM (.asm, .nasm) and GNU as (.s, .S). Lexer, building with nasm/gcc, errors, instructions and registers."""
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ARM = platform.machine().lower() in ('aarch64', 'arm64')
WINDOWS, MAC = os.name == 'nt', sys.platform == 'darwin'

INSTRUCTIONS = frozenset('''mov movzx movsx movsxd movabs lea push pop pushf popf pushfq popfq xchg bswap cmpxchg xadd add adc sub sbb inc dec neg mul
imul div idiv and or xor not test cmp shl sal shr sar rol ror rcl rcr shld shrd bt bts btr btc bsf bsr popcnt lzcnt tzcnt jmp je jne jz jnz
ja jae jb jbe jg jge jl jle jc jnc jo jno js jns jp jnp jpe jpo jcxz jecxz jrcxz loop loope loopne call ret retn leave enter syscall sysenter int
int3 iret iretq hlt nop pause ud2 endbr64 cbw cwde cdqe cwd cdq cqo lahf sahf clc stc cmc cld std cli sti rep repe repz repne repnz lock
movsb movsw movsd movsq cmpsb cmpsw cmpsd cmpsq scasb scasw scasd scasq lodsb lodsw lodsd lodsq stosb stosw stosd stosq in out cpuid rdtsc
sete setne setz setnz setg setge setl setle seta setae setb setbe sets setns seto setno cmove cmovne cmovz cmovnz cmovg cmovge cmovl cmovle cmova
cmovae cmovb cmovbe cmovs cmovns movss movaps movups movapd movupd movdqa movdqu movd movq addss addsd addps addpd subss subsd subps subpd
mulss mulsd mulps mulpd divss divsd divps divpd sqrtss sqrtsd sqrtps sqrtpd minss minsd maxss maxsd comiss comisd ucomiss ucomisd cvtsi2ss
cvtsi2sd cvtss2si cvtsd2si cvttss2si cvttsd2si cvtss2sd cvtsd2ss xorps xorpd andps andpd orps orpd pxor por pand paddb paddw paddd paddq psubb psubw
psubd psubq pmulld pcmpeqb pcmpeqd pmovmskb shufps pshufd punpcklbw fld fst fstp fild fist fistp fadd fsub fmul fdiv fsqrt fsin fcos finit
movb movw movl addb addw addl addq subb subw subl subq cmpb cmpw cmpl cmpq leaq leal pushq popq callq retq incl incq decl decq imull imulq
xorl xorq andl andq orl orq testl testq testb shll shlq shrl shrq sarl sarq negl negq notq idivl idivq divq movzbl movsbl movslq movzwl cltq cltd cqto
ldr ldrb ldrh ldrsw ldp str strb strh stp adr adrp b bl blr br cbz cbnz tbz tbnz b.eq b.ne b.lt b.le b.gt b.ge b.lo b.hi adds subs madd msub sdiv udiv
movk movz movn mvn eor orr lsl lsr asr cmn csel cset svc brk'''.split())
REGISTERS = frozenset('''rax rbx rcx rdx rsi rdi rbp rsp rip r8 r9 r10 r11 r12 r13 r14 r15 eax ebx ecx edx esi edi ebp esp eip ax bx cx dx si di bp sp
al ah bl bh cl ch dl dh sil dil bpl spl cs ds es fs gs ss rflags eflags xzr wzr lr fp'''.split()
                      + ['r%d%s' % (i, s) for i in range(8, 16) for s in 'dwb'] + ['%smm%d' % (p, i) for p in 'xyz' for i in range(16)]
                      + ['%s%d' % (p, i) for p in 'xw' for i in range(31)] + ['st%d' % i for i in range(8)] + ['mm%d' % i for i in range(8)])
DIRECTIVES = frozenset('''section segment global extern common default rel abs bits use16 use32 use64 org align alignb db dw dd dq dt do resb resw resd resq
rest equ times incbin istruc iend struc endstruc at cpu'''.split())
SIZES = frozenset('byte word dword qword tword oword xmmword ymmword ptr short near far strict nosplit wrt'.split())
WORDS = INSTRUCTIONS | DIRECTIVES | SIZES | frozenset(r for r in REGISTERS if not re.match(r'[xyz]mm1|[xw]\d\d|w\d', r))

TEMPLATES = {
    'main': ('program with main', 'global main\n\nsection .text\nmain:\n    $END$\n    xor eax, eax\n    ret'),
    'start': ('program with _start (Linux)', 'global _start\n\nsection .text\n_start:\n    $END$\n    mov eax, 60\n    xor edi, edi\n    syscall'),
    'fn': ('function with a stack frame', '$END$:\n    push rbp\n    mov rbp, rsp\n    \n    pop rbp\n    ret'),
    'loop': ('loop from ecx to 0', '    mov ecx, $END$\n.next:\n    \n    dec ecx\n    jnz .next'),
    'msg': ('text and its length', 'msg: db "$END$", 10\nlen: equ $ - msg'),
}


def is_gas(path):
    return (path or '').lower().endswith('.s')


# ======================================================================== lexer
_NUMBER = re.compile(r'0[xX][\da-fA-F_]+|0[bB][01_]+|\d[\da-fA-F_]*[hH]\b|[01][01_]*[bB]\b|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?')
_WORD = re.compile(r'[^\W\d][\w$]*')
_DOTTED = re.compile(r'b\.\w+')            # ARM: b.eq


def tokenize(line, state, gas=False):
    """([(start, end, kind)], state); state 1 is inside /* */ (GNU as)."""
    toks, i, n = [], 0, len(line)
    if state == 1:
        j = line.find('*/')
        if j < 0:
            return ([(0, n, 'comment')] if n else []), 1
        toks.append((0, j + 2, 'comment'))
        i = j + 2
    first = True                                   # the instruction of the line is still to come
    while i < n:
        c = line[i]
        if c.isspace():
            i += 1
            continue
        if c == ';' and not (gas and not ARM and not MAC) or gas and (line.startswith('//', i) or c == '#' and not line[i + 1:i + 2].isdigit()):
            if not (gas and c == '#' and re.match(r'#\s*(include|define|undef|if|ifdef|ifndef|else|elif|endif)\b', line[i:])):
                toks.append((i, n, 'comment'))
                break
        if gas and line.startswith('/*', i):
            j = line.find('*/', i + 2)
            if j < 0:
                toks.append((i, n, 'comment'))
                return toks, 1
            toks.append((i, j + 2, 'comment'))
            i = j + 2
            continue
        if c == '"' or c in "'`" and not gas:
            j = i + 1
            while j < n and line[j] != c:
                j += 2 if line[j] == '\\' and (gas or c == '`') else 1
            j = min(n, j + 1)
            toks.append((i, j, 'string'))
            i = j
            continue
        m = _NUMBER.match(line, i)
        if m:
            toks.append((i, m.end(), 'number'))
            i = m.end()
            continue
        m = _WORD.match(line, i + 1 if c in '%.#@' else i)
        if not m:
            toks.append((i, i + 1, 'op'))
            if c == ';':                           # GNU as on x86: the next statement
                first = True
            i += 1
            continue
        low, e = m.group().lower(), m.end()
        label = re.match(r'\s*:(?!:)', line[e:])
        if c == '%' and low in REGISTERS:
            kind = 'builtin'
        elif c in '%#@' or c == '.' and first and not label and gas:
            kind = 'annotation'                    # %define, .section, #include
            first = first and c == '%'
        elif c == '.':                             # local label: the name without the dot
            toks.append((i, i + 1, 'op'))
            i += 1
            kind = 'method_decl' if first and label else 'ident'
        elif first and label:
            kind = 'method_decl'
        elif low in REGISTERS:
            kind = 'builtin'
        elif first:
            dotted = _DOTTED.match(line, i)
            e = dotted.end() if dotted else e
            kind = 'keyword' if dotted or low in INSTRUCTIONS else 'annotation' if low in DIRECTIVES else \
                'method_decl' if re.match(r'\s+(equ|d[bwdqt]|res[bwdq])\b', line[e:], re.I) else 'call'
            first = kind == 'method_decl' or low in ('rep', 'repe', 'repz', 'repne', 'repnz', 'lock', 'times')
        else:
            kind = 'annotation' if low in DIRECTIVES and low not in ('at', 'do') else 'keyword' if low in SIZES else 'ident'
        toks.append((i, e, kind))
        i = e
    return toks, 0


# ======================================================================== building
ENTRY = re.compile(r'^\s*(?:_start|_?main|WinMain)\s*:', re.M)
_START = re.compile(r'^\s*_start\s*:', re.M)
_BITS32 = re.compile(r'^\s*(?:\[?\s*bits\s+32\b|use32\b|\.code32\b)', re.M | re.I)
_EXTERN = re.compile(r'^\s*\[?\s*extern\b', re.M | re.I)


def nasm_exe():
    p = shutil.which('nasm')
    if not p and WINDOWS:
        for base in (os.environ.get('ProgramFiles'), os.path.join(os.environ.get('LOCALAPPDATA') or '', 'bin')):
            cand = os.path.join(base or '', 'NASM', 'nasm.exe')
            if os.path.exists(cand):
                return cand
    return p


def _read(path):
    from .textfile import read_text
    return read_text(path)


def sources_for(main_file):
    """The program and the files of the same kind in its folder that have no entry point of their own."""
    d = os.path.dirname(main_file)
    exts = ('.s',) if is_gas(main_file) else ('.asm', '.nasm')
    return [main_file] + [p for p in (os.path.join(d, n) for n in sorted(os.listdir(d)))
                          if p != main_file and p.lower().endswith(exts) and not ENTRY.search(_read(p))]


def _format(bits32):
    return ('win32' if bits32 else 'win64') if WINDOWS else ('macho32' if bits32 else 'macho64') if MAC else 'elf32' if bits32 else 'elf64'


def _need(gas):
    """(nasm or None, C compiler); RuntimeError when the tools are missing."""
    from .languages import INSTALL, compiler
    nasm, cc = nasm_exe(), compiler('c')
    if not gas and not nasm:
        raise RuntimeError('NASM is not installed: %s' % INSTALL['asm'])
    if not cc:
        raise RuntimeError('No %s compiler found. Install it: %s' % ('C', INSTALL['c']))
    return nasm, cc


def build_steps(src, exe):
    """[argv, …] to assemble and link a program with debug information."""
    gas = is_gas(src)
    nasm, cc = _need(gas)
    files = sources_for(src)
    text = '\n'.join(_read(f) for f in files)
    bits32, start = bool(_BITS32.search(text)), bool(_START.search(_read(src)))
    steps, objects = [], files
    if not gas:
        objects = []
        for i, f in enumerate(files):
            obj = os.path.join(os.path.dirname(exe), '%s-%d.o' % (os.path.splitext(os.path.basename(exe))[0], i))
            steps.append([nasm, '-f', _format(bits32), '-g'] + ([] if WINDOWS or MAC else ['-F', 'dwarf']) +
                         ['-I', os.path.dirname(f) + os.sep, '-o', obj, f])
            objects.append(obj)
        if MAC:
            cc = [cc, '-arch', 'x86_64']
    link = (cc if isinstance(cc, list) else [cc]) + ['-g'] + (['-m32'] if bits32 else [])
    if not WINDOWS and not MAC:
        link += ['-no-pie', '-Wl,-z,noexecstack']          # plain addresses (mov rsi, msg) work, as in most tutorials
    if start:
        link += ['-nostartfiles'] if gas or _EXTERN.search(text) else ['-nostdlib'] + ([] if WINDOWS or MAC else ['-static'])
        link += ['-Wl,-e,_start']
    return steps + [link + ['-o', exe] + objects]


def check(path, text):
    """Errors in unsaved text: [(path, row, col, severity, message)]."""
    gas = is_gas(path)
    try:
        nasm, cc = _need(gas)
    except RuntimeError:
        return []
    folder = os.path.dirname(path)
    with tempfile.TemporaryDirectory(prefix='tidea-asm-') as tmp:     # a failing assembler deletes its output file
        f, obj = os.path.join(tmp, os.path.basename(path)), os.path.join(tmp, 'check.o')
        with open(f, 'w', encoding='utf-8') as fh:
            fh.write(text + ('' if text.endswith('\n') else '\n'))
        cmd = [cc, '-c', '-I', folder, '-o', obj, f] if gas else \
            [nasm, '-f', _format(bool(_BITS32.search(text))), '-I', folder + os.sep, '-o', obj, f]
        try:
            r = subprocess.run(cmd, capture_output=True, cwd=folder, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return []
        found = parse_output(r.stderr.decode('utf-8', 'replace'), folder)
        return [(path, row, col, sev, msg) for p, row, col, sev, msg in found if os.path.basename(p) == os.path.basename(f)]


_DIAG = re.compile(r'^(?:\S*ld(?:\.\w+)?(?:\.exe)?: )?((?:[A-Za-z]:)?[^:]+):(\d+):(?:(\d+):)?(?:\(\.\w+\+\w+\):)?\s*'
                   r'(?:(fatal error|error|warning|Error|Warning|fatal|panic):\s*(.*)|(undefined reference to .*))$')


def parse_output(text, base_dir):
    """Messages of nasm, GNU as, clang and the linker."""
    out = []
    for line in text.splitlines():
        m = _DIAG.match(line.rstrip())
        if m:
            p = m.group(1)
            p = p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p))
            sev = 'WARNING' if (m.group(4) or '').lower() == 'warning' else 'ERROR'
            out.append((p, int(m.group(2)) - 1, int(m.group(3) or 1) - 1, sev, m.group(5) or m.group(6)))
    return out


# ======================================================================== new projects
def hello():
    """(file name, text) of a program for this computer."""
    if ARM:
        u = '_' if MAC else ''
        load = (lambda r, s: '    adrp %s, %s@PAGE\n    add %s, %s, %s@PAGEOFF\n' % (r, s, r, r, s)) if MAC else \
            (lambda r, s: '    adrp %s, %s\n    add %s, %s, :lo12:%s\n' % (r, s, r, r, s))
        # variadic arguments go on the stack on macOS and into registers elsewhere
        value = '    str x19, [sp, #-16]!\n' if MAC else '    mov w1, w19\n'
        clean = '    add sp, sp, #16\n' if MAC else ''
        return 'main.s', ('// Run: F5, debug: Shift+F9 (the registers are in the Variables list)\n.global {u}main\n\n.data\nhello: .asciz "Hello and welcome!\\n"\n'
                          'line:  .asciz "i = %d\\n"\n\n.text\n.align 2\n{u}main:\n    stp x29, x30, [sp, #-32]!\n    str x19, [sp, #16]\n').format(u=u) + \
            load('x0', 'hello') + '    bl %sprintf\n    mov w19, #1\nnext:\n' % u + value + load('x0', 'line') + '    bl %sprintf\n' % u + clean + \
            '    add w19, w19, #1\n    cmp w19, #5\n    b.le next\n\n    mov w0, #0\n    ldr x19, [sp, #16]\n    ldp x29, x30, [sp], #32\n    ret\n'
    u = '_' if MAC else ''
    a1, a2 = ('rcx', 'edx') if WINDOWS else ('rdi', 'esi')
    space = ('    sub rsp, 32           ; room the called functions may use (Windows)\n', '    add rsp, 32\n') if WINDOWS else ('', '')
    return 'main.asm', '''; Run: F5, debug: Shift+F9 (the registers are in the Variables list)
default rel
global {u}main
extern {u}printf

section .data
hello:  db "Hello and welcome!", 10, 0
line:   db "i = %d", 10, 0

section .text
{u}main:
    push rbx              ; keeps the stack aligned to 16 bytes
{before}    lea {a1}, [hello]
    xor eax, eax
    call {u}printf

    mov ebx, 1
.next:
    lea {a1}, [line]
    mov {a2}, ebx
    xor eax, eax
    call {u}printf
    inc ebx
    cmp ebx, 5
    jle .next

    xor eax, eax
{after}    pop rbx
    ret
'''.format(u=u, a1=a1, a2=a2, before=space[0], after=space[1])
