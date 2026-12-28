"""Render a Markdown AST into GTK widgets. No WebView or remote resources."""

import html
import re
from textwrap import dedent
from urllib.parse import urlsplit

import mistune
from pygments import lex
from pygments.lexers import get_lexer_by_name
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, Punctuation, String, Text
from pygments.util import ClassNotFound

from .i18n import tr
from .ui import Gtk, Pango, START, label, column, row, copy_button, truncated

parse = mistune.create_markdown(
    renderer="ast", plugins=["table", "strikethrough", "task_lists", "url"]
)
TAGS = {"strong": "b", "emphasis": "i", "strikethrough": "s"}
COLORS = ((Comment, "#a0a6bc"), (Keyword, "#c8a4ff"), (Name.Builtin, "#89defa"),
          (Name.Function, "#98bcff"), (Name.Class, "#ffcb86"), (Operator, "#85d1fb"),
          (Number, "#ffac8c"), (String, "#a6e3af"), (Name.Decorator, "#f9a4cd"))
SHELL_COLORS = COLORS + ((Name.Variable, "#ffcb86"), (Name.Attribute, "#c8a4ff"),
                         (Punctuation, "#85d1fb"), (Generic.Prompt, "#a6e3af"))


def reasoning_blocks(source):
    """Treat indentation alone as prose in reasoning, including mixed indent levels."""
    pending = list(reversed(parse(source)))
    while pending:
        token = pending.pop()
        if token["type"] == "block_code" and token.get("style") == "indent":
            # Mistune has removed one indent level. Keep relative indentation
            # for nested lists and code inside explicit fences.
            pending.extend(reversed(parse(dedent(token["raw"]))))
        elif token["type"] != "blank_line":
            yield token


def parse_reasoning(source):
    """Unwrap a Markdown fence only when it encloses the entire reasoning section."""
    tokens = list(reasoning_blocks(source))
    if len(tokens) == 1 and tokens[0]["type"] == "block_code":
        info = tokens[0].get("attrs", {}).get("info", "").strip().lower()
        if info in ("markdown", "md"):
            return reasoning_blocks(tokens[0]["raw"])
    return tokens


def safe_link(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("https", "http") and bool(parsed.hostname)
    except ValueError:
        return False


def inline(tokens):
    result = []
    for token in tokens:
        kind = token["type"]
        raw = html.escape(token.get("raw", ""), quote=False)
        content = inline(token["children"]) if "children" in token else raw
        if kind in TAGS:
            tag = TAGS[kind]
            content = f"<{tag}>{content}</{tag}>"
        elif kind == "codespan":
            content = f"<tt>{raw}</tt>"
        elif kind == "link":
            url = token["attrs"]["url"]
            if safe_link(url):
                content = f'<a href="{html.escape(url)}">{content}</a>'
        elif kind == "image":
            content = f"<i>[{content or tr('изображение')}]</i>"
        elif kind in ("linebreak", "softbreak"):
            content = "\n"
        result.append(content)
    return "".join(result)


def shell_tokens(source, lexer):
    """Distinguish command names and options that BashLexer emits as plain text."""
    command = True
    assignment = False
    # Shell comments and console sessions need a line terminator even mid-stream.
    remaining = len(source)
    for typ, value in lex(source + "\n", lexer):
        value = value[:remaining]
        remaining -= len(value)
        if not value:
            continue
        if typ in Text.Whitespace or typ in Comment:
            if "\n" in value or assignment:
                command = True
                assignment = False
        elif typ in Generic.Prompt or (command and typ is Text and value == "$"):
            typ = Generic.Prompt
            command = True
        elif typ in (Operator, Punctuation, Keyword) and value in {
            "|", "||", "&&", "&", ";", "(", "$(", "if", "then", "elif", "else", "do", "while", "until",
        }:
            command = True
            assignment = False
        elif command and typ in Name.Variable and value.isidentifier():
            # A leading VAR=value leaves the following command position open.
            command = False
            assignment = True
        elif typ is Text and value.startswith("-"):
            typ = Name.Attribute
        elif typ is Text and value in {">", ">>", "<", "<<"}:
            typ = Operator
        elif command and typ is Text:
            typ = Name.Function
            command = value in {"sudo", "env", "nohup", "time"}
        elif typ not in String.Escape:
            command = False
        yield typ, value


def highlight(source, language):
    if not language or len(source) > 50000:
        return html.escape(source)
    try:
        lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return html.escape(source)
    shell = "bash" in lexer.aliases or "shell-session" in lexer.aliases
    tokens = shell_tokens(source, lexer) if shell else lex(source, lexer)
    colors = SHELL_COLORS if shell else COLORS
    output = []
    for typ, value in tokens:
        text = html.escape(value, quote=False)
        color = next((color for group, color in colors if typ in group), None)
        output.append(f'<span foreground="{color}">{text}</span>' if color else text)
    return "".join(output)


def rich(markup, *classes, wrap=True):
    widget = label("", *classes, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR,
                   selectable=True, valign=START, hexpand=True)
    widget.set_markup(markup)
    return widget


def horizontal(child):
    return Gtk.ScrolledWindow(child=child, vscrollbar_policy=Gtk.PolicyType.NEVER,
                              hexpand=True, propagate_natural_height=True)


def code_block(token):
    code = token["raw"].removesuffix("\n")
    info = token.get("attrs", {}).get("info", "").split()
    language = info[0] if info else ""
    frame = column(css_classes=["code-frame"], overflow=Gtk.Overflow.HIDDEN)
    bar = row(css_classes=["code-header"])
    bar.append(truncated(language or tr("Код"), "caption", "heading"))
    bar.append(copy_button(code))
    frame.append(bar)
    frame.append(horizontal(rich(highlight(code, language), "code-body", wrap=False)))
    return frame


def table(token):
    head, body = token["children"]
    grid = Gtk.Grid(column_spacing=1, row_spacing=1, hexpand=True, valign=START, css_classes=["md-table"])
    for y, line in enumerate([head] + body["children"]):
        for x, cell in enumerate(line["children"]):
            widget = rich(inline(cell["children"]), "cell", "head-cell" if not y else "body-cell")
            widget.set_xalign({"center": 0.5, "right": 1}.get(cell["attrs"]["align"], 0))
            if len(widget.get_text()) <= 36:
                widget.set_wrap(False)
            else:
                widget.set_max_width_chars(36)
                widget.set_width_chars(32)
            widget.set_valign(Gtk.Align.FILL)
            grid.attach(widget, x, y, 1, 1)
    return horizontal(grid)


def render_list(token):
    attrs = token["attrs"]
    box = column(6)
    for i, item in enumerate(token["children"], attrs.get("start", 1)):
        marker = f"{i}." if attrs["ordered"] else "•"
        if item["type"] == "task_list_item":
            marker = "☑" if item["attrs"]["checked"] else "☐"
        line = row(9)
        line.append(label(marker, "marker", valign=START, width_chars=2))
        line.append(blocks(item["children"]))
        box.append(line)
    return box


def blocks(tokens):
    box = column(7, hexpand=True)
    for token in tokens:
        if token["type"] != "blank_line":
            box.append(block(token))
    return box


def block(token):
    kind = token["type"]
    if kind == "block_code":
        return code_block(token)
    if kind == "list":
        return render_list(token)
    if kind == "block_quote":
        box = blocks(token["children"])
        box.add_css_class("quote")
        return box
    if kind == "thematic_break":
        return Gtk.Separator()
    if kind == "table":
        return table(token)
    if kind == "heading":
        return rich(inline(token["children"]), "h" + str(min(3, token["attrs"]["level"])))
    return rich(inline([token]), "paragraph")


class StreamingParagraph(Gtk.Box):
    """Keep GTK from rewrapping thousands of lines of plain text on every token."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.offset = 0
        self.add_label()

    def add_label(self):
        self.tail = rich("", "paragraph")
        self.append(self.tail)

    def update(self, text):
        while len(text) - self.offset > 2048:
            start, end = self.offset + 1024, self.offset + 2048
            cut = text.rfind(" ", start, end)
            if cut < 0:
                cut = end
            self.tail.set_text(text[self.offset:cut])
            self.offset = cut + int(text[cut].isspace())
            self.add_label()
        self.tail.set_text(text[self.offset:])


def plain_paragraph(token):
    children = token.get("children", [])
    if token["type"] == "paragraph" and len(children) == 1 and children[0]["type"] == "text":
        return children[0]["raw"]
    return ""


class Markdown(Gtk.Box):
    """Keep unchanged blocks mounted while Ollama is streaming."""

    def __init__(self, *, streaming=False, parser=parse):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         hexpand=True, css_classes=["markdown"])
        self.rendered = []
        self.streaming = streaming
        self.parser = parser

    def update(self, source):
        source = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "�", source)
        try:
            tokens = [t for t in self.parser(source) if t["type"] != "blank_line"]
            self._sync(tokens)
        except (ValueError, KeyError, TypeError, RecursionError, IndexError):
            self._sync([{"type": "text", "raw": source}])

    def _sync(self, tokens):
        common = 0
        for new, old in zip(tokens, self.rendered):
            if new != old:
                break
            common += 1
        # Split only plain text *after* Markdown parsing. Delimiters, links and
        # fenced code can span any number of incoming chunks.
        tail = self.get_last_child()
        if (isinstance(tail, StreamingParagraph) and common == len(self.rendered) - 1
                and common < len(tokens)):
            text = plain_paragraph(tokens[common])
            if text.startswith(plain_paragraph(self.rendered[common])):
                tail.update(text)
                self.rendered[common] = tokens[common]
                common += 1
        while len(self.rendered) > common:
            self.remove(self.get_last_child())
            self.rendered.pop()
        for token in tokens[common:]:
            text = plain_paragraph(token) if self.streaming else ""
            if len(text) > 2048:
                paragraph = StreamingParagraph()
                paragraph.update(text)
                self.append(paragraph)
            else:
                self.append(block(token))
            self.rendered.append(token)
