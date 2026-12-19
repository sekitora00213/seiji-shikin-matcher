"""共通データモデル（抽出明細・突合結果）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

from pydantic import BaseModel, Field

Side = Literal["income", "expense"]

STATUS_MATCH = "一致候補"
STATUS_REVIEW = "要確認（仮マッチ）"
STATUS_UNMATCHED = "未マッチ候補"
STATUS_AGGREGATE = "要確認（合算マッチ）"  # 分割支払い等、複数明細の合計で一致
UNREADABLE = "[判読不明]"


# ---- Gemini 構造化出力用スキーマ（チャンク単位・ページ番号はチャンク内の相対値） ----
class ExtractedRow(BaseModel):
    page_in_chunk: int = Field(description="このPDF（チャンク）内でのページ番号。1始まり。")
    side: Side = Field(description="収入明細なら income、支出明細なら expense")
    form_category: str = Field(description="様式・区分名（例：寄附、政党交付金、本部又は支部から供与された交付金、政治活動費、寄附・交付金）")
    date: str = Field(description="西暦 YYYY-MM-DD。和暦は西暦に変換。不明なら空文字。")
    counterparty: str = Field(description="相手先（寄附者・支出先）の名称。相手先の欄がない様式や空欄の行は空文字（行事名・摘要は note へ）。判読できない場合は [判読不明]")
    amount_yen: int = Field(description="金額（円、整数）。判読できない場合は 0")
    note: str = Field(description="住所・備考。取消線・訂正印がある場合はその旨を明記。なければ空文字。")
    uncertain_note: str = Field(description="読み取りに自信がない箇所とその理由。なければ空文字。")


class ExtractionResult(BaseModel):
    report_title: str = Field(
        default="",
        description="このPDFの表紙・様式上部の標題をそのまま（例：政治資金収支報告書、収支報告書（訂正）、訂正願）。なければ空文字。",
    )
    rows: list[ExtractedRow]


# ---- アプリ内部で使う明細 ----
class TransactionRecord(BaseModel):
    doc_label: str  # 文書ID（2ファイル照合の "A"/"B"、プロジェクトの "D1" など）
    file_name: str
    page_number: int  # 元PDFでの1始まり実ページ
    side: Side
    form_category: str = ""
    date: str = ""
    counterparty: str = ""
    amount_yen: int = 0
    note: str = ""
    uncertain_note: str = ""


@dataclass
class MatchResult:
    status: str
    score: float
    reason: str
    left: Optional[TransactionRecord]
    right: Optional[TransactionRecord]
    # 合算マッチのとき同じグループの行が共有するID（例 "G1"）と、グループ全体の明細
    group_id: Optional[str] = None
    group_left: list[TransactionRecord] = field(default_factory=list)
    group_right: list[TransactionRecord] = field(default_factory=list)
    pair: str = ""  # 複数団体照合での組合せ（例「X後援会 → Y支部」）

    def to_flat_dict(self) -> dict:
        def part(prefix: str, r: Optional[TransactionRecord]) -> dict:
            keys = ["file_name", "page_number", "side", "form_category", "date",
                    "counterparty", "amount_yen", "note", "uncertain_note"]
            if r is None:
                return {f"{prefix}_{k}": None for k in keys}
            d = r.model_dump()
            return {f"{prefix}_{k}": d[k] for k in keys}

        return {
            "pair": self.pair,
            "status": self.status,
            "group_id": self.group_id or "",
            "score": round(self.score, 1),
            "reason": self.reason,
            **part("A", self.left),
            **part("B", self.right),
        }
