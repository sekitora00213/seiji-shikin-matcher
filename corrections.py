"""訂正報告書の差し替えと、訂正前後の差分（API呼び出しなし）。

訂正報告書（文書C）が別の報告書（文書T）を差し替えるとき：
- pages=None なら T の明細をすべて C の明細に置き換える（全体差し替え）
- pages=(p1, p2) なら T の p1〜p2 頁から抽出した明細だけを C の明細に置き換える（ページ差し替え）
訂正の訂正（C2 が C1 を差し替え）も連鎖して反映する。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

from matcher import name_similarity, normalize_name
from models import TransactionRecord


@dataclass(frozen=True)
class Supersede:
    target: str                                  # 差し替え先の文書ID
    pages: Optional[tuple[int, int]] = None      # 差し替え先の頁範囲（None=全体）


def parse_pages(text: str) -> Optional[tuple[int, int]]:
    """「3」「3-5」「3〜5」→ (3,5)。空欄は None（全体）。解釈できなければ ValueError。"""
    t = (text or "").strip().translate(str.maketrans("０１２３４５６７８９－〜～ー", "0123456789----"))
    if not t:
        return None
    m = re.fullmatch(r"(\d+)\s*(?:-\s*(\d+))?", t)
    if not m:
        raise ValueError(f"頁範囲「{text}」を解釈できません（例: 3 / 3-5）")
    a, b = int(m.group(1)), int(m.group(2) or m.group(1))
    if a < 1 or b < a:
        raise ValueError(f"頁範囲「{text}」が不正です")
    return a, b


def apply_corrections(
    records_by_doc: dict[str, list[TransactionRecord]],
    corrections: dict[str, Supersede],
) -> tuple[dict[str, list[TransactionRecord]], dict[str, list[TransactionRecord]], list[str]]:
    """差し替えを反映した「有効な明細」を返す。

    戻り値: (有効な明細 {文書ID: 明細}, 差し替えで外れた明細 {訂正文書ID: 外れた明細}, 警告メッセージ)
    文書IDが records_by_doc にない（未抽出など）差し替えは警告して無視する。循環指定も無視する。
    """
    warnings: list[str] = []
    valid: dict[str, Supersede] = {}
    for c, s in corrections.items():
        if c == s.target:
            warnings.append(f"{c}: 自分自身は差し替えられません")
        elif c not in records_by_doc:
            warnings.append(f"{c}: 未抽出または団体名未入力のため差し替えを反映していません")
        elif s.target not in records_by_doc:
            warnings.append(f"{c}: 差し替え先 {s.target} が未抽出または照合対象外のため反映していません")
        else:
            valid[c] = s
    # 循環（C1→C2→C1）を除外
    for c in list(valid):
        seen, cur = {c}, valid[c].target
        while cur in valid:
            if cur in seen:
                warnings.append(f"{c}: 差し替え指定が循環しているため反映していません")
                valid.pop(c)
                break
            seen.add(cur)
            cur = valid[cur].target

    effective = {d: list(recs) for d, recs in records_by_doc.items()}
    removed: dict[str, list[TransactionRecord]] = {}
    # 差し替え先が先に処理されるよう、連鎖の深い順（古い報告書に近い順）に並べる
    def depth(c: str) -> int:
        n, cur = 0, valid[c].target
        while cur in valid:
            n, cur = n + 1, valid[cur].target
        return n

    for c in sorted(valid, key=depth):
        s = valid[c]
        keep, gone = [], []
        for r in effective[s.target]:
            hit = s.pages is None or s.pages[0] <= r.page_number <= s.pages[1]
            (gone if hit else keep).append(r)
        effective[s.target] = keep
        removed[c] = gone
    return effective, removed, warnings


DIFF_SAME, DIFF_AMOUNT, DIFF_DATE, DIFF_DELETED, DIFF_ADDED = "変更なし", "金額変更", "日付変更", "削除", "追加"


def diff_records(
    before: list[TransactionRecord], after: list[TransactionRecord], name_threshold: float = 0.85,
) -> list[dict]:
    """訂正前後の明細を突き合わせ、変更なし／金額変更／日付変更／削除／追加 に分類する。"""
    b_left, a_left = list(before), list(after)
    out: list[dict] = []

    def take(pred, kind):
        for b in list(b_left):
            for a in a_left:
                if b.side == a.side and pred(b, a):
                    out.append({"kind": kind, "before": b, "after": a})
                    b_left.remove(b)
                    a_left.remove(a)
                    break

    same_name = lambda b, a: (normalize_name(b.counterparty) == normalize_name(a.counterparty)  # noqa: E731
                              or name_similarity(b.counterparty, a.counterparty) >= name_threshold)
    take(lambda b, a: same_name(b, a) and b.amount_yen == a.amount_yen and b.date == a.date, DIFF_SAME)
    take(lambda b, a: same_name(b, a) and b.date == a.date and b.date, DIFF_AMOUNT)
    take(lambda b, a: same_name(b, a) and b.amount_yen == a.amount_yen and b.amount_yen, DIFF_DATE)
    out += [{"kind": DIFF_DELETED, "before": b, "after": None} for b in b_left]
    out += [{"kind": DIFF_ADDED, "before": None, "after": a} for a in a_left]
    order = {DIFF_DELETED: 0, DIFF_ADDED: 1, DIFF_AMOUNT: 2, DIFF_DATE: 3, DIFF_SAME: 4}
    out.sort(key=lambda x: order[x["kind"]])
    return out


# ---------------- 訂正報告書の自動判定 ----------------
# 「訂正印」は原本にも出てくるため手がかりにしない
_CORR_RE = re.compile(r"訂正(?:報告書|願|後|前|分|版)|\(訂正\)|【訂正】|\[訂正\]")


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def detect_correction(
    head_text: str = "", titles: Optional[list[str]] = None, records: Optional[list[TransactionRecord]] = None,
) -> tuple[bool, list[str]]:
    """訂正報告書かどうかを判定し、(判定, 根拠のリスト) を返す。

    head_text: PDF冒頭頁のテキスト層（スキャンPDFでは空）
    titles:    抽出時にAI/OCRが読み取った標題
    records:   抽出済み明細（備考に「訂正後」が書かれていれば訂正報告書とみなす）
    """
    reasons: list[str] = []
    hit = next(((src, line) for src, text in [("PDF本文", head_text)] + [("標題", t) for t in (titles or [])]
                for line in (text or "").splitlines() if _CORR_RE.search(_norm_text(line))), None)
    if hit is None and _CORR_RE.search(_norm_text(head_text)):  # 字が行をまたいで分かれている場合
        hit = ("PDF本文", "訂正の表示")
    if hit:
        line = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", hit[1])).strip()
        reasons.append(f"{hit[0]}に「{line[:40]}{'…' if len(line) > 40 else ''}」")
    n = sum(1 for r in records or [] if "訂正後" in _norm_text(r.note))
    if n:
        reasons.append(f"備考に「訂正後」の明細 {n} 件")
    return bool(reasons), reasons


@dataclass
class AutoTarget:
    target: Optional[str]
    note: str


def auto_targets(docs: list[dict]) -> dict[str, AutoTarget]:
    """訂正報告書と判定された文書の差し替え先を決める。

    docs: [{"id", "org", "year", "is_correction"}]（id はアップロード順に D1, D2…）
    同じ団体（表記ゆれは正規化）・同じ年度の原本が1つだけならそれを差し替え先にする。
    同じ団体・年度に訂正報告書が複数あれば、アップロード順に「前の訂正報告書」を差し替える（訂正の訂正）。
    年度が片方未入力なら、団体が同じ原本が1つだけのときに限り採用する。
    """
    def num(i: str) -> int:
        return int(re.sub(r"\D", "", i) or 0)

    out: dict[str, AutoTarget] = {}
    corr = sorted((d for d in docs if d["is_correction"]), key=lambda d: num(d["id"]))
    for d in corr:
        if not d["org"]:
            out[d["id"]] = AutoTarget(None, "団体名が未入力のため差し替え先を決められません")
            continue
        org = normalize_name(d["org"])
        same = [o for o in docs if o["id"] != d["id"] and o["org"] and normalize_name(o["org"]) == org
                and (not d["year"] or not o["year"] or o["year"] == d["year"])]
        prev_corr = [o for o in same if o["is_correction"] and num(o["id"]) < num(d["id"])
                     and o["year"] == d["year"]]
        if prev_corr:
            t = max(prev_corr, key=lambda o: num(o["id"]))
            out[d["id"]] = AutoTarget(t["id"], f"同じ団体・年度の前の訂正報告書 {t['id']} を差し替え（訂正の訂正）")
            continue
        originals = [o for o in same if not o["is_correction"]]
        if len(originals) == 1:
            t = originals[0]
            yr = "・年度" if d["year"] and t["year"] else "（年度未確認）"
            out[d["id"]] = AutoTarget(t["id"], f"同じ団体{yr}の報告書 {t['id']} を差し替え")
        elif not originals:
            out[d["id"]] = AutoTarget(None, "同じ団体・年度の差し替え先の報告書が投入されていません")
        else:
            out[d["id"]] = AutoTarget(None, "差し替え先の候補が複数あります（"
                                      + "、".join(o["id"] for o in originals) + "）。手動で選んでください")
    return out
