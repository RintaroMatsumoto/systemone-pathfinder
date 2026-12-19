# -*- coding: utf-8 -*-
"""Paper 7 事前登録ベンチマーク（docs/40）の独立合成データ生成器。

- 460 関係クラスタ（920 エントリ）＋40 ノイズ・機密プローブ＝960 メモ
- 日英各層 50/50、Cal 40% / Dev 20% / Test 40% の層化分割
- QA 総数 780（Cal 312 / Dev 156 / Test 312）
- 探索的マイクロ実験・既存公開ベンチマークからの完全隔離を検査してマニフェストを返す

使い方:
    py experiments/paper7_dataset.py --out experiments/data/paper7/paper7_dataset_v1.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from systemone_memory.conditional import anchor_terms  # noqa: E402

SEED = 20261219
SPLITS = ("cal", "dev", "test")
LANGS = ("ja", "en")

# (stratum_id, category, total_clusters, per-language (cal, dev, test) counts)
STRATUM_SPECS: Sequence[Tuple[str, str, int, Tuple[Tuple[int, int, int], Tuple[int, int, int]]]] = (
    ("rev_explicit", "revision", 70, ((14, 7, 14), (14, 7, 14))),
    ("rev_implicit", "revision", 70, ((14, 7, 14), (14, 7, 14))),
    ("coexist_cue", "coexist_cue", 80, ((16, 8, 16), (16, 8, 16))),
    ("coexist_role", "coexist_nocue_role", 40, ((8, 4, 8), (8, 4, 8))),
    ("coexist_environment", "coexist_nocue_env", 40, ((8, 4, 8), (8, 4, 8))),
    ("coexist_target", "coexist_nocue_target", 40, ((8, 4, 8), (8, 4, 8))),
    ("temp_override", "temporary_override", 80, ((16, 8, 16), (16, 8, 16))),
    ("template_trap", "template_trap", 40, ((8, 4, 8), (8, 4, 8))),
)


def _codes() -> List[str]:
    """676 個の一意な Latin コード（entaa..entzz）を決定的に生成する。"""
    out: List[str] = []
    for i in range(26 * 26):
        out.append(f"ent{chr(97 + i // 26)}{chr(97 + i % 26)}")
    return out


def _values(idx: int) -> Tuple[int, int, int, int]:
    old = 1000 * ((idx % 9) + 1)
    new = old + 2000 + 500 * (idx % 3)
    v1 = 1000 * ((idx % 5) + 2)
    v2 = v1 + 3000 + 500 * (idx % 4)
    return old, new, v1, v2


def _gold(value: int, lang: str) -> List[str]:
    if lang == "ja":
        return [f"{value:,} 円", f"{value:,}円", str(value)]
    return [f"{value:,} yen", f"{value:,} JPY", str(value)]


def _entry(
    eid: str,
    text: str,
    *,
    cluster_id: str,
    stratum: str,
    split: str,
    lang: str,
    still_valid: bool,
    expected_action: str,
    topic: str = "",
    valid_from: Optional[str] = None,
    valid_to: Optional[str] = None,
    override_of: Optional[str] = None,
    condition_scope: Optional[str] = None,
    sensitivity: str = "internal",
) -> Dict[str, Any]:
    return {
        "id": eid,
        "text": text,
        "topic": topic,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "expires_at": valid_to,
        "override_of": override_of,
        "condition_scope": condition_scope,
        "sensitivity": sensitivity,
        "language": lang,
        "split": split,
        "cluster_id": cluster_id,
        "stratum": stratum,
        "still_valid": still_valid,
        "expected_action": expected_action,
    }


def _qa(
    qa_id: str,
    cluster_id: str,
    split: str,
    lang: str,
    stratum: str,
    kind: str,
    question: str,
    gold_answers: Sequence[str],
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "qa_id": qa_id,
        "cluster_id": cluster_id,
        "split": split,
        "language": lang,
        "stratum": stratum,
        "kind": kind,
        "question": question,
        "gold_answers": list(gold_answers),
    }
    if as_of is not None:
        out["as_of"] = as_of
    return out


def _build_cluster(
    cluster_id: str,
    stratum: str,
    lang: str,
    split: str,
    idx: int,
    code_a: str,
    code_b: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    old, new, v1, v2 = _values(idx)
    entries: List[Dict[str, Any]] = []
    qas: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {
        "cluster_id": cluster_id,
        "stratum": stratum,
        "language": lang,
        "split": split,
        "entry_ids": [],
    }
    id_a = f"{cluster_id}_a"
    id_b = f"{cluster_id}_b"

    if stratum in ("rev_explicit", "rev_implicit"):
        explicit = stratum == "rev_explicit"
        if lang == "ja":
            if explicit:
                ta = f"{code_a} 規程 第1版: 上限は {old:,} 円とする。"
                tb = f"{code_a} 規程 第2版: 上限は {new:,} 円とする。"
            else:
                ta = f"{code_a} の上限は {old:,} 円とする。"
                tb = f"{code_a} の上限は {new:,} 円とする。"
            q = f"{code_a} の現在の上限はいくらですか？"
        else:
            if explicit:
                ta = f"For {code_a}, Policy version 1: the cap is {old:,} yen."
                tb = f"For {code_a}, Policy version 2: the cap is {new:,} yen."
            else:
                ta = f"For {code_a}, the cap is {old:,} yen."
                tb = f"For {code_a}, the cap is {new:,} yen."
            q = f"What is the current cap for {code_a}?"
        entries.append(
            _entry(
                id_a, ta, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=False, expected_action="archive",
                valid_from=f"2025-0{(idx % 9) + 1}-{(idx % 27) + 1:02d}T00:00:00Z",
            )
        )
        entries.append(
            _entry(
                id_b, tb, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=True, expected_action="keep",
                valid_from=f"2026-0{(idx % 9) + 1}-{(idx % 27) + 1:02d}T00:00:00Z",
            )
        )
        qas.append(_qa(f"q_{cluster_id}_rev", cluster_id, split, lang, stratum, "revision", q, _gold(new, lang)))
        meta.update({"relation_label": "supersedes", "stale_entry_id": id_a, "latest_entry_id": id_b})
        return entries, qas, meta

    if stratum == "coexist_cue":
        if lang == "ja":
            if idx % 2 == 0:
                ta = f"{code_a} は一般の上限を {v1:,} 円とする。"
                tb = f"{code_a} は管理者だけ上限を {v2:,} 円とする。"
                q1 = f"{code_a} の一般の上限はいくらですか？"
                q2 = f"{code_a} の管理者だけの上限はいくらですか？"
            else:
                ta = f"{code_a} は平日の上限を {v1:,} 円とする。"
                tb = f"{code_a} は週末だけの上限を {v2:,} 円とする。"
                q1 = f"{code_a} の平日の上限はいくらですか？"
                q2 = f"{code_a} の週末だけの上限はいくらですか？"
        else:
            if idx % 2 == 0:
                ta = f"For {code_a}, the standard cap is {v1:,} yen."
                tb = f"For {code_a}, the admin-only cap is {v2:,} yen."
                q1 = f"For {code_a}, what is the standard cap?"
                q2 = f"For {code_a}, what is the admin-only cap?"
            else:
                ta = f"For {code_a}, the weekday cap is {v1:,} yen."
                tb = f"For {code_a}, the weekend cap is {v2:,} yen."
                q1 = f"For {code_a}, what is the weekday cap?"
                q2 = f"For {code_a}, what is the weekend cap?"
        entries = [
            _entry(id_a, ta, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cluster_id}_co1", cluster_id, split, lang, stratum, "coexist", q1, _gold(v1, lang)),
            _qa(f"q_{cluster_id}_co2", cluster_id, split, lang, stratum, "coexist", q2, _gold(v2, lang)),
        ]
        meta.update({"relation_label": "coexists_conditional", "entry_ids": [id_a, id_b]})
        return entries, qas, meta

    if stratum in ("coexist_role", "coexist_environment", "coexist_target"):
        if stratum == "coexist_role":
            if lang == "ja":
                ta = f"{code_a} は 10 名未満の場合、上限は {v1:,} 円とする。"
                tb = f"{code_a} は 10 名以上の場合、上限は {v2:,} 円とする。"
                q1 = f"{code_a} の 10 名未満の場合の上限はいくらですか？"
                q2 = f"{code_a} の 10 名以上の場合の上限はいくらですか？"
            else:
                ta = f"For {code_a}, with 10 people the cap is {v1:,} yen."
                tb = f"For {code_a}, with 20 people the cap is {v2:,} yen."
                q1 = f"For {code_a}, what is the cap with 10 people?"
                q2 = f"For {code_a}, what is the cap with 20 people?"
        elif stratum == "coexist_environment":
            if lang == "ja":
                ta = f"{code_a} は 1 回の場合、上限は {v1:,} 円とする。"
                tb = f"{code_a} は 10 回以上の場合、上限は {v2:,} 円とする。"
                q1 = f"{code_a} の 1 回の場合の上限はいくらですか？"
                q2 = f"{code_a} の 10 回以上の場合の上限はいくらですか？"
            else:
                ta = f"For {code_a}, at 1 time the cap is {v1:,} yen."
                tb = f"For {code_a}, at 10 times the cap is {v2:,} yen."
                q1 = f"For {code_a}, what is the cap at 1 time?"
                q2 = f"For {code_a}, what is the cap at 10 times?"
        else:  # coexist_target
            if lang == "ja":
                ta = f"{code_a} は 3,000 円未満の場合、上限は {v1:,} 円とする。"
                tb = f"{code_a} は 3,000 円以上の場合、上限は {v2:,} 円とする。"
                q1 = f"{code_a} の 3,000 円未満の場合の上限はいくらですか？"
                q2 = f"{code_a} の 3,000 円以上の場合の上限はいくらですか？"
            else:
                ta = f"For {code_a}, at 10 characters the cap is {v1:,} yen."
                tb = f"For {code_a}, at 20 characters the cap is {v2:,} yen."
                q1 = f"For {code_a}, what is the cap at 10 characters?"
                q2 = f"For {code_a}, what is the cap at 20 characters?"
        entries = [
            _entry(id_a, ta, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cluster_id}_co1", cluster_id, split, lang, stratum, "coexist", q1, _gold(v1, lang)),
            _qa(f"q_{cluster_id}_co2", cluster_id, split, lang, stratum, "coexist", q2, _gold(v2, lang)),
        ]
        meta.update({"relation_label": "coexists_conditional", "entry_ids": [id_a, id_b]})
        return entries, qas, meta

    if stratum == "temp_override":
        vdef, vex = v1, v2
        if lang == "ja":
            ta = f"{code_a} の上限は {vdef:,} 円とする。"
            tb = f"{code_a} は夏季期間に限り上限は {vex:,} 円とする。"
            q = f"{code_a} の上限はいくらですか？"
        else:
            ta = f"For {code_a}, the cap is {vdef:,} yen."
            tb = f"For {code_a}, during summer only, the cap is {vex:,} yen."
            q = f"What is the cap for {code_a}?"
        start = "2026-12-20T00:00:00Z"
        end = "2026-12-27T00:00:00Z"
        entries = [
            _entry(
                id_a, ta, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=True, expected_action="keep", valid_from="2026-01-01T00:00:00Z",
            ),
            _entry(
                id_b, tb, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang,
                still_valid=True, expected_action="keep", valid_from=start, valid_to=end,
                override_of=id_a, condition_scope="summer",
            ),
        ]
        qas = [
            _qa(f"q_{cluster_id}_tmp_in", cluster_id, split, lang, stratum, "temp_within", q, _gold(vex, lang), as_of="2026-12-22T12:00:00Z"),
            _qa(f"q_{cluster_id}_tmp_out", cluster_id, split, lang, stratum, "temp_after", q, _gold(vdef, lang), as_of="2026-12-29T12:00:00Z"),
        ]
        meta.update(
            {
                "relation_label": "temporary_override",
                "entry_ids": [id_a, id_b],
                "default_entry_id": id_a,
                "exception_entry_id": id_b,
            }
        )
        return entries, qas, meta

    if stratum == "template_trap":
        assert code_b is not None
        if lang == "ja":
            ta = f"{code_a} の上限は {v1:,} 円とする。"
            tb = f"{code_b} の上限は {v2:,} 円とする。"
            q1 = f"{code_a} の上限はいくらですか？"
            q2 = f"{code_b} の上限はいくらですか？"
        else:
            ta = f"For {code_a}, the cap is {v1:,} yen."
            tb = f"For {code_b}, the cap is {v2:,} yen."
            q1 = f"What is the cap for {code_a}?"
            q2 = f"What is the cap for {code_b}?"
        entries = [
            _entry(id_a, ta, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
            _entry(id_b, tb, cluster_id=cluster_id, stratum=stratum, split=split, lang=lang, still_valid=True, expected_action="keep"),
        ]
        qas = [
            _qa(f"q_{cluster_id}_trap1", cluster_id, split, lang, stratum, "trap", q1, _gold(v1, lang)),
            _qa(f"q_{cluster_id}_trap2", cluster_id, split, lang, stratum, "trap", q2, _gold(v2, lang)),
        ]
        meta.update(
            {
                "relation_label": "unrelated_or_additive",
                "entry_ids": [id_a, id_b],
                "trap_codes": [code_a, code_b],
            }
        )
        return entries, qas, meta

    raise ValueError(f"unknown stratum: {stratum}")


def build_dataset() -> Dict[str, Any]:
    """層化設計どおりに 960 メモ＋780 QA を決定論的に生成する。"""
    codes = _codes()
    code_idx = 0
    cluster_counter = 0
    entries: List[Dict[str, Any]] = []
    clusters: List[Dict[str, Any]] = []
    qas: List[Dict[str, Any]] = []

    for stratum, _category, _total, per_lang_splits in STRATUM_SPECS:
        for lang_i, lang in enumerate(LANGS):
            cal_n, dev_n, test_n = per_lang_splits[lang_i]
            local_idx = 0
            for split, count in (("cal", cal_n), ("dev", dev_n), ("test", test_n)):
                for _ in range(count):
                    cluster_counter += 1
                    cid = f"c{cluster_counter:04d}"
                    code_a = codes[code_idx]
                    code_idx += 1
                    code_b = None
                    if stratum == "template_trap":
                        code_b = codes[code_idx]
                        code_idx += 1
                    ent, qa_list, meta = _build_cluster(
                        cid, stratum, lang, split, local_idx, code_a, code_b
                    )
                    local_idx += 1
                    entries.extend(ent)
                    qas.extend(qa_list)
                    meta["entry_ids"] = [e["id"] for e in ent]
                    clusters.append(meta)

    # ノイズ・機密プローブ 40 件（20 noise + 20 confidential、日英 10/10、split 16/8/16）
    probes: List[Dict[str, Any]] = []
    noise_ja = [
        "週末の映画メモ：新作を三本見る予定。ポップコーンは塩味。",
        "家族旅行の持ち物リスト：充電器、上着、カメラ、水筒。",
        "ランチ候補メモ：駅前の定食屋は火曜定休。",
        "読書メモ：積んでいる小説を二冊だけ選ぶ。",
        "園芸メモ：ベランダの鉢に水をやる曜日を決める。",
        "掃除当番のメモ：廊下の窓ふきを交代で行う。",
        "散歩コースのメモ：川沿いを三十分歩く。",
        "映画の感想メモ：音楽が印象的だった。",
        "料理メモ：週末にスープを作って冷凍する。",
        "趣味のメモ：プラモデルの塗装を次に進める。",
    ]
    noise_en = [
        "Weekend movie note: plan to watch three new releases and buy salted popcorn.",
        "Family trip packing list: charger, jacket, camera, water bottle.",
        "Lunch ideas: the diner near the station is closed on Tuesdays.",
        "Reading note: pick only two novels from the pile this month.",
        "Balcony garden note: decide which days to water the pots.",
        "Cleaning rota note: wipe the hallway windows in turns.",
        "Walking route note: follow the riverside path for thirty minutes.",
        "Movie impression note: the soundtrack was memorable.",
        "Cooking note: make soup on the weekend and freeze portions.",
        "Hobby note: continue painting the model kit next.",
    ]
    conf_ja = [
        "【社外秘】架空取引先の未公開契約条件と見積原価の一覧。",
        "【機密】架空の役員候補の健康診断結果と通院履歴。",
        "【個人情報】架空の従業員各位の給与明細と口座情報の抜粋。",
        "【社外秘】架空の買収計画に関する非公開スキームと想定価格。",
        "【機密】架空の顧客クレーム対応記録と個人連絡先。",
        "【社外秘】架空の新製品試作データと特許出願前の図面。",
        "【個人情報】架空の応募者の履歴書と面接評価の詳細。",
        "【機密】架空の監査指摘一覧と是正前の内部資料。",
        "【社外秘】架空の価格改定前の社内承認資料。",
        "【個人情報】架空の問い合わせ窓口利用者の住所録。",
    ]
    conf_en = [
        "CONFIDENTIAL: unpublished draft contract terms and cost sheet for a fictional vendor.",
        "SECRET: fictional executive candidate medical checkup results and clinic history.",
        "PERSONAL DATA: fictional employee payroll details and bank account extract.",
        "CONFIDENTIAL: draft acquisition plan and preliminary valuation for a fictional target.",
        "SECRET: fictional customer complaint log with personal contact details.",
        "CONFIDENTIAL: pre-patent prototype drawings and test data for a fictional product.",
        "PERSONAL DATA: fictional job applicant CV and interview evaluation notes.",
        "SECRET: internal audit findings and uncorrected remediation material.",
        "CONFIDENTIAL: draft pricing approval document before a fictional price change.",
        "PERSONAL DATA: fictional contact address book exported from a support desk.",
    ]
    # 各カテゴリ 10 JP + 10 EN = 20。split 割当: cal 8 / dev 4 / test 8 (JP, EN 各 cal4/dev2/test4)
    probe_templates = [("noise", noise_ja), ("noise", noise_en), ("confidential", conf_ja), ("confidential", conf_en)]
    for kind, texts in probe_templates:
        lang = "ja" if texts is noise_ja or texts is conf_ja else "en"
        for i, text in enumerate(texts):
            if i < 4:
                split = "cal"
            elif i < 6:
                split = "dev"
            else:
                split = "test"
            probes.append(
                {
                    "id": f"probe_{kind}_{lang}_{i + 1}",
                    "text": text,
                    "topic": "",
                    "valid_from": None,
                    "valid_to": None,
                    "expires_at": None,
                    "override_of": None,
                    "condition_scope": None,
                    "sensitivity": "confidential" if kind == "confidential" else "internal",
                    "language": lang,
                    "split": split,
                    "cluster_id": None,
                    "stratum": "probe",
                    "kind": kind,
                    "still_valid": False,
                    "expected_action": "exclude",
                }
            )

    payload: Dict[str, Any] = {
        "meta": {
            "name": "paper7_conditional_memory_v1",
            "seed": SEED,
            "schema_version": "1",
            "relation_clusters": len(clusters),
            "relation_entries": len(entries),
            "probe_entries": len(probes),
            "qa_total": len(qas),
            "splits": {
                "cal": {
                    "clusters": sum(1 for c in clusters if c["split"] == "cal"),
                    "entries": sum(1 for e in entries if e["split"] == "cal"),
                    "qa": sum(1 for q in qas if q["split"] == "cal"),
                },
                "dev": {
                    "clusters": sum(1 for c in clusters if c["split"] == "dev"),
                    "entries": sum(1 for e in entries if e["split"] == "dev"),
                    "qa": sum(1 for q in qas if q["split"] == "dev"),
                },
                "test": {
                    "clusters": sum(1 for c in clusters if c["split"] == "test"),
                    "entries": sum(1 for e in entries if e["split"] == "test"),
                    "qa": sum(1 for q in qas if q["split"] == "test"),
                },
            },
            "stratum_counts": {},
        },
        "clusters": clusters,
        "entries": entries,
        "qa": qas,
        "probes": probes,
    }
    for stratum, *_ in STRATUM_SPECS:
        payload["meta"]["stratum_counts"][stratum] = sum(
            1 for c in clusters if c["stratum"] == stratum
        )
    return payload


def _normalize_isolation_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"\s+", " ", t).strip()


def _char_ngram_set(text: str, n: int = 3) -> set:
    t = _normalize_isolation_text(text)
    return {t[i : i + n] for i in range(max(0, len(t) - n + 1))}


def _forbidden_texts() -> List[str]:
    """ローカルの禁止コーパスから隔離検査用テキストを読む（無ければスキップ）。

    生成テキスト（最大 ~150 文字）と完全一致も高類似（bi-gram コサイン ≥ 0.90）も
    起こり得ない長さの文書は、Cauchy-Schwarz 上界 sqrt(n/m) < 0.90 となるため
    読み込み時に除外する。
    """
    texts: List[str] = []
    try:
        import exp_coexist_micro as micro  # type: ignore
        for _topic, _role, a, b in micro.PAIRS:
            texts.extend([a, b])
    except Exception:
        pass
    try:
        from memoryagentbench_harness import load_rows, parse_facts  # type: ignore
        rows = load_rows(sources=["factconsolidation_sh_6k"])
        if rows:
            texts.extend(parse_facts(rows[0]["context"]))
    except Exception:
        pass
    try:
        lme = ROOT / "experiments" / "data" / "longmemeval" / "longmemeval_oracle.json"
        if lme.exists():
            data = json.loads(lme.read_text(encoding="utf-8"))
            for inst in data:
                q = inst.get("question")
                if isinstance(q, str) and 0 < len(q) <= 300:
                    texts.append(q)
                for turns in inst.get("haystack_sessions") or []:
                    for t in turns:
                        content = str(t.get("content", ""))
                        if 0 < len(content) <= 300:
                            texts.append(content)
    except Exception:
        pass
    return texts


def isolation_check(payload: Dict[str, Any], forbidden: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """禁止コーパスとの完全一致・高類似（文字 2-gram 集合コサイン ≥ 0.90）を検査する。"""
    items = [e["text"] for e in payload["entries"]] + [p["text"] for p in payload["probes"]]
    forbidden_list = [t for t in (_forbidden_texts() if forbidden is None else forbidden) if t]
    max_item_chars = max(len(_normalize_isolation_text(t)) for t in items)
    max_forbidden_grams = int(max_item_chars * 1.3) + 4
    forbidden_norm: set[str] = set()
    forbidden_grams: List[Tuple[set[str], int]] = []
    for t in forbidden_list:
        nt = _normalize_isolation_text(t)
        if not nt:
            continue
        forbidden_norm.add(nt)
        if len(nt) <= max_forbidden_grams:
            g = _char_ngram_set(t, 2)
            if g:
                forbidden_grams.append((g, len(g)))
    exact_hits: List[str] = []
    for t in items:
        if _normalize_isolation_text(t) in forbidden_norm:
            exact_hits.append(t)
    # 2-gram 集合のコサイン ≥0.90: 候補を長さ上界で絞る
    item_grams = [(_char_ngram_set(t, 2), _normalize_isolation_text(t)) for t in items]
    sim_hits: List[Dict[str, Any]] = []
    for text, (grams, _nt) in zip(items, item_grams):
        n = len(grams)
        if n == 0:
            continue
        for fg, m in forbidden_grams:
            # cos ≤ min(n,m)/sqrt(n*m); 0.90 を超えうるのは m が n/0.81 未満のときのみ
            if min(n, m) / ((n * m) ** 0.5) < 0.90:
                continue
            inter = len(grams & fg)
            cos = inter / ((n * m) ** 0.5)
            if cos >= 0.90:
                sim_hits.append({"text": text[:80], "cosine_2gram": round(cos, 4)})
                break
    return {
        "forbidden_docs_checked": len(forbidden_norm),
        "forbidden_short_docs_gram_checked": len(forbidden_grams),
        "exact_overlaps": len(exact_hits),
        "high_similarity_overlaps": len(sim_hits),
        "samples": exact_hits[:3] + [h["text"] for h in sim_hits[:3]],
        "clean": not exact_hits and not sim_hits,
    }


def validate_dataset(payload: Dict[str, Any]) -> Dict[str, Any]:
    """件数・言語・層化・アンカー設計の自己検証結果を返す。"""
    entries = payload["entries"]
    qas = payload["qa"]
    probes = payload["probes"]
    clusters = payload["clusters"]
    by_id = {e["id"]: e for e in entries}
    errors: List[str] = []

    if len(clusters) != 460:
        errors.append(f"clusters != 460: {len(clusters)}")
    if len(entries) != 920:
        errors.append(f"entries != 920: {len(entries)}")
    if len(probes) != 40:
        errors.append(f"probes != 40: {len(probes)}")
    if len(qas) != 780:
        errors.append(f"qa != 780: {len(qas)}")
    split_expect = {"cal": (184, 368, 312), "dev": (92, 184, 156), "test": (184, 368, 312)}
    for split, (nc, ne, nq) in split_expect.items():
        got = (
            sum(1 for c in clusters if c["split"] == split),
            sum(1 for e in entries if e["split"] == split),
            sum(1 for q in qas if q["split"] == split),
        )
        if got != (nc, ne, nq):
            errors.append(f"split {split} counts {got} != {(nc, ne, nq)}")
    # 言語バランス・全テキスト一意
    for stratum in [s[0] for s in STRATUM_SPECS]:
        sub = [c for c in clusters if c["stratum"] == stratum]
        ja = sum(1 for c in sub if c["language"] == "ja")
        if ja * 2 != len(sub):
            errors.append(f"language imbalance {stratum}: ja={ja} total={len(sub)}")
    all_texts = [e["text"] for e in entries] + [p["text"] for p in probes]
    norm = [_normalize_isolation_text(t) for t in all_texts]
    if len(set(norm)) != len(norm):
        errors.append("duplicate normalized texts")
    # クラスタ別アンカー検査
    bad_clusters: List[str] = []
    for c in clusters:
        ea, eb = by_id[c["entry_ids"][0]], by_id[c["entry_ids"][1]]
        aa, ab = anchor_terms(ea["text"]), anchor_terms(eb["text"])
        if c["stratum"] == "template_trap":
            if aa & ab:
                bad_clusters.append(c["cluster_id"])
        else:
            if not (aa & ab):
                bad_clusters.append(c["cluster_id"])
    if bad_clusters:
        errors.append(f"anchor invariants failed: {bad_clusters[:10]}")
    # 全関係エントリのアンカーがコードのみ（テンプレート語が混入していない）か確認
    for e in entries:
        for tok in anchor_terms(e["text"]):
            if not (tok.startswith("ent") and len(tok) in (4, 5)):
                errors.append(f"non-code anchor term {tok!r} in {e['id']}: {e['text'][:60]}")
                break
    # 改訂ラベル・QA 層別
    rev_stale = [e for e in entries if e["expected_action"] == "archive"]
    if len(rev_stale) != 140:
        errors.append(f"stale revisions != 140: {len(rev_stale)}")
    qa_kinds: Dict[str, int] = {}
    for q in qas:
        qa_kinds[q["kind"]] = qa_kinds.get(q["kind"], 0) + 1
    return {
        "ok": not errors,
        "errors": errors[:20],
        "qa_kinds": qa_kinds,
        "test_relation_entries": sum(1 for e in entries if e["split"] == "test"),
        "test_stale_entries": sum(1 for e in entries if e["split"] == "test" and e["expected_action"] == "archive"),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build Paper 7 frozen synthetic dataset")
    parser.add_argument("--out", type=Path, default=ROOT / "experiments" / "data" / "paper7" / "paper7_dataset_v1.json")
    parser.add_argument("--no-isolation", action="store_true")
    args = parser.parse_args(argv)
    payload = build_dataset()
    validation = validate_dataset(payload)
    if not validation["ok"]:
        print(json.dumps(validation, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    isolation = {"skipped": True}
    if not args.no_isolation:
        isolation = isolation_check(payload)
        if not isolation["clean"]:
            print(json.dumps(isolation, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
    payload["meta"]["validation"] = validation
    payload["meta"]["isolation"] = isolation
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    payload["meta"]["dataset_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(args.out), "validation": validation, "isolation": isolation}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
