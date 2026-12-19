import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corrections import Supersede, apply_corrections, auto_targets, detect_correction  # noqa: E402
from extractor import extract_records  # noqa: E402
from matcher import MatchParams, run_project_matching  # noqa: E402
from models import STATUS_AGGREGATE, STATUS_MATCH, STATUS_UNMATCHED  # noqa: E402
from pdf_utils import head_text, page_count  # noqa: E402
from samples import KOENKAI, SEIKEI, SHIBU, build_samples  # noqa: E402


def _extract():
    docs = []
    for i, (s, data) in enumerate(build_samples(), 1):
        recs = extract_records(provider="local", api_key="", model="textlayer", pdf_bytes=data, file_name=s.name,
                               doc_label=f"D{i}", start_page=1, end_page=page_count(data), chunk_size=3,
                               options={"side_mode": "auto"}, meta=(meta := {}))
        docs.append({"id": f"D{i}", "s": s, "data": data, "records": recs, "titles": meta.get("titles", [])})
    return docs


def _match(docs, use_correction: bool):
    by_id = {d["id"]: d["records"] for d in docs}
    corr = {}
    if use_correction:
        teisei = next(d for d in docs if "teisei" in d["s"].name)
        orig = next(d for d in docs if d["s"].name == "sample_shibu_2024.pdf")
        corr[teisei["id"]] = Supersede(orig["id"], None)
    eff, _, _ = apply_corrections(by_id, corr)
    by_org = {}
    for d in docs:
        if use_correction or "teisei" not in d["s"].name:
            by_org.setdefault(d["s"].org, []).extend(eff[d["id"]])
    return run_project_matching(by_org, {o: o for o in by_org}, MatchParams())


def _find(results, amount, status):
    return [m for m in results if m.status == status
            and amount in {r.amount_yen for r in (m.left, m.right) if r} | {r.amount_yen for r in m.group_left + m.group_right}]


def test_samples_scenarios():
    docs = _extract()
    assert sum(len(d["records"]) for d in docs) == 18
    results, info = _match(docs, use_correction=True)
    assert _find(results, 300_000, STATUS_MATCH)               # 1対1
    assert _find(results, 100_000, STATUS_MATCH)               # 年度またぎ（12/26 → 1/8）
    assert _find(results, 50_000, STATUS_AGGREGATE)            # 50,000×2 → 100,000
    assert _find(results, 200_000, STATUS_MATCH)               # 訂正後は一致
    assert _find(results, 80_000, STATUS_UNMATCHED)            # 相手側の報告書なし
    assert any("架空印刷" in str(x) for x in info["out_of_scope"])


def test_samples_without_correction_leave_mismatch():
    results, _ = _match(_extract(), use_correction=False)
    assert _find(results, 200_000, STATUS_UNMATCHED) and _find(results, 20_000, STATUS_UNMATCHED)


def test_correction_detected_and_targeted():
    docs = _extract()
    teisei = next(d for d in docs if "teisei" in d["s"].name)
    assert detect_correction(head_text(teisei["data"]), teisei["titles"], teisei["records"])
