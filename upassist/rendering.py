"""Isolated Qt documents for prose and individually scrollable source blocks."""
import re
from math import ceil
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QSyntaxHighlighter, QTextDocument, QTextFormat,
                           QTextImageFormat, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QLayout, QPlainTextEdit, QScrollArea, QSizePolicy,
                               QTextBrowser, QVBoxLayout, QWidget)

from .design import label, button
from .formulas import formula

FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)")
INLINE = re.compile(
    r"(?P<code>`+)[^\n]*?(?P=code)|"
    r"(?<!\\)(?P<open>\$\$|\\\[|\\\()(?P<expr>.{1,1500}?)(?P<close>\$\$|\\\]|\\\))|"
    r"(?<![\w\\$])\$(?![\s$])(?P<single>[^$\n]{1,500}?)(?<![\s\\])\$(?![\w$])", re.S)


def sections(source):
    """Keep code bytes (including terminating newline) separate from Markdown."""
    lines = source.splitlines(keepends=True)
    start = index = 0
    while index < len(lines):
        match = FENCE.match(lines[index])
        if not match:
            index += 1
            continue
        if index > start:
            yield None, "".join(lines[start:index])
        fence, info = match.groups()
        end = re.compile(r"[ \t]*" + fence[0] + "{" + str(len(fence)) + r",}\s*$")
        start = index = index+1
        while index < len(lines) and not end.fullmatch(lines[index]):
            index += 1
        yield (info.strip().split() or ["text"])[0][:32], "".join(lines[start:index])
        start = index = index+1
    if start < len(lines):
        yield None, "".join(lines[start:])


def math_markup(text, dark):
    images = {}
    prefix = "UPM" + uuid4().hex
    def substitute(match):
        if match["code"]:
            return match[0]
        expression = match["single"]
        if expression is not None:
            if (not re.search(r"[A-Za-z\\^_+=*/<>α-ω∫∑-]", expression) or
                    re.match(r"^\d[\d,.]*\s+[A-Za-z]", expression) or
                    re.fullmatch(r"[A-Za-z]+(?:\s+[A-Za-z]+)+", expression)):
                return match[0]
        else:
            if {"$$": "$$", r"\(": r"\)", r"\[": r"\]"}[match["open"]] != match["close"]:
                return match[0]
            expression = match["expr"]
        display = match["open"] in ("$$", r"\[")
        image = formula(expression, dark, display) if len(images) < 128 else None
        if image is None:
            # Preserve the backslashes of unsupported math through Markdown.
            return "`" + match[0] + "`"
        key = prefix + str(len(images)) + "X"
        images[key] = (image, match[0], display)
        return "\n\n"+key+"\n\n" if display else key
    return INLINE.sub(substitute, text), images


class Prose(QTextBrowser):
    def __init__(self, text, markdown, dark):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setAcceptDrops(False)
        self.setUndoRedoEnabled(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.images = []
        doc = self.document()
        doc.setDocumentMargin(2)
        if markdown:
            # Qt collapses runs of empty paragraphs. Retain additional blank lines.
            source = re.sub(r"\n{3,}", lambda m: "\n\n" + "\u00a0\n\n"*(len(m[0])-2), text)
            source, images = math_markup(source, dark)
            doc.setMarkdown(source, QTextDocument.MarkdownFeature.MarkdownNoHTML |
                            QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
            for name, (image, raw, display) in images.items():
                cursor = doc.find(name)
                if cursor.isNull():
                    continue
                url = "upmath:" + name
                doc.addResource(QTextDocument.ImageResource, QUrl(url), image)
                fmt = QTextImageFormat()
                fmt.setName(url)
                fmt.setProperty(QTextFormat.ImageAltText, raw)
                fmt.setVerticalAlignment(QTextImageFormat.AlignMiddle)
                if display:
                    block = cursor.blockFormat()
                    block.setAlignment(Qt.AlignCenter)
                    cursor.setBlockFormat(block)
                cursor.insertImage(fmt)
                self.images.append((cursor, fmt, image.deviceIndependentSize()))
        else:
            self.setPlainText(text)
        doc.documentLayout().documentSizeChanged.connect(self.fit)
        self.fit()

    def loadResource(self, *args):
        return None

    def fit(self, *_):
        height = ceil(self.document().size().height()) + 5
        if height != self.height():
            self.setFixedHeight(max(1, height))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(1, self.viewport().width())
        for cursor, fmt, size in self.images:
            scale = min(1, max(1, width-14)/size.width())
            if fmt.width() != scale*size.width():
                fmt.setWidth(scale*size.width())
                fmt.setHeight(scale*size.height())
                c = type(cursor)(cursor)
                c.movePosition(type(c).PreviousCharacter, type(c).KeepAnchor)
                c.setCharFormat(fmt)
        self.document().setTextWidth(width)
        self.fit()

    def wheelEvent(self, event):
        event.ignore()


KEYWORDS = set(("int float double char bool string long unsigned const static void return if else for "
                "in while do switch case break continue include using namespace std class struct "
                "public private protected import from def as with try except finally raise pass lambda "
                "and or not none true false print async await function var let new export default this "
                "echo then fi done local select distinct update set delete insert into values where join "
                "on group by order having create table null limit get-childitem write-host write-output "
                "param foreach display color background margin padding font-size").split())


class Highlight(QSyntaxHighlighter):
    def __init__(self, doc, language, dark):
        super().__init__(doc)
        comment = r"#.*" if language in ("python","py","ps1","powershell","sh","bash","shell") else (
            r"--.*" if language == "sql" else r"//.*|/\*.*?\*/|<!--.*?-->")
        self.pattern = re.compile(
            rf"({comment})|('(?:\\.|[^'\\])*'|"+r'"(?:\\.|[^"\\])*")|'
            r"(\b\d+(?:\.\d+)?\b|#[\da-fA-F]{3,8}\b)|([\w$-]+)|([<>/{}=+*])")
        self.colors = [QColor(c) for c in (("#8ed6ae","#ffca91","#91caff","#c6aaff","#8ee3f4")
                                         if dark else ("#337555","#963b14","#155bad","#6935ae","#025a77"))]

    def highlightBlock(self, text):
        # QTextDocument offsets use UTF-16 units.
        offset = last = 0
        for match in self.pattern.finditer(text):
            if match.lastindex == 4 and match[0].lower() not in KEYWORDS and not match[0].startswith("$"):
                continue
            offset += len(text[last:match.start()].encode("utf-16-le"))//2
            size = len(match[0].encode("utf-16-le"))//2
            self.setFormat(offset, size, self.colors[match.lastindex-1])
            last = match.end()
            offset += size


class Code(QFrame):
    def __init__(self, language, source, dark):
        super().__init__()
        from PySide6.QtWidgets import QHBoxLayout
        self.setObjectName("card")
        self.source = source
        self.language = language
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(label(language, "title"), 1)
        self.copy = button("Copy Code", "copy", self.copy_code)
        header.addWidget(self.copy)
        layout.addLayout(header)
        self.view = QPlainTextEdit()
        self.view.setObjectName("source")
        self.view.setReadOnly(True)
        self.view.setAcceptDrops(False)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setPlainText(source)
        self.view.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        if language.lower() not in ("text", "plain", "plaintext", "txt"):
            self.highlight = Highlight(self.view.document(), language.lower(), dark)
        self.view.setFixedHeight(min(420, 30 + self.view.blockCount()*self.view.fontMetrics().lineSpacing()))
        layout.addWidget(self.view)

    def copy_code(self):
        QApplication.clipboard().setText(self.source)


class Transcript(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setAcceptDrops(False)
        self.content = QWidget()
        self.column = QVBoxLayout(self.content)
        self.column.setSizeConstraint(QLayout.SetMinimumSize)
        self.column.setAlignment(Qt.AlignTop)
        self.column.setContentsMargins(3, 6, 9, 6)
        self.column.setSpacing(6)
        self.setWidget(self.content)

    def clear(self):
        while self.column.count():
            item = self.column.takeAt(0).widget()
            item.hide()
            item.deleteLater()

    def add(self, role, text, dark):
        caption = label("You" if role == "user" else "UP Assist", "speaker")
        self.column.addWidget(caption)
        for language, raw in sections(text) if role == "assistant" else [(None, text)]:
            if language:
                self.column.addWidget(Code(language, raw, dark))
            elif raw.strip():
                self.column.addWidget(Prose(raw, role == "assistant", dark))
        QTimer.singleShot(35, self.bottom)

    def bottom(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def toPlainText(self):
        parts = []
        for index in range(self.column.count()):
            item = self.column.itemAt(index).widget()
            if isinstance(item, Prose):
                parts.append(item.toPlainText())
            elif isinstance(item, Code):
                parts.append(item.source)
            else:
                parts.append(item.text())
        return "\n".join(parts)

    def openLinks(self):
        return False

    def loadResource(self, *args):
        return None
