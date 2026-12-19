"""PDF操作（ページ数取得・チャンク分割・PNGレンダリング）。すべてメモリ上で処理する。"""
from __future__ import annotations

import hashlib

import pymupdf as fitz  # PyMuPDF


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def page_count(data: bytes) -> int:
    with fitz.open(stream=data, filetype="pdf") as doc:
        return doc.page_count


def split_chunks(data: bytes, start_page: int, end_page: int, chunk_size: int) -> list[tuple[int, bytes]]:
    """1始まりの [start_page, end_page] を chunk_size ページごとに分割。

    戻り値: [(チャンク先頭の元PDF実ページ番号, チャンクPDFのバイト列), ...]
    """
    out: list[tuple[int, bytes]] = []
    with fitz.open(stream=data, filetype="pdf") as src:
        n = src.page_count
        start = max(1, start_page)
        end = min(n, end_page)
        if start > end:
            return out
        for first in range(start, end + 1, chunk_size):
            last = min(first + chunk_size - 1, end)
            with fitz.open() as dst:
                dst.insert_pdf(src, from_page=first - 1, to_page=last - 1)
                out.append((first, dst.tobytes(garbage=3, deflate=True)))
    return out


def render_page_png(data: bytes, page_number: int, dpi: int) -> bytes:
    """1始まりの page_number をPNGで返す。"""
    with fitz.open(stream=data, filetype="pdf") as doc:
        idx = min(max(page_number, 1), doc.page_count) - 1
        pix = doc[idx].get_pixmap(dpi=dpi)
        return pix.tobytes("png")


def head_text(data: bytes, max_pages: int = 2) -> str:
    """冒頭頁のテキスト層（訂正報告書の判定用）。スキャンPDFでは空文字。"""
    with fitz.open(stream=data, filetype="pdf") as doc:
        return "\n".join(doc[i].get_text() for i in range(min(max_pages, doc.page_count)))
