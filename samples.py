"""お試し用の架空の報告書PDF（テキスト層つき）をメモリ上で作る。

団体・人物・住所はすべて架空。APIキーなしで、ローカルOCR（PDFテキスト層）による
抽出 → 照合 → 原本表示を一通り試せるように、次の場面を含める。

- 1対1の一致（後援会 → 政経研究会 300,000円）
- 年度をまたぐ計上ズレ（後援会 令和6年12月26日支出 → 支部 令和7年1月8日収入）
- 分割支払いの合算（政経研究会が50,000円×2回 → 支部は100,000円で1回計上）
- 誤記と訂正報告書（支部の原本は20,000円、訂正報告書で200,000円に訂正）
- 照合対象外（印刷会社への支出、個人からの寄附＝住所の非表示の確認用）
- 相手側の報告書がない支出（政経研究会の令和7年分は含めていない）
"""
from __future__ import annotations

from dataclasses import dataclass

import pymupdf as fitz

KOENKAI = "架空一郎後援会"
SEIKEI = "架空一郎政経研究会"
SHIBU = "架空党〇〇県第1選挙区支部"


@dataclass(frozen=True)
class SampleDoc:
    name: str
    org: str
    year: str
    pages: list[tuple[str, list[str]]]  # (見出し, 明細行)


def _shibu_2024(amount: int) -> list[tuple[str, list[str]]]:
    return [(f"{SHIBU} 令和6年 収入の内訳", [
        f"寄附 令和6年3月1日 {KOENKAI} 150,000円",
        f"寄附 令和6年5月20日 架空花子 東京都千代田区架空町1-2-3 10,000円",
        f"寄附 令和6年9月1日 {SEIKEI} 100,000円",
        f"寄附 令和6年10月15日 {KOENKAI} {amount:,}円",
    ])]


SAMPLES: list[SampleDoc] = [
    SampleDoc("sample_koenkai_2024.pdf", KOENKAI, "2024", [(f"{KOENKAI} 令和6年 支出の内訳", [
        f"寄附 令和6年3月1日 {SHIBU} 150,000円",
        f"寄附 令和6年3月10日 {SEIKEI} 300,000円",
        "印刷費 令和6年6月1日 株式会社架空印刷 30,000円",
        f"寄附 令和6年10月15日 {SHIBU} 200,000円",
        f"寄附 令和6年12月26日 {SHIBU} 100,000円",
    ])]),
    SampleDoc("sample_koenkai_2025.pdf", KOENKAI, "2025", [(f"{KOENKAI} 令和7年 支出の内訳", [
        f"寄附 令和7年4月1日 {SEIKEI} 80,000円",
    ])]),
    SampleDoc("sample_seikei_2024.pdf", SEIKEI, "2024", [
        (f"{SEIKEI} 令和6年 収入の内訳", [f"寄附 令和6年3月12日 {KOENKAI} 300,000円"]),
        (f"{SEIKEI} 令和6年 支出の内訳", [
            f"寄附 令和6年7月1日 {SHIBU} 50,000円",
            f"寄附 令和6年8月1日 {SHIBU} 50,000円",
        ]),
    ]),
    SampleDoc("sample_shibu_2024.pdf", SHIBU, "2024", _shibu_2024(20_000)),  # 金額の誤記（本当は200,000円）
    SampleDoc("sample_shibu_2024_teisei.pdf", SHIBU, "2024",
              [(f"{SHIBU} 令和6年分 収支報告書（訂正報告書）", [])] + _shibu_2024(200_000)),
    SampleDoc("sample_shibu_2025.pdf", SHIBU, "2025", [(f"{SHIBU} 令和7年 収入の内訳", [
        f"寄附 令和7年1月8日 {KOENKAI} 100,000円",
    ])]),
]


def render(doc: SampleDoc) -> bytes:
    pdf = fitz.open()
    for title, lines in doc.pages:
        page = pdf.new_page(width=842, height=595)  # A4横
        page.insert_text((50, 50), "【サンプル】架空の団体・人物によるお試し用の報告書です", fontname="japan",
                         fontsize=9, color=(0.6, 0, 0))
        page.insert_text((50, 85), title, fontname="japan", fontsize=15)
        for k, line in enumerate(lines):
            page.insert_text((50, 130 + k * 26), line, fontname="japan", fontsize=12)
    return pdf.tobytes()


def build_samples() -> list[tuple[SampleDoc, bytes]]:
    return [(d, render(d)) for d in SAMPLES]
