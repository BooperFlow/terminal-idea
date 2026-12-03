"""Windows CI: start tidea.exe in a real console (ConPTY via pywinpty), open a Java project, run it with F5."""
import os
import re
import sys
import queue
import tempfile
import threading
import time

from winpty import PtyProcess

exe = os.path.abspath(sys.argv[1])
proj = tempfile.mkdtemp(prefix='tidea-win-')
os.makedirs(os.path.join(proj, 'src'))
with open(os.path.join(proj, 'src', 'Main.java'), 'w', encoding='utf-8') as f:
    f.write('public class Main {\n    public static void main(String[] args) {\n'
            '        System.out.println("win-run-ok " + (6 * 7) + " Привет");\n    }\n}\n')
p = PtyProcess.spawn([exe, os.path.join(proj, 'src', 'Main.java')], dimensions=(32, 120))
chunks = queue.Queue()


def reader():
    # pywinpty's read() blocks while there is no output: keep it off the main thread
    while True:
        try:
            data = p.read(65536)
        except Exception:
            chunks.put(None)
            return
        if data:
            chunks.put(data)


threading.Thread(target=reader, daemon=True).start()
screen = ''


def plain_text():
    return re.sub(r'\x1b\[[0-9;?<>:]*[A-Za-z~]|\x1b\][^\x07]*\x07', '', screen)


def pump(seconds, until=None):
    global screen
    end = time.time() + seconds
    while time.time() < end:
        try:
            chunk = chunks.get(timeout=0.2)
        except queue.Empty:
            continue
        if chunk is None:
            break
        screen += chunk
        # the renderer moves the cursor instead of printing runs of spaces: compare without spaces
        if until and until.replace(' ', '') in plain_text().replace(' ', ''):
            return True
    return False


ok_ui = pump(40, 'Navigate')
print('UI rendered:', ok_ui)
time.sleep(4)
p.write('\x1b[15~')                       # F5 = run
ok_run = pump(90, 'win-run-ok 42')
print('Program ran:', ok_run)
pump(2)
print(plain_text()[-2000:])
sys.stdout.flush()
try:
    p.terminate(force=True)
except Exception:
    pass
os._exit(0 if ok_ui and ok_run else 1)
