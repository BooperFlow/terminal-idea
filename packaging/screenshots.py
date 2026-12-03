#!/usr/bin/env python3
"""Pictures for the README: runs the real IDE on a demo project and saves its frames as SVG (docs/*.svg).
Needs a JDK and git; run: python3 packaging/screenshots.py"""
import os
import subprocess
import sys
import tempfile
import time
from html import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_HOME = os.path.realpath(tempfile.mkdtemp(prefix='tidea-shots-'))
os.environ.update(HOME=DEMO_HOME, COLORTERM='truecolor', TERM='xterm-256color')       # paths in the pictures start with ~
sys.path.insert(0, os.path.join(ROOT, 'tests'))
import harness  # noqa: E402
from tidea.util import cw  # noqa: E402

CW, CH, SIZE = 9, 19, 15          # cell size and font size in pixels
FONT = "'JetBrains Mono','Cascadia Mono',Consolas,Menlo,'DejaVu Sans Mono',monospace"
# box drawing as lines (left, right, up, down), so that rows join without gaps
BOX = {'─': 'lr', '│': 'ud', '┌': 'rd', '┐': 'ld', '└': 'ru', '┘': 'lu', '├': 'udr', '┤': 'udl', '┬': 'lrd', '┴': 'lru', '┼': 'lrud'}
BLOCKS = {'▐': (0.5, 0.5), '▕': (0.85, 0.15), '▎': (0, 0.25), '▌': (0, 0.5), '█': (0, 1)}

MAIN = '''import java.util.List;

public class Main {
    record Planet(String name, double gravity) { }

    static double weight(Planet planet, double mass) {
        return mass * planet.gravity();
    }

    public static void main(String[] args) {
        List<Planet> planets = List.of(
                new Planet("Mercury", 3.7),
                new Planet("Earth", 9.8),
                new Planet("Jupiter", 24.8));
        double mass = 70;
        for (Planet planet : planets) {
            double newtons = weight(planet, mass);

        }
    }
}
'''


class Shots:
    def __init__(self, w=116, h=32):
        self.w, self.h = w, h
        harness.FakeTerm.size = lambda t: (h, w)
        self.rows, self.frames = {}, []

    def open(self, root, files):
        self.app = a = harness.make_app(root, files, services=True)
        a.screen.flush = lambda cursor=None: setattr(a, 'cursor_at', cursor)
        a.term.h, a.term.w = self.h, self.w
        return a

    def pump(self, seconds=0.0, until=None, limit=40):
        t = time.time()
        while True:
            a = self.app
            a.process_queue()
            a.periodic()
            a.completion_tick()
            a.status_text = ''
            a.draw()
            if (until is None and time.time() - t >= seconds) or (until is not None and until()):
                return
            if time.time() - t > limit:
                raise SystemExit('the demo did not get there: %s' % until)
            time.sleep(0.03)

    def color(self, style, back):
        th = self.app.theme
        fg, bg, flags = style
        if 'r' in flags:
            fg, bg = bg, fg
        rgb = th._rgb(bg if back else fg)
        if not back and 'f' in flags:
            rgb = tuple((x + y) // 2 for x, y in zip(rgb, th._rgb(bg)))
        return '#%02x%02x%02x' % rgb

    def row_svg(self, cells):
        out, x = [], 0
        base = self.color(('fg', 'bg', ''), True)
        while x < len(cells):                                        # backgrounds
            c, e = self.color(cells[x][1], True), x
            while e < len(cells) and self.color(cells[e][1], True) == c:
                e += 1
            if c != base:
                out.append('<rect x="%d" width="%d" height="%g" fill="%s"/>' % (x * CW, (e - x) * CW, CH + 0.5, c))
            x = e
        x = 0
        while x < len(cells):
            ch, style = cells[x]
            col = self.color(style, False)
            if ch in ('', ' '):
                x += 1
            elif ch in BOX:
                mx, my = x * CW + CW / 2, CH / 2
                ends = {'l': (x * CW, my), 'r': ((x + 1) * CW, my), 'u': (mx, 0), 'd': (mx, CH)}
                out.append('<path d="%s" stroke="%s"/>' % (''.join('M%g %gL%g %g' % (mx, my, *ends[d]) for d in BOX[ch]), col))
                x += 1
            elif ch in BLOCKS:
                o, w = BLOCKS[ch]
                out.append('<rect x="%g" width="%g" height="%d" fill="%s"/>' % (x * CW + o * CW, w * CW, CH, col))
                x += 1
            else:
                e = x + 1                                            # a run of plain text; symbols stand alone
                if ch.isascii():
                    while e < len(cells) and cells[e][1] == style and cells[e][0].isascii() and cells[e][0]:
                        e += 1
                text = ''.join(c[0] for c in cells[x:e]).rstrip()
                flags = style[2]
                extra = (' font-weight="bold"' if 'b' in flags else '') + (' font-style="italic"' if 'i' in flags else '') + \
                    (' text-decoration="underline"' if 'u' in flags or 'w' in flags else '')
                width = sum(max(1, cw(c)) for c in text) * CW
                out.append('<text x="%d" y="14" fill="%s"%s textLength="%d">%s</text>' % (x * CW, col, extra, width, escape(text)))
                x = e
        return ''.join(out)

    def shot(self, seconds):
        """Keep the current screen for some seconds."""
        uses = []
        for y, cells in enumerate(self.app.screen.cells):
            svg = self.row_svg(cells)
            if svg:
                uses.append('<use href="#r%d" y="%d"/>' % (self.rows.setdefault(svg, len(self.rows)), y * CH))
        c = self.app.cursor_at
        if c:
            uses.append('<rect x="%d" y="%d" width="2" height="%d" fill="#ddd"/>' % (c[1] * CW, c[0] * CH, CH))
        self.frames.append((seconds, ''.join(uses)))

    def save(self, name, label):
        W, H = self.w * CW, self.h * CH
        total = sum(s for s, _ in self.frames)
        css = ['rect{shape-rendering:crispEdges}text{white-space:pre}path{fill:none;stroke-width:1}']
        body = []
        t = 0
        for i, (s, g) in enumerate(self.frames):
            if len(self.frames) > 1:
                a, z = 100 * t / total, 100 * (t + s) / total
                css.append('@keyframes k%d{0%%{visibility:%s}%s%.3f%%{visibility:visible}%.3f%%,100%%{visibility:hidden}}'
                           '#f%d{visibility:hidden;animation:k%d %.2fs step-end infinite}' % (
                               i, 'visible' if not i else 'hidden', '', max(a, 0.001), z, i, i, total))
            body.append('<g id="f%d">%s</g>' % (i, g))
            t += s
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="-10 -10 %d %d" font-family="%s" font-size="%d" role="img"><title>%s</title>'
               '<style>%s</style><defs>%s</defs><rect x="-10" y="-10" width="%d" height="%d" rx="8" fill="%s"/>'
               '<rect width="%d" height="%d" fill="%s"/>%s</svg>\n') % (
            W + 20, H + 20, FONT, SIZE, escape(label), ''.join(css), ''.join('<g id="r%d">%s</g>' % (n, r) for r, n in self.rows.items()),
            W + 20, H + 20, self.color(('fg', 'panel_bg', ''), True), W, H, self.color(('fg', 'bg', ''), True), ''.join(body))
        path = os.path.join(ROOT, 'docs', name)
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(svg)
        print(path, len(svg) // 1024, 'KB,', len(self.frames), 'frames', flush=True)
        self.rows, self.frames = {}, []


def main():
    root = os.path.join(DEMO_HOME, 'planets')
    os.makedirs(os.path.join(root, 'src'))
    src = os.path.join(root, 'src', 'Main.java')

    def git(*args):
        subprocess.run(['git', '-c', 'user.name=Ada', '-c', 'user.email=ada@example.com'] + list(args), cwd=root, check=True, capture_output=True)
    git('init', '-q', '-b', 'main')
    for name, text, message in (('.gitignore', 'out/\n.tidea/\n', 'Start the project'), ('README.md', '# Planets\n', 'Describe the project'),
                                ('src/Main.java', MAIN.replace('24.8', '2.48'), 'Weight on other planets'), ('README.md', '# Planets\n\nHow heavy?\n', 'typo'),
                                ('src/Main.java', MAIN, 'Fix the gravity of Jupiter')):
        with open(os.path.join(root, *name.split('/')), 'w') as f:
            f.write(text)
        git('add', '.')
        git('commit', '-qm', message)

    s = Shots()
    a = s.open(root, ['src/Main.java'])
    a.project_w = 22
    b = a.buf
    b.move_to(17, 0)
    s.pump(until=lambda: a.intel.loaded and a.java_version and not a.analyzer.running and b.path in a.analyzed_paths())
    s.pump(1.5)

    # 1: write code with completion, run it
    harness.keys(a, 'Tab', 'Tab', 'Tab')
    s.pump(0.3)
    s.shot(1.2)
    for ch in 'Sys':
        harness.keys(a, ch)
        s.pump(0.15)
        s.shot(0.18)
    s.shot(0.9)
    harness.keys(a, 'Enter')
    for ch in '.ou':
        harness.keys(a, ch)
        s.pump(0.15)
        s.shot(0.18)
    s.shot(0.9)
    harness.keys(a, 'Enter')
    for ch in '.println(planet.name() + ": " + newtons':
        harness.keys(a, ch)
        s.pump(0.05)
        if ch not in '(".':
            s.shot(0.06)
    a.completion = None
    harness.keys(a, 'End')
    line = b.lines[b.row]
    b.replace_line(b.row, line.rstrip(';') + ';')
    b.move_to(b.row, len(b.lines[b.row]))
    a.save_all(quiet=True)
    s.pump(2.5)
    s.shot(1.0)
    harness.keys(a, 'F5')
    s.pump(until=lambda: 'exit code' in harness.screen_text(a))
    s.pump(0.5)
    s.shot(4)
    s.save('demo.svg', 'Terminal IDEA: completion and running a Java program')

    # 2: debugger
    a.breakpoints[b.path] = {17: ''}
    harness.keys(a, 'S-F9')
    s.pump(until=lambda: a.debug and a.debug.location and a.debug.variables if hasattr(a.debug, 'variables') else a.debug and a.debug.location)
    s.pump(1.5)
    s.shot(1)
    s.save('debugger.svg', 'Terminal IDEA: the debugger')
    a.action_stop()
    s.pump(1)

    # 3: interactive rebase
    a.bottom_visible = False
    a.focus = 'editor'
    a.git_interactive_rebase()
    harness.keys(a, 'Down', 'f', 'Up', 'Up')
    s.pump(0.3)
    s.shot(1)
    s.save('rebase.svg', 'Terminal IDEA: interactive rebase')
    a.stop_services()
    import shutil
    shutil.rmtree(DEMO_HOME, ignore_errors=True)
    shutil.rmtree(harness.HOME, ignore_errors=True)
    os._exit(0)


if __name__ == '__main__':
    main()
