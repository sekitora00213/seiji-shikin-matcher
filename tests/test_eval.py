import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval_extraction import Row, score  # noqa: E402


def r(page, date, cp, amt, side="income", doc="A"):
    return Row(doc, page, side, date, cp, amt)


def test_score():
    truth = [r(1, "2025-01-10", "架空政治団体A", 1000000), r(1, "2025-02-10", "山田太郎", 50000),
             r(1, "2025-03-10", "鈴木花子", 30000), r(2, "2025-04-01", "甲社", 70000)]
    pred = [r(1, "2025-01-10", "架空政治団体A", 1000000),   # 正
            r(1, "2025-02-11", "山田太郎", 50000),            # 日付誤り
            r(1, "2025-05-05", "合計", 1080000),              # 余分
            r(2, "2025-04-01", "甲社", 7000),                 # 金額誤り（名前・日付で対応）
            r(9, "2025-04-01", "対象外頁", 1)]                # 正解にない頁は評価外
    res = score(truth, pred)
    assert res["正解の明細数"] == 4 and res["抽出された明細数"] == 4 and res["対応がついた明細数"] == 3
    assert [t.counterparty for t in res["_missed"]] == ["鈴木花子"]
    assert [p.counterparty for p in res["_extra"]] == ["合計"]
    assert res["金額の正答率"] == round(2 / 3, 3) and res["日付の正答率"] == round(2 / 3, 3)
    assert res["3項目すべて正しい率（正解全体に対して）"] == 0.25


def test_blank_counterparty_counts_as_match():
    truth = [r(3, "", "", 77000)]
    res = score(truth, [r(3, "", "", 77000)])
    assert res["3項目すべて正しい率（正解全体に対して）"] == 1.0
    res = score(truth, [r(3, "", "新年会", 77000)])
    assert res["相手先の完全一致率"] == 0.0
