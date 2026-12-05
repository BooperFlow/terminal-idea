"""A notebook as one HTML page: its text, code and results (pictures inside the page), readable without Jupyter."""
import html
import re

STYLE = """body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;max-width:960px;margin:2em auto;padding:0 1em;color:#1d1d1f}
.cell{margin:1.2em 0}.code{display:flex;gap:.6em}.n{color:#888;font:12px monospace;min-width:4.5em;text-align:right;padding-top:.6em}
pre{margin:0;padding:.6em .8em;overflow-x:auto;font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap}
.src pre{background:#f5f5f7;border-radius:6px}.out{margin-left:5.1em}.out pre{background:#fff}.err pre{background:#fdecec;color:#8a1f1f}
.out img{max-width:100%}.out table{border-collapse:collapse}.out td,.out th{border:1px solid #ddd;padding:.2em .5em}
code{background:#f5f5f7;padding:.1em .3em;border-radius:4px;font-size:90%}
@media (prefers-color-scheme:dark){body{background:#1d1d1f;color:#e8e8ed}.src pre,code{background:#2c2c2e}.out pre{background:#1d1d1f}
.err pre{background:#3a1f1f;color:#ffb4b4}.out td,.out th{border-color:#444}}"""
ANSI = re.compile(r'\x1b\[[\d;]*[A-Za-z]')


def joined(x):
    return ''.join(x) if isinstance(x, list) else str(x or '')


def inline(text):
    """Code, links, bold and italic of Markdown in one line (escaped)."""
    parts = re.split(r'(`[^`]+`)', text)
    out = []
    for p in parts:
        if p.startswith('`') and p.endswith('`') and len(p) > 1:
            out.append('<code>%s</code>' % html.escape(p[1:-1]))
            continue
        p = html.escape(p)
        p = re.sub(r'!\[([^\]]*)\]\(([^)\s]+)\)', r'<img alt="\1" src="\2">', p)
        p = re.sub(r'\[([^\]]+)\]\(([^)\s]+)\)', r'<a href="\2">\1</a>', p)
        p = re.sub(r'\*\*(.+?)\*\*|__(.+?)__', lambda m: '<b>%s</b>' % (m.group(1) or m.group(2)), p)
        p = re.sub(r'(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)|(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)', lambda m: '<i>%s</i>' % (m.group(1) or m.group(2)), p)
        out.append(p)
    return ''.join(out)


def markdown(text):
    """The Markdown that notebooks use: headings, paragraphs, lists, quotes, code blocks, rules; HTML in it stays."""
    lines = text.split('\n')
    out, para, i = [], [], 0
    lists = []

    def flush():
        if para:
            out.append('<p>%s</p>' % inline(' '.join(para)))
            para.clear()

    def close_lists(depth=0):
        while len(lists) > depth:
            out.append('</%s>' % lists.pop())
    while i < len(lines):
        line = lines[i]
        fence = re.match(r'\s*(```|~~~)', line)
        if fence:
            flush()
            close_lists()
            body = []
            i += 1
            while i < len(lines) and not lines[i].lstrip().startswith(fence.group(1)):
                body.append(lines[i])
                i += 1
            out.append('<pre><code>%s</code></pre>' % html.escape('\n'.join(body)))
            i += 1
            continue
        m = re.match(r'(#{1,6})\s+(.*)', line)
        item = re.match(r'(\s*)([-*+]|\d+[.)])\s+(.*)', line)
        if m:
            flush()
            close_lists()
            out.append('<h%d>%s</h%d>' % (len(m.group(1)), inline(m.group(2).rstrip('#').strip()), len(m.group(1))))
        elif re.fullmatch(r'\s*([-*_])(\s*\1){2,}\s*', line):
            flush()
            close_lists()
            out.append('<hr>')
        elif item:
            flush()
            kind = 'ol' if item.group(2)[0].isdigit() else 'ul'
            depth = len(item.group(1).expandtabs(4)) // 2 + 1
            close_lists(depth)
            if len(lists) == depth and lists[-1] != kind:      # a numbered list after a bulleted one
                close_lists(depth - 1)
            while len(lists) < depth:
                lists.append(kind)
                out.append('<%s>' % kind)
            out.append('<li>%s</li>' % inline(item.group(3)))
        elif line.startswith('>'):
            flush()
            close_lists()
            out.append('<blockquote>%s</blockquote>' % inline(line.lstrip('> ')))
        elif line.lstrip().startswith('<'):
            flush()
            close_lists()
            out.append(line)
        elif not line.strip():
            flush()
            close_lists()
        else:
            para.append(line.strip())
        i += 1
    flush()
    close_lists()
    return '\n'.join(out)


def output_html(out):
    kind = out.get('output_type')
    if kind == 'stream':
        return '<div class="out%s"><pre>%s</pre></div>' % (' err' if out.get('name') == 'stderr' else '', html.escape(ANSI.sub('', joined(out.get('text')))))
    if kind == 'error':
        tb = '\n'.join(out.get('traceback') or ['%s: %s' % (out.get('ename'), out.get('evalue'))])
        return '<div class="out err"><pre>%s</pre></div>' % html.escape(ANSI.sub('', tb))
    data = out.get('data') or {}
    if 'image/png' in data:
        return '<div class="out"><img src="data:image/png;base64,%s"></div>' % joined(data['image/png']).replace('\n', '')
    if 'image/svg+xml' in data:
        return '<div class="out">%s</div>' % joined(data['image/svg+xml'])
    if 'text/html' in data:
        return '<div class="out">%s</div>' % joined(data['text/html'])
    return '<div class="out"><pre>%s</pre></div>' % html.escape(ANSI.sub('', joined(data.get('text/plain'))))


def page(nb, title):
    cells = []
    for c in nb.get('cells', []):
        src = joined(c.get('source'))
        if c['cell_type'] == 'markdown':
            cells.append('<div class="cell md">%s</div>' % markdown(src))
        elif c['cell_type'] == 'raw':
            cells.append('<div class="cell"><pre>%s</pre></div>' % html.escape(src))
        else:
            n = c.get('execution_count')
            cells.append('<div class="cell"><div class="code"><div class="n">[%s]</div><div class="src" style="flex:1"><pre>%s</pre></div></div>%s</div>'
                         % (n if n is not None else ' ', html.escape(src), ''.join(output_html(o) for o in c.get('outputs') or [])))
    return ('<!DOCTYPE html>\n<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>%s</title><style>%s</style></head><body>\n%s\n</body></html>\n' % (html.escape(title), STYLE, '\n'.join(cells)))
