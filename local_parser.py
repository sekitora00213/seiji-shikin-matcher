"""OCR／テキスト層の「行」から明細を組み立てるルールベース解析（AIなし）。

収支報告書の明細行は概ね「区分・日付・相手先・住所・金額」が1行に並ぶため、
1行ごとに日付（和暦/西暦）と金額を正規表現で拾い、残りを相手先とみなす。
精度はAIより低い前提で、全行の uncertain_note に解析方法を記録する。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from privacy import strip_address
from models import ExtractedRow

ERA_BASE = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}

_DATE_PATTERNS = [
    # 令和6年12月25日 / 令和元年5月1日 / R6.12.25 / H31/4/1
    re.compile(r"(令和|平成|昭和|R|H|S)\s*(元|\d{1,2})\s*[年./\-]\s*(\d{1,2})\s*[月./\-]\s*(\d{1,2})\s*日?"),
    # 2024年12月25日 / 2024/12/25 / 2024-12-25 / 2024.12.25
    re.compile(r"(20\d{2}|19\d{2})\s*[年./\-]\s*(\d{1,2})\s*[月./\-]\s*(\d{1,2})\s*日?"),
]
# 金額: 3桁区切り、または「円」付き、または「\」付き
_AMOUNT = re.compile(r"[¥\\]?\s*(\d{1,3}(?:,\d{3})+|\d+)\s*(円)?")
_SKIP = re.compile(r"(合計|小計|総計|総額|繰越|前年|翌年|本年の収入額|本年の支出額|^計\b|^計$|訂正前|その他の支出|その他の寄附|10万円未満)")  # 訂正前の行・基準額未満の一括記載は採らない

_SIDE_HINTS = [
    ("expense", ("支出の内訳", "支出項目", "支出")),
    ("income", ("収入の内訳", "寄附の内訳", "収入")),
]
_CATEGORIES = ["政党交付金", "交付金", "寄附", "党費", "会費", "機関紙誌", "事業", "借入金",
               "組織活動費", "選挙関係費", "政治活動費", "経常経費", "人件費", "事務所費"]


def normalize(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


def find_date(line: str) -> tuple[str, Optional[tuple[int, int]]]:
    """(YYYY-MM-DD または '', 一致範囲)"""
    m = _DATE_PATTERNS[0].search(line)
    if m:
        era, y, mo, d = m.groups()
        year = ERA_BASE[era] + (1 if y == "元" else int(y))
        return _fmt(year, int(mo), int(d)), m.span()
    m = _DATE_PATTERNS[1].search(line)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        return _fmt(y, mo, d), m.span()
    return "", None


def _fmt(y: int, m: int, d: int) -> str:
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    return f"{y:04d}-{m:02d}-{d:02d}"


def find_amount(line: str) -> tuple[int, Optional[tuple[int, int]]]:
    """行末側から金額らしい数値を探す（区切りカンマ・円・4桁以上のいずれかを満たすもの）。"""
    best = None
    for m in _AMOUNT.finditer(line):
        num, yen = m.group(1), m.group(2)
        if "," in num or yen or len(num) >= 4:
            best = m
    if not best:
        return 0, None
    return int(best.group(1).replace(",", "")), best.span()


def detect_side(page_lines: list[str], fallback: Optional[str]) -> Optional[str]:
    head = " ".join(page_lines[:10])
    for side, words in _SIDE_HINTS:
        if any(w in head for w in words):
            return side
    return fallback


def detect_category(text: str) -> str:
    for c in _CATEGORIES:
        if c in text:
            return c
    return ""


def parse_page_lines(
    pages: Iterable[list[str]],
    side_mode: str = "auto",
    engine_label: str = "ローカルOCR",
) -> list[ExtractedRow]:
    """pages: チャンク内各ページの行リスト。side_mode: auto / income / expense"""
    rows: list[ExtractedRow] = []
    last_side: Optional[str] = None
    for p_idx, raw_lines in enumerate(pages, start=1):
        lines = [normalize(l) for l in raw_lines if normalize(l)]
        if side_mode in ("income", "expense"):
            side = side_mode
        else:
            side = detect_side(lines, last_side)
            last_side = side
        page_category = detect_category(" ".join(lines[:10]))

        for line in lines:
            if _SKIP.search(line):
                continue
            date, dspan = find_date(line)
            # 日付部分を伏せてから金額を探す（日付の数字を金額と誤認しないため）
            masked = line if not dspan else line[: dspan[0]] + " " * (dspan[1] - dspan[0]) + line[dspan[1]:]
            amount, aspan = find_amount(masked)
            if amount <= 0:
                continue
            rest = masked[: aspan[0]] + " " + masked[aspan[1]:]
            category = detect_category(rest) or page_category
            name = rest
            if category:
                name = name.replace(category, " ", 1)
            name = strip_address(re.sub(r"\s+", " ", name).strip(" 　:：・-"))  # 住所は備考（行全体）にだけ残す
            if not date and not name:
                continue  # 数字だけの行（ページ番号・集計値など）は捨てる
            notes = [f"{engine_label}＋ルール解析のため要確認"]
            if not date:
                notes.append("日付を検出できず")
            if side is None:
                notes.append("収入/支出を判定できず（収入として仮置き）")
            rows.append(ExtractedRow(
                page_in_chunk=p_idx,
                side=side or "income",
                form_category=category,
                date=date,
                counterparty=name[:80] or "[判読不明]",
                amount_yen=amount,
                note=line[:200],
                uncertain_note="；".join(notes),
            ))
    return rows
