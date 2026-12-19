"""明細構造化抽出（プロバイダ非依存の共通部）。

チャンク分割・プロンプト・ページ番号補正をここで行い、API呼び出しだけを
providers/ 配下の各プロバイダ（Gemini / Claude / OpenAI）に委ねる。
返り値は list[TransactionRecord] に統一。
"""
from __future__ import annotations

from typing import Callable, Optional

from models import TransactionRecord
from pdf_utils import split_chunks
from providers import PROVIDERS

PROMPT = """\
あなたは日本の政治資金収支報告書の転記担当者です。添付PDF（全{n}ページ）から、収入・支出の個別明細を1行ずつ抽出してください。

ルール:
1. 収入明細は side="income"、支出明細は side="expense" とする。様式名・区分名（例：寄附、政党交付金、本部又は支部から供与された交付金、組織活動費、寄附・交付金）を form_category に入れる。
2. 合計行・小計行・前年繰越額・翌年繰越額・総括表の集計値は抽出しない（二重計上防止）。個別の明細行のみ。「その他の支出」「その他の寄附」「1件10万円未満のもの」など、基準額未満の分を一括した欄の金額も明細ではないので抽出しない。
3. 日付は西暦 YYYY-MM-DD に変換する（令和1年=2019年、令和n年=2018+n年、平成n年=1988+n年）。日付欄が空・不明なら空文字。
4. 金額は円単位の整数。カンマ・「円」は除く。
5. 不鮮明・判読困難な箇所は推測で補完しない。文字が読めない場合は該当項目を "[判読不明]"（金額は 0）とし、uncertain_note に何がどう読めないかを書く。読めたが自信がない場合も uncertain_note に記録する。
6. 取消線・訂正印・二重線がある行は note に「取消線あり」「訂正印あり」等と明記する。住所や備考欄の内容も note に入れる。
7. 訂正報告書・訂正願などで「訂正前」「訂正後」が併記されている場合は、訂正後の値だけを1行として抽出し、note に「訂正後（訂正前: 金額○円・日付○）」のように訂正前の値を書く。訂正前だけの行は抽出しない。
8. page_in_chunk はこの添付PDF内でのページ番号（1始まり）。
9. 明細が1件もなければ rows を空配列にする。
10. 相手先を書く欄がない様式（機関紙誌の発行その他の事業による収入、その他の収入など）や、相手先欄が空欄の行では counterparty を空文字にする。事業・行事の名称（例：新年会、総会、祝賀会）や摘要は counterparty に入れず note に書く。空欄は判読不明ではないので "[判読不明]" にしない。
11. report_title には表紙・様式上部の標題（「訂正」「訂正願」等の表示があればそれも含めて）をそのまま書く。標題が見えなければ空文字。
"""


class ExtractionError(RuntimeError):
    pass


def extract_records(
    *,
    provider: str,
    api_key: str,
    model: str,
    pdf_bytes: bytes,
    file_name: str,
    doc_label: str,
    start_page: int,
    end_page: int,
    chunk_size: int = 3,
    on_progress: Optional[Callable[[int, int, int, int], None]] = None,
    options: Optional[dict] = None,
    meta: Optional[dict] = None,
) -> list[TransactionRecord]:
    """指定ページ範囲をチャンク分割してAIへ送り、明細を返す。

    meta を渡すと meta["titles"] に読み取った標題（重複なし）を入れる（訂正報告書の判定用）。

    on_progress(done_chunks, total_chunks, chunk_first_page, chunk_last_page)
    """
    prov = PROVIDERS[provider]
    chunks = split_chunks(pdf_bytes, start_page, end_page, chunk_size)
    total = len(chunks)
    records: list[TransactionRecord] = []

    for i, (first_page, chunk_bytes) in enumerate(chunks):
        last_page = min(first_page + chunk_size - 1, end_page)
        n_pages = last_page - first_page + 1
        if on_progress:
            on_progress(i, total, first_page, last_page)
        try:
            parsed = prov.module.extract_chunk(
                api_key=api_key, model=model, pdf_bytes=chunk_bytes,
                prompt=PROMPT.format(n=n_pages), options=options,
            )
        except ImportError as e:
            hint = ("README の「ローカルOCR」節を参照してエンジンを導入してください"
                    if prov.is_local else "pip install -r requirements.txt")
            raise ExtractionError(f"{prov.label} に必要なライブラリがありません: {e}（{hint}）") from e
        except Exception as e:  # noqa: BLE001 - UIへ原因を通知する
            raise ExtractionError(
                f"[{prov.label}] PDF {doc_label} の {first_page}〜{last_page} ページでエラー: "
                f"{type(e).__name__}: {e}"
            ) from e

        title = (getattr(parsed, "report_title", "") or "").strip()
        if meta is not None and title and title not in meta.setdefault("titles", []):
            meta["titles"].append(title)
        for row in parsed.rows:
            rel = min(max(row.page_in_chunk, 1), n_pages)
            records.append(
                TransactionRecord(
                    doc_label=doc_label,  # type: ignore[arg-type]
                    file_name=file_name,
                    page_number=first_page + rel - 1,  # 元PDFの実ページに補正
                    side=row.side,
                    form_category=row.form_category.strip(),
                    date=row.date.strip(),
                    counterparty=row.counterparty.strip(),
                    amount_yen=max(int(row.amount_yen), 0),
                    note=row.note.strip(),
                    uncertain_note=row.uncertain_note.strip(),
                )
            )

    if on_progress:
        on_progress(total, total, end_page, end_page)
    return records
