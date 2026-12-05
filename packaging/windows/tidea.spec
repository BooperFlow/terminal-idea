# PyInstaller spec: python -m PyInstaller packaging/windows/tidea.spec  (run from the repository root)
import os
from PyInstaller.utils.hooks import collect_all

root = os.path.abspath('.')
datas = [(os.path.join(root, 'tidea', 'java'), os.path.join('tidea', 'java')),
         (os.path.join(root, 'tidea', 'pydebug_helper.py'), 'tidea'),
         (os.path.join(root, 'tidea', 'pychild'), os.path.join('tidea', 'pychild')),
         (os.path.join(root, 'tidea', 'nbkernel_helper.py'), 'tidea'),
         (os.path.join(root, 'tidea', 'pycov_helper.py'), 'tidea')]
binaries, hiddenimports = [], []
try:
    d, b, h = collect_all('winpty')
    datas += d
    binaries += b
    hiddenimports += h
except Exception:
    pass

a = Analysis([os.path.join(root, 'packaging', 'windows', 'tidea_main.py')], pathex=[root], datas=datas,
             binaries=binaries, hiddenimports=hiddenimports + ['tidea.' + m[:-3] for m in os.listdir(os.path.join(root, 'tidea'))
                                                              if m.endswith('.py') and m != '__init__.py'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [('X utf8_mode=1', None, 'OPTION')], exclude_binaries=True, name='tidea', console=True,
          icon=os.path.join(root, 'build', 'terminal-idea.ico') if os.path.exists(os.path.join(root, 'build', 'terminal-idea.ico')) else None)
coll = COLLECT(exe, a.binaries, a.datas, name='tidea')
