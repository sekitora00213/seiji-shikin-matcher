import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from matcher import MatchParams, name_similarity, normalize_name, run_matching, summarize  # noqa: E402
from models import STATUS_MATCH, STATUS_REVIEW, STATUS_UNMATCHED, TransactionRecord  # noqa: E402


def rec(label, side, date, cp, amt, page=1, **kw):
    return TransactionRecord(doc_label=label, file_name=f"{label}.pdf", page_number=page,
                             side=side, form_category="寄附", date=date, counterparty=cp,
                             amount_yen=amt, **kw)


def test_normalize():
    assert normalize_name("株式会社　ＡＢＣ") == normalize_name("(株)ABC")
    assert normalize_name("○○労働組合") == normalize_name("○○労組")
    assert name_similarity("自由民主党 東京都第1選挙区支部", "自由民主党東京都第一選挙区支部") > 0.8


def test_matching_statuses():
    a = [
        rec("A", "expense", "2024-12-25", "山田太郎後援会", 100000, page=3),  # 年またぎで一致
        rec("A", "expense", "", "山田太郎後援会", 50000, page=4),            # 日付欠損→要確認
        rec("A", "expense", "2024-05-01", "山田太郎後援会", 70000, page=5),   # 相手なし
        rec("A", "expense", "2024-05-01", "山田太郎後援会", 0, page=6,
            uncertain_note="金額不鮮明"),                                     # 0円→未マッチ
        rec("A", "income", "2024-05-01", "誰か", 100000),                      # 方向外
    ]
    b = [
        rec("B", "income", "2025-01-10", "〇〇県連合会", 100000, page=7),
        rec("B", "income", "2024-06-01", "〇〇県連合会", 50000, page=8),
        rec("B", "income", "2024-08-01", "〇〇県連合会", 30000, page=9),       # 相手なし
    ]
    p = MatchParams(org_name_a="〇〇県連合会", org_name_b="山田太郎後援会")
    res, info = run_matching(a, b, p)
    assert info["a_considered"] == 4 and info["b_considered"] == 3
    by_amt = {(m.left.amount_yen if m.left else None, m.right.amount_yen if m.right else None): m
              for m in res}
    assert by_amt[(100000, 100000)].status == STATUS_MATCH
    assert by_amt[(50000, 50000)].status == STATUS_REVIEW
    assert by_amt[(70000, None)].status == STATUS_UNMATCHED
    assert by_amt[(0, None)].status == STATUS_UNMATCHED
    assert by_amt[(None, 30000)].status == STATUS_UNMATCHED
    s = summarize(res)
    assert s == {"未マッチ（Aのみ）": 2, "未マッチ（Bのみ）": 1, "要確認（仮マッチ）": 1,
                 "合算マッチ（グループ）": 0, "一致候補": 1}


def test_tolerance_and_no_names():
    a = [rec("A", "expense", "2024-01-01", "X", 1000)]
    b = [rec("B", "income", "2024-03-01", "Y", 1000)]
    res, _ = run_matching(a, b, MatchParams(date_tolerance_days=45))
    assert all(m.status == STATUS_UNMATCHED for m in res)
    res, _ = run_matching(a, b, MatchParams(date_tolerance_days=90))
    assert res[0].status == STATUS_REVIEW  # 団体名未入力なので要確認止まり


def test_greedy_one_to_one():
    a = [rec("A", "expense", "2024-04-01", "S", 5000), rec("A", "expense", "2024-04-20", "S", 5000)]
    b = [rec("B", "income", "2024-04-21", "T", 5000)]
    res, _ = run_matching(a, b, MatchParams(org_name_a="T", org_name_b="S"))
    pair = [m for m in res if m.left and m.right]
    assert len(pair) == 1 and pair[0].left.date == "2024-04-20"


def test_prefilter():
    a = [rec("A", "expense", "2024-04-01", "山田太郎後援会", 5000),
         rec("A", "expense", "2024-04-01", "全然別の会社", 5000)]
    b = [rec("B", "income", "2024-04-01", "〇〇支部", 5000)]
    res, info = run_matching(a, b, MatchParams(org_name_a="〇〇支部", org_name_b="山田太郎後援会",
                                               prefilter=True, prefilter_threshold=0.6))
    assert info["excluded_by_prefilter"] == 1
    assert len(res) == 1 and res[0].status == STATUS_MATCH


# ---- 合算突合 ----
from models import STATUS_AGGREGATE  # noqa: E402

ORG = dict(org_name_a="〇〇支部", org_name_b="山田後援会")


def _groups(res):
    g = {}
    for m in res:
        if m.status == STATUS_AGGREGATE:
            g[m.group_id] = ([r.amount_yen for r in m.group_left], [r.amount_yen for r in m.group_right])
    return g


def test_aggregate_n_to_1():
    a = [rec("A", "expense", "2024-03-01", "山田後援会", 30000),
         rec("A", "expense", "2024-09-01", "山田後援会", 30000)]
    b = [rec("B", "income", "2024-09-05", "〇〇支部", 60000)]
    res, info = run_matching(a, b, MatchParams(**ORG))
    assert _groups(res) == {"G1": ([30000, 30000], [60000])}
    assert info["aggregate_groups"] == 1
    assert sum(1 for m in res if m.status == STATUS_UNMATCHED) == 0
    assert summarize(res)["合算マッチ（グループ）"] == 1


def test_aggregate_1_to_n_and_subset():
    # B側で 5万+5万 が A の 10万に対応。残る 2万 は未マッチのまま
    a = [rec("A", "expense", "2024-04-01", "山田後援会", 100000)]
    b = [rec("B", "income", "2024-04-01", "〇〇支部", 50000),
         rec("B", "income", "2024-05-01", "〇〇支部", 20000),
         rec("B", "income", "2024-06-01", "〇〇支部", 50000)]
    res, _ = run_matching(a, b, MatchParams(**ORG))
    assert _groups(res) == {"G1": ([100000], [50000, 50000])}
    left = [m.right.amount_yen for m in res if m.status == STATUS_UNMATCHED]
    assert left == [20000]


def test_aggregate_n_to_m():
    a = [rec("A", "expense", "2024-01-10", "山田後援会", 40000),
         rec("A", "expense", "2024-06-10", "山田後援会", 20000)]
    b = [rec("B", "income", "2024-02-01", "〇〇支部", 35000),
         rec("B", "income", "2024-07-01", "〇〇支部", 25000)]
    res, _ = run_matching(a, b, MatchParams(**ORG))
    assert _groups(res) == {"G1": ([40000, 20000], [35000, 25000])}
    assert sum(1 for m in res if m.group_id == "G1") == 2  # 行数は max(N, M)


def test_aggregate_guards():
    a = [rec("A", "expense", "2023-01-01", "山田後援会", 30000),
         rec("A", "expense", "2024-12-31", "山田後援会", 30000)]  # 期間が1年+許容を超える
    b = [rec("B", "income", "2024-06-01", "〇〇支部", 60000)]
    res, _ = run_matching(a, b, MatchParams(**ORG))
    assert not _groups(res)
    # 団体名なしでは合算しない
    a2 = [rec("A", "expense", "2024-03-01", "X", 30000), rec("A", "expense", "2024-04-01", "X", 30000)]
    b2 = [rec("B", "income", "2024-04-01", "Y", 60000)]
    res, info = run_matching(a2, b2, MatchParams())
    assert not _groups(res) and info["aggregate_skipped_no_org"]
    # 無効化オプション
    res, _ = run_matching(a2, b2, MatchParams(aggregate=False, **ORG))
    assert not _groups(res)
    # 別の相手先どうしは合算しない
    a3 = [rec("A", "expense", "2024-03-01", "山田後援会", 30000), rec("A", "expense", "2024-04-01", "全く別の会社", 30000)]
    res, _ = run_matching(a3, b2, MatchParams(**ORG))
    assert not _groups(res)
