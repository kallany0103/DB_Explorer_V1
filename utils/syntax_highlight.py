"""Shared Pygments syntax highlighting helpers for Qt editors and HTML views."""

from __future__ import annotations

import html
import re
from typing import Any

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextDocument
from pygments import highlight as _pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import (
    JsonLexer,
    PlPgsqlLexer,
    PostgresLexer,
    PythonLexer,
    SqlLexer,
    TextLexer,
    XmlLexer,
)
from pygments.token import Comment, Error, Generic, Keyword, Name, Number, Operator, String, Token

_LEXERS: dict[str, type] = {
    "sql": SqlLexer,
    "oracle": SqlLexer,
    "sqlite": SqlLexer,
    "duckdb": SqlLexer,
    "postgres": PostgresLexer,
    "postgresql": PostgresLexer,
    "plpgsql": PlPgsqlLexer,
    "json": JsonLexer,
    "xml": XmlLexer,
    "python": PythonLexer,
    "py": PythonLexer,
}

_HTML_FORMATTER = HtmlFormatter(noclasses=True, nowrap=True, style="default")


def get_pygments_lexer(language: str | None = None) -> Any:
    """Return an explicit Pygments lexer instance (PyInstaller-safe)."""
    key = (language or "sql").strip().lower()
    lexer_cls = _LEXERS.get(key, SqlLexer if not language else TextLexer)
    return lexer_cls(stripnl=False, ensurenl=False)


def highlight_code_html(code: str, language: str | None = "sql") -> str:
    """Render *code* to inline-styled HTML spans suitable for QTextBrowser."""
    raw = (code or "").strip("\r\n")
    if not raw:
        return ""
    try:
        lexer = get_pygments_lexer(language or "sql")
        return _pygments_highlight(raw, lexer, _HTML_FORMATTER).rstrip("\n")
    except Exception:
        return html.escape(raw)


def _make_format(
    color_hex: str,
    bold: bool = False,
    italic: bool = False,
    weight: QFont.Weight | None = None,
) -> QTextCharFormat:
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(color_hex))
    if weight is not None:
        fmt.setFontWeight(weight)
    elif bold:
        fmt.setFontWeight(QFont.Weight.Bold)
    if italic:
        fmt.setFontItalic(True)
    return fmt


def _format_for_token(ttype: Any, formats: list[tuple[Any, QTextCharFormat]]) -> QTextCharFormat | None:
    for parent_type, fmt in formats:
        if ttype in parent_type:
            return fmt
    return None


def _highlight_tokens(
    highlighter: QSyntaxHighlighter,
    segment: str,
    offset: int,
    lexer: Any,
    formats: list[tuple[Any, QTextCharFormat]],
) -> None:
    idx = offset
    for ttype, value in lexer.get_tokens(segment):
        tok_len = len(value)
        if tok_len and ttype is not Token.Text and ttype is not Token.Whitespace:
            fmt = _format_for_token(ttype, formats)
            if fmt is not None:
                highlighter.setFormat(idx, tok_len, fmt)
        idx += tok_len


class PygmentsSqlHighlighter(QSyntaxHighlighter):
    """Block-level Pygments SQL highlighter with multi-line comment tracking."""

    MAX_LINE_LENGTH = 20_000
    _STATE_NORMAL = 0
    _STATE_BLOCK_COMMENT = 1

    def __init__(self, document: QTextDocument | None = None, dialect: str | None = "sql") -> None:
        super().__init__(document)
        self._lexer = get_pygments_lexer(dialect or "sql")
        self._formats: list[tuple[Any, QTextCharFormat]] = [
            (Keyword, _make_format("#0B63C7", weight=QFont.Weight.Medium)),
            (Name.Builtin, _make_format("#0369A1", weight=QFont.Weight.Medium)),
            (Name.Function, _make_format("#6D28D9")),
            (Operator.Word, _make_format("#0B63C7", weight=QFont.Weight.Medium)),
            (Operator, _make_format("#475569")),
            (String, _make_format("#B05500")),
            (Number, _make_format("#7D3AC1")),
            (Comment, _make_format("#2F7D4A", italic=True)),
            (Generic, _make_format("#334155")),
            (Error, _make_format("#DC2626")),
        ]
        self._comment_fmt = _make_format("#2F7D4A", italic=True)

    def set_dialect(self, dialect: str | None) -> None:
        """Switch SQL dialect lexer and rehighlight if changed."""
        new_lexer = get_pygments_lexer(dialect or "sql")
        if type(new_lexer) is not type(self._lexer):
            self._lexer = new_lexer
            self.rehighlight()

    def _format_for_token(self, ttype: Any) -> QTextCharFormat | None:
        for parent_type, fmt in self._formats:
            if ttype in parent_type:
                return fmt
        return None

    def highlightBlock(self, text: str) -> None:
        if not text:
            self.setCurrentBlockState(
                self._STATE_BLOCK_COMMENT
                if self.previousBlockState() == self._STATE_BLOCK_COMMENT
                else self._STATE_NORMAL
            )
            return

        if len(text) > self.MAX_LINE_LENGTH:
            self.setCurrentBlockState(self._STATE_NORMAL)
            return

        pos = 0
        length = len(text)
        in_comment = self.previousBlockState() == self._STATE_BLOCK_COMMENT

        if in_comment:
            end_idx = text.find("*/")
            if end_idx == -1:
                self.setFormat(0, length, self._comment_fmt)
                self.setCurrentBlockState(self._STATE_BLOCK_COMMENT)
                return
            end_pos = end_idx + 2
            self.setFormat(0, end_pos, self._comment_fmt)
            pos = end_pos

        while pos < length:
            start_idx = text.find("/*", pos)
            if start_idx == -1:
                self._highlight_segment(text[pos:], pos)
                self.setCurrentBlockState(self._STATE_NORMAL)
                return

            # Ensure '/*' isn't inside a single-quoted string before treating as block comment
            segment = text[pos:start_idx]
            if re.search(r"'[^']*$", segment):
                self._highlight_segment(text[pos:], pos)
                self.setCurrentBlockState(self._STATE_NORMAL)
                return

            if start_idx > pos:
                self._highlight_segment(segment, pos)

            end_idx = text.find("*/", start_idx + 2)
            if end_idx == -1:
                self.setFormat(start_idx, length - start_idx, self._comment_fmt)
                self.setCurrentBlockState(self._STATE_BLOCK_COMMENT)
                return

            end_pos = end_idx + 2
            self.setFormat(start_idx, end_pos - start_idx, self._comment_fmt)
            pos = end_pos

        self.setCurrentBlockState(self._STATE_NORMAL)

    def _highlight_segment(self, segment: str, offset: int) -> None:
        _highlight_tokens(self, segment, offset, self._lexer, self._formats)


class PygmentsJsonXmlHighlighter(QSyntaxHighlighter):
    """Pygments-backed JSON/XML highlighter with XML comment tracking and line-length capping."""

    MAX_LINE_LENGTH = 10_000
    _STATE_NORMAL = 0
    _STATE_XML_COMMENT = 1

    def __init__(self, document: QTextDocument | None = None) -> None:
        super().__init__(document)
        self._mode = "text"
        self._json_lexer = get_pygments_lexer("json")
        self._xml_lexer = get_pygments_lexer("xml")

        self._json_formats: list[tuple[Any, QTextCharFormat]] = [
            (Name.Tag, _make_format("#6D28D9", weight=QFont.Weight.Medium)),
            (String, _make_format("#15803D")),
            (Number, _make_format("#C2410C")),
            (Keyword, _make_format("#1E40AF", bold=True)),
        ]
        self._xml_comment_fmt = _make_format("#64748B", italic=True)
        self._xml_formats: list[tuple[Any, QTextCharFormat]] = [
            (Name.Tag, _make_format("#1D4ED8", weight=QFont.Weight.Medium)),
            (Name.Attribute, _make_format("#0E7490")),
            (String, _make_format("#15803D")),
            (Comment, self._xml_comment_fmt),
        ]

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str | None) -> None:
        """Sets highlighting mode: 'json', 'xml', or 'text'."""
        m = (mode or "").lower()
        if "json" in m:
            new_mode = "json"
        elif "xml" in m:
            new_mode = "xml"
        else:
            new_mode = "text"

        if self._mode != new_mode:
            self._mode = new_mode
            self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        if self._mode == "text":
            self.setCurrentBlockState(self._STATE_NORMAL)
            return

        if not text:
            state = (
                self._STATE_XML_COMMENT
                if self._mode == "xml" and self.previousBlockState() == self._STATE_XML_COMMENT
                else self._STATE_NORMAL
            )
            self.setCurrentBlockState(state)
            return

        scan_text = text if len(text) <= self.MAX_LINE_LENGTH else text[: self.MAX_LINE_LENGTH]
        if self._mode == "json":
            self.setCurrentBlockState(self._STATE_NORMAL)
            _highlight_tokens(self, scan_text, 0, self._json_lexer, self._json_formats)
            return

        self._highlight_xml(text, scan_text)

    def _highlight_xml(self, full_text: str, scan_text: str) -> None:
        idx = 0
        if self.previousBlockState() == self._STATE_XML_COMMENT:
            end_idx = scan_text.find("-->")
            if end_idx == -1:
                self.setFormat(0, len(full_text), self._xml_comment_fmt)
                self.setCurrentBlockState(self._STATE_XML_COMMENT)
                return
            comment_end = end_idx + 3
            self.setFormat(0, comment_end, self._xml_comment_fmt)
            idx = comment_end

        while idx < len(scan_text):
            comment_start = scan_text.find("<!--", idx)
            if comment_start == -1:
                _highlight_tokens(self, scan_text[idx:], idx, self._xml_lexer, self._xml_formats)
                break

            if comment_start > idx:
                _highlight_tokens(self, scan_text[idx:comment_start], idx, self._xml_lexer, self._xml_formats)

            comment_end = scan_text.find("-->", comment_start + 4)
            if comment_end == -1:
                self.setFormat(comment_start, len(full_text) - comment_start, self._xml_comment_fmt)
                self.setCurrentBlockState(self._STATE_XML_COMMENT)
                return

            end_pos = comment_end + 3
            self.setFormat(comment_start, end_pos - comment_start, self._xml_comment_fmt)
            idx = end_pos

        self.setCurrentBlockState(self._STATE_NORMAL)
