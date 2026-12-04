"""Build systems (Maven, Gradle, CMake, Make) and test runners (JUnit 5, pytest, CTest) with JUnit-XML results."""
import glob
import os
import re
import shutil
import xml.etree.ElementTree as ET

from . import languages
from .osdep import WINDOWS


def detect(root):
    if os.path.exists(os.path.join(root, 'pom.xml')):
        return 'maven'
    if any(os.path.exists(os.path.join(root, f)) for f in ('build.gradle', 'build.gradle.kts', 'settings.gradle',
                                                         'settings.gradle.kts')):
        return 'gradle'
    if os.path.exists(os.path.join(root, 'CMakeLists.txt')):
        return 'cmake'
    if os.path.exists(os.path.join(root, 'Makefile')) or os.path.exists(os.path.join(root, 'makefile')):
        return 'make'
    return None


def tool(name, root):
    return local_tool(name, root) or ({'maven': 'mvn'}.get(name, name) if languages.in_container else None)


def local_tool(name, root):
    if name == 'maven':
        w = os.path.join(root, 'mvnw.cmd' if WINDOWS else 'mvnw')
        return w if os.path.exists(w) else shutil.which('mvn')
    if name == 'gradle':
        w = os.path.join(root, 'gradlew.bat' if WINDOWS else 'gradlew')
        return w if os.path.exists(w) else shutil.which('gradle')
    if name == 'cmake':
        return shutil.which('cmake')
    if name == 'make':
        return shutil.which('make') or shutil.which('mingw32-make')
    return None


INSTALL = {'maven': 'sudo apt install maven', 'gradle': 'sudo apt install gradle', 'cmake': 'sudo apt install cmake',
           'make': 'sudo apt install make'}

GRADLE_INIT = '''allprojects {
    tasks.register("tideaClasspath") {
        doLast {
            def ss = project.extensions.findByName("sourceSets")
            if (ss != null) println("TIDEA_CP=" + (ss.main.runtimeClasspath + ss.main.compileClasspath).asPath)
        }
    }
}
'''


def build_commands(name, root):
    """List of argv lists to build the project."""
    exe = tool(name, root)
    if not exe:
        return None
    if name == 'maven':
        return [[exe, '-B', '-q', 'test-compile']]
    if name == 'gradle':
        return [[exe, '-q', '--console=plain', 'testClasses']]
    if name == 'cmake':
        out = os.path.join(root, 'out', 'cmake')
        return [[exe, '-S', root, '-B', out, '-DCMAKE_BUILD_TYPE=Debug', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON'],
                [exe, '--build', out, '-j', str(os.cpu_count() or 2)]]
    if name == 'make':
        return [[exe, '-j%d' % (os.cpu_count() or 2)]]
    return None


def classpath_commands(name, root):
    """Command that prints / writes the runtime classpath (Java build tools)."""
    exe = tool(name, root)
    if name == 'maven' and exe:
        return [exe, '-B', '-q', 'dependency:build-classpath', '-Dmdep.outputFile=target/.tidea-classpath']
    if name == 'gradle' and exe:
        init = os.path.join(root, '.tidea', 'classpath.gradle')
        os.makedirs(os.path.dirname(init), exist_ok=True)
        with open(init, 'w', encoding='utf-8') as f:
            f.write(GRADLE_INIT)
        return [exe, '-q', '--console=plain', '-I', init, 'tideaClasspath']
    return None


def parse_classpath(name, root, output):
    if name == 'maven':
        try:
            with open(os.path.join(root, 'target', '.tidea-classpath'), encoding='utf-8') as f:
                deps = f.read().strip()
        except OSError:
            deps = ''
        parts = [os.path.join(root, 'target', 'classes'), os.path.join(root, 'target', 'test-classes')]
        return os.pathsep.join(parts + ([deps] if deps else []))
    if name == 'gradle':
        m = re.search(r'TIDEA_CP=(.*)', output)
        return m.group(1).strip() if m else ''
    return ''


def executables(root, build_dir):
    """Executables produced by a CMake / Make build (newest first)."""
    res = []
    base = build_dir if os.path.isdir(build_dir) else root
    for dp, dns, fns in os.walk(base):
        dns[:] = [d for d in dns if d not in ('CMakeFiles', '.git', '.tidea', 'src', 'include')]
        for fn in fns:
            p = os.path.join(dp, fn)
            if WINDOWS:
                ok = fn.endswith('.exe')
            else:
                ok = os.access(p, os.X_OK) and '.' not in fn and not fn.endswith('.sh')
            if ok:
                res.append(p)
    res.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return res


# ======================================================================== tests
def junit_console_jar(project):
    cands = glob.glob(os.path.join(project.root, 'lib', '**', 'junit-platform-console-standalone*.jar'), recursive=True)
    cands += glob.glob(os.path.join(project.root, '*.jar'))
    cands = [c for c in cands if 'junit-platform-console-standalone' in os.path.basename(c)]
    cands += [p for p in ('/usr/share/java/junit-platform-console-standalone.jar',) if os.path.exists(p)]
    return cands[0] if cands else None


def detect_tests(project, lang_hint=None):
    """Which test framework to use: maven, gradle, junit, pytest, ctest (or None)."""
    root = project.root
    if os.path.exists(os.path.join(root, 'Cargo.toml')) or (lang_hint == 'rust' and glob.glob(os.path.join(root, '*', 'Cargo.toml'))):
        return 'cargo'
    if (os.path.exists(os.path.join(root, 'go.mod')) or lang_hint == 'go') and glob.glob(os.path.join(root, '**', '*_test.go'), recursive=True):
        return 'gotest'
    if lang_hint in (None, 'javascript', 'typescript') and (os.path.exists(os.path.join(root, 'package.json')) or lang_hint) and \
            [f for pat in ('*.test.js', '*.test.mjs', '*.test.ts', '*.spec.js', '*.spec.ts', 'test/*.js', 'test/*.mjs', 'test/*.ts', 'tests/*.js')
             for f in glob.glob(os.path.join(root, '**', pat), recursive=True) if 'node_modules' not in f]:
        return 'nodetest'
    bs = detect(root)
    if bs in ('maven', 'gradle'):
        return bs
    if bs == 'cmake':
        return 'ctest'
    has_py_tests = bool(glob.glob(os.path.join(root, '**', 'test_*.py'), recursive=True) +
                        glob.glob(os.path.join(root, '**', '*_test.py'), recursive=True))
    if has_py_tests and (lang_hint in (None, 'python')):
        return 'pytest'
    if os.path.isdir(os.path.join(root, 'src', 'test', 'java')) or glob.glob(os.path.join(root, '**', '*Test.java'), recursive=True):
        return 'junit'
    return 'pytest' if has_py_tests else None


def parse_junit_xml(paths):
    """JUnit XML report(s) -> [(suite, name, status, time, message, details, file)]."""
    res = []
    for p in paths:
        try:
            root = ET.parse(p).getroot()
        except (ET.ParseError, OSError):
            continue
        suites = [root] if root.tag == 'testsuite' else root.iter('testsuite')
        for s in suites:
            for tc in s.iter('testcase'):
                status, msg, details = 'passed', '', ''
                for tag in ('failure', 'error'):
                    el = tc.find(tag)
                    if el is not None:
                        status, msg, details = 'failed', el.get('message', '') or '', (el.text or '').strip()
                if tc.find('skipped') is not None:
                    status = 'skipped'
                try:
                    t = float(tc.get('time', '0') or 0)
                except ValueError:
                    t = 0.0
                res.append((tc.get('classname') or s.get('name', ''), tc.get('name', ''), status, t, msg, details,
                            tc.get('file', '')))
    return res
