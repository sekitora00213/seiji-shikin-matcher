"""ローカルOCR（APIキー不要・オフライン）による1チャンク抽出。

エンジン:
- textlayer : PDF埋め込みテキストをそのまま使う（OCRなし・最速。スキャン画像PDFでは空になる）
- yomitoku  : YomiToku（日本語文書AI。pip install yomitoku、初回にモデルをダウンロード。CC BY-NC-SA 4.0）
- tesseract : Tesseract OCR（本体と jpn 言語データの別途インストール、pip install pytesseract）

得られた「行」を local_parser でルール解析して明細にする。
"""
from __future__ import annotations

import pymupdf

from local_parser import parse_page_lines
from models import ExtractionResult

DEFAULT_MODEL = "textlayer"
ENV_KEY = ""

ENGINES = {
    "textlayer": "PDFテキスト層（OCRなし）",
    "yomitoku": "YomiToku",
    "tesseract": "Tesseract",
}

_yomitoku_analyzer = None  # モデル読み込みは重いので使い回す


def _lines_textlayer(page: pymupdf.Page) -> list[str]:
    """単語を y 座標で行にまとめ、x 順に連結（表のセルを1行に戻すため）。"""
    words = page.get_text("words")  # x0, y0, x1, y1, text, block, line, word
    rows: list[list[tuple[float, float, str]]] = []
    for x0, y0, x1, y1, text, *_ in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (y0 + y1) / 2
        if rows and abs(rows[-1][0][1] - yc) <= max(2.5, (y1 - y0) * 0.4):
            rows[-1].append((x0, yc, text))
        else:
            rows.append([(x0, yc, text)])
    return [" ".join(t for _, _, t in sorted(r)) for r in rows]


def _render_bgr(page: pymupdf.Page, dpi: int):
    import numpy as np

    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return rgb[:, :, ::-1].copy()


def _lines_yomitoku(page: pymupdf.Page, dpi: int, device: str) -> list[str]:
    global _yomitoku_analyzer
    from yomitoku import DocumentAnalyzer

    if _yomitoku_analyzer is None:
        _yomitoku_analyzer = DocumentAnalyzer(configs={}, device=device, visualize=False)
    results, _ocr, _layout = _yomitoku_analyzer(_render_bgr(page, dpi))

    items: list[tuple[int, str]] = []  # (y, 行テキスト)
    for table in results.tables:
        by_row: dict[int, list] = {}
        for cell in table.cells:
            by_row.setdefault(cell.row, []).append(cell)
        for _, cells in sorted(by_row.items()):
            cells.sort(key=lambda c: c.col)
            text = " ".join((c.contents or "").replace("\n", " ") for c in cells).strip()
            if text:
                items.append((min(c.box[1] for c in cells), text))
    for para in results.paragraphs:
        for i, part in enumerate((para.contents or "").split("\n")):
            if part.strip():
                items.append((para.box[1] + i, part.strip()))
    return [t for _, t in sorted(items, key=lambda x: x[0])]


def _lines_tesseract(page: pymupdf.Page, dpi: int) -> list[str]:
    import pytesseract
    from PIL import Image

    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    text = pytesseract.image_to_string(img, lang="jpn", config="--psm 6")
    return [l for l in text.splitlines() if l.strip()]


def extract_chunk(*, api_key: str, model: str, pdf_bytes: bytes, prompt: str,
                  options: dict | None = None) -> ExtractionResult:
    opts = options or {}
    engine = model or DEFAULT_MODEL
    dpi = int(opts.get("ocr_dpi", 200))
    side_mode = opts.get("side_mode", "auto")
    if engine not in ENGINES:
        raise ValueError(f"未知のローカルOCRエンジン: {engine}（{', '.join(ENGINES)}）")

    pages: list[list[str]] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            if engine == "textlayer":
                pages.append(_lines_textlayer(page))
            elif engine == "yomitoku":
                pages.append(_lines_yomitoku(page, dpi, opts.get("device", "cpu")))
            else:
                pages.append(_lines_tesseract(page, dpi))

    if engine == "textlayer" and not any(pages):
        raise RuntimeError("このページ範囲には埋め込みテキストがありません（スキャン画像PDF）。"
                           "YomiToku か Tesseract を選んでください。")
    # 各頁の上部3行から標題らしい行（「報告書」「訂正」を含む）を拾う（OCR画像PDFの訂正報告書判定用）
    title = next((ln for p in pages for ln in p[:3] if "報告書" in ln or "訂正" in ln), "")
    return ExtractionResult(report_title=title.strip(),
                            rows=parse_page_lines(pages, side_mode=side_mode, engine_label=ENGINES[engine]))
