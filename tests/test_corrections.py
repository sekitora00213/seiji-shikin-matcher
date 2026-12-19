import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corrections import (  # noqa: E402
    DIFF_ADDED, DIFF_AMOUNT, DIFF_DATE, DIFF_DELETED, DIFF_SAME, Supersede, apply_corrections, diff_records,
    parse_pages,
)
from models import TransactionRecord  # noqa: E402


def rec(doc, page, date, cp, amt, side="expense"):
    return TransactionRecord(doc_label=doc, file_name=f"{doc}.pdf", page_number=page, side=side,
                             date=date, counterparty=cp, amount_yen=amt)


ORIG = [rec("D1", 1, "2024-05-01", "甲会", 10000), rec("D1", 2, "2024-06-01", "乙会", 20000),
        rec("D1", 3, "2024-07-01", "丙会", 30000)]


def test_parse_pages():
    assert parse_pages("") is None
    assert parse_pages("3") == (3, 3)
    assert parse_pages("２〜４") == (2, 4)
    with pytest.raises(ValueError):
        parse_pages("5-2")


def test_full_replacement():
    corr = [rec("D2", 1, "2024-05-01", "甲会", 10000), rec("D2", 1, "2024-06-01", "乙会", 25000)]
    eff, removed, warn = apply_corrections({"D1": ORIG, "D2": corr}, {"D2": Supersede("D1")})
    assert eff["D1"] == [] and eff["D2"] == corr and removed["D2"] == ORIG and not warn


def test_page_replacement():
    corr = [rec("D2", 1, "2024-06-01", "乙会", 25000)]
    eff, removed, _ = apply_corrections({"D1": ORIG, "D2": corr}, {"D2": Supersede("D1", (2, 2))})
    assert [r.counterparty for r in eff["D1"]] == ["甲会", "丙会"]
    assert [r.counterparty for r in removed["D2"]] == ["乙会"]


def test_chain_cycle_and_missing():
    c1 = [rec("D2", 1, "2024-06-01", "乙会", 25000)]
    c2 = [rec("D3", 1, "2024-06-01", "乙会", 22000)]
    eff, removed, warn = apply_corrections(
        {"D1": ORIG, "D2": c1, "D3": c2},
        {"D2": Supersede("D1", (2, 2)), "D3": Supersede("D2")},
    )
    assert eff["D2"] == [] and eff["D3"] == c2 and len(eff["D1"]) == 2 and not warn
    # 循環と未抽出
    _, _, warn = apply_corrections({"D1": ORIG, "D2": c1},
                                   {"D1": Supersede("D2"), "D2": Supersede("D1"), "D9": Supersede("D1")})
    assert any("循環" in w for w in warn) and any("D9" in w for w in warn)


def test_diff():
    after = [rec("D2", 1, "2024-05-01", "甲会", 10000),          # 変更なし
             rec("D2", 1, "2024-06-01", "乙会", 25000),          # 金額変更
             rec("D2", 1, "2024-08-15", "丙会", 30000),          # 日付変更
             rec("D2", 1, "2024-09-01", "丁会", 5000)]           # 追加
    before = ORIG + [rec("D1", 3, "2024-10-01", "戊会", 7000)]   # 削除
    kinds = {(d["kind"], (d["before"] or d["after"]).counterparty) for d in diff_records(before, after)}
    assert kinds == {(DIFF_SAME, "甲会"), (DIFF_AMOUNT, "乙会"), (DIFF_DATE, "丙会"),
                     (DIFF_ADDED, "丁会"), (DIFF_DELETED, "戊会")}


from corrections import auto_targets, detect_correction  # noqa: E402


def test_detect_correction():
    assert detect_correction("政治資金収支報告書（訂正）\n令和6年分")[0]
    assert detect_correction("", ["収支報告書 訂正願"])[0]
    assert detect_correction("訂 正 後\n寄附")[0]                      # 字間の空白
    assert not detect_correction("政治資金収支報告書 令和6年分\n訂正印")[0]  # 訂正印は原本にもある
    r = rec("D2", 1, "2024-06-01", "乙会", 25000).model_copy(update={"note": "訂正後（訂正前: 20,000円）"})
    ok, reasons = detect_correction("", [], [r])
    assert ok and "備考" in reasons[0]


def d_(i, org, year, corr):
    return {"id": i, "org": org, "year": year, "is_correction": corr}


def test_auto_targets():
    docs = [d_("D1", "山田後援会", "2024", False), d_("D2", "山田後援会", "2025", False),
            d_("D3", "山田　後援会", "2024", True),   # 表記ゆれ・同年度 → D1
            d_("D4", "山田後援会", "2024", True),     # 訂正の訂正 → D3
            d_("D5", "乙支部", "2024", True),         # 原本なし
            d_("D6", "山田後援会", "", True)]         # 年度未入力・同団体の原本が2つ → 決められない
    a = auto_targets(docs)
    assert a["D3"].target == "D1" and a["D4"].target == "D3"
    assert a["D5"].target is None and "投入されていません" in a["D5"].note
    assert a["D6"].target is None and "複数" in a["D6"].note
    assert "D1" not in a and "D2" not in a
