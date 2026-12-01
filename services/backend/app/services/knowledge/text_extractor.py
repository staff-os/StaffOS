"""Text extraction dispatcher — mime/扩展名 → 纯文本。

支持：md / txt / json / csv / html / pdf / docx。其他类型抛 BadRequestError。
HTML 用 stdlib html.parser 去标签，不引入 bs4。
"""

from __future__ import annotations

import io
import json
from html.parser import HTMLParser
from pathlib import PurePosixPath

from app.core.exceptions import BadRequestError

_TEXT_MIMES = {
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
}
_HTML_MIMES = {"text/html", "application/xhtml+xml"}
_PDF_MIMES = {"application/pdf"}
_DOCX_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

_EXT_MIME_FALLBACK = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".pdf": "application/pdf",
    ".docx": _DOCX_MIMES.copy().pop(),
}


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._buf: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: D401
        if tag in {"script", "style"}:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data):
        if self._skip == 0 and data.strip():
            self._buf.append(data)

    @property
    def text(self) -> str:
        return "\n".join(self._buf)


def normalize_mime(mime: str | None, filename: str) -> str:
    if mime and mime.lower() not in {"application/octet-stream", ""}:
        return mime.lower()
    ext = PurePosixPath(filename).suffix.lower()
    return _EXT_MIME_FALLBACK.get(ext, "application/octet-stream")


def _extract_plain_text(content: bytes) -> str:
    return content.decode("utf-8", errors="replace")


def _extract_json(content: bytes) -> str:
    try:
        obj = json.loads(content.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return content.decode("utf-8", errors="replace")
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _extract_html(content: bytes) -> str:
    raw = content.decode("utf-8", errors="replace")
    parser = _HtmlTextExtractor()
    parser.feed(raw)
    return parser.text


def _extract_pdf(content: bytes) -> str:
    try:
        from pypdf import PdfReader  # 延迟导入，避免无依赖时启动报错
    except ImportError as exc:
        raise BadRequestError(
            "未安装 PDF 解析依赖", "errors.knowledge.pdf_lib_missing",
        ) from exc
    reader = PdfReader(io.BytesIO(content))
    parts: list[str] = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # pragma: no cover - 个别页解析异常不阻塞整体
            continue
    return "\n\n".join(p for p in parts if p.strip())


def _extract_docx(content: bytes) -> str:
    try:
        import docx  # type: ignore[import-not-found]
    except ImportError as exc:
        raise BadRequestError(
            "未安装 DOCX 解析依赖", "errors.knowledge.docx_lib_missing",
        ) from exc
    doc = docx.Document(io.BytesIO(content))
    parts: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n\n".join(parts)


def extract(mime: str | None, filename: str, content: bytes) -> str:
    """根据 MIME 类型分发到对应解析器，返回纯文本。"""
    canonical = normalize_mime(mime, filename)
    if canonical in _TEXT_MIMES:
        if canonical == "application/json":
            return _extract_json(content)
        return _extract_plain_text(content)
    if canonical in _HTML_MIMES:
        return _extract_html(content)
    if canonical in _PDF_MIMES:
        return _extract_pdf(content)
    if canonical in _DOCX_MIMES:
        return _extract_docx(content)
    raise BadRequestError(
        f"不支持的文件类型: {canonical}",
        "errors.knowledge.unsupported_mime",
        message_params={"mime": canonical},
    )
