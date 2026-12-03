"""Supported languages: Java, C, C++, Python — detection, toolchains, templates, keywords."""
import os
import re
import shutil
import subprocess

LANGS = ('java', 'c', 'cpp', 'python')
LANG_NAMES = {'java': 'Java', 'c': 'C', 'cpp': 'C++', 'python': 'Python'}
EXTS = {
    'java': ('.java',),
    'c': ('.c', '.h'),
    'cpp': ('.cpp', '.cc', '.cxx', '.c++', '.hpp', '.hh', '.hxx', '.h++', '.ipp'),
    'python': ('.py', '.pyw'),
}
SOURCE_EXTS = {'java': ('.java',), 'c': ('.c',), 'cpp': ('.cpp', '.cc', '.cxx', '.c++'), 'python': ('.py',)}
COMMENT = {'java': '//', 'c': '//', 'cpp': '//', 'python': '#'}

C_KEYWORDS = frozenset('''auto break case char const continue default do double else enum extern float for goto if
inline int long register restrict return short signed sizeof static struct switch typedef union unsigned void
volatile while _Bool _Complex _Imaginary _Alignas _Alignof _Atomic _Generic _Noreturn _Static_assert _Thread_local
bool true false NULL nullptr typeof constexpr static_assert thread_local alignas alignof'''.split())
CPP_KEYWORDS = C_KEYWORDS | frozenset('''alignas alignof and and_eq asm bitand bitor catch char8_t char16_t char32_t class
compl concept consteval constexpr constinit const_cast co_await co_return co_yield decltype delete dynamic_cast explicit
export friend mutable namespace new noexcept not not_eq operator or or_eq private protected public reinterpret_cast
requires static_cast template this throw try typeid typename using virtual wchar_t xor xor_eq override final import
module std string vector map set'''.split()) - frozenset(['std', 'string', 'vector', 'map', 'set'])
PY_KEYWORDS = frozenset('''False None True and as assert async await break class continue def del elif else except
finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case
type'''.split())
PY_BUILTINS = frozenset('''abs all any ascii bin bool breakpoint bytearray bytes callable chr classmethod compile complex
delattr dict dir divmod enumerate eval exec filter float format frozenset getattr globals hasattr hash help hex id input
int isinstance issubclass iter len list locals map max memoryview min next object oct open ord pow print property range
repr reversed round set setattr slice sorted staticmethod str sum super tuple type vars zip Exception ValueError
TypeError KeyError IndexError RuntimeError StopIteration ZeroDivisionError FileNotFoundError OSError NotImplementedError
AttributeError ImportError NameError AssertionError ArithmeticError'''.split())
C_LIB = '''printf scanf puts gets fgets fputs putchar getchar malloc calloc realloc free memcpy memset memmove strlen
strcpy strncpy strcmp strncmp strcat strchr strstr sprintf snprintf fprintf fscanf fopen fclose fread fwrite feof
atoi atof strtol strtod rand srand time exit abs sqrt pow sin cos tan floor ceil fabs qsort bsearch EOF stdin stdout
stderr size_t FILE'''.split()
CPP_LIB = C_LIB + '''std::cout std::cin std::cerr std::endl std::string std::vector std::map std::unordered_map std::set
std::pair std::make_pair std::sort std::min std::max std::swap std::getline std::to_string std::stoi std::array
std::unique_ptr std::make_unique std::shared_ptr std::move std::find std::reverse std::accumulate std::size_t'''.split()

LIVE_TEMPLATES = {
    'c': {
        'main': ('main() function', 'int main(void) {\n    $END$\n    return 0;\n}'),
        'mainargs': ('main(argc, argv)', 'int main(int argc, char *argv[]) {\n    $END$\n    return 0;\n}'),
        'pf': ('printf', 'printf("$END$\\n");'),
        'sf': ('scanf', 'scanf("%d", &$END$);'),
        'fori': ('for loop', 'for (int i = 0; i < $END$; i++) {\n    \n}'),
        'inc': ('#include <stdio.h>', '#include <stdio.h>\n$END$'),
        'ifn': ('if NULL', 'if ($END$ == NULL) {\n    \n}'),
        'st': ('struct', 'typedef struct {\n    $END$\n} Name;'),
    },
    'cpp': {
        'main': ('main() function', 'int main() {\n    $END$\n    return 0;\n}'),
        'cout': ('std::cout', 'std::cout << $END$ << std::endl;'),
        'cin': ('std::cin', 'std::cin >> $END$;'),
        'fori': ('for loop', 'for (int i = 0; i < $END$; i++) {\n    \n}'),
        'iter': ('range-based for', 'for (auto& item : $END$) {\n    \n}'),
        'inc': ('#include <iostream>', '#include <iostream>\n$END$'),
        'cls': ('class', 'class Name {\npublic:\n    $END$\n};'),
    },
    'python': {
        'main': ('if __name__ == "__main__"', 'if __name__ == "__main__":\n    $END$'),
        'iter': ('for … in …', 'for item in $END$:\n    '),
        'itere': ('for i, item in enumerate(…)', 'for i, item in enumerate($END$):\n    '),
        'fori': ('for i in range(…)', 'for i in range($END$):\n    '),
        'def': ('function', 'def $END$():\n    pass'),
        'cls': ('class', 'class $END$:\n    def __init__(self):\n        pass'),
        'ifm': ('if __name__ == "__main__": main()', 'def main():\n    $END$\n\n\nif __name__ == "__main__":\n    main()'),
        'with': ('with open(…)', 'with open($END$, encoding="utf-8") as f:\n    '),
        'try': ('try/except', 'try:\n    $END$\nexcept Exception as e:\n    print(e)'),
        'pr': ('print', 'print($END$)'),
    },
}

HELLO = {
    'c': ('main.c', '#include <stdio.h>\n\nint main(void) {\n    printf("Hello and welcome!\\n");\n\n'
                    '    for (int i = 1; i <= 5; i++) {\n        printf("i = %d\\n", i);\n    }\n    return 0;\n}\n'),
    'cpp': ('main.cpp', '#include <iostream>\n\nint main() {\n    std::cout << "Hello and welcome!" << std::endl;\n\n'
                        '    for (int i = 1; i <= 5; i++) {\n        std::cout << "i = " << i << std::endl;\n    }\n    return 0;\n}\n'),
    'python': ('main.py', 'def main():\n    print("Hello and welcome!")\n\n    for i in range(1, 6):\n'
                          '        print(f"i = {i}")\n\n\nif __name__ == "__main__":\n    main()\n'),
}
if os.name == 'nt':
    INSTALL = {'c': 'winget install BrechtSanders.WinLibs.POSIX.UCRT  (gcc, g++, gdb)',
               'cpp': 'winget install BrechtSanders.WinLibs.POSIX.UCRT  (gcc, g++, gdb)',
               'python': 'winget install Python.Python.3.13', 'gdb': 'winget install BrechtSanders.WinLibs.POSIX.UCRT',
               'java': 'winget install EclipseAdoptium.Temurin.25.JDK'}
else:
    INSTALL = {'c': 'sudo apt install gcc gdb', 'cpp': 'sudo apt install g++ gdb', 'python': 'sudo apt install python3',
               'gdb': 'sudo apt install gdb', 'java': 'sudo apt install openjdk-25-jdk-headless'}
MAIN_RE = {
    'c': re.compile(r'^\s*(?:int|void)\s+main\s*\(', re.M),
    'cpp': re.compile(r'^\s*(?:int|auto|void)\s+main\s*\(', re.M),
    'python': re.compile(r'^if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:', re.M),
}


def lang_of(path, project_lang=None):
    if not path:
        return None
    p = path.lower()
    if p.endswith('.h'):
        return 'cpp' if project_lang == 'cpp' else 'c'
    for lang, exts in EXTS.items():
        if p.endswith(exts):
            return lang
    return None


def detect_project_language(root, limit=4000):
    """(best language, {lang: file count}) by counting source files (ignores build/output folders)."""
    counts = {l: 0 for l in LANGS}
    skip = {'.git', 'out', 'target', 'build', 'node_modules', '.idea', '.tidea', '__pycache__', 'venv', '.venv',
            'cmake-build-debug', 'cmake-build-release', 'dist'}
    seen = 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in skip and not d.startswith('.')]
        for fn in fns:
            seen += 1
            low = fn.lower()
            for lang in LANGS:
                if low.endswith(SOURCE_EXTS[lang]):
                    counts[lang] += 1
            if seen > limit:
                break
        if seen > limit:
            break
    for marker, lang in (('pom.xml', 'java'), ('build.gradle', 'java'), ('build.gradle.kts', 'java'),
                         ('pyproject.toml', 'python'), ('requirements.txt', 'python'), ('setup.py', 'python'),
                         ('CMakeLists.txt', 'cpp'), ('Makefile', None)):
        if lang and os.path.exists(os.path.join(root, marker)):
            counts[lang] += 5
    best = max(LANGS, key=lambda l: counts[l])
    return (best if counts[best] else None), counts


def has_main(text, lang):
    rx = MAIN_RE.get(lang)
    return bool(rx and rx.search(text))


def main_line(text, lang):
    rx = MAIN_RE.get(lang)
    m = rx.search(text) if rx else None
    return text.count('\n', 0, m.start()) + (1 if text[m.start()] == '\n' else 0) if m else None


# ------------------------------------------------------------------ toolchains
def compiler(lang):
    names = {'c': ('gcc', 'cc', 'clang'), 'cpp': ('g++', 'c++', 'clang++')}[lang]
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


_python_override = None


def set_python(path):
    global _python_override
    _python_override = path if path and os.path.isfile(path) else None


def python_exe():
    if _python_override:
        return _python_override
    from .osdep import python_candidates
    for name in python_candidates():
        p = shutil.which(name)
        if p and 'WindowsApps' not in p:          # skip the Microsoft Store stub
            return p
    return None


def tool_version(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        line = (r.stdout or r.stderr).strip().splitlines()[0]
        return line
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return ''


def c_standard(lang, config):
    return config.get('cstd' if lang == 'c' else 'cxxstd') or ('c17' if lang == 'c' else 'c++20')


def c_sources_for(main_file, lang):
    """The main file plus other sources in its folder that don't define main() (simple multi-file programs)."""
    d = os.path.dirname(main_file)
    srcs = [main_file]
    for fn in sorted(os.listdir(d)):
        p = os.path.join(d, fn)
        if p == main_file or not fn.lower().endswith(SOURCE_EXTS[lang]):
            continue
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                if not has_main(f.read(), lang):
                    srcs.append(p)
        except OSError:
            continue
    return srcs


def c_build_command(main_file, lang, out_exe, config, debug=True):
    cc = compiler(lang)
    if not cc:
        return None
    flags = ['-g', '-O0'] if debug else ['-O2']
    cmd = [cc, '-std=' + c_standard(lang, config), '-Wall', '-Wextra', '-fdiagnostics-plain-output',
           '-fno-diagnostics-color'] + flags + config.get('cflags', '').split() + ['-o', out_exe] + \
        c_sources_for(main_file, lang)
    if lang == 'c':
        cmd.append('-lm')
    cmd += config.get('ldflags', '').split()
    return cmd


_C_DIAG = re.compile(r'^(.+?):(\d+):(\d+): (fatal error|error|warning|note): (.*)$')


def parse_gcc_output(text, path_map=None):
    """gcc/g++ diagnostics -> [(path, row, col_byte, severity, message)]."""
    out = []
    for line in text.splitlines():
        m = _C_DIAG.match(line)
        if not m:
            continue
        path, row, col, sev, msg = m.group(1), int(m.group(2)) - 1, int(m.group(3)) - 1, m.group(4), m.group(5)
        if sev == 'note':
            continue
        path = (path_map or {}).get(path, path)
        out.append((os.path.realpath(path), row, col, 'ERROR' if 'error' in sev else 'WARNING', msg))
    return out
