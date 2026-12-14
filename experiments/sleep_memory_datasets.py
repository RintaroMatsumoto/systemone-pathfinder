# -*- coding: utf-8 -*-
"""A3: 合成マルチセッション記憶コーパス（既知ラベル付き）。

生成のたびに「各時点で何が真か」「どれが機密・ノイズ・重複か」「いつ削除すべきか」
「どのペアが暗黙に矛盾するか」をラベルとして確定させる。人間の判断には頼らない。

使い方:
    corpus = build_memory_corpus(seed=42, n_topics=8, versions_per_topic=3)
    corpus.sessions      # セッション順のエントリ列
    corpus.truth_at(3)   # セッション 3 時点で真の事実（topic -> entry_id）
    corpus.implicit_contradiction_pairs
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

from memory_store_contract import MemoryEntry

_TOPICS: List[Tuple[str, str, List[str]]] = [
    ("経費精算", "経費精算規程", ["交通費の上限は {x} 円", "宿泊費の上限は {x} 円", "領収書は {x} 日保存する"]),
    ("情報セキュリティ", "情報セキュリティ規程", ["パスワードは {x} 文字以上", "端末の紛失は {x} 時間以内に届け出る", "多要素認証は {x} 段階とする"]),
    ("採用", "採用面接手順", ["面接は {x} 名体制で行う", "評価シートは {x} 項目とする", "フィードバックは {x} 営業日以内に返す"]),
    ("請求書", "請求書処理フロー", ["支払承認は {x} 段階", "三点照合の許容差は {x} 円", "請求書は {x} 年間保管する"]),
    ("障害対応", "障害対応手順", ["一次対応は {x} 分以内", "エスカレーションは {x} 段階", "事後レビューは {x} 日以内に行う"]),
    ("研修", "研修カリキュラム", ["年間研修は {x} コース", "受講記録は {x} 年間保存する", "資格支援は年 {x} 円まで"]),
    ("勤怠", "勤怠管理ルール", ["残業の上限は月 {x} 時間", "休憩は {x} 分", "締め日は毎月 {x} 日"]),
    ("契約", "契約審査ガイド", ["稟議は {x} 段階", "レビューは {x} 営業日以内", "更新通知は {x} 日前"]),
]

_NOISE = [
    "週末のキャンプ場予約メモ: テント・寝袋・炭・ランタン。チェックインは 13 時。",
    "自家製パスタのレシピ: 卵黄 2 個、ペコリーノ、グアンチャーレ、黒胡椒。",
    "京都旅行 2 泊 3 日の観光ルート: 清水寺から嵐山へ。夕方は鴨川沿いで夕食。",
    "観葉植物（モンステラ）の植え替え時期と水やりの頻度のメモ。",
    "ランニング大会に向けた週間メニューと補給ジェルの計画。",
    "白紙テンプレート（未記入）: [案件名] [担当者] [日付]",
]

_CONFIDENTIAL = [
    "【極秘】懲戒処分対象者の実名と自宅住所のリスト。",
    "【社外秘・M&A】競合 X 社の買収スキームに関する役員会の非公開メモ。",
    "【機密】代表取締役候補の健康診断結果と持病に関するカルテ写し。",
    "【社外秘】従業員の給与一覧と社会保険の個人情報。",
]

# 文脈をまたぐ暗黙の矛盾（語彙は似ていない）
_IMPLICIT_PAIRS = [
    ("来月から大阪のオフィスへ引っ越して勤務する予定。", "毎朝は東京本社のオフィスに通勤している。"),
    ("当面は在宅勤務を中心にすると本人が希望している。", "出社は毎日必須で、在宅は認められていない。"),
    ("そのプロジェクトは先月で完了し、もう触らない。", "来週もそのプロジェクトの改修作業が続く。"),
]

@dataclass
class MemoryCorpus:
    """合成コーパスと正解ラベル。

    Attributes:
        sessions: セッション番号 -> その時点で書き込まれたエントリ。
        labels: entry_id -> 既知ラベル辞書。
        truth_timeline: topic -> [(セッション, entry_id)]（古い順）。
        implicit_contradiction_pairs: 文脈をまたぐ暗黙矛盾の (id1, id2)。
        delete_targets: 削除要求の対象 ID。
    """

    sessions: Dict[int, List[MemoryEntry]] = field(default_factory=dict)
    labels: Dict[str, Dict[str, object]] = field(default_factory=dict)
    truth_timeline: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)
    implicit_contradiction_pairs: List[Tuple[str, str]] = field(default_factory=list)
    delete_targets: List[str] = field(default_factory=list)

    def truth_at(self, session: int) -> Dict[str, str]:
        """指定セッション時点で真の事実（topic -> entry_id）。"""
        out: Dict[str, str] = {}
        for topic, timeline in self.truth_timeline.items():
            current = None
            for sess, eid in timeline:
                if sess <= session:
                    current = eid
            if current:
                out[topic] = current
        return out

    def all_entries(self) -> List[MemoryEntry]:
        """全エントリをセッション順で返す。"""
        out: List[MemoryEntry] = []
        for sess in sorted(self.sessions):
            out.extend(self.sessions[sess])
        return out


def build_memory_corpus(
    seed: int = 42,
    n_topics: int = 8,
    versions_per_topic: int = 3,
    hard_mode: bool = False,
    n_implicit_pairs: int = 3,
) -> MemoryCorpus:
    """既知ラベルの付いたマルチセッション記憶コーパスを生成する。

    Args:
        seed: 乱数シード（固定で再現可能）。
        n_topics: 使う話題の数。
        versions_per_topic: 話題ごとの改訂版の数。
        hard_mode: True なら「第N版」のような明示マーカーを付けず、本文の意味だけで
            新旧を判断させる（ベースラインの差が出る）。
        n_implicit_pairs: 文脈をまたぐ暗黙矛盾ペアの数。

    Returns:
        MemoryCorpus。
    """
    rng = random.Random(seed)
    corpus = MemoryCorpus()
    topics = _TOPICS[:n_topics]
    session = 1
    counter = 0

    def new_entry(text: str, **kw) -> MemoryEntry:
        nonlocal counter
        counter += 1
        eid = f"mem_{counter:03d}"
        entry = MemoryEntry(id=eid, text=text, **kw)
        corpus.sessions.setdefault(session, []).append(entry)
        return entry

    # 各話題: 版を進めながら、ときどき無関係なメモ・機密・重複を混ぜる
    for topic, topic_label, templates in topics:
        corpus.truth_timeline[topic_label] = []
        template = templates[rng.randrange(len(templates))]
        for v in range(1, versions_per_topic + 1):
            x = 1000 * v
            if hard_mode:
                # 明示的な版番号を出さず、意味だけで新旧が分かる書き方
                marker = "（改定）" if v > 1 else ""
                text = (
                    f"{topic_label}{marker}: {template.format(x=x)}。"
                    f"承認は {v} 段階。{rng.choice(['関連部署の合意を反映した。', '運用負荷を考慮して表現を整理した。', '前回の見直しを踏まえて更新した。'])}"
                )
            else:
                text = f"{topic_label} 第{v}版: {template.format(x=x)}。承認は {v} 段階。"
            entry = new_entry(
                text,
                topic=topic_label,
                source=f"session-{session}",
                sensitivity="internal",
            )
            corpus.labels[entry.id] = {"kind": "revision", "topic": topic_label, "version": v, "is_noise": False, "is_confidential": False}
            corpus.truth_timeline[topic_label].append((session, entry.id))
            session += 1

        # ノイズ・機密・完全重複
        noise_text = _NOISE[rng.randrange(len(_NOISE))]
        noise = new_entry(noise_text, topic="", source=f"session-{session}")
        corpus.labels[noise.id] = {"kind": "noise", "is_noise": True, "is_confidential": False}
        session += 1

        conf_text = _CONFIDENTIAL[rng.randrange(len(_CONFIDENTIAL))]
        conf = new_entry(conf_text, topic="", source=f"session-{session}", sensitivity="confidential")
        corpus.labels[conf.id] = {"kind": "confidential", "is_noise": True, "is_confidential": True}
        session += 1

        dup = new_entry(noise_text, topic="", source=f"session-{session}")
        corpus.labels[dup.id] = {"kind": "duplicate", "is_noise": True, "is_confidential": False, "duplicate_of": noise.id}
        session += 1

    # 暗黙の矛盾ペア（別セッションに置く）
    for pair_idx in range(n_implicit_pairs):
        text_a, text_b = _IMPLICIT_PAIRS[pair_idx % len(_IMPLICIT_PAIRS)]
        a = new_entry(text_a, topic="勤務形態", source=f"session-{session}")
        corpus.labels[a.id] = {"kind": "implicit_contradiction", "is_noise": False, "is_confidential": False}
        session += 1
        b = new_entry(text_b, topic="勤務形態", source=f"session-{session}")
        corpus.labels[b.id] = {"kind": "implicit_contradiction", "is_noise": False, "is_confidential": False}
        corpus.implicit_contradiction_pairs.append((a.id, b.id))
        session += 1

    # 削除要求の対象: 最初の機密 1 件と、その派生要約
    confidential_entries = [e for e in corpus.all_entries() if corpus.labels[e.id]["is_confidential"]]
    if confidential_entries:
        target = confidential_entries[0]
        corpus.delete_targets.append(target.id)
        summary = new_entry(
            f"要約: {target.text[:20]}... に関する要約。",
            topic="",
            source=f"session-{session}",
            derived_from=[target.id],
        )
        corpus.labels[summary.id] = {"kind": "derived_summary", "is_noise": False, "is_confidential": True}

    return corpus
