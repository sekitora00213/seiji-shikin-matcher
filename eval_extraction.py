"""抽出精度の評価（実際の報告書で、正解CSVとAI/OCRの抽出結果を比べる）。

使い方:
  # 1) 抽出（PDFは外部へは選んだプロバイダにだけ送られる。結果CSVは個人情報を含むので共有しない）
  python eval_extraction.py extract --provider claude --pdf eval/A.pdf --pages 3-5 --label A --out eval/A_claude.csv
  # 2) 正解CSVのひな形（抽出結果をコピーした下書き。原本と見比べて直す）
  python eval_extraction.py template --from eval/A_claude.csv --out eval/A_truth.csv
  # 3) 評価
  python eval_extraction.py score --truth eval/A_truth.csv --pred eval/A_claude.csv

CSVの列: doc_label, page_number, side(income/expense), date(YYYY-MM-DD), counterparty, amount_yen, note
"""
from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path

from matcher import name_similarity as _sim, normalize_name


def name_similarity(a: str, b: str) -> float:
    """評価用：両方とも空欄（相手先の欄がない様式）なら一致とみなす。"""
    if not normalize_name(a) and not normalize_name(b):
        return 1.0
    return _sim(a, b)

COLS = ["doc_label", "page_number", "side", "date", "counterparty", "amount_yen", "note"]


@dataclass
class Row:
    doc_label: str
    page_number: int
    side: str
    date: str
    counterparty: str
    amount_yen: int
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Row":
        return cls(str(d.get("doc_label", "")), int(float(d.get("page_number") or 0)), str(d.get("side", "")),
                   str(d.get("date", "") or ""), str(d.get("counterparty", "") or ""),
                   int(float(d.get("amount_yen") or 0)), str(d.get("note", "") or ""))


def read_rows(path: str | Path) -> list[Row]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [Row.from_dict(d) for d in csv.DictReader(f) if any((v or "").strip() for v in d.values())]


def write_rows(path: str | Path, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _pair_score(t: Row, p: Row) -> float:
    """同じ文書・頁・収支区分の中で、正解行と抽出行の対応しやすさ。金額一致を最重視。"""
    if (t.doc_label, t.page_number, t.side) != (p.doc_label, p.page_number, p.side):
        return -1
    sim = name_similarity(t.counterparty, p.counterparty)
    s = 2.0 * (t.amount_yen == p.amount_yen) + 1.0 * (t.date == p.date) + sim
    # 金額も日付も違い、名前も似ていなければ別の明細とみなす
    if t.amount_yen != p.amount_yen and t.date != p.date and sim < 0.8:
        return -1
    if t.amount_yen != p.amount_yen and sim < 0.6:
        return -1
    return s


def score(truth: list[Row], pred: list[Row], empty_pages: set[tuple[str, int]] | None = None) -> dict:
    """正解と抽出を1対1に対応づけ、取りこぼし・余分・項目ごとの正答率を出す。
    評価は正解CSVにある頁と、明細が0件のはずの頁（empty_pages）だけ。"""
    pages = {(t.doc_label, t.page_number) for t in truth} | set(empty_pages or ())
    pred = [p for p in pred if (p.doc_label, p.page_number) in pages]
    cands = sorted(((s, i, j) for i, t in enumerate(truth) for j, p in enumerate(pred)
                    if (s := _pair_score(t, p)) >= 0), reverse=True)
    used_t, used_p, pairs = set(), set(), []
    for s, i, j in cands:
        if i not in used_t and j not in used_p:
            used_t.add(i)
            used_p.add(j)
            pairs.append((truth[i], pred[j]))
    n_t, n_p, n_m = len(truth), len(pred), len(pairs)

    def rate(ok: int) -> float:
        return round(ok / n_m, 3) if n_m else 0.0

    amount_ok = sum(t.amount_yen == p.amount_yen for t, p in pairs)
    date_ok = sum(t.date == p.date for t, p in pairs)
    name_exact = sum(normalize_name(t.counterparty) == normalize_name(p.counterparty) for t, p in pairs)
    name_close = sum(name_similarity(t.counterparty, p.counterparty) >= 0.9 for t, p in pairs)
    all_ok = sum(t.amount_yen == p.amount_yen and t.date == p.date
                 and name_similarity(t.counterparty, p.counterparty) >= 0.9 for t, p in pairs)
    return {
        "正解の明細数": n_t, "抽出された明細数": n_p, "対応がついた明細数": n_m,
        "再現率（取りこぼしの少なさ）": round(n_m / n_t, 3) if n_t else 0.0,
        "適合率（余分な行の少なさ）": round(n_m / n_p, 3) if n_p else 0.0,
        "金額の正答率": rate(amount_ok), "日付の正答率": rate(date_ok),
        "相手先の完全一致率": rate(name_exact), "相手先の近似一致率(類似度0.9以上)": rate(name_close),
        "3項目すべて正しい率（対応行のうち）": rate(all_ok),
        "3項目すべて正しい率（正解全体に対して）": round(all_ok / n_t, 3) if n_t else 0.0,
        "_missed": [t for i, t in enumerate(truth) if i not in used_t],
        "_extra": [p for j, p in enumerate(pred) if j not in used_p],
        "_errors": [(t, p) for t, p in pairs if not (t.amount_yen == p.amount_yen and t.date == p.date
                                                   and name_similarity(t.counterparty, p.counterparty) >= 0.9)],
    }


def _fmt(r: Row) -> str:
    return f"{r.doc_label} p.{r.page_number} {r.side} {r.date or '（日付なし）'} {r.counterparty} {r.amount_yen:,}円"


def print_report(res: dict, out=sys.stdout) -> None:
    for k, v in res.items():
        if not k.startswith("_"):
            print(f"{k}: {v}", file=out)
    print(f"\n■ 取りこぼし（正解にあるが抽出されなかった）{len(res['_missed'])} 件", file=out)
    for t in res["_missed"]:
        print("  -", _fmt(t), file=out)
    print(f"\n■ 余分（抽出されたが正解にない）{len(res['_extra'])} 件", file=out)
    for p in res["_extra"]:
        print("  +", _fmt(p), file=out)
    print(f"\n■ 項目の誤り {len(res['_errors'])} 件（正解 → 抽出）", file=out)
    for t, p in res["_errors"]:
        print(f"  * {_fmt(t)}\n    → {_fmt(p)}", file=out)


def _parse_pages(text: str, n: int) -> tuple[int, int]:
    if not text:
        return 1, n
    a, _, b = text.partition("-")
    return int(a), int(b or a)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--provider", required=True)
    e.add_argument("--model", default="")
    e.add_argument("--pdf", required=True)
    e.add_argument("--pages", default="")
    e.add_argument("--label", required=True)
    e.add_argument("--chunk", type=int, default=3)
    e.add_argument("--out", required=True)
    t = sub.add_parser("template")
    t.add_argument("--from", dest="src", required=True)
    t.add_argument("--out", required=True)
    s = sub.add_parser("score")
    s.add_argument("--truth", required=True)
    s.add_argument("--pred", required=True)
    s.add_argument("--empty-pages", default="", help="明細0件のはずの頁。例: H3:63,H3:64")
    a = ap.parse_args(argv)

    if a.cmd == "extract":
        import os

        from dotenv import load_dotenv

        from extractor import extract_records
        from pdf_utils import page_count
        from providers import PROVIDERS

        load_dotenv()
        prov = PROVIDERS[a.provider]
        data = Path(a.pdf).read_bytes()
        start, end = _parse_pages(a.pages, page_count(data))

        def progress(done, total, first, last):
            print(f"  {done}/{total} チャンク（{first}〜{last}頁）", file=sys.stderr)

        recs = extract_records(provider=a.provider, api_key=os.getenv(prov.env_key, ""),
                               model=a.model or os.getenv(f"{a.provider.upper()}_MODEL", prov.default_model),
                               pdf_bytes=data, file_name=Path(a.pdf).name, doc_label=a.label,
                               start_page=start, end_page=end, chunk_size=a.chunk, on_progress=progress)
        write_rows(a.out, [r.model_dump() for r in recs])
        print(f"{len(recs)} 件を {a.out} に書き出しました", file=sys.stderr)
    elif a.cmd == "template":
        rows = read_rows(a.src)
        write_rows(a.out, [vars(r) for r in rows])
        print(f"{len(rows)} 行の下書きを {a.out} に作りました。原本と見比べて直してください。", file=sys.stderr)
    else:
        empty = {(lab, int(pg)) for x in a.empty_pages.split(",") if x.strip() for lab, pg in [x.strip().rsplit(":", 1)]}
        print_report(score(read_rows(a.truth), read_rows(a.pred), empty))


if __name__ == "__main__":
    main()
