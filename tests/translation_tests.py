"""Every text the interface shows has a Russian translation: collects them from the source code."""
import ast
import glob
import os
import re

from harness import HOME, make_app

from tidea import i18n
from tidea.ru import MESSAGES

# which arguments of these calls are shown to the user
SHOWN = {'status': [0], 'ConfirmDialog': [0, 1], 'InputDialog': [0], 'ListPopup': [0], 'TextViewer': [0], 'Field': [0], 'ChecklistPopup': [0],
         'HunkPopup': [0], 'DiffPopup': [0]}
# names of programs and texts put together from translated parts
SAME = re.compile(r'Docker Compose: Xx|GitHub…|(gh|Claude|rustfmt|GitHub|Rebase|cargo Xx|HTTP|Maven Central): Xx|OK|Git|git init|Pull request #3|Names:|'
                  r'Xx: HEAD → Xx|Xx in Xx|New Xx|Delete Xx "Xx"\?|Nothing more to Xx')


def literals(n):
    """The texts an expression can have (values stay %s)."""
    if isinstance(n, ast.Constant):
        return [n.value] if isinstance(n.value, str) else []
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod):
        return literals(n.left)
    if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'ai':      # the text of an assistant
        return literals(n.args[0])
    if isinstance(n, ast.IfExp):
        return literals(n.body) + literals(n.orelse)
    if isinstance(n, ast.BoolOp):
        return [x for v in n.values for x in literals(v)]
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        a, b = literals(n.left), literals(n.right)
        return [x + y for x in a or ['%s'] for y in b or ['%s']] if a or b else []
    return []


def shown_texts(source):
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, 'id', '')
        if name not in SHOWN:
            continue
        args = [n.args[i] for i in SHOWN[name] if i < len(n.args)] + [k.value for k in n.keywords if k.arg == 'hint']
        if name == 'ConfirmDialog' and len(n.args) > 2:
            args += [t.elts[0] for t in ast.walk(n.args[2]) if isinstance(t, ast.Tuple) and len(t.elts) == 2]
        for a in args:
            yield from literals(a)


def example(text):
    text = re.sub(r'(?<=[a-z])(?<!%[sdf])%s', 's', text)
    for kind, value in (('f', '1.5'), ('d', '3'), ('[sr]', 'Xx')):
        text = re.sub(r'%[-\d.]*' + kind, value, text)
    return text.replace('%%', '%')


def run(check):
    old, i18n._lang = i18n._lang, 'ru'
    try:
        missing = set()
        for f in glob.glob(os.path.join(os.path.dirname(i18n.__file__), '*.py')):
            with open(f, encoding='utf-8') as fh:
                for text in shown_texts(fh.read()):
                    for line in example(text).split('\n'):
                        if re.search('[A-Za-z]{2}', line.replace('Xx', '')) and i18n.trm(line) == line and not SAME.fullmatch(line):
                            missing.add(line)
        check('every message has a Russian translation', not missing, sorted(missing))
        a = make_app(HOME)
        english = [it[0] for _, items in a.menus_base() for it in items if it and i18n.tr(it[0]) == it[0] and it[0] not in ('TODO', 'Claude', 'OpenCode', 'Git', 'Karel')]
        check('every menu command has a Russian translation', not english, english)
        wrong = []
        for line in MESSAGES.strip().split('\n'):
            en, ru = line.split(' => ')
            values = len(re.findall(r'%[-\d.]*[sdf]', re.sub(r'(?<=[a-z])(?<!%[sdf])%s', '', en)))
            used = re.findall(r'(?<!\{)\{(\d*)\}(?!\})', ru)
            if '%' in en and not en.startswith('Choose a ') and values != (int(max(used)) + 1 if used and used[0] else len(used)):
                wrong.append(line)
        check('translations use every value', not wrong, wrong)
        for en, ru in (('Saved 1 file', 'Сохранено файлов: 1'), ('Saved 3 files', 'Сохранено файлов: 3'), ('Cannot read a: b: c', 'Не прочитать a: b: c'),
                       ("'{0}' is odd", "'{0}' is odd"), ('Pattern not found: {x} %s', 'Не найдено: {x} %s'), ('NullPointerException at Main', 'NullPointerException at Main')):
            check('translated: %s' % en, i18n.trm(en) == ru, i18n.trm(en))
    finally:
        i18n._lang = old
