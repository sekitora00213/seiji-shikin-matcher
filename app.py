"""政治資金収支報告書 突合ビューア - Streamlit UI

複数の報告書PDF（団体×年度）をまとめて投入し、団体の全ての組合せ（X の支出 ⇄ Y の収入）を照合する。
"""
from __future__ import annotations

import os
from collections import Counter

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from corrections import (
    Supersede, apply_corrections, auto_targets, detect_correction, diff_records, parse_pages,
)
from extractor import ExtractionError, extract_records
from matcher import MatchParams, normalize_name, run_project_matching, summarize
from models import STATUS_AGGREGATE, STATUS_MATCH, STATUS_REVIEW, STATUS_UNMATCHED
from privacy import mask_addresses, mask_note
from pdf_utils import file_hash, head_text, page_count, render_page_png
from providers import PROVIDERS

load_dotenv()
st.set_page_config(page_title="政治資金収支報告書 突合ビューア", layout="wide")

ss = st.session_state
ss.setdefault("docs", {})      # ファイルハッシュ → 文書情報（抽出結果を含む）
ss.setdefault("doc_seq", 0)
ss.setdefault("aliases", {})   # 団体名 → 別名（「、」区切り）
ss.setdefault("last_selected_id", None)
for _s in ("L", "R"):
    ss.setdefault(f"view_doc_{_s}", None)
    ss.setdefault(f"view_page_{_s}", 1)


@st.cache_data(max_entries=128, show_spinner=False)
def cached_png(h: str, page: int, dpi: int, _data: bytes) -> bytes:
    # _data はハッシュ計算対象外。キーは (ファイルハッシュ, ページ, DPI)
    return render_page_png(_data, page, dpi)


@st.cache_data(max_entries=64, show_spinner=False)
def cached_head_text(h: str, _data: bytes) -> str:
    try:
        return head_text(_data)
    except Exception:  # noqa: BLE001 - 判定用なので読めなければ空扱い
        return ""


@st.cache_data(max_entries=64, show_spinner=False)
def cached_page_count(h: str, _data: bytes) -> int:
    return page_count(_data)


def doc_title(d: dict) -> str:
    return f"{d['id']}｜{d['org'] or '（団体名未入力）'}｜{d['year'] or '年度未入力'}｜{d['name']}"


# ---------------- サイドバー ----------------
with st.sidebar:
    st.header("設定")
    ss.setdefault("provider", os.getenv("EXTRACT_PROVIDER", "gemini")
                  if os.getenv("EXTRACT_PROVIDER", "gemini") in PROVIDERS else list(PROVIDERS)[0])
    provider_key = st.selectbox("AIプロバイダ", list(PROVIDERS), format_func=lambda k: PROVIDERS[k].label,
                                key="provider")
    prov = PROVIDERS[provider_key]
    provider_options: dict = {}
    if prov.is_local:
        from providers.local_ocr import ENGINES

        api_key = ""
        ss.setdefault("ocr_engine", os.getenv("LOCAL_OCR_ENGINE", "textlayer")
                      if os.getenv("LOCAL_OCR_ENGINE", "textlayer") in ENGINES else "textlayer")
        model = st.selectbox(
            "OCRエンジン", list(ENGINES), format_func=lambda k: ENGINES[k], key="ocr_engine",
            help="テキスト層: 電子作成PDF向け（OCRなし）。スキャン画像PDFは YomiToku / Tesseract を選択",
        )
        provider_options["side_mode"] = st.radio(
            "明細の収入/支出の判定", ["auto", "income", "expense"], horizontal=True,
            format_func={"auto": "自動（見出し）", "income": "すべて収入", "expense": "すべて支出"}.get,
            help="自動はページ上部の「収入」「支出」等の見出しで判定します",
        )
        if model != "textlayer":
            provider_options["ocr_dpi"] = st.slider("OCR解像度（DPI）", 150, 400, 250, 50)
        st.caption("ローカルOCRはルール解析のため、AIより抽出漏れ・誤読が増えます。全行が要確認扱いになります。")
    else:
        api_key = st.text_input(
            f"{prov.label} APIキー", value=os.getenv(prov.env_key, ""), type="password",
            key=f"api_key_{provider_key}",
            help=f".env の {prov.env_key} が既定値になります"
            + ("。空欄なら SDK が環境の資格情報を自動で使います" if prov.key_optional else ""),
        )
        model = st.text_input(
            "モデル名", value=os.getenv(f"{provider_key.upper()}_MODEL", prov.default_model),
            key=f"model_{provider_key}",
        )
    chunk_size = st.slider("チャンクのページ数", 1, 5, 3)

    st.divider()
    st.subheader("突合条件（API再実行なし）")
    route_th = st.slider(
        "団体への振り分け 類似度下限", 0.0, 1.0, 0.6, 0.05,
        help="各明細の相手先名を、最も似ている団体（別名込み）に振り分けます。下限未満は「対象外」",
    )
    tol = st.slider("日付の許容ズレ（日）", 0, 90, 45)
    min_score = st.slider("仮マッチ採用スコア下限", 0, 100, 50)
    aggregate = st.toggle(
        "分割支払いの合算突合", value=True,
        help="1対1で残った明細を相手先ごとにまとめ、合計額が一致する組合せ（N対1・1対N・N対M）を探します",
    )
    agg_th = st.slider("合算時の名称類似度下限", 0.0, 1.0, 0.6, 0.05, disabled=not aggregate)

    st.divider()
    dpi = st.slider("プレビュー解像度（DPI）", 50, 300, 110, 10)

    st.divider()
    addr_mode = st.radio(
        "出力・一覧での住所", ["individual", "all", "off"], index=0,
        format_func={"individual": "個人の住所を伏せる", "all": "すべての住所を伏せる", "off": "伏せない"}.get,
        help="照合結果・生データの一覧とCSVで、備考欄の住所を［住所非表示］に置き換えます。"
             "相手先名に団体・法人を示す語（会・党・支部・株式会社 等）がなければ個人とみなします（判断できない名前も個人扱い）。"
             "判定根拠の文には備考が引用されることがあるため、「伏せない」以外では相手先にかかわらず住所を伏せます。"
             "照合や原本ビューアの表示には影響しません。住所の検出は簡易判定のため、出力前に目視で確認してください。",
    )


def mask_cp(name: str) -> str:
    """相手先名に住所が混じっていた場合（AIの抽出揺れなど）に伏せる。"""
    return mask_note(name, name, addr_mode)

st.title("政治資金収支報告書 突合ビューア")
st.warning(
    "⚠️ 本ツールは目視確認の支援ツールです。未マッチ候補には AI/OCR の誤読・計上時期のズレ・名目違い・"
    "訂正報告書の存在などが含まれるため、記載漏れや違法性の断定には用いないでください。必ず原本で確認してください。"
)

# ---------------- 報告書の投入（複数団体・複数年度） ----------------
st.header("1. 報告書PDF")
uploads = st.file_uploader(
    "報告書PDF（複数可：照合したい団体の報告書を、前後の年度も含めてまとめて選択）",
    type=["pdf"], accept_multiple_files=True, key="uploads",
)


def _load_samples() -> None:
    """架空の報告書を読み込み、APIキー不要のローカルOCR（テキスト層）に切り替える。"""
    ss.sample_on = True
    ss.provider = "local"
    ss.ocr_engine = "textlayer"


ss.setdefault("sample_on", False)
sc1, sc2 = st.columns([1, 3])
if not ss.sample_on:
    sc1.button("サンプルで試す", on_click=_load_samples,
               help="架空の団体の報告書6件を読み込みます。APIキー不要（ローカルOCR・テキスト層で抽出）で、"
                    "外部には何も送信しません。")
    sc2.caption("手元にPDFがなくても、架空の報告書で抽出 → 照合 → 原本表示を試せます。")
else:
    sc1.button("サンプルを外す", on_click=lambda: ss.update(sample_on=False))
    sc2.caption("サンプル（架空の団体・人物）を読み込み中です。団体名・年度は入力済みなので、"
                "下の「明細を抽出（ローカルOCR）」を押してください。1対1の一致、年度またぎ、分割支払いの合算、"
                "訂正報告書による差し替え、照合対象外の明細を確認できます。")

present: set[str] = set()
if ss.sample_on:
    if "sample_pdfs" not in ss:  # PDFの生成日時が埋め込まれるため、1回だけ作って同じバイト列を使い回す
        from samples import build_samples

        ss.sample_pdfs = build_samples()
    for s, data in ss.sample_pdfs:
        h = file_hash(data)
        present.add(h)
        if h not in ss.docs:
            ss.doc_seq += 1
            ss.docs[h] = {"id": f"D{ss.doc_seq}", "name": s.name, "data": data, "hash": h,
                          "pages": cached_page_count(h, data), "org": s.org, "year": s.year,
                          "start": 1, "end": cached_page_count(h, data), "records": None}
for up in uploads or []:
    data = up.getvalue()
    h = file_hash(data)
    present.add(h)
    if h in ss.docs:
        continue
    try:
        n = cached_page_count(h, data)
    except Exception as e:  # noqa: BLE001
        st.error(f"{up.name} を開けませんでした: {e}")
        continue
    ss.doc_seq += 1
    ss.docs[h] = {"id": f"D{ss.doc_seq}", "name": up.name, "data": data, "hash": h, "pages": n,
                  "org": "", "year": "", "start": 1, "end": n, "records": None}
for h in [h for h in ss.docs if h not in present]:  # 選択から外したファイルは破棄
    del ss.docs[h]

docs: list[dict] = list(ss.docs.values())
id_to_doc = {d["id"]: d for d in docs}
if not docs:
    st.info("報告書PDFを選択してください（または「サンプルで試す」）。同じ団体の複数年度分は、団体名を同じにすると"
            "1つの団体としてまとめて照合します。")
    st.stop()

st.caption("各PDFに団体名（必須）・年度・抽出ページ範囲を入力してください。"
           "同じ団体の別年度は同じ団体名に（全角/半角・空白の違いは同一とみなします）。")
known_orgs = list(dict.fromkeys(d["org"] for d in docs if d["org"]))
hc = st.columns([0.6, 2.6, 2.6, 1, 0.9, 0.9, 0.9])
for c, t in zip(hc, ["ID", "ファイル", "団体名", "年度", "開始頁", "終了頁", "抽出"]):
    c.markdown(f"**{t}**")
for d in docs:
    h, n = d["hash"], d["pages"]
    if h in ss.get("year_pending", {}):
        ss[f"year_{h}"] = ss["year_pending"].pop(h)
    for k, v in (("org", d["org"]), ("year", d["year"]), ("start", d["start"]), ("end", d["end"])):
        ss.setdefault(f"{k}_{h}", v)
    c = st.columns([0.6, 2.6, 2.6, 1, 0.9, 0.9, 0.9])
    c[0].markdown(d["id"])
    c[1].markdown(f"{d['name']}<br><small>{n} 頁</small>", unsafe_allow_html=True)
    d["org"] = c[2].text_input("団体名", key=f"org_{h}", label_visibility="collapsed",
                               placeholder="例: 〇〇後援会" if not known_orgs else "既出: " + "／".join(known_orgs[:3])
                               ).strip()
    d["year"] = c[3].text_input("年度", key=f"year_{h}", label_visibility="collapsed",
                                placeholder="例: 2024").strip()
    d["start"] = int(c[4].number_input("開始頁", 1, n, key=f"start_{h}", label_visibility="collapsed"))
    d["end"] = int(c[5].number_input("終了頁", 1, n, key=f"end_{h}", label_visibility="collapsed"))
    c[6].markdown(f"{len(d['records'])} 件" if d["records"] is not None else "未")

# 団体名は正規化して同一判定し、最初に入力された表記を代表名にする
_canon: dict[str, str] = {}
for d in docs:
    if d["org"]:
        d["org"] = _canon.setdefault(normalize_name(d["org"]), d["org"])

orgs = list(dict.fromkeys(d["org"] for d in docs if d["org"]))
if orgs:
    with st.expander(f"団体の別名（{len(orgs)} 団体）", expanded=False):
        st.caption("相手先欄の書き方が正式名と違う場合（略称・旧名称など）に登録すると、照合対象に入りやすくなります。")
        for o in orgs:
            k = f"alias_{normalize_name(o)}"
            ss.setdefault(k, ss.aliases.get(o, ""))
            ss.aliases[o] = st.text_input(f"{o} の別名（、区切り）", key=k,
                                          placeholder="例: 〇〇党第1支部、〇〇第一支部").strip()

corrections: dict[str, Supersede] = {}
ss.setdefault("corr_manual", set())  # 利用者が差し替え先を手で選んだ文書（自動判定で上書きしない）


def _mark_manual(h: str) -> None:
    ss.corr_manual.add(h)


def _reset_auto(h: str) -> None:
    ss.corr_manual.discard(h)
    ss.pop(f"corr_target_{h}", None)
    ss[f"corr_pages_{h}"] = ""  # pop では入力欄に古い値が残るため空文字を代入


if len(docs) >= 2:
    # ---- 自動判定（PDF本文の冒頭・抽出時の標題・備考の「訂正後」から） ----
    detection = {d["id"]: detect_correction(cached_head_text(d["hash"], d["data"]), d.get("titles"), d["records"])
                 for d in docs}
    autos = auto_targets([{"id": d["id"], "org": d["org"], "year": d["year"],
                           "is_correction": detection[d["id"]][0]} for d in docs])
    n_detect = sum(1 for v in detection.values() if v[0])
    _auto_on = ss.get("corr_auto", True)
    n_corr = sum(1 for d in docs if (ss.get(f"corr_target_{d['hash']}") if d["hash"] in ss.corr_manual
                                     else _auto_on and autos.get(d["id"]) and autos[d["id"]].target))
    with st.expander(f"訂正報告書の差し替え（自動判定 {n_detect} 件／差し替え指定 {n_corr} 件）",
                     expanded=n_detect > 0 or n_corr > 0):
        auto_on = st.toggle("訂正報告書を自動判定して差し替え先を設定", value=True, key="corr_auto",
                            help="PDF冒頭の「訂正報告書」「（訂正）」「訂正願」「訂正前／訂正後」等の表示、"
                                 "抽出時に読み取った標題、備考の「訂正後」から判定し、同じ団体・年度の報告書を差し替え先にします")
        st.caption("照合には訂正後の明細を使います。差し替え頁を空欄にすると差し替え先の明細をすべて置き換え、"
                   "「3-5」のように指定するとその頁の明細だけを置き換えます（頁は差し替え先PDFの頁番号）。"
                   "自動の設定は手で変更でき、変更した行は自動判定で上書きしません（「↺ 自動」で戻せます）。")
        for d in docs:
            h = d["hash"]
            others = [o["id"] for o in docs if o["id"] != d["id"]]
            is_corr, reasons = detection[d["id"]]
            auto = autos.get(d["id"])
            manual = h in ss.corr_manual
            if not manual:  # 自動設定（OFFなら差し替えなし）をウィジェット生成前に反映
                ss[f"corr_target_{h}"] = auto.target if auto_on and auto and auto.target else ""
            if ss.get(f"corr_target_{h}") not in ["", None, *others]:
                ss[f"corr_target_{h}"] = ""
            cc = st.columns([2.1, 2.3, 1.5, 1.3])
            cc[0].markdown(f"**{d['id']}** {d['name']}<br><small>{d['org'] or '団体名未入力'}｜{d['year'] or '年度未入力'}</small>",
                           unsafe_allow_html=True)
            tgt = cc[1].selectbox("差し替え先", ["", *others], key=f"corr_target_{h}", label_visibility="collapsed",
                                  on_change=_mark_manual, args=(h,),
                                  format_func=lambda i: "（原本・差し替えなし）" if not i else
                                  f"{i} を差し替え｜{id_to_doc[i]['name']}")
            pg_text = cc[2].text_input("差し替え頁", key=f"corr_pages_{h}", label_visibility="collapsed",
                                       placeholder="差し替え頁（空欄=全体）", disabled=not tgt,
                                       on_change=_mark_manual, args=(h,))
            if manual:
                cc[3].button("↺ 自動", key=f"corr_reset_{h}", on_click=_reset_auto, args=(h,),
                             help="手動の設定を消して自動判定の差し替え先に戻す")
            if is_corr:
                msg = "🔎 訂正報告書と判定（" + "／".join(reasons) + "）"
                if manual:
                    msg += " → 手動設定を優先"
                elif auto:
                    msg += " → " + auto.note
                st.caption(msg)
            elif manual and tgt:
                st.caption("訂正報告書の表示は見つかりませんでしたが、手動で差し替え先が指定されています")
            if tgt:
                try:
                    pages = parse_pages(pg_text)
                except ValueError as e:
                    st.error(f"{d['id']}: {e}")
                    continue
                t = id_to_doc[tgt]
                if pages and pages[1] > t["pages"]:
                    st.error(f"{d['id']}: 差し替え頁 {pages[1]} が {tgt} の頁数（{t['pages']}）を超えています")
                    continue
                if d["org"] and t["org"] and d["org"] != t["org"]:
                    st.warning(f"{d['id']} と差し替え先 {tgt} の団体名が異なります（{d['org']} / {t['org']}）")
                if d["year"] and t["year"] and d["year"] != t["year"]:
                    st.warning(f"{d['id']} と差し替え先 {tgt} の年度が異なります（{d['year']} / {t['year']}）")
                if (not pages and d["records"] is not None and t["records"]
                        and len(d["records"]) < len(t["records"]) / 2):
                    st.warning(f"{d['id']} の明細（{len(d['records'])} 件）が差し替え先 {tgt}（{len(t['records'])} 件）の半分未満です。"
                               "訂正した頁だけの訂正報告書なら、差し替え頁を指定してください（全体差し替えのままだと、"
                               "訂正していない明細が「削除」扱いになります）。")
                corrections[d["id"]] = Supersede(tgt, pages)

# ---------------- 抽出 ----------------
run_targets = st.radio("抽出対象", ["未抽出のみ", "すべて"], horizontal=True)
_planned = [d for d in docs if run_targets == "すべて" or d["records"] is None]
_planned_pages = sum(d["end"] - d["start"] + 1 for d in _planned if d["end"] >= d["start"])
consent = True
if prov.is_local:
    st.caption(f"抽出対象: {len(_planned)} 件・{_planned_pages} ページ。PDFはこのPC内で処理し、外部には送信しません。")
elif _planned:
    _price = getattr(prov.module, "PRICE_PER_PAGE_JPY", None) if model == prov.default_model else None
    st.info(
        f"**送信の確認**：抽出対象 {len(_planned)} 件・計 {_planned_pages} ページの画像を **{prov.label}（{model}）** に送信します。"
        "報告書には個人の寄附者の氏名・住所が含まれることがあります。送信したデータの扱いは各社の規約に従います。"
        + (f"\n\n費用の目安：約 {_planned_pages * _price[0]:,}〜{_planned_pages * _price[1]:,} 円"
           f"（1ページあたり {_price[0]}〜{_price[1]} 円。表の密度で変わります）" if _price else
           "\n\n費用は各社の料金表で確認してください。")
    )
    consent = st.checkbox(f"上記の内容で {prov.label} に送信する", key=f"consent_{provider_key}")
if st.button("明細を抽出（ローカルOCR）" if prov.is_local else "AIで明細を抽出", type="primary",
                disabled=not consent):
    targets = [d for d in docs if run_targets == "すべて" or d["records"] is None]
    if not api_key and not prov.key_optional:
        st.error(f"{prov.label} のAPIキーを入力してください。")
    elif not targets:
        st.info("未抽出の報告書はありません。")
    else:
        msgs, failed = [], False
        for d in targets:
            bar = st.progress(0.0, text=f"{d['id']} {d['name']}: 準備中…")

            def cb(done, total, first, last, _bar=bar, _d=d):
                if done >= total:
                    _bar.progress(1.0, text=f"{_d['id']} {_d['name']}: 完了（{total}チャンク）")
                else:
                    _bar.progress(done / max(total, 1), text=f"{_d['id']} {_d['name']}: チャンク "
                                  f"{done + 1}/{total}（{first}〜{last}ページ）を処理中…")

            try:
                d["records"] = extract_records(
                    provider=provider_key, api_key=api_key, pdf_bytes=d["data"], file_name=d["name"],
                    doc_label=d["id"], start_page=d["start"], end_page=d["end"], chunk_size=chunk_size,
                    model=model, on_progress=cb, options=provider_options, meta=(meta := {}),
                )
                d["titles"] = meta.get("titles", [])
                if not d["year"]:  # 年度が空なら明細の日付の最頻年を入れる
                    years = Counter(r.date[:4] for r in d["records"] if len(r.date) >= 4)
                    if years:
                        d["year"] = years.most_common(1)[0][0]
                        ss.setdefault("year_pending", {})[d["hash"]] = d["year"]  # 次の描画で入力欄へ
                msgs.append(f"{d['id']} {d['name']}: {len(d['records'])} 件抽出しました（{prov.label} / {model}）。")
            except ExtractionError as e:
                st.error(str(e))
                failed = True
                break
        ss.last_selected_id = None
        if msgs and not failed:
            ss["extract_msgs"] = msgs
            st.rerun()  # 表の「抽出」列を更新するため再描画
for _msg in ss.pop("extract_msgs", []):
    st.success(_msg)

# ---------------- 照合 ----------------
ready_docs = [d for d in docs if d["records"] is not None and d["org"]]
ready_orgs = list(dict.fromkeys(d["org"] for d in ready_docs))
pending = [d for d in docs if d["records"] is None or not d["org"]]
if pending:
    st.caption("照合から外れている報告書: " + "、".join(
        f"{d['id']}（{'団体名未入力' if not d['org'] else '未抽出'}）" for d in pending))
if len(ready_orgs) < 2:
    st.info("団体名が入力され抽出済みの報告書が、2団体以上そろうと照合結果が表示されます。")
    st.stop()

effective, superseded, corr_warnings = apply_corrections({d["id"]: d["records"] for d in ready_docs}, corrections)
for w in corr_warnings:
    st.warning("訂正の差し替え: " + w)
corr_docs = set(superseded)  # 実際に反映された訂正報告書
records_by_org = {o: [r for d in ready_docs if d["org"] == o for r in effective[d["id"]]] for o in ready_orgs}
org_specs = {o: "、".join([o] + ([ss.aliases[o]] if ss.aliases.get(o) else [])) for o in ready_orgs}
params = MatchParams(
    date_tolerance_days=tol, min_score=float(min_score), prefilter_threshold=route_th,
    aggregate=aggregate, aggregate_name_threshold=agg_th,
)
# 抽出結果・団体設定・条件が同じなら、行選択などの再描画で突合を再計算しない（直近1件だけ保持）
_match_key = (tuple((d["hash"], id(d["records"]), d["org"]) for d in ready_docs), tuple(sorted(corrections.items())),
              tuple(sorted(org_specs.items())), tuple(sorted(vars(params).items())))
if ss.get("match_cache", (None,))[0] != _match_key:
    ss["match_cache"] = (_match_key, *run_project_matching(records_by_org, org_specs, params))
_, results, info = ss["match_cache"]

st.header("2. 照合結果")
summary = summarize(results)
_side_label = {"未マッチ（Aのみ）": "未マッチ（支出側のみ）", "未マッチ（Bのみ）": "未マッチ（収入側のみ）"}
for c, (k, v) in zip(st.columns(len(summary)), summary.items()):
    c.metric(_side_label.get(k, k), v)
st.caption(f"{len(ready_orgs)} 団体・{len(ready_docs)} 報告書 ／ 照合した組合せ {len(info['pairs'])} 件"
           + (f" ／ 訂正報告書 {len(corr_docs)} 件を反映（差し替えで外れた明細 "
              f"{sum(len(v) for v in superseded.values())} 件）" if corr_docs else ""))
if info["pairs"]:
    st.dataframe(pd.DataFrame(info["pairs"]), hide_index=True, width="stretch")

fcol1, fcol2 = st.columns([1, 1])
all_status = [STATUS_UNMATCHED, STATUS_AGGREGATE, STATUS_REVIEW, STATUS_MATCH]
status_filter = fcol1.multiselect("ステータスで絞り込み", all_status, default=all_status)
pair_names = [p["組合せ"] for p in info["pairs"]]
pair_filter = fcol2.multiselect("組合せで絞り込み", pair_names, default=pair_names)

rows = []
for idx, m in enumerate(results):
    if m.status in status_filter and m.pair in pair_filter:
        d = m.to_flat_dict()
        d["A_note"] = mask_note(d["A_note"] or "", d["A_counterparty"] or "", addr_mode) if m.left else None
        d["B_note"] = mask_note(d["B_note"] or "", d["B_counterparty"] or "", addr_mode) if m.right else None
        for k in ("A_counterparty", "B_counterparty"):
            if d[k]:
                d[k] = mask_cp(d[k])
        if addr_mode != "off":
            d["reason"] = mask_addresses(d["reason"])
        d["id"] = idx
        d["corrected"] = "／".join(f"{lbl}:{r.doc_label}" for lbl, r in (("支出", m.left), ("収入", m.right))
                                  if r and r.doc_label in corr_docs)
        rows.append(d)
df = pd.DataFrame(rows)

col_labels = {
    "pair": "組合せ", "status": "ステータス", "group_id": "合算G", "score": "スコア",
    "A_file_name": "支出側ファイル", "A_page_number": "支出側頁", "A_date": "支出日", "A_counterparty": "支出先",
    "A_amount_yen": "支出額", "B_file_name": "収入側ファイル", "B_page_number": "収入側頁", "B_date": "収入日",
    "B_counterparty": "収入元", "B_amount_yen": "収入額", "corrected": "訂正後明細", "reason": "判定根拠",
}
selected: int | None = None
if df.empty:
    st.info("該当する行がありません。")
else:
    table_key = "tbl_" + str(abs(hash((tuple(status_filter), tuple(pair_filter), len(df)))))
    event = st.dataframe(
        df[list(col_labels)].rename(columns=col_labels),
        on_select="rerun", selection_mode="single-row", hide_index=True, width="stretch", key=table_key,
        column_config={"支出額": st.column_config.NumberColumn(format="%d"),
                       "収入額": st.column_config.NumberColumn(format="%d")},
    )
    sel_rows = event.selection.rows if event and event.selection else []
    if sel_rows:
        selected = int(df.iloc[sel_rows[0]]["id"])
    csv_df = df.drop(columns=["id"]).rename(columns=lambda c: col_labels.get(c, c))
    st.download_button("照合結果をCSVでダウンロード", data=csv_df.to_csv(index=False).encode("utf-8-sig"),
                       file_name="match_results.csv", mime="text/csv")

org_of_doc = {d["id"]: d["org"] for d in docs}
year_of_doc = {d["id"]: d["year"] for d in docs}
if corr_docs:
    with st.expander(f"訂正による変更点（訂正報告書 {len(corr_docs)} 件）"):
        st.caption("差し替えで外れた明細（訂正前）と訂正報告書の明細（訂正後）を突き合わせた結果です。"
                   "削除・金額変更の明細は、照合結果と合わせて原本で確認してください。")
        diff_rows = []
        for c in sorted(corr_docs):
            s_ = corrections[c]
            for x in diff_records(superseded[c], effective[c]):
                b, a = x["before"], x["after"]
                diff_rows.append({
                    "訂正報告書": c, "差し替え先": s_.target + (f" p.{s_.pages[0]}-{s_.pages[1]}" if s_.pages else " 全体"),
                    "変更": x["kind"], "区分": "支出" if (b or a).side == "expense" else "収入",
                    "相手先": mask_cp((a or b).counterparty),
                    "訂正前 日付": b.date if b else "", "訂正前 金額": b.amount_yen if b else None,
                    "訂正前 頁": b.page_number if b else None,
                    "訂正後 日付": a.date if a else "", "訂正後 金額": a.amount_yen if a else None,
                    "訂正後 頁": a.page_number if a else None,
                })
        ddf = pd.DataFrame(diff_rows)
        show_same = st.toggle("変更なしの明細も表示", value=False)
        if not show_same and not ddf.empty:
            ddf = ddf[ddf["変更"] != "変更なし"]
        if ddf.empty:
            st.info("変更のある明細はありません。")
        else:
            st.dataframe(ddf, hide_index=True, width="stretch")
            st.download_button("変更点をCSVでダウンロード", data=ddf.to_csv(index=False).encode("utf-8-sig"),
                               file_name="correction_diff.csv", mime="text/csv")

oos = info["out_of_scope"]
with st.expander(f"照合対象外の明細（どの団体にも該当しない相手先）：{len(oos)} 件"):
    st.caption("投入した団体以外との取引です。団体との取引なのに入っている場合は、「団体の別名」を登録するか"
               "「団体への振り分け 類似度下限」を下げてください。")
    if oos:
        st.dataframe(pd.DataFrame([{
            "団体": o, "文書": r.doc_label, "年度": year_of_doc.get(r.doc_label, ""), "頁": r.page_number,
            "区分": "支出" if r.side == "expense" else "収入", "日付": r.date, "相手先": mask_cp(r.counterparty),
            "金額": r.amount_yen,
        } for o, r in oos]), hide_index=True, width="stretch")
with st.expander("抽出済み生データ（全報告書）"):
    st.dataframe(pd.DataFrame([{"団体": d["org"], "年度": d["year"],
                                **r.model_dump(), "counterparty": mask_cp(r.counterparty),
                                "note": mask_note(r.note, r.counterparty, addr_mode)}
                               for d in ready_docs for r in d["records"]]), width="stretch")

# ---------------- 左右並列ビューア ----------------
st.header("3. 原本確認ビューア")
if selected is None:
    st.info("照合結果の行を選択すると、支出側（左）と収入側（右）の該当ページが表示されます。")
    st.stop()

m = results[selected]
x_org, _, y_org = m.pair.partition(" → ")


def default_doc(rec, org: str) -> str | None:
    if rec and rec.doc_label in id_to_doc:
        return id_to_doc[rec.doc_label]["hash"]
    return next((d["hash"] for d in docs if d["org"] == org), None)


sel_key = repr((m.pair, m.left, m.right))
if ss.last_selected_id != sel_key:  # 行選択が変わったら表示文書・ページを明細に合わせる
    ss.last_selected_id = sel_key
    for side, rec, org in (("L", m.left, x_org), ("R", m.right, y_org)):
        ss[f"view_doc_{side}"] = default_doc(rec, org)
        ss[f"view_page_{side}"] = rec.page_number if rec else 1

st.markdown(f"**{m.pair}**　**{m.status}**　スコア {m.score:.1f}　— {m.reason}")
if m.group_id:
    with st.expander(f"合算グループ {m.group_id} の全明細（支出 {len(m.group_left)}件 ⇄ 収入 {len(m.group_right)}件）",
                     expanded=True):
        st.dataframe(pd.DataFrame(
            [{"側": side, "文書": r.doc_label, "頁": r.page_number,
              "日付": r.date, "相手先": mask_cp(r.counterparty), "金額": r.amount_yen}
             for side, grp in (("支出", m.group_left), ("収入", m.group_right)) for r in grp]
        ), hide_index=True, width="stretch")
        st.caption("文書・頁は各ビューアの選択欄や「◀前／次▶」で切り替えて確認してください。")


def shift_page(side: str, delta: int, n: int) -> None:
    ss[f"view_page_{side}"] = min(max(ss[f"view_page_{side}"] + delta, 1), n)


hashes = [d["hash"] for d in docs]
vcols = st.columns(2)
for (side, rec, org, heading), col in zip((("L", m.left, x_org, "支出側"), ("R", m.right, y_org, "収入側")), vcols):
    with col:
        st.subheader(f"{heading}：{org}")
        if rec:
            st.markdown(
                f"- 文書: **{rec.doc_label}**（{year_of_doc.get(rec.doc_label, '')}） ／ 頁: **{rec.page_number}** ／ "
                f"様式: {rec.form_category}\n"
                f"- 日付: {rec.date or '（空）'} ／ 相手先: {rec.counterparty}\n"
                f"- 金額: **{rec.amount_yen:,} 円**\n"
                f"- 備考: {rec.note or '—'}\n"
                f"- AI読み取り注意点: {rec.uncertain_note or '—'}"
            )
        else:
            st.markdown("_対応する明細はありません（この団体の報告書の任意のページを確認できます）_")
        if ss[f"view_doc_{side}"] not in hashes:
            ss[f"view_doc_{side}"] = hashes[0]
        st.selectbox("表示する報告書", hashes, key=f"view_doc_{side}",
                     format_func=lambda h: doc_title(ss.docs[h]), label_visibility="collapsed")
        d = ss.docs[ss[f"view_doc_{side}"]]
        n = d["pages"]
        ss[f"view_page_{side}"] = min(max(int(ss[f"view_page_{side}"]), 1), n)
        n1, n2, n3 = st.columns([1, 2, 1])
        n1.button("◀ 前", key=f"prev_{side}", on_click=shift_page, args=(side, -1, n), width="stretch")
        n2.number_input("表示ページ", 1, n, key=f"view_page_{side}", label_visibility="collapsed")
        n3.button("次 ▶", key=f"next_{side}", on_click=shift_page, args=(side, 1, n), width="stretch")
        page = int(ss[f"view_page_{side}"])
        st.image(cached_png(d["hash"], page, dpi, d["data"]), caption=f"{d['name']} p.{page} / {n}",
                 width="stretch")
