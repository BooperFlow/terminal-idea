"""Editor tests: what refactorings and generated code do to a program. Each change must leave a program that compiles and
prints what it printed before (Java with javac, Python with python3), not only "no exception"."""
from common import Dir, check, os, subprocess, sys

JAVA = '''public class Main {
    static int area(int w, int h) {
        int border = 2;
        int inner = (w - border) * (h - border);
        return inner + w * h;
    }

    public static void main(String[] a) {
        int total = 0;
        for (int i = 1; i <= 3; i++) {
            int w = i + 4;
            int h = i * 2 + 5;
            total += area(w, h);
        }
        System.out.println("total " + total);
    }
}
'''

PYTHON = '''def area(w, h):
    border = 2
    inner = (w - border) * (h - border)
    return inner + w * h


def main():
    total = 0
    for i in range(1, 4):
        w = i + 4
        h = i * 2 + 5
        total += area(w, h)
    print("total", total)


main()
'''


def _java_out(d, text):
    from tidea.javatools import java_bin
    import shutil
    javac = shutil.which('javac') or os.path.join(os.path.dirname(java_bin() or ''), 'javac')
    path = d.path('j/Main.java')
    d.write('j/Main.java', text.encode())
    r = subprocess.run([javac, '-d', d.path('j/out'), path], capture_output=True, text=True)
    if r.returncode:
        return 'does not compile: ' + r.stderr[-300:]
    r = subprocess.run([java_bin(), '-cp', d.path('j/out'), 'Main'], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else 'fails: ' + r.stderr[-300:]


def _python_out(d, text):
    d.write('p.py', text.encode())
    r = subprocess.run([sys.executable, d.path('p.py')], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else 'fails: ' + r.stderr[-300:]


def _find(lines, text):
    """(row, start column) of the first line that has text."""
    row = next(i for i, l in enumerate(lines) if text in l)
    return row, lines[row].index(text)


def refactor_tests():
    from tidea import refactor
    from tidea.javatools import java_bin
    d = Dir()
    langs = [('python', PYTHON, _python_out)]
    if java_bin():
        langs.insert(0, ('java', JAVA, _java_out))
    else:
        print('  skip  refactorings of Java: no JDK')
    for lang, src, run in langs:
        lines = src.split('\n')
        want = run(d, src)
        check('%s: the program runs before' % lang, want.startswith('total'), want)

        # extract variable: w * h in area
        row, col = _find(lines, 'w * h')
        res = refactor.extract_variable(lines, lang, row, col, col + len('w * h'), 'size')
        new = res[0] if isinstance(res, tuple) else None
        got = run(d, '\n'.join(new)) if new else res
        check('%s: extract variable keeps what it does' % lang, new and got == want and any('size' in l and '=' in l for l in new), (got, res if not new else ''))

        # inline variable: border
        row, col = _find(lines, 'border =')
        res = refactor.inline_variable(lines, lang, row, col + 1)
        new = res[0] if isinstance(res, tuple) else None
        got = run(d, '\n'.join(new)) if new else res
        check('%s: inline variable keeps what it does' % lang, new and got == want and not any('border' in l for l in new), (got, res if not new else ''))

        # extract method: the two lines that make w and h use i; the loop then calls the new method
        r1 = _find(lines, 'w = i + 4')[0]
        res = refactor.extract_method(lines, lang, r1, r1, 'width')
        new = res[0] if isinstance(res, tuple) else None
        got = run(d, '\n'.join(new)) if new else res
        check('%s: extract method keeps what it does' % lang, new and got == want and sum('width' in l for l in new) >= 2, (got, res if not new else ''))

        # change signature: area(w, h) -> surface(h, w); the call changes its arguments
        text = '\n'.join(lines)
        decl = refactor.declaration_at(lines, _find(lines, 'area(int w' if lang == 'java' else 'def area')[0], lang)
        if decl:
            name, pos, params = decl
            new_text, calls = refactor.change_signature_text(text, lang, 'area', 'surface', params, [params[1], params[0]], {}, pos)
            got = run(d, new_text)
            check('%s: change signature (name and order) keeps what it does' % lang, got == want and calls == 1 and 'surface(h, w)' in new_text,
                  (got, calls))
        else:
            check('%s: change signature finds the declaration' % lang, False)
        bad = refactor.extract_variable(lines, lang, _find(lines, 'total = 0')[0], 0, 3, 'x')
        check('%s: a selection that is no expression is refused' % lang, isinstance(bad, str), bad)


GEN = '''public class Point {
    private int x;
    private String name;
}
'''


def codegen_tests():
    """Generated constructor, getters, setters, toString, equals and hashCode compile and do what they say."""
    from tidea import codegen, javaparse
    from tidea.buffer import Buffer
    from tidea.javatools import java_bin
    if not java_bin():
        print('  skip  generated code: no JDK')
        return
    d = Dir()
    d.write('j/Point.java', GEN.encode())
    b = Buffer.load(d.path('j/Point.java'), GEN.encode())
    info = javaparse.parse(b.text())
    t = info.types[0]
    fields = [m for m in t.members if m.kind == 'field']
    for text in (codegen.gen_constructor(t, fields), '\n'.join(codegen.gen_getter(f) for f in fields),
                 '\n'.join(codegen.gen_setter(f) for f in fields), codegen.gen_tostring(t, fields), codegen.gen_equals_hashcode(t, fields)):
        info = javaparse.parse(b.text())
        codegen.insert_member(b, info, info.types[0], text)
    codegen.add_import(b, 'java.util.Objects')                  # as Generate does it for equals and hashCode (fixes.py)
    point = b.text()
    d.write('j/Point.java', point.encode())
    d.write('j/Main.java', b'''public class Main {
    public static void main(String[] a) {
        Point p = new Point(3, "a"), q = new Point(3, "a"), r = new Point(4, "a");
        p.setX(5);
        q.setX(5);
        System.out.println(p.getX() + " " + p.getName() + " " + p.equals(q) + " " + (p.hashCode() == q.hashCode()) + " " + p.equals(r) + " " + p);
    }
}
''')
    import shutil
    javac = shutil.which('javac') or os.path.join(os.path.dirname(java_bin()), 'javac')
    r = subprocess.run([javac, '-d', d.path('j/out'), d.path('j/Point.java'), d.path('j/Main.java')], capture_output=True, text=True)
    check('generated code compiles', r.returncode == 0, (r.stderr[-400:], point))
    if r.returncode == 0:
        out = subprocess.run([java_bin(), '-cp', d.path('j/out'), 'Main'], capture_output=True, text=True).stdout.strip()
        check('generated code does what it says', out.startswith('5 a true true false') and "Point{x=5, name='a'}" in out, out)
