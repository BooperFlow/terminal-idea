"""Diagnostics, quick fixes, code generation and renaming."""
import os
import re
import shutil
import subprocess

from . import codegen, javaparse, textfile
from .codeinsight import backward_expr, class_name
from .highlight import KEYWORDS, NORMAL, tokenize
from .languages import OTHER_LANGS
from .lsp import from_units, line_at
from .util import rel, strip_packages, word_bounds
from .widgets import ChecklistPopup, Field, InputDialog, ListItem, ListPopup, TextViewer
from .actutil import IDENT_RE, read_lines


class FixesMixin:
    # ================================================================ diagnostics
    def open_source_texts(self):
        """Current text of every open C/C++/Python buffer (for on-the-fly checks)."""
        return {b.path: '\n'.join(list(b.lines)) for b in list(self.buffers)
                if b.path and b.lang in ('c', 'cpp', 'python', 'go', 'javascript', 'typescript', 'asm')}

    def unsaved_java_texts(self):
        return {b.path: '\n'.join(list(b.lines)) for b in list(self.buffers) if b.is_java and b.modified and b.path}

    def set_diagnostics(self, diags, ms):
        by = {}
        for d in diags:
            by.setdefault(d.path, []).append(d)
        self.diagnostics = by
        self.analysis_ms = ms
        self._analyzed = (set(self.project.java_files()) if self.project else set()) | \
            {b.path for b in self.buffers if b.lang}
        for b in self.buffers:
            b.diags = by.get(b.path, [])
        self.rebuild_problems()
        need = next((d for d in diags if re.search(r'preview feature|not supported in -source|not supported in -release|'
                                                   r'release version \d+ not supported|class file has wrong version', d.message)), None)
        if need:
            have = self.jdk['major'] if getattr(self, 'jdk', None) else 0
            how = ' or: sudo apt install openjdk-25-jdk-headless openjdk-25-jre' if shutil.which('apt') and have < 25 else ''
            self.status('This code needs a newer Java than %s: File > Project SDK…%s' % (self.java_version or '?', how), error=True)

    def lsp_diagnostics(self, lang, path, items):
        from .javatools import Diagnostic
        path = os.path.realpath(path)
        diags = []
        client = self.lsp.clients.get(lang) if getattr(self, 'lsp', None) else None
        lines = client.lines(path) if client and items else []
        for d in items:
            r = d.get('range', {})
            st, en = r.get('start', {}), r.get('end', {})
            row = st.get('line', 0)
            text = line_at(lines, row)
            col = from_units(text, st.get('character', 0))
            length = max(1, from_units(text, en.get('character', 0)) - col) if en.get('line', row) == row else 1
            sev = 'ERROR' if d.get('severity', 1) == 1 else 'WARNING'
            code = 'unnecessary' if 1 in (d.get('tags') or []) else str(d.get('code', '') or '')
            src = d.get('source', '')
            diags.append(Diagnostic(sev, path, row, col, length, d.get('message', '') + (' [%s]' % src if src else ''), code))
        self.lsp_diags[path] = diags
        if not hasattr(self, 'lsp_raw'):
            self.lsp_raw = {}
        self.lsp_raw[path] = items
        self.diagnostics[path] = diags
        for b in self.buffers:
            if b.path == path:
                b.diags = diags
        self.rebuild_problems()

    def lsp_for(self, b, wait=0.0):
        if not b or not b.path or not b.lang or not getattr(self, 'lsp', None):
            return None
        c = self.lsp.client(b.lang, wait=wait)
        if c is not None:
            try:
                c.sync(b.path, b.text())
            except Exception:  # noqa: BLE001
                return None
        return c

    def apply_workspace_edit(self, edit):
        """Apply an LSP WorkspaceEdit to open buffers (undoable) and files on disk; returns #files."""
        from .lsp import workspace_edit_steps
        touched, moved = set(), False
        for kind, path, *args in workspace_edit_steps(edit):
            path = os.path.realpath(path)
            try:
                if kind == 'edit':
                    self._edit_file(path, args[0])
                else:
                    moved = True
                    getattr(self, '_%s_file' % kind)(path, *args)
            except (OSError, ValueError) as e:           # the steps after it count on this one
                self.status('Cannot edit %s: %s' % (path, e), error=True)
                break
            touched.add(path)
        if moved:
            self.project.invalidate_tree()
            self.refresh_index(force=True)
        return len(touched)

    def _edit_file(self, path, edits):
        from .lsp import apply_text_edits
        b = next((b for b in self.buffers if b.path == path), None)
        if b is not None:
            b.snapshot('edit')
            b.lines = apply_text_edits(list(b.lines), edits)
            b.changed(0)
            b.clamp()
        else:
            text = textfile.read(path)[0]
            self.history.record(path, text, 'before rename')
            textfile.rewrite(path, '\n'.join(apply_text_edits(text.split('\n'), edits)))

    def _in_project(self, *paths):
        root = os.path.realpath(self.project.root) + os.sep
        if not all(p.startswith(root) for p in paths):
            raise ValueError('outside of the project')

    def _create_file(self, path, options):
        self._in_project(path)
        if os.path.exists(path) and not options.get('overwrite'):
            if options.get('ignoreIfExists'):
                return
            raise ValueError('it exists already')
        if os.path.isfile(path):
            self.history.record(path, textfile.read(path)[0], 'before overwriting')
        textfile.write_bytes(path, b'')

    def _rename_file(self, path, new, options):
        new = os.path.join(os.path.realpath(os.path.dirname(new)), os.path.basename(new))
        self._in_project(path, new)
        if os.path.exists(new) and not os.path.samefile(path, new):
            if options.get('ignoreIfExists') and not options.get('overwrite'):
                return
            raise ValueError('%s exists already' % os.path.basename(new))
        os.makedirs(os.path.dirname(new), exist_ok=True)
        os.rename(path, new)
        for b in self.buffers:
            if b.path and (b.path == path or b.path.startswith(path + os.sep)):
                b.path = new + b.path[len(path):]

    def _delete_file(self, path, options):
        self._in_project(path)
        if not os.path.exists(path):
            if options.get('ignoreIfNotExists'):
                return
            raise ValueError('it does not exist')
        if os.path.isdir(path):
            os.rmdir(path)                  # only empty folders: what is in them cannot be brought back
        else:
            b = next((b for b in self.buffers if b.path == path), None)
            self.history.record(path, b.text() if b else textfile.read(path)[0], 'before deleting')
            os.remove(path)
        for i in range(len(self.buffers) - 1, -1, -1):
            if self.buffers[i].path == path:
                self.close_tab(i, force=True)

    def quick_doc(self):
        """Ctrl+Q: documentation of the symbol at the caret (language server, or the IDE's own index for Java)."""
        b = self.buf
        if not b or not b.lang:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        name = b.lines[b.row][s:e]
        text = ''
        c = self.lsp_for(b, wait=3)
        if c is not None:
            try:
                text = c.hover(b.path, b.row, b.col)
            except Exception as ex:  # noqa: BLE001
                text = ''
                self.status('Documentation: %s' % ex, error=True)
        if not text and b.is_java and self.intel:
            text = self.java_doc(b, name)
        if not text:
            self.status('No documentation for %s' % (name or 'this place'))
            return
        lines = []
        for para in text.replace('\r', '').split('\n'):
            while len(para) > 92:
                cut = para.rfind(' ', 0, 92)
                cut = cut if cut > 30 else 92
                lines.append(para[:cut])
                para = para[cut:].lstrip()
            lines.append(para)
        self.popups.append(TextViewer('Documentation — %s' % name, lines, width=100))

    def java_doc(self, b, name):
        """Signature + Javadoc for project symbols, signature + owner for JDK members."""
        try:
            res = self.intel.find_declaration(b, b.row, b.col)
        except Exception:  # noqa: BLE001
            res = None
        if isinstance(res, tuple):
            path, row, col = res
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    lines = f.read().split('\n')
            except OSError:
                return ''
            sig = lines[row].strip()
            doc = []
            r = row - 1
            while r >= 0 and lines[r].strip().startswith('@'):
                r -= 1
            if r >= 0 and lines[r].strip().endswith('*/'):
                while r >= 0:
                    doc.insert(0, lines[r].strip().lstrip('/*').rstrip('*/').strip())
                    if lines[r].strip().startswith('/**') or lines[r].strip().startswith('/*'):
                        break
                    r -= 1
            elif r >= 0 and lines[r].strip().startswith('///'):
                while r >= 0 and lines[r].strip().startswith('///'):
                    doc.insert(0, lines[r].strip()[3:].strip())
                    r -= 1
            return '%s\n%s:%d\n\n%s' % (sig, rel(path, self.project.root), row + 1, '\n'.join(d for d in doc if d))
        return res or ''

    def parameter_info(self):
        """Ctrl+P: signatures of the call around the caret."""
        b = self.buf
        if not b or not b.lang:
            return
        sigs, active = [], 0
        c = self.lsp_for(b, wait=3)
        if c is not None:
            try:
                res = c.signature_help(b.path, b.row, b.col)
                if res:
                    sigs = [s.get('label', '') for s in res['signatures']]
                    active = res.get('activeSignature', 0) or 0
            except Exception:  # noqa: BLE001
                sigs = []
        if not sigs and b.is_java and self.intel:
            line = b.lines[b.row][:b.col]
            depth, i = 0, len(line) - 1
            while i >= 0:
                if line[i] == ')':
                    depth += 1
                elif line[i] == '(':
                    if depth == 0:
                        break
                    depth -= 1
                i -= 1
            if i > 0:
                m = re.search(r'([\w$]+)\s*$', line[:i])
                if m:
                    name = m.group(1)
                    info = self.intel.file_context(b)
                    cleaned = info.cleaned
                    off = info.offset(b.row, i)
                    start = backward_expr(cleaned, info.offset(b.row, m.start(1)) - 1) if m.start(1) > 0 and line[m.start(1) - 1] == '.' else None
                    try:
                        if start is not None:
                            t = self.intel.expr_type(cleaned[start:info.offset(b.row, m.start(1)) - 1], cleaned, off, info)
                        else:
                            cls = info.type_at(off)
                            t = self.intel._type_ref(cls, info) if cls else None
                        if t is not None:
                            sigs = ['%s(%s)' % (mm.name, mm.params) for mm in self.intel.members(t)
                                    if mm.kind == 'method' and mm.name == name]
                            if name[:1].isupper():
                                sigs += ['new %s(…)' % name]
                    except Exception:  # noqa: BLE001
                        sigs = []
        if not sigs:
            self.status('No parameter information here')
            return
        items = [ListItem(s, '', None, 'method' if i != active else 'run') for i, s in enumerate(sigs[:30])]
        self.popups.append(ListPopup('Parameter info', items, lambda it: None, filterable=False,
                                     anchor=self.caret_anchor(), width=min(100, max(40, max(len(s) for s in sigs) + 8))))

    def rebuild_problems(self):
        items = []
        root = self.project.root if self.project else ''
        for path in sorted(self.diagnostics, key=lambda p: (not any(d.is_error for d in self.diagnostics[p]), p)):
            ds = sorted(self.diagnostics[path], key=lambda d: (not d.is_error, d.row, d.col))
            ne = sum(1 for d in ds if d.is_error)
            items.append(([(os.path.basename(path), 'bright', 'b'), ('  %s' % os.path.dirname(rel(path, root)), 'dim', ''),
                           ('  %d problem%s' % (len(ds), '' if len(ds) == 1 else 's'), 'red' if ne else 'warning', '')],
                          (path, ds[0].row, ds[0].col) if ds else None))
            for d in ds:
                items.append(([('  %s ' % ('●' if d.is_error else '▲'), 'red' if d.is_error else 'warning', ''),
                               (d.first_line(), 'fg', ''), ('  :%d' % (d.row + 1), 'dim', '')], (path, d.row, d.col)))
        self.lists['Problems'] = items

    def scan_todos(self):
        items = []
        if not self.project:
            return
        bufs = {b.path: b for b in self.buffers}
        rx = re.compile(r'//.*?\b(TODO|FIXME)\b(.*)|/?\*.*?\b(TODO|FIXME)\b(.*)')
        for f in self.project.java_files():
            lines = bufs[f].lines if f in bufs else (open(f, encoding='utf-8', errors='replace').read().split('\n'))
            for i, l in enumerate(lines):
                m = rx.search(l)
                if m:
                    tag = m.group(1) or m.group(3)
                    text = (m.group(2) or m.group(4) or '').strip(' :*/')
                    items.append(([(tag + ' ', 'todo', 'b'), (text, 'fg', ''), ('  %s:%d' % (rel(f, self.project.root), i + 1), 'dim', '')],
                                  (f, i, l.find(tag))))
        self.lists['TODO'] = items

    # ================================================================ code actions
    def quick_fix(self):
        b = self.buf
        if b and b.lang in OTHER_LANGS:
            acts = []
            here = sorted([d for d in b.diags if d.row == b.row], key=lambda d: (not d.is_error, abs(d.col - b.col)))
            if here:
                d0 = here[0]
                acts.append(ListItem(self.ai('✦ Ask Claude: explain this %s and how to fix it') % ('error' if d0.is_error else 'warning'), '',
                                     lambda: self.ask_claude('Explain this %s and how to fix it: %s' % (
                                         'error' if d0.is_error else 'warning', d0.message)), 'bulb'))
                acts.append(ListItem(self.ai('✦ Ask Claude to fix it in the code'), '',
                                     lambda: self.ask_claude('Fix this problem in the file: %s' % d0.message), 'bulb'))
            if b.sel():
                acts.append(ListItem(self.ai('✦ Ask Claude about the selected code'), '', lambda: self.ask_claude(), 'bulb'))
            if not acts:
                self.status('No intentions available here')
                return
            self.popups.append(ListPopup('Intention actions', acts, lambda it: it.value(), anchor=self.caret_anchor(), width=60))
            return
        if not b or not b.is_java:
            return
        self.refresh_index(force=True)
        info = javaparse.parse(b.text(), class_name(b.path))
        acts = []
        seen = set()

        def add(label, fn, icon='bulb'):
            if label not in seen:
                seen.add(label)
                acts.append(ListItem(label, '', fn, icon))
        here = sorted([d for d in b.diags if d.row == b.row], key=lambda d: (not d.is_error, abs(d.col - b.col)))
        for d in here:
            msg = d.message
            m = re.search(r'symbol:\s+(class|variable)\s+([\w$]+)', msg)
            if m and m.group(2)[:1].isupper():
                name = m.group(2)
                for fq in (self.intel.import_candidates(name) if self.intel else [])[:12]:
                    add("Import class '%s'" % fq, lambda fq=fq: self._fix_import(fq))
                add("Create class '%s'" % name, lambda n=name: self._fix_create_class(n))
            m = re.search(r'symbol:\s+method\s+([\w$]+)\((.*?)\)', msg)
            if m and 'location: class' in msg:
                add("Create method '%s'" % m.group(1), lambda n=m.group(1), a=m.group(2): self._fix_create_method(n, a))
            if "';' expected" in msg:
                add("Insert ';'", lambda d=d: self._fix_insert(d.row, d.col, ';'))
            if "')' expected" in msg:
                add("Insert ')'", lambda d=d: self._fix_insert(d.row, d.col, ')'))
            m = re.search(r'unreported exception ([\w.$]+); must be caught', msg)
            if m:
                exc = m.group(1)
                add("Add exception to method signature", lambda e=exc: self._fix_throws(e))
                add("Surround with try/catch", lambda e=exc: self._fix_try(e))
            m = re.search(r'non-static (method|variable) ([\w$]+)', msg)
            if m:
                add("Make '%s' static" % m.group(2), lambda n=m.group(2): self._fix_make_static(n))
            m = re.search(r'class ([\w$]+) is public, should be declared in a file named ([\w$]+)\.java', msg)
            if m:
                add("Rename file to %s.java" % m.group(1), lambda n=m.group(1): self._fix_rename_file(n))
                base = os.path.basename(b.path)[:-5]
                add("Rename class to '%s'" % base, lambda o=m.group(1), n=base: self._rename_in_buffer(b, o, n))
            m = re.search(r'([\w$]+) is not abstract and does not override abstract method ([\w$]+)\((.*?)\) in ([\w$.]+)', msg)
            if m:
                add("Implement methods", lambda m=m: self._fix_implement(m.group(2), m.group(3), m.group(4)))
            m = re.search(r'possible lossy conversion from (\w+) to (\w+)', msg)
            if m:
                add("Cast to '%s'" % m.group(2), lambda d=d, t=m.group(2): self._fix_insert(d.row, d.col, '(%s) ' % t))
            if 'missing return statement' in msg:
                add("Add 'return' statement", lambda d=d: self._fix_insert_line(d.row, 'return null;'))
            if 'might not have been initialized' in msg:
                vm = re.search(r'variable ([\w$]+)', msg)
                if vm:
                    add("Initialize variable '%s'" % vm.group(1), lambda n=vm.group(1): self._fix_init_var(n))
        # intention without diagnostics: unresolved capitalized identifier
        s, e = word_bounds(b.lines[b.row], b.col)
        word = b.lines[b.row][s:e]
        if word[:1].isupper() and self.intel and self.intel.loaded:
            if self.intel.resolve_class(word, info) is None:
                for fq in self.intel.import_candidates(word)[:12]:
                    add("Import class '%s'" % fq, lambda fq=fq: self._fix_import(fq))
        if here:
            d0 = here[0]
            add(self.ai('✦ Ask Claude: explain this %s and how to fix it') % ('error' if d0.is_error else 'warning'),
                lambda d0=d0: self.ask_claude('Explain this compiler %s and how to fix it: %s' % (
                    'error' if d0.is_error else 'warning', d0.message.replace('\n', ' '))), 'bulb')
        if b.sel():
            add(self.ai('✦ Ask Claude about the selected code'), lambda: self.ask_claude(), 'bulb')
        if info.imports:
            add('Optimize imports', self.optimize_imports, 'action')
        if not acts:
            self.status('No intentions available here')
            return
        self.popups.append(ListPopup('Intention actions', acts, lambda it: it.value(), filterable=True,
                                     anchor=self.caret_anchor(), width=60))

    def _fix_import(self, fq):
        if codegen.add_import(self.buf, fq):
            self.status('Imported %s' % fq)

    def _fix_insert(self, row, col, text):
        b = self.buf
        b.snapshot('edit')
        line = b.lines[row]
        col = min(col, len(line))
        b.lines[row] = line[:col] + text + line[col:]
        b.changed(row)
        b.move_to(row, col + len(text))

    def _fix_insert_line(self, row, text):
        b = self.buf
        b.snapshot('edit')
        from .buffer import indent_of, INDENT
        ind = indent_of(b.lines[row]) + INDENT
        b.lines.insert(row, ind + text)
        b.changed(row)
        b.move_to(row, len(ind + text))

    def _fix_init_var(self, name):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        off = info.offset(b.row, b.col)
        pat = re.compile(r'\b([\w$<>\[\]]+)\s+(' + re.escape(name) + r')\s*;')
        best = None
        for m in pat.finditer(info.cleaned, 0, off):
            best = m
        if not best:
            return
        r, c = info.pos(best.end(2))
        typ = best.group(1)
        val = '0' if typ in ('int', 'long', 'short', 'byte', 'double', 'float') else 'false' if typ == 'boolean' else "'\\0'" if typ == 'char' else 'null'
        self._fix_insert(r, c, ' = ' + val)

    def _fix_create_class(self, name):
        d = os.path.dirname(self.buf.path)
        pkg = self.project.package_of_dir(d)
        path = os.path.join(d, name + '.java')
        if not os.path.exists(path):
            with open(path, 'w', encoding='utf-8') as f:
                f.write(codegen.new_class_source(pkg, name, 'Class'))
        self.project.invalidate_tree()
        self.open_file(path)
        self.refresh_index(force=True)

    def _fix_create_method(self, name, args):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        off = info.offset(b.row, b.col)
        t = info.type_at(off)
        m = info.member_at(off)
        if not t:
            return
        params = []
        for i, a in enumerate([x.strip() for x in split_args(args)]):
            simple = strip_packages(a) or 'Object'
            params.append('%s arg%d' % (simple, i))
        static = 'static ' if m is not None and m.static else ''
        text = 'private %svoid %s(%s) {\n}' % (static, name, ', '.join(params))
        row = codegen.finfo_row_after(info, m) if m is not None and m.close is not None else None
        codegen.insert_member(b, info, t, text, row=row)
        b.move_to(b.row + 1, 0) if b.row + 1 < len(b.lines) else None
        self.status("Created method %s — fix the return type if needed" % name)

    def _fix_throws(self, exc):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        m = info.member_at(info.offset(b.row, b.col))
        simple = exc.rsplit('.', 1)[-1]
        if codegen.add_throws(b, info, m, simple):
            if '.' in exc and not exc.startswith('java.lang.'):
                codegen.add_import(b, exc)

    def _fix_try(self, exc):
        b = self.buf
        codegen.surround_try_catch(b, b.row, exc)
        if '.' in exc and not exc.startswith('java.lang.'):
            codegen.add_import(b, exc)

    def _fix_make_static(self, name):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        while t is not None:
            for mem in t.members:
                if mem.name == name and not mem.static:
                    line = b.lines[mem.line]
                    m = re.match(r'^(\s*(?:@\w+\s+)*(?:(?:public|private|protected)\s+)?)', line)
                    pos = m.end() if m else len(line) - len(line.lstrip())
                    b.snapshot('edit')
                    b.lines[mem.line] = line[:pos] + 'static ' + line[pos:]
                    if b.row == mem.line and b.col >= pos:
                        b.col += 7
                    b.changed(mem.line)
                    self.status("Made '%s' static" % name)
                    return
            t = t.outer
        self.status("Cannot find declaration of '%s'" % name)

    def _fix_rename_file(self, cls):
        b = self.buf
        new = os.path.join(os.path.dirname(b.path), cls + '.java')
        if os.path.exists(new):
            self.status('%s already exists' % os.path.basename(new), error=True)
            return
        if not self.save_buffer(b):
            return
        os.rename(b.path, new)
        b.path = new
        b.mtime = os.path.getmtime(new)
        self.project.invalidate_tree()
        self.refresh_index(force=True)

    def _fix_implement(self, method, params, iface):
        b = self.buf
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        if t is None:
            return
        ret = 'void'
        ptypes = [x.strip() for x in split_args(params)]
        if self.intel:
            ref = self.intel.resolve_class(iface.rsplit('.', 1)[-1], info) or self.intel.resolve_class(iface, info)
            if ref:
                for mem in self.intel.members(ref):
                    if mem.kind == 'method' and mem.name == method and mem.count == len(ptypes):
                        ret = mem.ret
                        break
        if len(ret) == 1 and ret.isupper():
            ret = 'Object'
        names = []
        for i, p in enumerate(ptypes):
            base = re.sub(r'<.*', '', p.split('.')[-1]).replace('[]', '')
            n = codegen.lower_camel(base) if base and base[0].isupper() else 'arg%d' % i
            if n in names:
                n += str(i)
            names.append(n)
        simple_params = ', '.join('%s %s' % (strip_packages(p), n) for p, n in zip(ptypes, names))
        default = {'void': '', 'boolean': 'return false;', 'int': 'return 0;', 'long': 'return 0;', 'double': 'return 0;',
                   'float': 'return 0;', 'char': "return '\\0';", 'short': 'return 0;', 'byte': 'return 0;'}.get(ret, 'return null;')
        body = '\n    ' + default if default else '\n    '
        text = '@Override\npublic %s %s(%s) {%s\n}' % (ret, method, simple_params, body)
        codegen.insert_member(b, info, t, text, row=codegen.finfo_row_close(info, t))
        self.status('Implemented %s()' % method)

    def generate(self):
        b = self.buf
        if not b or not b.is_java:
            if self.focus == 'project' or not b:
                self.new_popup()
            return
        info = javaparse.parse(b.text(), class_name(b.path))
        t = info.type_at(info.offset(b.row, b.col))
        if t is None:
            self.new_class_dialog()
            return
        fields = t.fields(include_static=False)
        if t.kind == 'record':
            fields = []
        labels = ['%s: %s' % (f.name, f.type) for f in fields]

        def run_gen(kind):
            def with_fields(idxs):
                sel = [fields[i] for i in idxs]
                if kind == 'Constructor':
                    text = codegen.gen_constructor(t, sel)
                elif kind == 'Getter':
                    text = '\n\n'.join(codegen.gen_getter(f) for f in sel)
                elif kind == 'Setter':
                    text = '\n\n'.join(codegen.gen_setter(f) for f in sel if 'final' not in f.mods)
                elif kind == 'Getter and Setter':
                    text = '\n\n'.join(codegen.gen_getter(f) + '\n\n' + codegen.gen_setter(f) for f in sel)
                elif kind == 'toString()':
                    text = codegen.gen_tostring(t, sel)
                else:
                    text = codegen.gen_equals_hashcode(t, sel)
                if not text.strip():
                    return
                info2 = javaparse.parse(b.text(), class_name(b.path))
                t2 = next((x for x in info2.all_types() if x.qualified == t.qualified), None)
                if t2 is None:
                    return
                codegen.insert_member(b, info2, t2, text)
                if kind == 'equals() and hashCode()':
                    codegen.add_import(b, 'java.util.Objects')
                self.follow_caret = True
            if kind in ('toString()', 'equals() and hashCode()', 'Constructor', 'Getter', 'Setter', 'Getter and Setter') and fields:
                self.popups.append(ChecklistPopup('Select fields — %s' % kind, labels, with_fields, checked=kind != 'Constructor' or True))
            else:
                with_fields([])
        kinds = ['Constructor', 'Getter', 'Setter', 'Getter and Setter', 'equals() and hashCode()', 'toString()']
        if t.kind in ('interface',):
            kinds = []
        items = [ListItem(k, '', k, 'method') for k in kinds]
        items += [ListItem('main() method', '', 'main', 'run')]
        if not items:
            return

        def pick(it):
            if it.value == 'main':
                info2 = javaparse.parse(b.text(), class_name(b.path))
                t2 = next((x for x in info2.all_types() if x.qualified == t.qualified), None)
                codegen.insert_member(b, info2, t2, 'public static void main(String[] args) {\n    \n}')
                b.move_to(b.row + 1, len(b.lines[b.row + 1]) if b.row + 1 < len(b.lines) else 0)
            else:
                run_gen(it.value)
        self.popups.append(ListPopup('Generate', items, pick, filterable=False, anchor=self.caret_anchor(), width=36))

    def surround_with(self):
        b = self.buf
        if not b or b.lang == 'asm':
            return
        items = [ListItem(label, '', (h, f), 'template') for label, h, f in codegen.SURROUND]
        self.popups.append(ListPopup('Surround With', items, lambda it: codegen.surround(b, *it.value),
                                     anchor=self.caret_anchor(), width=36))

    def reformat_code(self):
        b = self.buf
        if b and b.lang == 'asm':
            from . import asm, asmedit
            new = asmedit.reformat(b.lines, asm.is_gas(b.path))
            if new == b.lines:
                self.status('Code is already formatted')
            else:
                row = b.row
                b.set_text('\n'.join(new))
                b.move_to(row, len(new[row]) - len(new[row].lstrip()))
                self.status('Code reformatted')
            return
        if b and b.lang == 'rust':
            from .languages import rust_edition
            fmt = shutil.which('rustfmt') or (os.path.expanduser('~/.cargo/bin/rustfmt') if os.path.exists(os.path.expanduser('~/.cargo/bin/rustfmt')) else None)
            if not fmt:
                self.status('Reformat for Rust uses rustfmt: rustup component add rustfmt (or sudo apt install rustfmt)', error=True)
                return
            try:
                r = subprocess.run([fmt, '--emit', 'stdout', '--edition', rust_edition(self.project.config)], input=b.text().encode('utf-8'),
                                   capture_output=True, timeout=30, cwd=os.path.dirname(b.path) if b.path else None)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.status('rustfmt: %s' % e, error=True)
                return
            if r.returncode != 0:
                self.status('rustfmt: %s' % (r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['failed'])[0], error=True)
                return
            new = r.stdout.decode('utf-8')
            if new.endswith('\n') and not b.text().endswith('\n'):
                new = new[:-1]
            if new == b.text():
                self.status('Code is already formatted')
            else:
                row = b.row
                b.set_text(new)
                b.move_to(min(row, len(b.lines) - 1), 0)
                self.status('Reformatted with rustfmt')
            return
        if b and b.lang in ('go', 'javascript', 'typescript', 'kotlin'):
            from .langx import format_command
            cmd = format_command(b.lang, b.path or 'file')
            if not cmd:
                tool = {'go': 'gofmt (comes with Go)', 'kotlin': 'ktlint'}.get(b.lang, 'prettier (sudo apt install node-prettier)')
                self.status('Reformat for this language uses %s — not found' % tool, error=True)
                return
            try:
                r = subprocess.run(cmd, input=b.text().encode('utf-8'), capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.status('%s: %s' % (os.path.basename(cmd[0]), e), error=True)
                return
            new = r.stdout.decode('utf-8')
            if r.returncode != 0 or not new:
                self.status('%s: %s' % (os.path.basename(cmd[0]), (r.stderr.decode('utf-8', 'replace').strip().splitlines() or ['failed'])[0]), error=True)
                return
            if new.endswith('\n') and not b.text().endswith('\n'):
                new = new[:-1]
            if new == b.text():
                self.status('Code is already formatted')
            else:
                row = b.row
                b.set_text(new)
                b.move_to(min(row, len(b.lines) - 1), 0)
                self.status('Reformatted with %s' % os.path.basename(cmd[0]))
            return
        if b and b.lang == 'python':
            self.status('Reformat is not available for Python (indentation is the syntax); use Tab / Shift+Tab')
            return
        if not b or b.lang not in ('java', 'c', 'cpp'):
            return
        s = b.sel()
        if s:
            r1, r2 = b.sel_rows()
            ch = codegen.reformat(b, r1, r2)
        else:
            ch = codegen.reformat(b)
        self.status('Code reformatted' if ch else 'Code is already formatted')

    def optimize_imports(self):
        b = self.buf
        if not b or not b.is_java:
            return
        n = codegen.optimize_imports(b)
        self.status('Imports are already optimized' if n < 0 else 'Removed %d unused import%s' % (n, '' if n == 1 else 's') if n else 'Imports sorted')

    # ---------------------------------------------------------------- rename
    def rename(self):
        b = self.buf
        if not b:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        if s == e:
            self.status('Place the caret on an identifier to rename it')
            return
        old = b.lines[b.row][s:e]
        if old in KEYWORDS:
            self.status('Cannot rename a keyword')
            return
        self.refresh_index(force=True)
        is_class = b.is_java and old[:1].isupper() and old in self.project.index

        def ok(vals):
            new = vals[0].strip()
            if not IDENT_RE.match(new) or new in KEYWORDS:
                return 'Not a valid identifier'
            if new == old:
                return None
            c = self.lsp_for(b, wait=3)
            if c is not None:
                try:
                    edit = c.rename(b.path, b.row, s, new)
                except Exception as ex:  # noqa: BLE001
                    edit = None
                    self.status('Rename via %s failed: %s — renaming in this file' % (c.name, ex), error=True)
                if edit:
                    n = self.apply_workspace_edit(edit)
                    self.status('Renamed %s → %s in %d file%s (%s)' % (old, new, n, '' if n == 1 else 's', c.name))
                    return None
            if is_class:
                self.rename_class(old, new)
            else:
                n = self._rename_in_buffer(b, old, new)
                self.status('Renamed %d occurrence%s in %s' % (n, '' if n == 1 else 's', b.name))
        title = 'Rename class' if is_class else 'Rename'
        self.popups.append(InputDialog(title, [Field("Rename '%s' and its usages to:" % old, old)], ok, width=56,
                                       hint='Classes are renamed in the whole project; other symbols in this file.'))

    def _rename_in_buffer(self, b, old, new):
        new_lines, n = rename_tokens(b.lines, old, new, b.lang or 'java')
        if n:
            b.snapshot('edit')
            line_before = b.lines[b.row]
            b.lines = new_lines
            b.changed(0)
            b.col = max(0, b.col + (len(b.lines[b.row]) - len(line_before)) if b.col > 0 else 0)
            b.clamp()
        return n

    def rename_class(self, old, new):
        total = 0
        files = 0
        bufs = {b.path: b for b in self.buffers}
        for f in self.project.java_files():
            if f in bufs:
                n = self._rename_in_buffer(bufs[f], old, new)
            else:
                try:
                    text = textfile.read(f)[0]
                    if old not in text:
                        continue
                    new_lines, n = rename_tokens(text.split('\n'), old, new)
                    if n:
                        self.history.record(f, text, 'before rename')
                        textfile.rewrite(f, '\n'.join(new_lines))
                except OSError as e:
                    self.status('Cannot edit %s: %s' % (f, e), error=True)
                    continue
            if n:
                total += n
                files += 1
        for f in self.project.java_files():
            if os.path.basename(f) == old + '.java':
                dst = os.path.join(os.path.dirname(f), new + '.java')
                if not os.path.exists(dst):
                    b = bufs.get(f)
                    if b and not self.save_buffer(b):
                        continue
                    os.rename(f, dst)
                    if b:
                        b.path = dst
                        b.mtime = os.path.getmtime(dst)
        self.save_all(quiet=True)
        self.project.invalidate_tree()
        self.refresh_index(force=True)
        if self.analyzer:
            self.analyzer.schedule(0.2)
        self.status('Renamed class %s → %s: %d usage%s in %d file%s' % (old, new, total, '' if total == 1 else 's', files, '' if files == 1 else 's'))

    # ---------------------------------------------------------------- search
    def find_usages(self):
        b = self.buf
        if not b:
            return
        s, e = word_bounds(b.lines[b.row], b.col)
        if s == e:
            self.status('Place the caret on an identifier')
            return
        word = b.lines[b.row][s:e]
        if self.find_usages_lsp(b, s, word):
            return
        bufs = {x.path: x for x in self.buffers}
        items = []
        root = self.project.root
        lang = b.lang or 'java'
        if lang == 'java':
            files = self.project.java_files()
        else:
            from .languages import EXTS
            exts = EXTS['c'] + EXTS['cpp'] if lang in ('c', 'cpp') else EXTS[lang]
            files = self.project.walk_files(None, exts, limit=2000)
        if b.path and b.path not in files:
            files.append(b.path)
        from .languages import lang_of
        for f in files:
            lines = bufs[f].lines if f in bufs else read_lines(f)
            state = NORMAL
            flang = lang_of(f) or lang
            for i, line in enumerate(lines):
                toks, st2 = tokenize(line, state, flang)
                state = st2
                for ts, te, k in toks:
                    if k in ('ident', 'call', 'method_decl', 'constant', 'field', 'self', 'builtin') and line[ts:te] == word:
                        items.append(([('%s:%d  ' % (rel(f, root), i + 1), 'link', ''), (line[:ts].lstrip(), 'fg', ''),
                                       (word, 'match', 'b'), (line[te:].rstrip()[:200], 'fg', '')], (f, i, ts)))
        self.lists['Find'] = items
        self.list_sel['Find'] = 0
        self.find_title = "Usages of '%s' — %d found" % (word, len(items))
        self.show_bottom('Find', focus=True)

    def find_usages_lsp(self, b, s, word):
        c = self.lsp_for(b, wait=2)
        if c is None:
            return False
        try:
            locs = c.references(b.path, b.row, s)
        except Exception:  # noqa: BLE001
            return False
        if not locs:
            return False
        items = []
        root = self.project.root
        bufs = {x.path: x for x in self.buffers}
        for path, r, col in sorted(set(locs)):
            path = os.path.realpath(path)
            lines = bufs[path].lines if path in bufs else read_lines(path)
            text = lines[r] if r < len(lines) else ''
            items.append(([('%s:%d  ' % (rel(path, root), r + 1), 'link', ''), (text[:col].lstrip(), 'fg', ''),
                           (text[col:col + len(word)], 'match', 'b'), (text[col + len(word):].rstrip()[:200], 'fg', '')],
                          (path, r, col)))
        self.lists['Find'] = items
        self.list_sel['Find'] = 0
        self.find_title = "Usages of '%s' — %d found (%s)" % (word, len(items), c.name)
        self.show_bottom('Find', focus=True)
        return True

    def find_in_files(self):
        b = self.buf
        init = b.sel_text() if b and b.sel() and '\n' not in b.sel_text() else ''

        def ok(vals):
            q, mask = vals[0], vals[1].strip()
            if not q:
                return 'Enter text to find'
            ql = q.lower()
            items = []
            bufs = {x.path: x for x in self.buffers}
            root = self.project.root
            pats = [m.strip() for m in mask.split(',') if m.strip()]
            import fnmatch
            for f in self.project.all_files():
                base = os.path.basename(f)
                if pats and not any(fnmatch.fnmatch(base, p) for p in pats):
                    continue
                if f in bufs:
                    lines = bufs[f].lines
                else:
                    try:
                        if os.path.getsize(f) > 2 * 1024 * 1024:
                            continue
                        with open(f, 'rb') as fh:
                            data = fh.read()
                        if b'\0' in data[:4096]:
                            continue
                        lines = data.decode('utf-8', 'replace').split('\n')
                    except OSError:
                        continue
                for i, line in enumerate(lines):
                    j = line.lower().find(ql)
                    if j >= 0:
                        items.append(([('%s:%d  ' % (rel(f, root), i + 1), 'link', ''), (line[:j].lstrip()[-60:], 'fg', ''),
                                       (line[j:j + len(q)], 'match', 'b'), (line[j + len(q):][:200], 'fg', '')], (f, i, j)))
                        if len(items) > 5000:
                            break
            self.lists['Find'] = items
            self.list_sel['Find'] = 0
            self.find_title = "'%s' in %s — %d match%s" % (q, mask or 'all files', len(items), '' if len(items) == 1 else 'es')
            self.show_bottom('Find', focus=True)
        self.popups.append(InputDialog('Find in Files', [Field('Text to find (case-insensitive):', init),
                                                         Field('File mask (e.g. *.java, empty = all):', '')], ok, width=64))


def split_args(s):
    return javaparse.split_top(s, ',') if s.strip() else []


def rename_tokens(lines, old, new, lang='java'):
    out = []
    n = 0
    state = NORMAL
    for line in lines:
        toks, st2 = tokenize(line, state, lang)
        state = st2
        hits = [(s, e) for s, e, k in toks if k in ('ident', 'call', 'method_decl', 'constant', 'field', 'self') and line[s:e] == old]
        if hits:
            parts = []
            last = 0
            for s, e in hits:
                parts.append(line[last:s])
                parts.append(new)
                last = e
            parts.append(line[last:])
            line = ''.join(parts)
            n += len(hits)
        out.append(line)
    return out, n
