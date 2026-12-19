import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from privacy import MASK, is_individual, mask_addresses, mask_note  # noqa: E402


def test_is_individual():
    assert is_individual("山田 花子") and is_individual("[判読不明]") and is_individual("")
    assert not any(is_individual(n) for n in ["山田太郎後援会", "株式会社〇〇印刷", "〇〇党第1支部", "〇〇労組"])


def test_mask_addresses():
    assert mask_addresses("東京都千代田区永田町1-2-3 ○○ビル5階") == MASK
    assert mask_addresses("〒100-0014 東京都千代田区永田町一丁目7番1号") == MASK
    assert mask_addresses("横浜市中区山下町12 訂正印あり") == f"{MASK} 訂正印あり"
    assert mask_addresses("山田花子 大阪府大阪市北区梅田3-1-1 50,000円") == f"山田花子 {MASK} 50,000円"
    assert mask_addresses("会社役員（取消線あり）") == "会社役員（取消線あり）"  # 住所なしは元のまま（全角も保持）
    assert mask_addresses("") == ""


def test_mask_note_modes():
    note = "東京都港区1-2-3"
    assert mask_note(note, "山田花子", "individual") == MASK
    assert mask_note(note, "株式会社〇〇", "individual") == note
    assert mask_note(note, "株式会社〇〇", "all") == MASK
    assert mask_note(note, "山田花子", "off") == note


def test_strip_address_and_parser():
    from local_parser import parse_page_lines
    from privacy import strip_address
    assert strip_address("鈴木一郎 東京都港区赤坂1-2-3") == "鈴木一郎"
    assert strip_address("東京都港区赤坂1-2-3") == "東京都港区赤坂1-2-3"  # 名前がなければそのまま
    rows = parse_page_lines([["収入の内訳", "寄附 令和8年1月10日 鈴木一郎 東京都港区赤坂1-2-3 30,000円"]])
    assert rows[0].counterparty == "鈴木一郎" and rows[0].amount_yen == 30000 and "赤坂" in rows[0].note
