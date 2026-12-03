"""Windows CI: start tidea.exe in a real console (ConPTY via pywinpty), open a Java project, run it with F5."""
import os
import re
import sys
import tempfile
import time

from winpty import PtyProcess

exe = os.path.abspath(sys.argv[1])
proj = tempfile.mkdtemp(prefix='tidea-win-')
os.makedirs(os.path.join(proj, 'src'))
with open(os.path.join(proj, 'src', 'Main.java'), 'w', encoding='utf-8') as f:
    f.write('public class Main {\n    public static void main(String[] args) {\n'
            '        System.out.println("win-run-ok " + (6 * 7) + " Привет");\n    }\n}\n')
p = PtyProcess.spawn(subprocess_cmd := '"%s" "%s"' % (exe, os.path.join(proj, 'src', 'Main.java')), dimensions=(32, 120))
screen = ''


def pump(seconds, until=None):
    global screen
    end = time.time() + seconds
    while time.time() < end:
        try:
            chunk = p.read(65536)
        except EOFError:
            break
        if chunk:
            screen += chunk
            plain = re.sub(r'\x1b\[[0-9;?<>:]*[A-Za-z~]|\x1b\][^\x07]*\x07', '', screen)
            if until and until in plain:
                return True
        else:
            time.sleep(0.05)
    return False


ok_ui = pump(40, 'Navigate')
print('UI rendered:', ok_ui)
time.sleep(4)
p.write('\x1b[15~')                       # F5 = run
ok_run = pump(90, 'win-run-ok 42')
print('Program ran:', ok_run)
p.write('\x11')                           # Ctrl+Q
pump(5)
plain = re.sub(r'\x1b\[[0-9;?<>:]*[A-Za-z~]|\x1b\][^\x07]*\x07', '', screen)
print(plain[-2000:])
sys.exit(0 if ok_ui and ok_run else 1)
