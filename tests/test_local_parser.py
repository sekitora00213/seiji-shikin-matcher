import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymupdf  # noqa: E402

from local_parser import find_amount, find_date, parse_page_lines  # noqa: E402
from providers import local_ocr  # noqa: E402


def test_find_date():
    assert find_date("令和6年12月25日")[0] == "2024-12-25"
    assert find_date("令和元年5月1日")[0] == "2019-05-01"
    assert find_date("Ｒ６．１２．２５".translate(str.maketrans("Ｒ６．１２５", "R6.125")))[0] == "2024-12-25"
    assert find_date("平成31年4月1日")[0] == "2019-04-01"
    assert find_date("2025/01/10")[0] == "2025-01-10"
    assert find_date("日付なし")[0] == ""


def test_find_amount():
    assert find_amount("〇〇県連合会 100,000円")[0] == 100000
    assert find_amount("東京都千代田区1-2-3 50000")[0] == 50000
    assert find_amount("1丁目2番3号")[0] == 0


def test_parse_lines():
    pages = [
        ["山田太郎後援会 収支報告書（支出）", "寄附 令和6年12月25日 〇〇県連合会 100,000円",
         "寄附 〇〇県連合会 50,000円", "合計 150,000円", "1"],
        ["（続き）", "寄附 令和6年5月1日 ○○県連合会 70,000"],
    ]
    rows = parse_page_lines(pages)
    assert [(r.page_in_chunk, r.side, r.date, r.amount_yen) for r in rows] == [
        (1, "expense", "2024-12-25", 100000),
        (1, "expense", "", 50000),
        (2, "expense", "2024-05-01", 70000),  # 前ページの区分を引き継ぐ
    ]
    assert rows[0].counterparty == "〇〇県連合会"
    assert rows[0].form_category == "寄附"
    assert "日付を検出できず" in rows[1].uncertain_note
    assert all(r.side == "income" for r in parse_page_lines(pages, side_mode="income"))


def test_textlayer_engine_end_to_end():
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((50, 60), "〇〇県連合会 収支報告書（収入）", fontname="japan", fontsize=14)
    # 表のセルのように x をずらして同じ行に配置
    for x, t in [(50, "寄附"), (110, "令和7年1月10日"), (250, "山田太郎後援会"), (420, "100,000円")]:
        p.insert_text((x, 120), t, fontname="japan", fontsize=11)
    res = local_ocr.extract_chunk(api_key="", model="textlayer", pdf_bytes=doc.tobytes(), prompt="")
    assert len(res.rows) == 1
    r = res.rows[0]
    assert (r.side, r.date, r.counterparty, r.amount_yen) == ("income", "2025-01-10", "山田太郎後援会", 100000)


def test_textlayer_empty_raises():
    doc = pymupdf.open()
    doc.new_page()
    try:
        local_ocr.extract_chunk(api_key="", model="textlayer", pdf_bytes=doc.tobytes(), prompt="")
    except RuntimeError as e:
        assert "埋め込みテキスト" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_skip_lump_sum_rows():
    rows = parse_page_lines([["その他の支出 30,000円", "寄附 令和7年1月5日 山田太郎 50,000円"]], side_mode="expense")
    assert [r.amount_yen for r in rows] == [50000]
