import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from matcher import MatchParams, org_similarity, run_project_matching, split_aliases  # noqa: E402
from models import STATUS_AGGREGATE, STATUS_MATCH, STATUS_UNMATCHED, TransactionRecord  # noqa: E402


def rec(doc, side, date, cp, amt, page=1):
    return TransactionRecord(doc_label=doc, file_name=f"{doc}.pdf", page_number=page, side=side,
                             form_category="寄附", date=date, counterparty=cp, amount_yen=amt)


ORGS = {
    "koen": "山田太郎後援会",
    "shikin": "山田太郎政経研究会、山田政経研",  # 資金管理団体（別名あり）
    "shibu": "〇〇党〇〇県第1選挙区支部、〇〇党第1支部",
}


def test_aliases():
    assert split_aliases("A会、B会 / C会") == ["A会", "B会", "C会"]
    assert org_similarity("山田政経研", ORGS["shikin"]) == 1.0


def test_multi_org_multi_year():
    recs = {
        # 後援会：2024年分と2025年分の報告書
        "koen": [
            rec("D1", "expense", "2024-12-26", "〇〇党〇〇県第1選挙区支部", 100000),  # 年またぎ → 支部の2025年分
            rec("D1", "expense", "2024-05-01", "山田政経研", 50000),
            rec("D1", "expense", "2024-06-01", "印刷会社", 30000),                   # 団体外 → 対象外
            rec("D2", "expense", "2025-03-01", "〇〇党第1支部", 20000),
        ],
        "shikin": [
            rec("D3", "income", "2024-05-02", "山田太郎後援会", 50000),
            rec("D3", "expense", "2024-07-01", "〇〇党第1支部", 10000),
            rec("D3", "expense", "2024-08-01", "〇〇党第1支部", 10000),
        ],
        "shibu": [
            rec("D4", "income", "2025-01-08", "山田太郎後援会", 100000),
            rec("D5", "income", "2024-09-01", "山田太郎政経研究会", 20000),          # 1万×2 の合算
        ],
    }
    res, info = run_project_matching(recs, ORGS, MatchParams())
    pairs = {(m.pair, m.status) for m in res}
    assert ("山田太郎後援会 → 〇〇党〇〇県第1選挙区支部", STATUS_MATCH) in pairs
    assert ("山田太郎後援会 → 山田太郎政経研究会", STATUS_MATCH) in pairs
    assert ("山田太郎政経研究会 → 〇〇党〇〇県第1選挙区支部", STATUS_AGGREGATE) in pairs
    # 支部側に受入れ記載がない 2万円 は未マッチ
    un = [m for m in res if m.status == STATUS_UNMATCHED]
    assert [(m.pair, m.left.amount_yen) for m in un] == [("山田太郎後援会 → 〇〇党〇〇県第1選挙区支部", 20000)]
    # 対象外
    assert [(o, r.counterparty) for o, r in info["out_of_scope"]] == [("koen", "印刷会社")]
    # 合算グループIDは組合せごとに一意
    gids = {m.group_id for m in res if m.group_id}
    assert all(g.startswith("P") and "-G" in g for g in gids)
    assert {p["組合せ"] for p in info["pairs"]} == {
        "山田太郎後援会 → 〇〇党〇〇県第1選挙区支部",
        "山田太郎後援会 → 山田太郎政経研究会",
        "山田太郎政経研究会 → 〇〇党〇〇県第1選挙区支部",
    }


def test_similar_branch_names_are_different_orgs():
    """共通部分が長い別の支部を照合相手と取り違えない（番号違い・地域違い）。"""
    hq, b2, b15 = "架空党本部", "架空党参議院比例区第2総支部", "架空党参議院比例区第15総支部"
    assert org_similarity("架空党参議院比例区第18総支部", b15) < 0.6
    assert org_similarity("架空党静岡県参議院選挙区第2総支部", b2) < 0.6
    # 表記ゆれは同じ団体のまま
    assert org_similarity("架空党参院比例区第2総支部", b2) >= 0.9
    assert org_similarity("架空党参議院比例区第２総支部", b2) == 1.0
    recs = {
        "hq": [
            rec("H", "expense", "2025-03-14", b15, 3000000),
            rec("H", "expense", "2025-03-14", "架空党参議院比例区第18総支部", 3000000),
            rec("H", "expense", "2025-03-14", "架空党青森県第2区総支部", 300000),
        ],
        "b15": [rec("B", "income", "2025-03-14", hq, 3000000)],
        "b2": [],
    }
    results, info = run_project_matching(recs, {"hq": hq, "b2": b2, "b15": b15}, MatchParams())
    assert [m.status for m in results] == [STATUS_MATCH]
    assert len(info["out_of_scope"]) == 2
