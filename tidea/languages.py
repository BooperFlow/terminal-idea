"""Supported languages: Java, C, C++, Python, Rust, Go, JavaScript, TypeScript, Kotlin, assembly — detection, toolchains,
templates, keywords."""
import os
import re
import shutil
import subprocess

from . import asm

LANGS = ('java', 'c', 'cpp', 'python', 'rust', 'go', 'javascript', 'typescript', 'kotlin', 'asm')
OTHER_LANGS = LANGS[1:]          # everything except Java (which has its own compiler service)
LANG_NAMES = {'java': 'Java', 'c': 'C', 'cpp': 'C++', 'python': 'Python', 'rust': 'Rust', 'go': 'Go',
              'javascript': 'JavaScript', 'typescript': 'TypeScript', 'kotlin': 'Kotlin', 'asm': 'Assembly'}
EXTS = {
    'java': ('.java',),
    'c': ('.c', '.h'),
    'cpp': ('.cpp', '.cc', '.cxx', '.c++', '.hpp', '.hh', '.hxx', '.h++', '.ipp'),
    'python': ('.py', '.pyw'),
    'rust': ('.rs',),
    'go': ('.go',),
    'javascript': ('.js', '.mjs', '.cjs', '.jsx'),
    'typescript': ('.ts', '.mts', '.cts', '.tsx'),
    'kotlin': ('.kt', '.kts'),
    'asm': ('.asm', '.nasm', '.s'),
}
SOURCE_EXTS = {'java': ('.java',), 'c': ('.c',), 'cpp': ('.cpp', '.cc', '.cxx', '.c++'), 'python': ('.py',), 'rust': ('.rs',),
               'go': ('.go',), 'javascript': ('.js', '.mjs', '.cjs'), 'typescript': ('.ts', '.mts', '.cts'), 'kotlin': ('.kt',),
               'asm': ('.asm', '.nasm', '.s')}
COMMENT = {'java': '//', 'c': '//', 'cpp': '//', 'python': '#', 'rust': '//', 'go': '//', 'javascript': '//',
           'typescript': '//', 'kotlin': '//', 'asm': ';'}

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

RUST_KEYWORDS = frozenset('''as async await break const continue crate dyn else enum extern false fn for if impl in let loop
match mod move mut pub ref return self Self static struct super trait true type unsafe use where while union macro_rules
i8 i16 i32 i64 i128 isize u8 u16 u32 u64 u128 usize f32 f64 bool char str'''.split())
RUST_LIB = '''println! print! eprintln! eprint! format! vec! panic! assert! assert_eq! assert_ne! debug_assert! todo!
unimplemented! unreachable! write! writeln! matches! dbg! Vec String Option Some None Result Ok Err Box Rc Arc RefCell
Cell HashMap HashSet BTreeMap BTreeSet VecDeque Default Clone Copy Debug Display PartialEq Eq PartialOrd Ord Hash Iterator
IntoIterator From Into ToString std::io std::io::stdin std::collections std::fmt std::env::args read_line trim parse
unwrap expect iter into_iter collect map filter len push pop insert remove contains clone to_string as_str'''.split()

GO_KEYWORDS = frozenset('''break case chan const continue default defer else fallthrough for func go goto if import interface
map package range return select struct switch type var true false nil iota'''.split())
GO_TYPES = frozenset('''bool byte complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string uint uint8
uint16 uint32 uint64 uintptr any comparable'''.split())
GO_LIB = '''fmt.Println fmt.Printf fmt.Sprintf fmt.Scan fmt.Scanln fmt.Errorf len cap append make new copy delete panic recover
print println strings.Split strings.Join strings.Contains strings.TrimSpace strconv.Itoa strconv.Atoi os.Args os.Exit
bufio.NewReader bufio.NewScanner os.Stdin errors.New sort.Ints sort.Strings math.Sqrt math.Max math.Min time.Now'''.split()
JS_KEYWORDS = frozenset('''break case catch class const continue debugger default delete do else export extends finally for
function if import in instanceof let new return super switch this throw try typeof var void while with yield async await
of static get set true false null undefined NaN Infinity'''.split())
TS_KEYWORDS = JS_KEYWORDS | frozenset('''interface type enum implements private protected public readonly abstract declare
namespace module keyof infer as is satisfies never unknown any number string boolean bigint symbol object void'''.split())
JS_LIB = '''console.log console.error console.table Math.floor Math.random Math.max Math.min JSON.stringify JSON.parse
Array.from Object.keys Object.values Object.entries Promise setTimeout setInterval parseInt parseFloat String Number
Boolean Array Object Map Set Date Error RegExp require module.exports process.argv process.exit map filter reduce forEach
push pop slice splice join split includes indexOf length toString'''.split()
KOTLIN_KEYWORDS = frozenset('''as break class continue do else false for fun if in interface is null object package return super
this throw true try typealias typeof val var when while by catch constructor delegate dynamic field file finally get import
init param property receiver set setparam where actual abstract annotation companion const crossinline data enum expect
external final infix inline inner internal lateinit noinline open operator out override private protected public reified
sealed suspend tailrec vararg'''.split())
KOTLIN_TYPES = frozenset('Int Long Short Byte Double Float Boolean Char String Unit Any Nothing Array List MutableList Map '
                         'MutableMap Set MutableSet Pair'.split())
KOTLIN_LIB = '''println print readLine readln listOf mutableListOf mapOf mutableMapOf setOf arrayOf repeat require check
error TODO run let apply also with takeIf lazy forEach map filter first last size isEmpty joinToString toInt toString'''.split()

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
    'rust': {
        'main': ('fn main()', 'fn main() {\n    $END$\n}'),
        'pl': ('println!', 'println!("{}", $END$);'),
        'pld': ('println! debug', 'println!("{:?}", $END$);'),
        'fori': ('for i in 0..n', 'for i in 0..$END$ {\n    \n}'),
        'iter': ('for item in …', 'for item in $END$ {\n    \n}'),
        'fn': ('function', 'fn $END$() {\n    \n}'),
        'st': ('struct', '#[derive(Debug, Clone)]\nstruct $END$ {\n    \n}'),
        'impl': ('impl block', 'impl $END$ {\n    \n}'),
        'match': ('match', 'match $END$ {\n    _ => {}\n}'),
        'test': ('#[test] function', '#[test]\nfn $END$() {\n    \n}'),
        'tmod': ('tests module', '#[cfg(test)]\nmod tests {\n    use super::*;\n\n    #[test]\n    fn $END$() {\n        \n    }\n}'),
        'rl': ('read a line from stdin', 'let mut line = String::new();\nstd::io::stdin().read_line(&mut line).unwrap();\n$END$'),
    },
    'go': {
        'main': ('func main()', 'func main() {\n\t$END$\n}'),
        'pl': ('fmt.Println', 'fmt.Println($END$)'),
        'pf': ('fmt.Printf', 'fmt.Printf("%v\\n", $END$)'),
        'fori': ('for i := 0; i < n; i++', 'for i := 0; i < $END$; i++ {\n\t\n}'),
        'forr': ('for _, v := range …', 'for _, v := range $END$ {\n\t\n}'),
        'err': ('if err != nil', 'if err != nil {\n\treturn $END$err\n}'),
        'fn': ('function', 'func $END$() {\n\t\n}'),
        'st': ('struct', 'type $END$ struct {\n\t\n}'),
        'test': ('test function', 'func Test$END$(t *testing.T) {\n\t\n}'),
    },
    'javascript': {
        'log': ('console.log', 'console.log($END$);'),
        'fn': ('function', 'function $END$() {\n    \n}'),
        'af': ('arrow function', 'const $END$ = () => {\n    \n};'),
        'fori': ('for loop', 'for (let i = 0; i < $END$; i++) {\n    \n}'),
        'forof': ('for … of', 'for (const item of $END$) {\n    \n}'),
        'cls': ('class', 'class $END$ {\n    constructor() {\n        \n    }\n}'),
        'test': ('node:test case', "test('$END$', () => {\n    \n});"),
    },
    'typescript': {
        'log': ('console.log', 'console.log($END$);'),
        'fn': ('function', 'function $END$(): void {\n    \n}'),
        'af': ('arrow function', 'const $END$ = (): void => {\n    \n};'),
        'fori': ('for loop', 'for (let i = 0; i < $END$; i++) {\n    \n}'),
        'forof': ('for … of', 'for (const item of $END$) {\n    \n}'),
        'int': ('interface', 'interface $END$ {\n    \n}'),
        'cls': ('class', 'class $END$ {\n    constructor() {\n        \n    }\n}'),
    },
    'kotlin': {
        'main': ('fun main()', 'fun main() {\n    $END$\n}'),
        'pl': ('println', 'println($END$)'),
        'fori': ('for (i in 0 until n)', 'for (i in 0 until $END$) {\n    \n}'),
        'iter': ('for (item in …)', 'for (item in $END$) {\n    \n}'),
        'fn': ('function', 'fun $END$() {\n    \n}'),
        'dc': ('data class', 'data class $END$(val name: String)'),
        'when': ('when', 'when ($END$) {\n    else -> {}\n}'),
    },
    'asm': asm.TEMPLATES,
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
    'rust': ('main.rs', 'fn main() {\n    println!("Hello and welcome!");\n\n    for i in 1..=5 {\n'
                        '        println!("i = {i}");\n    }\n}\n'),
    'go': ('main.go', 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("Hello and welcome!")\n\n'
                      '\tfor i := 1; i <= 5; i++ {\n\t\tfmt.Println("i =", i)\n\t}\n}\n'),
    'javascript': ('main.js', 'function main() {\n    console.log("Hello and welcome!");\n\n    for (let i = 1; i <= 5; i++) {\n'
                              '        console.log(`i = ${i}`);\n    }\n}\n\nmain();\n'),
    'typescript': ('main.ts', 'function greet(name: string): string {\n    return `Hello, ${name}!`;\n}\n\n'
                              'console.log(greet("world"));\nfor (let i = 1; i <= 5; i++) {\n    console.log(`i = ${i}`);\n}\n'),
    'kotlin': ('Main.kt', 'fun main() {\n    println("Hello and welcome!")\n\n    for (i in 1..5) {\n'
                          '        println("i = $i")\n    }\n}\n'),
    'asm': asm.hello(),
}
if os.name == 'nt':
    INSTALL = {'c': 'winget install BrechtSanders.WinLibs.POSIX.UCRT  (gcc, g++, gdb)',
               'cpp': 'winget install BrechtSanders.WinLibs.POSIX.UCRT  (gcc, g++, gdb)',
               'python': 'winget install Python.Python.3.13', 'gdb': 'winget install BrechtSanders.WinLibs.POSIX.UCRT',
               'java': 'winget install EclipseAdoptium.Temurin.25.JDK', 'rust': 'winget install Rustlang.Rustup',
               'go': 'winget install GoLang.Go', 'javascript': 'winget install OpenJS.NodeJS.LTS',
               'typescript': 'winget install OpenJS.NodeJS.LTS  (Node 22.6+ runs .ts directly)',
               'kotlin': 'tidea --install-languages kotlin', 'asm': 'tidea --install-languages asm'}
elif asm.MAC:
    INSTALL = {'c': 'xcode-select --install', 'cpp': 'xcode-select --install', 'python': 'brew install python', 'gdb': 'brew install gdb',
               'java': 'brew install openjdk', 'rust': 'brew install rust', 'go': 'brew install go', 'javascript': 'brew install node',
               'typescript': 'brew install node', 'kotlin': 'brew install kotlin', 'asm': 'brew install nasm'}
else:
    INSTALL = {'c': 'sudo apt install gcc gdb', 'cpp': 'sudo apt install g++ gdb', 'python': 'sudo apt install python3',
               'gdb': 'sudo apt install gdb', 'java': 'sudo apt install openjdk-25-jdk-headless',
               'rust': 'sudo apt install rustc cargo', 'go': 'sudo apt install golang-go',
               'javascript': 'sudo apt install nodejs', 'typescript': 'sudo apt install nodejs node-typescript',
               'kotlin': 'tidea --install-languages kotlin', 'asm': 'sudo apt install nasm gcc gdb'}
MAIN_RE = {
    'c': re.compile(r'^\s*(?:int|void)\s+main\s*\(', re.M),
    'cpp': re.compile(r'^\s*(?:int|auto|void)\s+main\s*\(', re.M),
    'python': re.compile(r'^if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:', re.M),
    'rust': re.compile(r'^\s*(?:pub\s+)?(?:async\s+)?fn\s+main\s*\(', re.M),
    'go': re.compile(r'^func\s+main\s*\(\s*\)', re.M),
    'kotlin': re.compile(r'^\s*(?:suspend\s+)?fun\s+main\s*\(', re.M),
    'javascript': re.compile(r'\A', re.M),         # every script runs
    'typescript': re.compile(r'\A', re.M),
    'asm': asm.ENTRY,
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
                         ('CMakeLists.txt', 'cpp'), ('Cargo.toml', 'rust'), ('Makefile', None), ('go.mod', 'go'),
                         ('package.json', 'javascript'), ('tsconfig.json', 'typescript')):
        if lang in ('rust', 'go', 'typescript') and os.path.exists(os.path.join(root, marker)):
            counts[lang] += 20
        if lang and os.path.exists(os.path.join(root, marker)):
            counts[lang] += 5
    best = max(LANGS, key=lambda l: counts[l])
    return (best if counts[best] else None), counts


def has_main(text, lang):
    rx = MAIN_RE.get(lang)
    return bool(rx and rx.search(text))


def main_line(text, lang):
    if lang in ('javascript', 'typescript'):
        return None
    rx = MAIN_RE.get(lang)
    m = rx.search(text) if rx else None
    return text.count('\n', 0, m.start()) + (1 if text[m.start()] == '\n' else 0) if m else None


# ------------------------------------------------------------------ toolchains
# programs are built and run in a container: tools missing on this computer are looked for there
in_container = False


def compiler(lang):
    names = {'c': ('gcc', 'cc', 'clang'), 'cpp': ('g++', 'c++', 'clang++')}[lang]
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return names[1] if in_container else None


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
    return 'python3' if in_container else None


_clang = {}


def is_clang(cc):
    if cc not in _clang:
        _clang[cc] = 'clang' in tool_version([cc, '--version']).lower()
    return _clang[cc]


def diag_flags(cc, column_bytes=False):
    """Plain, uncolored diagnostics; gcc and clang spell the options differently."""
    if is_clang(cc):
        return ['-fno-color-diagnostics', '-fno-caret-diagnostics', '-fdiagnostics-absolute-paths']
    return ['-fdiagnostics-plain-output', '-fno-diagnostics-color'] + (['-fdiagnostics-column-unit=byte'] if column_bytes else [])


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
    cc = {'c': 'cc', 'cpp': 'c++'}[lang] if in_container else compiler(lang)
    if not cc:
        return None
    flags = ['-g', '-O0'] if debug else ['-O2']
    cmd = [cc, '-std=' + c_standard(lang, config), '-Wall', '-Wextra'] + ([] if in_container else diag_flags(cc)) + flags + config.get('cflags', '').split() + ['-o', out_exe] + \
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


# ------------------------------------------------------------------ Rust
def rustc():
    from .osdep import bin_path
    p = shutil.which('rustc')
    if not p:
        cand = bin_path(os.path.join(os.path.expanduser('~'), '.cargo'), 'rustc')
        p = cand if os.path.exists(cand) else 'rustc' if in_container else None
    return p


def cargo():
    from .osdep import bin_path
    p = shutil.which('cargo')
    if not p:
        cand = bin_path(os.path.join(os.path.expanduser('~'), '.cargo'), 'cargo')
        p = cand if os.path.exists(cand) else 'cargo' if in_container else None
    return p


def cargo_root(path, stop=None):
    """Folder with Cargo.toml that contains path (not above stop), or None."""
    d = path if os.path.isdir(path) else os.path.dirname(path)
    stop = os.path.realpath(stop) if stop else None
    while True:
        if os.path.exists(os.path.join(d, 'Cargo.toml')):
            return d
        if stop and os.path.realpath(d) == stop:
            return None
        nd = os.path.dirname(d)
        if nd == d:
            return None
        d = nd


def cargo_package_name(root):
    try:
        with open(os.path.join(root, 'Cargo.toml'), encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return None
    sec = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith('['):
            sec = s
        elif sec == '[package]':
            m = re.match(r'name\s*=\s*"([^"]+)"', s)
            if m:
                return m.group(1)
    return None


def cargo_bin_for(root, main_file):
    """Cargo binary target name for a main file (src/main.rs -> package, src/bin/x.rs -> x)."""
    relp = os.path.relpath(main_file, root).replace(os.sep, '/')
    if relp.startswith('src/bin/'):
        rest = relp[len('src/bin/'):]
        return rest.split('/')[0] if '/' in rest else os.path.splitext(rest)[0]
    if relp.startswith('examples/'):
        return None
    return cargo_package_name(root)


def rust_edition(config):
    return config.get('rust_edition') or '2021'


def rustc_build_command(main_file, out_exe, config, debug=True):
    rc = rustc()
    if not rc:
        return None
    return [rc, '--edition', rust_edition(config), '--error-format=short', '--color=never'] + \
        (['-g', '-C', 'opt-level=0'] if debug else ['-O']) + config.get('rustflags', '').split() + ['-o', out_exe, main_file]


_RS_DIAG = re.compile(r'^(.+?):(\d+):(\d+): (error|warning)(?:\[(\w+)\])?: (.*)$')


def parse_rust_short(text, base_dir):
    """rustc/cargo --error-format=short -> [(path, row, col_char, severity, message)]."""
    out = []
    for line in text.splitlines():
        m = _RS_DIAG.match(line.strip())
        if not m:
            continue
        path = m.group(1)
        if not os.path.isabs(path):
            path = os.path.join(base_dir, path)
        msg = m.group(6) + (' [%s]' % m.group(5) if m.group(5) else '')
        out.append((os.path.realpath(path), int(m.group(2)) - 1, int(m.group(3)) - 1,
                    'ERROR' if m.group(4) == 'error' else 'WARNING', msg))
    return out


def parse_cargo_json(text, base_dir):
    """cargo --message-format=json -> (diagnostics, executables)."""
    import json as _json
    diags, exes = [], []
    for line in text.splitlines():
        if not line.startswith('{'):
            continue
        try:
            msg = _json.loads(line)
        except ValueError:
            continue
        if msg.get('reason') == 'compiler-artifact' and msg.get('executable'):
            exes.append((msg.get('target', {}).get('name', ''), msg['executable']))
        if msg.get('reason') != 'compiler-message':
            continue
        m = msg.get('message', {})
        lvl = m.get('level', '')
        if lvl not in ('error', 'warning') or not m.get('spans'):
            continue
        span = next((s for s in m['spans'] if s.get('is_primary')), m['spans'][0])
        path = span.get('file_name', '')
        if not os.path.isabs(path):
            path = os.path.join(base_dir, path)
        code = (m.get('code') or {}).get('code') if m.get('code') else None
        text_msg = m.get('message', '') + (' [%s]' % code if code else '')
        unused = 'never used' in text_msg or text_msg.startswith('unused')
        length = max(1, span.get('column_end', 0) - span.get('column_start', 0)) if span.get('line_start') == span.get('line_end') else 1
        diags.append((os.path.realpath(path), span.get('line_start', 1) - 1, span.get('column_start', 1) - 1, length,
                      'ERROR' if lvl == 'error' else 'WARNING', text_msg, 'unnecessary' if unused else ''))
    return diags, exes


def parse_cargo_test(text):
    """`cargo test` text output -> [(suite, name, status, time, message, details, file)]."""
    res, failures = [], {}
    for m in re.finditer(r'^---- (\S+) stdout ----\n(.*?)(?=^---- |^failures:|\Z)', text, re.M | re.S):
        failures[m.group(1)] = m.group(2).strip()
    for m in re.finditer(r'^test (\S+) \.\.\. (ok|FAILED|ignored)', text, re.M):
        full, st = m.group(1), m.group(2)
        suite, _, name = full.rpartition('::')
        status = {'ok': 'passed', 'FAILED': 'failed', 'ignored': 'skipped'}[st]
        det = failures.get(full, '')
        msg = next((l for l in det.splitlines() if 'panicked' in l or 'assert' in l), det.splitlines()[0] if det else '')
        res.append((suite or 'crate', name, status, 0.0, msg, det, ''))
    return res


# ------------------------------------------------------------------ Go, JavaScript, TypeScript, Kotlin
def _which(*names, extra_dirs=()):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for d in extra_dirs:
        for n in names:
            for ext in ('.exe', '.bat', '.cmd') if os.name == 'nt' else ('',):      # kotlinc without .bat is a Unix script
                p = os.path.join(os.path.expanduser(d), n + ext)
                if os.path.isfile(p):
                    return p
    return names[0] if in_container else None


def go_exe():
    return _which('go', extra_dirs=('/usr/local/go/bin', '/usr/lib/go/bin', '~/go/bin', '~/sdk/go/bin', 'C:/Program Files/Go/bin'))


def node_exe():
    return _which('node', 'nodejs', extra_dirs=('~/.local/bin', '~/.volta/bin', 'C:/Program Files/nodejs'))


def tsc_exe():
    return _which('tsc', extra_dirs=('node_modules/.bin',))


# where tidea --install-languages puts the Kotlin compiler
KOTLIN_HOME = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'Programs', 'kotlinc') if os.name == 'nt' else \
    os.path.expanduser('~/.local/share/kotlinc')


def kotlinc_exe():
    return _which('kotlinc', 'kotlinc-jvm', extra_dirs=('~/.sdkman/candidates/kotlin/current/bin', '/opt/kotlinc/bin',
                                                         '/usr/share/kotlin/bin', os.path.join(KOTLIN_HOME, 'bin')))


_node_ver = {}


def node_version(node):
    if node not in _node_ver:
        v = tool_version([node, '--version'])
        m = re.search(r'(\d+)\.(\d+)', v)
        _node_ver[node] = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return _node_ver[node]


def go_module_root(path, stop=None):
    d = os.path.dirname(os.path.abspath(path))
    while True:
        if os.path.isfile(os.path.join(d, 'go.mod')):
            return d
        if stop and os.path.normcase(d) == os.path.normcase(stop) or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def kotlin_main_class(path, text=None):
    """JVM class that holds a Kotlin file's top-level main (MainKt for Main.kt, or @file:JvmName)."""
    if text is None:
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                text = f.read()
        except OSError:
            text = ''
    m = re.search(r'@file\s*:\s*JvmName\s*\(\s*"([\w$]+)"', text)
    pkg = re.search(r'^\s*package\s+([\w.]+)', text, re.M)
    stem = os.path.splitext(os.path.basename(path))[0]
    cls = m.group(1) if m else (stem[:1].upper() + stem[1:]).replace('-', '_') + 'Kt'
    return (pkg.group(1) + '.' if pkg else '') + cls


_GO_DIAG = re.compile(r'^(?:#.*|)(.+?\.go):(\d+)(?::(\d+))?: (.*)$')
_KT_DIAG = re.compile(r'^(.+?\.kts?):(\d+):(\d+): (error|warning): (.*)$')
_TS_DIAG = re.compile(r'^(.+?\.(?:tsx?|mts|cts|jsx?))\((\d+),(\d+)\): (error|warning) (TS\d+): (.*)$')
_NODE_ERR = re.compile(r'^(.+?\.(?:m?js|cjs|ts|mts|cts)):(\d+)$')


def parse_tool_output(lang, text, base_dir):
    """Compiler / checker output -> [(path, row, col, severity, message)]."""
    if lang == 'asm':
        return asm.parse_output(text, base_dir)
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        line = line.rstrip()
        if lang == 'go':
            m = _GO_DIAG.match(line)
            if m and not line.startswith('#'):
                p = m.group(1)
                p = p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p))
                out.append((p, int(m.group(2)) - 1, int(m.group(3) or 1) - 1, 'ERROR', m.group(4)))
        elif lang == 'kotlin':
            m = _KT_DIAG.match(line)
            if m:
                p = m.group(1)
                p = p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p))
                out.append((p, int(m.group(2)) - 1, int(m.group(3)) - 1, m.group(4).upper(), m.group(5)))
        elif lang in ('typescript', 'javascript'):
            m = _TS_DIAG.match(line)
            if m:
                p = m.group(1)
                p = p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p))
                out.append((p, int(m.group(2)) - 1, int(m.group(3)) - 1, m.group(4).upper(), '%s %s' % (m.group(5), m.group(6))))
                continue
            m = _NODE_ERR.match(line)
            if m:
                msg = next((l.strip() for l in lines[i + 1:i + 8] if re.match(r'^\s*\w*Error\b', l)), '')
                if msg:
                    caret = next((l for l in lines[i + 1:i + 4] if l.strip().startswith('^')), '')
                    out.append((m.group(1), int(m.group(2)) - 1, max(0, caret.find('^')), 'ERROR', msg))
    return out


def parse_go_test_json(text):
    """go test -json output -> [(package, test, status, seconds, message, details, file)]."""
    import json as _json
    res, outputs = {}, {}
    for line in text.splitlines():
        try:
            ev = _json.loads(line)
        except ValueError:
            continue
        test = ev.get('Test')
        if not test:
            continue
        key = (ev.get('Package', ''), test)
        if ev.get('Action') == 'output':
            outputs.setdefault(key, []).append(ev.get('Output', ''))
        elif ev.get('Action') in ('pass', 'fail', 'skip'):
            status = {'pass': 'passed', 'fail': 'failed', 'skip': 'skipped'}[ev['Action']]
            out = ''.join(outputs.get(key, []))
            msg = next((l.strip() for l in out.splitlines() if re.search(r'_test\.go:\d+:', l)), '')
            res[key] = (key[0], test, status, float(ev.get('Elapsed', 0) or 0), msg, out, '')
    return list(res.values())


def parse_node_tap(text):
    """node --test --test-reporter=tap -> [(file/suite, name, status, seconds, message, details, file)]."""
    res = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r'^(\s*)(not ok|ok) \d+ - (.*?)(?:\s+#\s*(SKIP|TODO).*)?$', line)
        if not m:
            continue
        name = m.group(3).strip()
        status = 'skipped' if m.group(4) else ('passed' if m.group(2) == 'ok' else 'failed')
        block = []
        for l in lines[i + 1:i + 60]:
            if re.match(r'^\s*(not ok|ok) \d+ - ', l) or re.match(r'^\s*# Subtest:', l):
                break
            block.append(l)
        dur = next((float(x) for x in re.findall(r'duration_ms:\s*([\d.]+)', '\n'.join(block))), 0.0) / 1000.0
        if any(re.match(r'^\s*type:\s*.?suite', l) for l in block):
            continue
        msg = next((l.split(':', 1)[1].strip().strip("'|") for l in block if l.strip().startswith('error:')), '')
        res.append(('', name, status, dur, msg, '\n'.join(block), ''))
    return res
