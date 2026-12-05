"""Lay a campaign's HTML out on separate, indented lines for the admin editor.

AI-drafted campaigns arrive as one enormous line, which is unreadable in the
textarea. This puts every block-level tag (table, tr, td, div, p, h1…) on a
line of its own, indented by depth — and touches nothing else: inline markup
(a, span, strong, img…) and the text inside it stay exactly as written, and
the inside of <pre>, <style>, <script> and <textarea> is copied verbatim.

Whitespace is only ever added or removed next to a block boundary, where a
browser or mail client collapses it anyway, so the email looks the same. The
result is stable: formatting formatted HTML gives the same HTML back.
"""
import re

INDENT = "  "

# Tags that start a line of their own. Inline tags are deliberately absent:
# a newline next to <a> or <span> would become a visible space.
BLOCK_TAGS = {
    'html', 'head', 'body', 'title', 'meta', 'link', 'base',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
    'colgroup', 'col', 'center',
    'div', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote',
    'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'hr',
    'section', 'article', 'header', 'footer', 'main', 'nav', 'aside',
    'figure', 'figcaption', 'form', 'fieldset',
    'pre', 'style', 'script', 'textarea',
}
VOID_TAGS = {'meta', 'link', 'base', 'col', 'hr', 'br', 'img', 'input',
             'area', 'source', 'wbr'}
RAW_TAGS = {'pre', 'style', 'script', 'textarea'}

# A comment, or a tag whose quoted attributes may themselves contain '>'.
_TOKEN = re.compile(r'(<!--.*?-->|<(?:[^>"\']|"[^"]*"|\'[^\']*\')*>)', re.S)
_NAME = re.compile(r'<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9:-]*)')


def format_html(html):
    """Return ``html`` with block-level tags on indented lines of their own."""
    if not html or '<' not in html:
        return html
    try:
        return _format(html)
    except Exception:  # never cost the office its email over a layout nicety
        return html


def _format(html):
    out = []          # pieces of the result
    depth = 0
    at_line_start = True
    raw_until = None  # the closing tag we are copying verbatim towards

    def newline():
        nonlocal at_line_start
        while out and not out[-1].strip():
            out.pop()
        if out:
            out[-1] = out[-1].rstrip(' \t\r\n')
            out.append('\n')
        out.append(INDENT * depth)
        at_line_start = True

    pieces = _TOKEN.split(html)
    i = 0
    while i < len(pieces):
        piece = pieces[i]
        i += 1
        if not piece:
            continue

        if raw_until:
            # Copy everything up to and including the matching close tag.
            out.append(piece)
            m = _NAME.match(piece)
            if m and m.group(1) and m.group(2).lower() == raw_until:
                raw_until = None
                at_line_start = False
            continue

        is_tag = piece.startswith('<')
        if not is_tag:
            text = piece.lstrip() if at_line_start else piece
            if text:
                out.append(text)
                at_line_start = False
            continue

        if piece.startswith('<!') and not piece.startswith('<!--'):
            newline()                      # <!DOCTYPE html>
            out.append(piece)
            at_line_start = False
            continue

        m = _NAME.match(piece)
        name = m.group(2).lower() if m else ''
        closing = bool(m and m.group(1))
        if name not in BLOCK_TAGS:
            out.append(piece)
            at_line_start = False
            continue

        if closing:
            depth = max(depth - 1, 0)
            newline()
            out.append(piece)
            at_line_start = False
            continue

        newline()
        out.append(piece)
        at_line_start = False
        self_closing = piece.rstrip('>').rstrip().endswith('/')
        if name in RAW_TAGS and not self_closing:
            raw_until = name
        elif name not in VOID_TAGS and not self_closing:
            depth += 1
            newline()

    return ''.join(out).strip() + '\n'
