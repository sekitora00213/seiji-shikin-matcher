"""ローカル突合・スコアリング（AI呼び出しなし）。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from difflib import SequenceMatcher
from typing import Optional

from models import (
    STATUS_AGGREGATE,
    STATUS_MATCH,
    STATUS_REVIEW,
    STATUS_UNMATCHED,
    UNREADABLE,
    MatchResult,
    TransactionRecord,
)

MATCH_THRESHOLD = 80.0  # 一致候補とみなすスコア

# スコア配分（合計100）：金額一致の基礎点＋日付＋名称
W_AMOUNT, W_DATE, W_NAME = 40.0, 30.0, 30.0
NEUTRAL = 0.5  # 情報欠損時の中立値

# 表記ゆれの正規化（NFKC・小文字化後に適用）
_REPLACEMENTS: list[tuple[str, str]] = [
    (r"株式会社|\(株\)|㈱", "株"),
    (r"有限会社|\(有\)|㈲", "有"),
    (r"合同会社|\(同\)", "同"),
    (r"一般社団法人|\(一社\)", "一社"),
    (r"公益社団法人|\(公社\)", "公社"),
    (r"一般財団法人|\(一財\)", "一財"),
    (r"労働組合総連合会", "労組総連"),
    (r"労働組合", "労組"),
    (r"協同組合", "協組"),
    (r"連合会", "連"),
    (r"政治団体", ""),
]
_STRIP = re.compile(r"[\s\u3000・･、。,.\-‐－―ー〜~\"'“”‘’「」『』()（）\[\]【】<>＜＞/／:：;；!?！？]")


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").lower()
    for pat, rep in _REPLACEMENTS:
        s = re.sub(pat, rep, s)
    s = _STRIP.sub("", s)
    return s


ALIAS_SEP = re.compile(r"[、,，/／|｜\n]")


def split_aliases(spec: str) -> list[str]:
    """「正式名、略称、別表記」→ 名前のリスト（区切り：、 , / | 改行）。"""
    return [n.strip() for n in ALIAS_SEP.split(spec or "") if n.strip()]


ORG_MAX_DIFF_CHARS = 4  # これより多く文字が違う団体名は別団体とみなす
ORG_DIFFERENT_CAP = 0.5  # 別団体とみなしたときの類似度の上限（prefilter_threshold 未満）


def _org_name_similarity(name: str, org: str) -> float:
    """団体名どうしの類似度。

    「国民民主党…第15総支部」と「…第18総支部」のように共通部分が長い別団体は、
    文字列の類似度だけだと高く出る。包含関係にない名前で、番号が違うか、
    違う文字が ORG_MAX_DIFF_CHARS より多ければ別団体として上限をかける。
    表記ゆれ（参院/参議院、全角数字、空白）は数文字の差なのでそのまま通る。
    """
    s = name_similarity(name, org)
    a, b = normalize_name(name), normalize_name(org)
    if s >= 1.0 or not a or not b or a in b or b in a:
        return s
    same = sum(m.size for m in SequenceMatcher(None, a, b).get_matching_blocks())
    if re.findall(r"\d+", a) != re.findall(r"\d+", b) or (len(a) - same) + (len(b) - same) > ORG_MAX_DIFF_CHARS:
        return min(s, ORG_DIFFERENT_CAP)
    return s


def org_similarity(name: str, org_spec: str) -> float:
    """相手先名と団体（別名込み）の類似度の最大値。"""
    return max((_org_name_similarity(name, n) for n in split_aliases(org_spec)), default=0.0)


def name_similarity(a: str, b: str) -> float:
    """0.0〜1.0。片方が空なら 0。包含関係は高めに評価。"""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb or UNREADABLE in (a or "") or UNREADABLE in (b or ""):
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    if (na in nb or nb in na) and min(len(na), len(nb)) >= 3:
        ratio = max(ratio, 0.9)
    return ratio


def _parse_date(s: str) -> Optional[date]:
    try:
        return date.fromisoformat((s or "").strip())
    except ValueError:
        return None


@dataclass
class MatchParams:
    direction: str = "A_expense_B_income"  # or "A_income_B_expense"
    date_tolerance_days: int = 45
    min_score: float = 50.0
    org_name_a: str = ""
    org_name_b: str = ""
    prefilter: bool = False
    prefilter_threshold: float = 0.6  # 0.0〜1.0
    aggregate: bool = True  # 第2段階：分割支払いの合算突合
    aggregate_name_threshold: float = 0.6  # 合算時の名称類似度下限（団体名入力時のみ有効）
    aggregate_max_items: int = 12  # 組合せ探索に使う1相手先あたりの最大件数


@dataclass
class _Cand:
    i: int
    j: int
    score: float
    day_diff: Optional[int]
    reason: str
    review_flags: list[str]


def _amount_ok(r: TransactionRecord) -> bool:
    return r.amount_yen > 0


def _record_flags(r: TransactionRecord) -> list[str]:
    flags = []
    if r.uncertain_note:
        flags.append(f"{r.doc_label}注意:{r.uncertain_note}")
    if any(k in r.note for k in ("取消", "訂正", "二重線")):
        flags.append(f"{r.doc_label}備考:{r.note}")
    return flags


def run_matching(
    records_a: list[TransactionRecord],
    records_b: list[TransactionRecord],
    params: MatchParams,
) -> tuple[list[MatchResult], dict]:
    """突合を実行し (結果一覧, 付帯情報) を返す。"""
    side_a, side_b = (
        ("expense", "income") if params.direction == "A_expense_B_income" else ("income", "expense")
    )
    a_list = [r for r in records_a if r.side == side_a]
    b_list = [r for r in records_b if r.side == side_b]

    # クロス照合：A明細の相手先 ⇔ Bの団体名、B明細の相手先 ⇔ Aの団体名
    org_a, org_b = params.org_name_a.strip(), params.org_name_b.strip()
    sim_a = [org_similarity(r.counterparty, org_b) if org_b else None for r in a_list]
    sim_b = [org_similarity(r.counterparty, org_a) if org_a else None for r in b_list]

    excluded = 0
    if params.prefilter:
        if org_b:
            keep = [k for k, s in enumerate(sim_a) if s is not None and s >= params.prefilter_threshold]
            excluded += len(a_list) - len(keep)
            a_list, sim_a = [a_list[k] for k in keep], [sim_a[k] for k in keep]
        if org_a:
            keep = [k for k, s in enumerate(sim_b) if s is not None and s >= params.prefilter_threshold]
            excluded += len(b_list) - len(keep)
            b_list, sim_b = [b_list[k] for k in keep], [sim_b[k] for k in keep]

    tol = max(0, int(params.date_tolerance_days))
    cands: list[_Cand] = []
    for i, a in enumerate(a_list):
        if not _amount_ok(a):
            continue
        da = _parse_date(a.date)
        for j, b in enumerate(b_list):
            if a.amount_yen != b.amount_yen:
                continue
            db = _parse_date(b.date)
            flags: list[str] = []
            reasons = [f"金額一致({a.amount_yen:,}円)"]

            # 日付
            if da and db:
                diff = abs((da - db).days)
                if diff > tol:
                    continue
                date_score = 1.0 if tol == 0 else 1.0 - diff / tol * 0.8  # 許容端でも0.2残す
                if diff == 0:
                    date_score = 1.0
                reasons.append(f"日付差{diff}日")
            else:
                diff = None
                date_score = NEUTRAL
                flags.append("日付欠損")
                reasons.append("日付欠損")

            # 名称（クロス照合）
            sims = [s for s in (sim_a[i], sim_b[j]) if s is not None]
            if sims:
                name_score = sum(sims) / len(sims)
                parts = []
                if sim_a[i] is not None:
                    parts.append(f"A相手先↔B団体名 {sim_a[i]:.2f}")
                if sim_b[j] is not None:
                    parts.append(f"B相手先↔A団体名 {sim_b[j]:.2f}")
                reasons.append("名称類似度 " + " / ".join(parts))
                if len(sims) < 2:
                    flags.append("団体名片側未入力")
            else:
                name_score = NEUTRAL
                flags.append("団体名未入力")
                reasons.append("団体名照合なし")

            score = W_AMOUNT + W_DATE * date_score + W_NAME * name_score
            flags += _record_flags(a) + _record_flags(b)
            cands.append(_Cand(i, j, score, diff, " / ".join(reasons), flags))

    # 1対1 貪欲マッチング（スコア降順→日付差昇順）
    cands.sort(key=lambda c: (-c.score, c.day_diff if c.day_diff is not None else 10**6))
    used_a: set[int] = set()
    used_b: set[int] = set()
    results: list[MatchResult] = []
    for c in cands:
        if c.score < params.min_score:
            break
        if c.i in used_a or c.j in used_b:
            continue
        used_a.add(c.i)
        used_b.add(c.j)
        structural = [f for f in c.review_flags if f in ("日付欠損", "団体名未入力", "団体名片側未入力")]
        is_match = c.score >= MATCH_THRESHOLD and not structural
        status = STATUS_MATCH if is_match else STATUS_REVIEW
        reason = c.reason
        if not is_match and c.score < MATCH_THRESHOLD:
            reason += f" / スコア{MATCH_THRESHOLD:.0f}未満"
        notes = [f for f in c.review_flags if f not in structural]
        if notes:
            reason += " / 注意: " + "; ".join(notes)
        results.append(MatchResult(status, c.score, reason, a_list[c.i], b_list[c.j]))

    def unmatched_reason(r: TransactionRecord, sim: Optional[float]) -> str:
        rs = []
        if r.amount_yen == 0:
            rs.append("金額0円または判読不明")
        elif UNREADABLE in r.counterparty or UNREADABLE in r.date:
            rs.append("判読不明項目あり")
        rs.append("対応する相手明細なし")
        if sim is not None:
            rs.append(f"名称類似度 {sim:.2f}")
        rs += _record_flags(r)
        return " / ".join(rs)

    # ---- 第2段階：分割支払い等の合算突合（1対1で残った明細のみ） ----
    n_groups = 0
    if params.aggregate:
        groups = _aggregate_stage(a_list, b_list, used_a, used_b, sim_a, sim_b, params)
        for g_no, g in enumerate(groups, start=1):
            gid = f"G{g_no}"
            ga = [a_list[i] for i in g.a_idx]
            gb = [b_list[j] for j in g.b_idx]
            used_a.update(g.a_idx)
            used_b.update(g.b_idx)
            reason = (f"合算 {gid}: A {len(ga)}件 計{sum(r.amount_yen for r in ga):,}円 ⇄ "
                      f"B {len(gb)}件 計{sum(r.amount_yen for r in gb):,}円 / {g.reason}")
            for k in range(max(len(ga), len(gb))):
                results.append(MatchResult(
                    STATUS_AGGREGATE, g.score, reason,
                    ga[k] if k < len(ga) else None, gb[k] if k < len(gb) else None,
                    group_id=gid, group_left=ga, group_right=gb,
                ))
        n_groups = len(groups)

    for i, a in enumerate(a_list):
        if i not in used_a:
            results.append(MatchResult(STATUS_UNMATCHED, 0.0, unmatched_reason(a, sim_a[i]), a, None))
    for j, b in enumerate(b_list):
        if j not in used_b:
            results.append(MatchResult(STATUS_UNMATCHED, 0.0, unmatched_reason(b, sim_b[j]), None, b))

    order = {STATUS_UNMATCHED: 0, STATUS_AGGREGATE: 1, STATUS_REVIEW: 2, STATUS_MATCH: 3}
    results.sort(key=lambda m: (order[m.status], -m.score, int((m.group_id or "G0")[1:])))

    info = {
        "a_considered": len(a_list),
        "b_considered": len(b_list),
        "excluded_by_prefilter": excluded,
        "aggregate_groups": n_groups,
        "aggregate_skipped_no_org": params.aggregate and not (org_a or org_b),
        "side_a": side_a,
        "side_b": side_b,
    }
    return results, info


# ---------------- 合算突合 ----------------
@dataclass
class _Group:
    a_idx: list[int]
    b_idx: list[int]
    score: float
    reason: str
    kind_rank: int  # 0: 相手先単位の全件合算(N:M) / 1: 一部の組合せ(N:1・1:N)


def _cluster(indices: list[int], recs: list[TransactionRecord], threshold: float = 0.85) -> list[list[int]]:
    """同一相手先（表記ゆれ込み）ごとに明細をまとめる。"""
    clusters: list[tuple[str, list[int]]] = []
    for i in indices:
        name = recs[i].counterparty
        for rep, members in clusters:
            if name_similarity(name, rep) >= threshold:
                members.append(i)
                break
        else:
            clusters.append((name, [i]))
    return [m for _, m in clusters]


def _dates_score(recs: list[TransactionRecord], tol: int) -> tuple[Optional[float], str]:
    """全明細の日付が「1年＋許容日数」の幅に収まるか。(点数 or None=不成立, 説明)"""
    ds = [_parse_date(r.date) for r in recs]
    present = [d for d in ds if d]
    if present:
        span = (max(present) - min(present)).days
        if span > 365 + tol:
            return None, ""
        desc = f"期間 {min(present)}〜{max(present)}"
    else:
        desc = ""
    if len(present) < len(ds):
        return NEUTRAL, (desc + " / " if desc else "") + "日付欠損あり"
    return 1.0, desc


def _subset_index(items: list[int], recs: list[TransactionRecord], max_items: int) -> dict[int, list[int]]:
    """items（日付順に最大 max_items 件）の2件以上の組合せについて {合計額: 最小件数の組合せ}。"""
    from itertools import combinations

    pool = sorted(items, key=lambda i: (recs[i].date or "9999", i))[:max_items]
    index: dict[int, list[int]] = {}
    for size in range(2, len(pool) + 1):
        for combo in combinations(pool, size):
            index.setdefault(sum(recs[i].amount_yen for i in combo), list(combo))
    return index


def _aggregate_stage(a_list, b_list, used_a, used_b, sim_a, sim_b, params: MatchParams) -> list[_Group]:
    tol = max(0, int(params.date_tolerance_days))
    th = params.aggregate_name_threshold
    # 団体名が1つも無いと全相手先×全相手先の組合せになり、偶然の一致と計算量が爆発するため行わない
    if not (params.org_name_a.strip() or params.org_name_b.strip()):
        return []

    def eligible(r: TransactionRecord, s: Optional[float]) -> bool:
        # 団体名が入力されている側は、相手先名が相手団体に似ている明細だけを対象にする
        return r.amount_yen > 0 and UNREADABLE not in r.counterparty and (s is None or s >= th)

    free_a = {i for i in range(len(a_list)) if i not in used_a and eligible(a_list[i], sim_a[i])}
    free_b = {j for j in range(len(b_list)) if j not in used_b and eligible(b_list[j], sim_b[j])}
    groups: list[_Group] = []

    def name_part(ai: list[int], bj: list[int]) -> tuple[Optional[float], str]:
        sims = [sim_a[i] for i in ai if sim_a[i] is not None] + [sim_b[j] for j in bj if sim_b[j] is not None]
        if not sims:
            return NEUTRAL, "団体名照合なし"
        s = sum(sims) / len(sims)
        if s < params.aggregate_name_threshold:
            return None, ""
        return s, f"名称類似度(平均) {s:.2f}"

    def make(ai: list[int], bj: list[int], kind_rank: int) -> Optional[_Group]:
        ds, dtxt = _dates_score([a_list[i] for i in ai] + [b_list[j] for j in bj], tol)
        if ds is None:
            return None
        ns, ntxt = name_part(ai, bj)
        if ns is None:
            return None
        score = W_AMOUNT + W_DATE * ds + W_NAME * ns
        if score < params.min_score:
            return None
        notes = [t for t in (dtxt, ntxt) if t]
        for r in [a_list[i] for i in ai] + [b_list[j] for j in bj]:
            notes += _record_flags(r)
        notes = list(dict.fromkeys(notes))  # 同じ注意書きの重複を除く
        return _Group(sorted(ai), sorted(bj), score, " / ".join(notes), kind_rank)

    mx = params.aggregate_max_items
    while True:
        best: Optional[_Group] = None
        clusters_a = [(c, _subset_index(c, a_list, mx)) for c in _cluster(sorted(free_a), a_list)]
        clusters_b = [(c, _subset_index(c, b_list, mx)) for c in _cluster(sorted(free_b), b_list)]
        for ca, idx_a in clusters_a:
            for cb, idx_b in clusters_b:
                cands: list[Optional[_Group]] = []
                # N:M 相手先単位の全件合算
                if (len(ca) > 1 or len(cb) > 1) and \
                        sum(a_list[i].amount_yen for i in ca) == sum(b_list[j].amount_yen for j in cb):
                    cands.append(make(ca, cb, 0))
                # N:1 A側の一部の合計 = B側1件
                for j in cb:
                    sub = idx_a.get(b_list[j].amount_yen)
                    if sub:
                        cands.append(make(sub, [j], 1))
                # 1:N A側1件 = B側の一部の合計
                for i in ca:
                    sub = idx_b.get(a_list[i].amount_yen)
                    if sub:
                        cands.append(make([i], sub, 1))
                for c in cands:
                    if c and (best is None or (c.score, -c.kind_rank) > (best.score, -best.kind_rank)):
                        best = c
        if best is None:
            return groups
        groups.append(best)
        free_a.difference_update(best.a_idx)
        free_b.difference_update(best.b_idx)


def summarize(results: list[MatchResult]) -> dict[str, int]:
    return {
        "未マッチ（Aのみ）": sum(1 for m in results if m.status == STATUS_UNMATCHED and m.left and not m.right),
        "未マッチ（Bのみ）": sum(1 for m in results if m.status == STATUS_UNMATCHED and m.right and not m.left),
        "要確認（仮マッチ）": sum(1 for m in results if m.status == STATUS_REVIEW),
        "合算マッチ（グループ）": len({m.group_id for m in results if m.status == STATUS_AGGREGATE}),
        "一致候補": sum(1 for m in results if m.status == STATUS_MATCH),
    }


# ---------------- 複数団体・複数年度の一括照合 ----------------
def run_project_matching(
    records_by_org: dict[str, list[TransactionRecord]],
    org_specs: dict[str, str],
    params: MatchParams,
) -> tuple[list[MatchResult], dict]:
    """団体の全ての組合せ（X の支出 ⇄ Y の収入）を照合する。

    records_by_org: 団体キー → その団体の報告書（複数年度可）から抽出した明細
    org_specs:      団体キー → 「正式名、別名…」
    各明細は、相手先名が最も似ている「自団体以外の団体」（類似度 params.prefilter_threshold 以上）の
    組合せに1回だけ振り分ける。どの団体にも該当しない明細は対象外（info["out_of_scope"]）。
    年度をまたぐ計上ズレは、同じ団体の複数年度分をまとめて照合することで拾う。
    """
    th = params.prefilter_threshold
    orgs = list(org_specs)
    pair_a: dict[tuple[str, str], list[TransactionRecord]] = {}
    pair_b: dict[tuple[str, str], list[TransactionRecord]] = {}
    out_of_scope: list[tuple[str, TransactionRecord]] = []

    for org in orgs:
        for r in records_by_org.get(org, []):
            best, best_s = None, 0.0
            for other in orgs:
                if other == org:
                    continue
                s = org_similarity(r.counterparty, org_specs[other])
                if s > best_s:
                    best, best_s = other, s
            if best is None or best_s < th:
                out_of_scope.append((org, r))
            elif r.side == "expense":
                pair_a.setdefault((org, best), []).append(r)  # org が best に支払った
            else:
                pair_b.setdefault((best, org), []).append(r)  # org が best から受け取った

    results: list[MatchResult] = []
    pairs_info: list[dict] = []
    for k, (x, y) in enumerate(p for p in ((x, y) for x in orgs for y in orgs if x != y)
                               if p in pair_a or p in pair_b):
        p = replace(params, direction="A_expense_B_income", prefilter=False,
                    org_name_a=org_specs[x], org_name_b=org_specs[y])
        res, inf = run_matching(pair_a.get((x, y), []), pair_b.get((x, y), []), p)
        label = f"{split_aliases(org_specs[x])[0]} → {split_aliases(org_specs[y])[0]}"
        for m in res:
            m.pair = label
            if m.group_id:
                m.group_id = f"P{k + 1}-{m.group_id}"
        results += res
        sm = summarize(res)
        sm["未マッチ（支出側のみ）"] = sm.pop("未マッチ（Aのみ）")
        sm["未マッチ（収入側のみ）"] = sm.pop("未マッチ（Bのみ）")
        pairs_info.append({"組合せ": label, "支出側明細": inf["a_considered"],
                           "収入側明細": inf["b_considered"], **sm})

    order = {STATUS_UNMATCHED: 0, STATUS_AGGREGATE: 1, STATUS_REVIEW: 2, STATUS_MATCH: 3}
    results.sort(key=lambda m: (order[m.status], -m.score, m.pair, m.group_id or ""))
    return results, {"pairs": pairs_info, "out_of_scope": out_of_scope}
