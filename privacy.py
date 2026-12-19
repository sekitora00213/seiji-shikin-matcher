"""出力時に個人の住所を伏せる（表示・照合には影響しない）。"""
from __future__ import annotations

import re
import unicodedata

MASK = "［住所非表示］"

# 団体・法人らしい名称の手がかり。どれも含まない相手先は「個人」とみなす（判断できないときも個人扱い＝伏せる側に倒す）
_ORG_WORDS = (
    "会", "党", "支部", "本部", "団", "組合", "労組", "協会", "協議", "連合", "連盟", "法人", "株", "有限", "合同",
    "社", "財団", "機構", "センター", "事務所", "研究所", "委員", "クラブ", "倶楽部", "グループ", "銀行", "信金",
    "金庫", "病院", "医院", "学園", "大学", "学校", "商店", "店", "工業", "産業", "建設", "興業", "商事", "物産",
    "ホールディングス", "HD", "政経", "後援", "フォーラム", "政策", "議員", "幹事", "選挙", "事業",
)
_UNREADABLE = "[判読不明]"


def is_individual(name: str) -> bool:
    n = unicodedata.normalize("NFKC", name or "").strip()
    if not n or _UNREADABLE in n:
        return True
    return not any(w in n for w in _ORG_WORDS)


_PREF = r"(?:北海道|東京都|京都府|大阪府|(?:青森|岩手|宮城|秋田|山形|福島|茨城|栃木|群馬|埼玉|千葉|神奈川|新潟|富山|石川|福井|山梨|長野|岐阜|静岡|愛知|三重|滋賀|兵庫|奈良|和歌山|鳥取|島根|岡山|広島|山口|徳島|香川|愛媛|高知|福岡|佐賀|長崎|熊本|大分|宮崎|鹿児島|沖縄)県)"
# 住所の始まり：郵便番号・都道府県・「○○市／区／郡／町／村」の後に番地らしきもの
_START = re.compile(
    rf"〒\s*\d{{3}}-?\d{{4}}|{_PREF}"
    r"|[一-龥ぁ-んァ-ヶ]{1,6}(?:市|区|郡)(?=[一-龥ぁ-んァ-ヶ]{0,12}(?:\d|[一二三四五六七八九十]+丁目|番地))"
)
# 住所の後ろに続いた備考を残すため、ここで住所を打ち切る
_STOP = re.compile(r"取消|訂正|二重線|備考|寄附|※|注[:：]|（|\(|／|;|；|、")
# 住所の続きにしないトークン（金額・日付）と、住所の続き（建物名・番地）とみなすトークン
_NOT_ADDR = re.compile(r"円$|^\d{1,3}(?:,\d{3})+$|^\d{5,}$|年\d*月|^\d{4}[-/]\d{1,2}[-/]\d{1,2}$")  # 金額・日付
_CONT = re.compile(r"\d|[一二三四五六七八九十]+(?:丁目|番|号)|番地|ビル|マンション|ハイツ|コーポ|荘|号室|階|方$")


def mask_addresses(text: str) -> str:
    """文中の住所らしき部分を MASK に置き換える。"""
    src = unicodedata.normalize("NFKC", text or "")
    if not _START.search(src):
        return text  # 住所がなければ元の表記のまま返す
    out, pos = [], 0
    while True:
        m = _START.search(src, pos)
        if not m:
            out.append(src[pos:])
            break
        out.append(src[pos:m.start()])
        end = m.start()
        # 空白区切りのトークンを、打ち切り語に当たるか住所らしくなくなるまで飲み込む
        first = True
        for tok in re.finditer(r"\S+", src[m.start():]):
            t0, t1 = m.start() + tok.start(), m.start() + tok.end()
            if not first and (_NOT_ADDR.search(tok.group()) or not _CONT.search(tok.group())):
                break
            stop = _STOP.search(src, t0 + (m.end() - m.start() if first else 0), t1)
            if stop:
                end = stop.start()
                break
            end = t1
            first = False
        out.append(MASK)
        pos = end
        if pos < len(src) and not src[pos].isspace():
            out.append(" ")
    return re.sub(r" {2,}", " ", "".join(out)).strip()


def strip_address(name: str) -> str:
    """「鈴木一郎 東京都港区…」のように相手先名の後ろに付いた住所を取り除く（名前が先頭にある場合のみ）。"""
    n = unicodedata.normalize("NFKC", name or "")
    m = _START.search(n)
    if not m or not n[:m.start()].strip():
        return name
    return n[:m.start()].rstrip(" 　,、:：")


def mask_note(note: str, counterparty: str, mode: str) -> str:
    """mode: "individual"（個人の相手先だけ伏せる）/ "all"（すべて伏せる）/ "off"（伏せない）"""
    if mode == "off" or (mode == "individual" and not is_individual(counterparty)):
        return note
    return mask_addresses(note)
