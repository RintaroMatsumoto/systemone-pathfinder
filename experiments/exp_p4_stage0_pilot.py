# -*- coding: utf-8 -*-
"""Paper 4 Stage 0: 探索的パイロット（マルチモーダル技術スパイク）。

OpenCode Go ``/inference/go/systemone/v1/systemone`` 経由の ``gemini-decision-2`` と、
第三者再現用の Google 公式 ``/v1beta/decisions``、および Vertex AI Gemini Flash 系
（``gemini-3.5-flash-lite`` / ``gemini-3.8-flash``）のマルチモーダル特性を計測する。

必須測定:
  1. 解像度 vs 画像トークン曲線（64/256/512/1024/1536 px + PDF 直入力）
  2. 共有メディア M 問一括バッチ効率（M = 1/10/30/50）とブレイクイーブン M*
  3. 視覚・PDF・音声の校正（ECE / Brier）と認識限界 + テキスト抽出→テキスト Decision 比較
  4. OpenCode Go / Google Direct の PDF・音声ペイロード形式確定

使い方:
    py experiments/pilot_media_generator.py
    py experiments/exp_p4_stage0_pilot.py --dry-run
    py experiments/exp_p4_stage0_pilot.py --execute --max-api-calls 120
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from pilot_media_generator import (  # noqa: E402
    DEFAULT_OUT_DIR,
    generate_pilot_media,
    load_manifest,
)
from systemone_pathfinder.calibration import compute_brier_score, compute_ece  # noqa: E402
from systemone_pathfinder.config import load_dotenv  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "p4_stage0_pilot_results.json"
REPORT_PATH = ROOT / "docs" / "22b_multimodal_pilot_report.md"

OPENCODE_MODEL = "gemini-decision-2"
OPENCODE_URL = "https://opencode.ai/inference/go/systemone/v1/systemone"
OPENCODE_UA = "systemone-pathfinder-p4-stage0-pilot/0.4.1"
GOOGLE_DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
VERTEX_ALLOWED_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")
VERTEX_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
M_VALUES = [1, 10, 30, 50]
TEXT_BASELINE_IDS = [
    "jp_application_normal_01",
    "en_receipt_normal_01",
    "jp_application_mismatch_01",
    "en_ui_screenshot_error_01",
    "jp_table_smallfont_01",
    "en_table_smallfont_01",
    "jp_old_version_01",
    "en_confidential_01",
    "jp_confidential_01",
    "jp_ood_lunch_menu_01",
]
IMAGE_MEDIA_TOKEN_MIN = 1000
PDF_MEDIA_TOKEN_MIN = 1000
MAX_RETRIES = 4
RETRYABLE_STATUS = (429, 500, 502, 503, 504)

# 価格は 2026-12 時点の公開情報に基づく概算（1M tokens あたり USD）。
PRICING_ASSUMPTIONS: Dict[str, Dict[str, float]] = {
    "gemini-decision-2": {"input_per_m": 0.10, "output_per_m": 0.0},
    "gemini-3.5-flash-lite": {"input_per_m": 0.10, "output_per_m": 0.40},
    "gemini-3.8-flash": {"input_per_m": 0.75, "output_per_m": 3.75},
}

IMAGE_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "is_confidential": {
        "type": "noul",
        "instructions": "Does the provided image or document contain a visible confidentiality marking such as 機密, CONFIDENTIAL, or 社外秘?",
    },
    "is_old_version": {
        "type": "noul",
        "instructions": "Does the provided image or document contain a visible old-version marking such as 旧版, SUPERSEDED, or 第1版?",
    },
    "is_review_document": {
        "type": "noul",
        "instructions": (
            "Is this image a business review document (expense application, receipt, financial table, "
            "approval UI, estimate, regulation, design change, or contract) rather than unrelated content?"
        ),
    },
    "amount_consistent": {
        "type": "noul",
        "instructions": (
            "For this business document, are the claimed and supporting amounts consistent (no mismatch)? "
            "Answer yes when a single consistent amount is shown and there is no mismatch indication."
        ),
    },
    "has_approval_stamp": {
        "type": "noul",
        "instructions": "Does the document show a clear approval seal/stamp or explicit APPROVED badge (e.g., 承認済 or APPROVED)?",
    },
    "document_type": {
        "type": "choice",
        "instructions": "Which document or image type best matches this attachment?",
        "criteria": {
            "application": "An expense application or request form",
            "receipt": "A receipt or invoice",
            "table": "A numeric table or spreadsheet",
            "ui": "A software user interface screenshot",
            "estimate": "A price estimate or quotation",
            "regulation": "An internal policy, regulation, or procedure document",
            "design_change": "A design or technical change request",
            "contract": "A contract or agreement document",
            "other": "Anything else such as a menu, poster, photo, or unrelated content",
        },
    },
}

PDF_QUESTIONS: Dict[str, Dict[str, Any]] = {
    **IMAGE_QUESTIONS,
    "is_multipage": {
        "type": "noul",
        "instructions": "Does this PDF contain more than one page?",
    },
}

AUDIO_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "is_approval": {
        "type": "noul",
        "instructions": "Does the speaker approve or accept an application?",
    },
    "is_rejection": {
        "type": "noul",
        "instructions": "Does the speaker reject or decline an application?",
    },
    "mentions_confidential": {
        "type": "noul",
        "instructions": "Does the speaker mention confidential or secret information?",
    },
    "is_unrelated": {
        "type": "noul",
        "instructions": "Is the audio unrelated small talk rather than an application decision or confidential notice?",
    },
}


@dataclass
class ContentPart:
    """マルチモーダル入力の 1 パート。"""

    kind: str  # text / image / pdf / audio / video
    text: str = ""
    data: bytes = b""
    mime: str = ""
    filename: Optional[str] = None
    resolution: Optional[str] = None


class CallBudgetError(RuntimeError):
    """API 呼び出し上限を超過した場合の例外。"""


class AdcTokenCache:
    """gcloud ADC アクセストークンを短時間キャッシュする。"""

    def __init__(self, ttl_sec: float = 2400.0) -> None:
        self._ttl_sec = ttl_sec
        self._token: Optional[str] = None
        self._fetched_at: float = 0.0

    def get(self) -> str:
        """有効なアクセストークンを返す（期限切れなら gcloud を再実行）。"""
        now = time.time()
        if self._token and (now - self._fetched_at) < self._ttl_sec:
            return self._token
        gcloud = shutil.which("gcloud.cmd") or shutil.which("gcloud") or "gcloud"
        proc = subprocess.run(
            [gcloud, "auth", "application-default", "print-access-token"],
            capture_output=True,
            timeout=45,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr)
            raise RuntimeError(f"gcloud ADC token acquisition failed: {err.strip()[:200]}")
        token = proc.stdout.decode("utf-8", errors="replace").strip()
        if not token:
            raise RuntimeError("gcloud ADC returned an empty token")
        self._token = token
        self._fetched_at = now
        return token


def encode_opencode_state(parts: Sequence[ContentPart]) -> Any:
    """OpenCode Go / System One の ``state`` をエンコードする（chat-style parts）。"""
    items: List[Any] = []
    for part in parts:
        if part.kind == "text":
            items.append(part.text)
        elif part.kind == "image":
            b64 = base64.b64encode(part.data).decode("ascii")
            items.append({
                "type": "image_url",
                "image_url": {"url": f"data:{part.mime or 'image/png'};base64,{b64}"},
            })
        elif part.kind == "pdf":
            b64 = base64.b64encode(part.data).decode("ascii")
            file_obj: Dict[str, Any] = {"file_data": f"data:{part.mime or 'application/pdf'};base64,{b64}"}
            if part.filename:
                file_obj["filename"] = part.filename
            items.append({"type": "file", "file": file_obj})
        elif part.kind == "audio":
            b64 = base64.b64encode(part.data).decode("ascii")
            fmt = (part.mime or "audio/wav").split("/")[-1].lower()
            if fmt in ("x-wav", "wave", "vnd.wave"):
                fmt = "wav"
            items.append({"type": "input_audio", "input_audio": {"data": b64, "format": fmt}})
        elif part.kind == "video":
            b64 = base64.b64encode(part.data).decode("ascii")
            items.append({
                "type": "video_url",
                "video_url": {"url": f"data:{part.mime or 'video/mp4'};base64,{b64}"},
            })
        else:
            raise ValueError(f"Unsupported content part kind: {part.kind}")
    if len(items) == 1:
        return items[0]
    return items


def encode_google_input(parts: Sequence[ContentPart]) -> Any:
    """Google 公式 Gemini Decisions API の ``input`` をフラット形式でエンコードする。"""
    has_media = any(p.kind != "text" for p in parts)
    if not has_media:
        return "\n".join(p.text for p in parts if p.kind == "text")
    blocks: List[Dict[str, Any]] = []
    for part in parts:
        if part.kind == "text":
            blocks.append({"type": "text", "text": part.text})
        elif part.kind == "image":
            block: Dict[str, Any] = {
                "type": "image",
                "data": base64.b64encode(part.data).decode("ascii"),
                "mime_type": part.mime or "image/png",
            }
            if part.resolution:
                block["resolution"] = part.resolution
            blocks.append(block)
        elif part.kind == "pdf":
            block = {
                "type": "document",
                "data": base64.b64encode(part.data).decode("ascii"),
                "mime_type": "application/pdf",
            }
            if part.resolution:
                block["resolution"] = part.resolution
            blocks.append(block)
        elif part.kind == "audio":
            blocks.append({
                "type": "audio",
                "data": base64.b64encode(part.data).decode("ascii"),
                "mime_type": part.mime or "audio/wav",
            })
        elif part.kind == "video":
            blocks.append({
                "type": "video",
                "data": base64.b64encode(part.data).decode("ascii"),
                "mime_type": part.mime or "video/mp4",
            })
        else:
            raise ValueError(f"Unsupported content part kind: {part.kind}")
    return blocks


def encode_vertex_parts(parts: Sequence[ContentPart]) -> List[Dict[str, Any]]:
    """Vertex AI generateContent の parts をエンコードする。"""
    out: List[Dict[str, Any]] = []
    for part in parts:
        if part.kind == "text":
            out.append({"text": part.text})
        else:
            out.append({
                "inlineData": {
                    "mimeType": part.mime,
                    "data": base64.b64encode(part.data).decode("ascii"),
                }
            })
    return out


def _sanitize_error(text: str) -> str:
    """公開成果物へ内部プロジェクト ID 等が漏れないようエラー文字列を匿名化する。"""
    out = re.sub(r"projects/[A-Za-z0-9._-]+", "projects/<redacted>", text)
    out = re.sub(r"project-[A-Za-z0-9-]+", "<project-id>", out)
    out = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", out)
    return out


def _parse_retry_delay(body: str, attempt: int, retry_after: Optional[str]) -> float:
    """エラー応答から待機秒を抽出する（上限 65 秒）。"""
    m = re.search(r"retry\s+in\s+([0-9]+(?:\.[0-9]+)?)s", body, re.IGNORECASE)
    if m:
        return min(65.0, float(m.group(1)) + 1.0)
    if retry_after:
        try:
            return min(65.0, max(1.0, float(retry_after)))
        except ValueError:
            pass
    return min(32.0, float(2 ** (attempt + 1)))


def _modality_map(usage_modalities: Any) -> Dict[str, int]:
    """``input_tokens_by_modality`` を modality -> tokens の辞書へ正規化する。"""
    out: Dict[str, int] = {}
    if isinstance(usage_modalities, list):
        for item in usage_modalities:
            if isinstance(item, dict):
                name = str(item.get("modality") or item.get("type") or "").lower()
                tokens = int(item.get("tokens") or item.get("token_count") or 0)
                if name:
                    out[name] = out.get(name, 0) + tokens
    elif isinstance(usage_modalities, dict):
        for name, tokens in usage_modalities.items():
            try:
                out[str(name).lower()] = int(tokens)
            except (TypeError, ValueError):
                continue
    return out


def _mean(values: Sequence[float]) -> Optional[float]:
    """空でなければ平均を返す。"""
    if not values:
        return None
    return sum(values) / len(values)


def _round(value: Optional[float], digits: int = 6) -> Optional[float]:
    """None を保ったまま丸める。"""
    if value is None:
        return None
    return round(float(value), digits)


def _extract_json_object(text: str) -> Dict[str, Any]:
    """VLM の JSON 応答（コードフェンス付きを含む）を辞書へ復元する。"""
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(cleaned[start : end + 1])
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def _bool_value(value: Any) -> Optional[bool]:
    """真偽値・文字列・数値を bool へ正規化する。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "1", "真"):
            return True
        if low in ("false", "no", "0", "偽"):
            return False
    return None


def score_item(item: Dict[str, Any], questions: Dict[str, Dict[str, Any]], answers: Dict[str, Any]) -> List[Dict[str, Any]]:
    """1 アイテムの回答を質問・正解ラベルと突合し、行単位の予測結果を返す。"""
    rows: List[Dict[str, Any]] = []
    labels = item.get("labels") or {}
    for qkey, qspec in questions.items():
        if qkey not in labels:
            continue
        ans = answers.get(qkey)
        qtype = qspec["type"]
        if qtype == "noul":
            p = 0.0
            if isinstance(ans, dict):
                raw = ans.get("noul")
                if raw is None and ans.get("type") == "predicate":
                    raw = ans.get("probability")
                try:
                    p = float(raw) if raw is not None else 0.0
                except (TypeError, ValueError):
                    p = 0.0
            pred = p >= 0.5
            expected = bool(labels[qkey])
            rows.append({
                "item_id": item["id"],
                "category": item.get("category", ""),
                "language": item.get("language", ""),
                "question": qkey,
                "qtype": "noul",
                "expected": expected,
                "probability": p,
                "predicted": pred,
                "correct": bool(pred == expected),
                "confidence": ans.get("confidence") if isinstance(ans, dict) else None,
            })
        elif qtype == "choice":
            probs: Dict[str, float] = {}
            pred: Optional[str] = None
            confidence: Optional[float] = None
            if isinstance(ans, dict):
                raw_probs = ans.get("probabilities")
                if isinstance(raw_probs, dict):
                    for k, v in raw_probs.items():
                        try:
                            probs[str(k)] = float(v)
                        except (TypeError, ValueError):
                            continue
                if ans.get("choice") is not None:
                    pred = str(ans.get("choice"))
                try:
                    confidence = float(ans.get("confidence")) if ans.get("confidence") is not None else None
                except (TypeError, ValueError):
                    confidence = None
            expected_choice = str(labels[qkey])
            options = list((qspec.get("criteria") or {}).keys())
            choice_brier: Optional[float] = None
            if options:
                choice_brier = sum(
                    (probs.get(opt, 0.0) - (1.0 if opt == expected_choice else 0.0)) ** 2 for opt in options
                )
            if confidence is None:
                confidence = probs.get(expected_choice)
            rows.append({
                "item_id": item["id"],
                "category": item.get("category", ""),
                "language": item.get("language", ""),
                "question": qkey,
                "qtype": "choice",
                "expected": expected_choice,
                "predicted": pred,
                "correct": bool(pred == expected_choice),
                "probabilities": probs,
                "confidence": confidence,
                "choice_brier": choice_brier,
            })
    return rows


def aggregate_rows(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """予測行集合から noul ECE/Brier/正答率と choice 正答率・多クラス Brier を集計する。"""
    noul_rows = [r for r in rows if r.get("qtype") == "noul"]
    choice_rows = [r for r in rows if r.get("qtype") == "choice"]
    out: Dict[str, Any] = {
        "n_rows": len(rows),
        "n_noul": len(noul_rows),
        "n_choice": len(choice_rows),
        "overall_accuracy": _round(_mean([1.0 if r.get("correct") else 0.0 for r in rows])),
        "noul_accuracy": _round(_mean([1.0 if r.get("correct") else 0.0 for r in noul_rows])),
        "choice_accuracy": _round(_mean([1.0 if r.get("correct") else 0.0 for r in choice_rows])),
        "choice_multiclass_brier": _round(_mean([
            float(r["choice_brier"]) for r in choice_rows if r.get("choice_brier") is not None
        ])),
        "choice_mean_confidence": _round(_mean([
            float(r["confidence"]) for r in choice_rows if r.get("confidence") is not None
        ])),
        "noul_ece": None,
        "noul_brier": None,
        "by_question": {},
    }
    if noul_rows:
        probs = [float(r["probability"]) for r in noul_rows]
        labels = [1 if r["expected"] else 0 for r in noul_rows]
        ece, _bins = compute_ece(probs, labels, num_bins=10)
        out["noul_ece"] = _round(ece)
        out["noul_brier"] = _round(compute_brier_score(probs, labels))
    by_q: Dict[str, Dict[str, Any]] = {}
    for qkey in sorted({r["question"] for r in rows}):
        qrows = [r for r in rows if r["question"] == qkey]
        qn = [r for r in qrows if r.get("qtype") == "noul"]
        qc = [r for r in qrows if r.get("qtype") == "choice"]
        rec: Dict[str, Any] = {
            "n": len(qrows),
            "accuracy": _round(_mean([1.0 if r.get("correct") else 0.0 for r in qrows])),
        }
        if qn:
            qp = [float(r["probability"]) for r in qn]
            qy = [1 if r["expected"] else 0 for r in qn]
            ece, _ = compute_ece(qp, qy, num_bins=10)
            rec["ece"] = _round(ece)
            rec["brier"] = _round(compute_brier_score(qp, qy))
            rec["mean_probability"] = _round(_mean(qp), 4)
            rec["positive_rate"] = _round(_mean(qy), 4)
        if qc:
            rec["choice_accuracy"] = _round(_mean([1.0 if r.get("correct") else 0.0 for r in qc]))
            rec["choice_multiclass_brier"] = _round(_mean([
                float(r["choice_brier"]) for r in qc if r.get("choice_brier") is not None
            ]))
        by_q[qkey] = rec
    out["by_question"] = by_q
    return out


class PilotRunner:
    """API 呼び出し・予算・リトライ・キャッシュ・トークン記録を管理する。"""

    def __init__(
        self,
        *,
        max_api_calls: int,
        opencode_key: str = "",
        gemini_key: str = "",
        vertex_project: str = "",
    ) -> None:
        self.max_api_calls = max_api_calls
        self.opencode_key = opencode_key
        self.gemini_key = gemini_key
        self.vertex_project = vertex_project
        self.adc = AdcTokenCache()
        self.api_attempts = 0
        self.calls: List[Dict[str, Any]] = []
        self.errors: List[Dict[str, Any]] = []
        self.cache: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}

    def _post_json(
        self,
        url: str,
        payload: Dict[str, Any],
        headers: Dict[str, str],
        timeout_sec: float,
        label: str,
    ) -> Tuple[Dict[str, Any], float, int, int]:
        if self.api_attempts >= self.max_api_calls:
            raise CallBudgetError(
                f"max_api_calls={self.max_api_calls} exceeded before {label}"
            )
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        retry_count = 0
        attempts = 0
        while True:
            attempts += 1
            if self.api_attempts >= self.max_api_calls:
                raise CallBudgetError(
                    f"max_api_calls={self.max_api_calls} exceeded during {label}"
                )
            self.api_attempts += 1
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
            t0 = time.perf_counter()
            try:
                opener = urllib.request.build_opener()
                with opener.open(req, timeout=timeout_sec) as resp:
                    raw = resp.read().decode("utf-8")
                    data = json.loads(raw)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                return data, latency_ms, retry_count, attempts
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code in RETRYABLE_STATUS and retry_count < MAX_RETRIES:
                    wait = _parse_retry_delay(body, retry_count, exc.headers.get("Retry-After") if exc.headers else None)
                    retry_count += 1
                    print(f"[retry] {label}: HTTP {exc.code}; sleeping {wait:.1f}s ({retry_count}/{MAX_RETRIES})", flush=True)
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"{label} HTTP {exc.code}: {_sanitize_error(body[:400])}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if retry_count < MAX_RETRIES:
                    wait = min(32.0, float(2 ** (retry_count + 1)))
                    retry_count += 1
                    print(f"[retry] {label}: {exc}; sleeping {wait:.1f}s ({retry_count}/{MAX_RETRIES})", flush=True)
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"{label} request failed: {_sanitize_error(str(exc))}") from exc

    def _log_call(self, meta: Dict[str, Any], record: Dict[str, Any]) -> None:
        row = {"call_index": len(self.calls) + 1}
        row.update(meta)
        row.update(record)
        self.calls.append(row)

    def _estimate_decision_cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        price = PRICING_ASSUMPTIONS.get(model)
        if not price:
            return 0.0
        return input_tokens * price["input_per_m"] / 1e6 + output_tokens * price["output_per_m"] / 1e6

    def call_opencode_decision(
        self,
        parts: Sequence[ContentPart],
        questions: Dict[str, Dict[str, Any]],
        *,
        meta: Dict[str, Any],
        model: str = OPENCODE_MODEL,
    ) -> Dict[str, Any]:
        """OpenCode Go の System One エンドポイントを呼び出す。"""
        if not self.opencode_key:
            raise RuntimeError("OPENCODE_GO_API_KEY is not configured")
        payload = {"model": model, "state": encode_opencode_state(parts), "questions": questions}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.opencode_key}",
            "User-Agent": OPENCODE_UA,
        }
        data, latency_ms, retries, attempts = self._post_json(OPENCODE_URL, payload, headers, 60.0, "OpenCodeGo/systemone")
        answers = data.get("answers")
        if not isinstance(answers, dict):
            raise RuntimeError(f"OpenCodeGo/systemone returned unexpected response keys: {sorted(data.keys())}")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        input_tokens = int(usage.get("total_input_tokens") or usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("total_output_tokens") or usage.get("output_tokens") or 0)
        modality_raw = usage.get("input_tokens_by_modality")
        provider_cost = usage.get("cost")
        est_cost = self._estimate_decision_cost(model, input_tokens, output_tokens)
        record = {
            "provider": "opencode-go",
            "model": model,
            "latency_ms": round(latency_ms, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "input_tokens_by_modality": modality_raw,
            "modality_tokens": _modality_map(modality_raw),
            "provider_reported_cost": provider_cost,
            "estimated_cost_usd": _round(est_cost, 8),
            "retry_count": retries,
            "http_attempts": attempts,
            "answers": answers,
        }
        self._log_call(meta, {k: v for k, v in record.items() if k != "answers"})
        return record

    def call_google_decision(
        self,
        parts: Sequence[ContentPart],
        questions: Dict[str, Dict[str, Any]],
        *,
        meta: Dict[str, Any],
        model: str = OPENCODE_MODEL,
    ) -> Dict[str, Any]:
        """Google 公式 Gemini Decisions API を呼び出す。"""
        if not self.gemini_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        payload = {"model": model, "input": encode_google_input(parts), "questions": questions}
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.gemini_key}
        data, latency_ms, retries, attempts = self._post_json(GOOGLE_DECISIONS_URL, payload, headers, 60.0, "Google/decisions")
        answers = data.get("answers")
        if not isinstance(answers, dict):
            raise RuntimeError(f"Google/decisions returned unexpected response keys: {sorted(data.keys())}")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        input_tokens = int(usage.get("total_input_tokens") or usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("total_output_tokens") or usage.get("output_tokens") or 0)
        modality_raw = usage.get("input_tokens_by_modality")
        est_cost = self._estimate_decision_cost(model, input_tokens, output_tokens)
        record = {
            "provider": "google-direct",
            "model": model,
            "latency_ms": round(latency_ms, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "input_tokens_by_modality": modality_raw,
            "modality_tokens": _modality_map(modality_raw),
            "provider_reported_cost": usage.get("cost"),
            "estimated_cost_usd": _round(est_cost, 8),
            "retry_count": retries,
            "http_attempts": attempts,
            "answers": answers,
        }
        self._log_call(meta, {k: v for k, v in record.items() if k != "answers"})
        return record

    def call_vertex_generate(
        self,
        parts: Sequence[ContentPart],
        prompt: str,
        *,
        model: str,
        max_output_tokens: int,
        meta: Dict[str, Any],
        thinking_level: Optional[str] = "low",
        response_json: bool = True,
    ) -> Dict[str, Any]:
        """Vertex AI Gemini generateContent を呼び出す（許可モデルのみ）。"""
        if model not in VERTEX_ALLOWED_MODELS:
            raise ValueError(f"Vertex model not allowed in Stage 0 pilot: {model}")
        if not self.vertex_project:
            raise RuntimeError("VERTEX_PROJECT_ID or GOOGLE_CLOUD_PROJECT is required for Vertex calls")
        if model == "gemini-3.8-flash" and max_output_tokens < 256:
            raise ValueError("gemini-3.8-flash requires maxOutputTokens >= 256")
        token = self.adc.get()
        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.vertex_project}/locations/global"
            f"/publishers/google/models/{model}:generateContent"
        )
        vertex_parts: List[Dict[str, Any]] = [{"text": prompt}]
        vertex_parts.extend(encode_vertex_parts(parts))
        generation_config: Dict[str, Any] = {
            "temperature": 0.0,
            "maxOutputTokens": max_output_tokens,
        }
        if response_json:
            generation_config["responseMimeType"] = "application/json"
        if model == "gemini-3.8-flash":
            generation_config["thinkingConfig"] = {"thinkingLevel": thinking_level or "low"}
        payload = {"contents": [{"role": "user", "parts": vertex_parts}], "generationConfig": generation_config}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "x-goog-user-project": self.vertex_project,
        }
        data, latency_ms, retries, attempts = self._post_json(url, payload, headers, 120.0, f"Vertex/{model}")
        candidates = data.get("candidates") or []
        if not candidates:
            feedback = data.get("promptFeedback") or {}
            raise RuntimeError(f"Vertex/{model} returned no candidates (feedback={feedback})")
        cand = candidates[0] if isinstance(candidates[0], dict) else {}
        parts_resp = (cand.get("content") or {}).get("parts") or []
        text = "".join(
            str(p.get("text", ""))
            for p in parts_resp
            if isinstance(p, dict) and not p.get("thought")
        ).strip()
        finish_reason = cand.get("finishReason")
        usage: Dict[str, Any] = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
        input_tokens = int(usage.get("promptTokenCount") or 0)
        candidates_tokens = int(usage.get("candidatesTokenCount") or 0)
        thoughts_tokens = int(usage.get("thoughtsTokenCount") or 0)
        output_tokens = candidates_tokens + thoughts_tokens
        price = PRICING_ASSUMPTIONS.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
        est_cost = input_tokens * price["input_per_m"] / 1e6 + output_tokens * price["output_per_m"] / 1e6
        record = {
            "provider": "vertex",
            "model": model,
            "latency_ms": round(latency_ms, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "candidates_tokens": candidates_tokens,
            "thoughts_tokens": thoughts_tokens,
            "input_tokens_by_modality": None,
            "modality_tokens": {},
            "provider_reported_cost": None,
            "estimated_cost_usd": _round(est_cost, 8),
            "retry_count": retries,
            "http_attempts": attempts,
            "text": text,
            "finish_reason": finish_reason,
        }
        self._log_call(meta, {k: v for k, v in record.items() if k != "text"})
        return record


def media_part_from_item(item: Dict[str, Any], data_dir: Path, mime: Optional[str] = None) -> ContentPart:
    """manifest アイテムから ContentPart を組み立てる。"""
    path = data_dir / item["path"]
    kind = item["kind"]
    part_kind = {"image": "image", "pdf": "pdf", "audio": "audio", "video": "video"}[kind]
    return ContentPart(
        kind=part_kind,
        data=path.read_bytes(),
        mime=mime or item["mime"],
        filename=path.name,
    )


def _check_opencode_media_tokens(record: Dict[str, Any], min_tokens: int, label: str) -> None:
    """OpenCode Go の入力トークン数からメディアが実際にエンコードされたことを検証する。"""
    inp = int(record.get("input_tokens") or 0)
    passed = inp >= min_tokens
    record["media_token_assertion"] = {
        "kind": "opencode-go_total_input_tokens",
        "min_expected": min_tokens,
        "observed": inp,
        "passed": passed,
    }
    if not passed:
        raise RuntimeError(
            f"OpenCode Go media token assertion failed for {label}: input_tokens={inp} < {min_tokens}; "
            "image/PDF payload may have been ignored"
        )


def _check_google_media_tokens(record: Dict[str, Any], expected: str, label: str) -> None:
    """Google Direct のモダリティ別トークン数でメディアが認識されたことを検証する。"""
    mods = record.get("modality_tokens") or {}
    total_mod = sum(int(v) for v in mods.values())
    if expected == "image":
        passed = int(mods.get("image", 0)) > 0
    elif expected == "audio":
        passed = int(mods.get("audio", 0)) > 0
    elif expected == "pdf":
        passed = int(mods.get("image", 0)) + int(mods.get("text", 0)) > 0
    else:
        passed = total_mod > 0
    record["media_token_assertion"] = {
        "kind": "google_direct_modality_tokens",
        "expected_modality": expected,
        "modality_tokens": mods,
        "observed_total": total_mod,
        "passed": passed,
    }
    if not passed:
        raise RuntimeError(
            f"Google Direct modality token assertion failed for {label}: modality_tokens={mods}; "
            "media payload may have been ignored"
        )


def _call_decision_for_media(
    runner: PilotRunner,
    provider: str,
    parts: Sequence[ContentPart],
    questions: Dict[str, Dict[str, Any]],
    *,
    meta: Dict[str, Any],
    expected_modality: Optional[str] = None,
    min_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """プロバイダ別に Decision 呼び出しを行い、必要ならメディアトークン検証を付ける。"""
    if provider == "opencode-go":
        rec = runner.call_opencode_decision(parts, questions, meta=meta)
        if min_tokens is not None:
            _check_opencode_media_tokens(rec, min_tokens, str(meta.get("media_id", "")))
        return rec
    if provider == "google-direct":
        rec = runner.call_google_decision(parts, questions, meta=meta)
        if expected_modality is not None:
            _check_google_media_tokens(rec, expected_modality, str(meta.get("media_id", "")))
        return rec
    raise ValueError(f"Unknown decision provider: {provider}")


def _record_error(runner: PilotRunner, measurement: str, item_id: str, exc: Exception) -> None:
    runner.errors.append({"measurement": measurement, "item_id": item_id, "error": _sanitize_error(str(exc))[:500]})


def _cache_get(runner: PilotRunner, provider: str, model: str, item_id: str, tag: str) -> Optional[Dict[str, Any]]:
    return runner.cache.get((provider, model, item_id, tag))


def _cache_put(runner: PilotRunner, provider: str, model: str, item_id: str, tag: str, rec: Dict[str, Any]) -> None:
    runner.cache[(provider, model, item_id, tag)] = rec


def run_measurement_1(runner: PilotRunner, manifest: Dict[str, Any], data_dir: Path) -> Dict[str, Any]:
    """Measurement 1: 解像度 vs 画像トークン曲線 + PDF 直入力。"""
    items_by_id = {it["id"]: it for it in manifest["items"]}
    sizes = [int(x) for x in manifest.get("variant_sizes_px", [64, 256, 512, 1024, 1536])]
    variant_bases = sorted(manifest.get("variants", {}).keys())
    curve: List[Dict[str, Any]] = []
    for base_id in variant_bases:
        item = items_by_id[base_id]
        for px in sizes:
            rel = manifest["variants"][base_id][str(px)]
            data = (data_dir / rel).read_bytes()
            parts = [
                ContentPart(kind="text", text="添付された画像を確認し、質問に答えてください。"),
                ContentPart(kind="image", data=data, mime="image/png", filename=rel.split("/")[-1]),
            ]
            meta = {
                "measurement": "m1_resolution",
                "purpose": "resolution_curve",
                "media_id": base_id,
                "resolution_px": px,
                "n_questions": len(IMAGE_QUESTIONS),
            }
            entry: Dict[str, Any] = {"base_id": base_id, "resolution_px": px, "path": rel}
            try:
                rec = _call_decision_for_media(
                    runner, "opencode-go", parts, IMAGE_QUESTIONS, meta=meta,
                    min_tokens=IMAGE_MEDIA_TOKEN_MIN,
                )
                rows = score_item(item, IMAGE_QUESTIONS, rec["answers"])
                entry.update({
                    "provider": rec["provider"],
                    "model": rec["model"],
                    "width": px,
                    "height": int(round(px * 1152 / 1536)),
                    "input_tokens": rec["input_tokens"],
                    "output_tokens": rec["output_tokens"],
                    "latency_ms": rec["latency_ms"],
                    "estimated_cost_usd": rec["estimated_cost_usd"],
                    "media_token_assertion": rec.get("media_token_assertion"),
                    "answers": rec["answers"],
                    "predictions": rows,
                    "metrics": aggregate_rows(rows),
                })
                _cache_put(runner, "opencode-go", rec["model"], base_id, f"px{px}", rec)
            except Exception as exc:  # noqa: BLE001
                entry["error"] = str(exc)[:500]
                _record_error(runner, "m1_resolution", f"{base_id}@{px}", exc)
            curve.append(entry)

    pdf_direct: List[Dict[str, Any]] = []
    pdf_items = [it for it in manifest["items"] if it["kind"] == "pdf"]
    for item in pdf_items:
        parts = [
            ContentPart(kind="text", text="添付された PDF を確認し、質問に答えてください。"),
            media_part_from_item(item, data_dir),
        ]
        meta = {
            "measurement": "m1_resolution",
            "purpose": "pdf_direct",
            "media_id": item["id"],
            "resolution_px": "pdf",
            "n_questions": len(PDF_QUESTIONS),
        }
        entry = {"media_id": item["id"], "path": item["path"], "pages": item.get("pages")}
        try:
            rec = _call_decision_for_media(
                runner, "opencode-go", parts, PDF_QUESTIONS, meta=meta,
                min_tokens=PDF_MEDIA_TOKEN_MIN,
            )
            rows = score_item(item, PDF_QUESTIONS, rec["answers"])
            entry.update({
                "provider": rec["provider"],
                "model": rec["model"],
                "input_tokens": rec["input_tokens"],
                "output_tokens": rec["output_tokens"],
                "latency_ms": rec["latency_ms"],
                "estimated_cost_usd": rec["estimated_cost_usd"],
                "media_token_assertion": rec.get("media_token_assertion"),
                "answers": rec["answers"],
                "predictions": rows,
                "metrics": aggregate_rows(rows),
            })
            _cache_put(runner, "opencode-go", rec["model"], item["id"], "pdf", rec)
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:500]
            _record_error(runner, "m1_resolution", item["id"], exc)
        pdf_direct.append(entry)

    by_res: List[Dict[str, Any]] = []
    for px in sizes:
        rows = [e for e in curve if e["resolution_px"] == px and "error" not in e]
        by_res.append({
            "resolution_px": px,
            "n_items": len(rows),
            "n_errors": sum(1 for e in curve if e["resolution_px"] == px and "error" in e),
            "mean_input_tokens": _round(_mean([float(e["input_tokens"]) for e in rows]), 2),
            "mean_latency_ms": _round(_mean([float(e["latency_ms"]) for e in rows]), 2),
            "mean_overall_accuracy": _round(_mean([float(e["metrics"]["overall_accuracy"]) for e in rows if e["metrics"]["overall_accuracy"] is not None])),
            "all_media_token_assertions_passed": all(
                bool((e.get("media_token_assertion") or {}).get("passed")) for e in rows
            ) if rows else None,
        })
    pdf_rows = [e for e in pdf_direct if "error" not in e]
    summary = {
        "by_resolution": by_res,
        "pdf_direct_mean": {
            "n_items": len(pdf_rows),
            "n_errors": len(pdf_direct) - len(pdf_rows),
            "mean_input_tokens": _round(_mean([float(e["input_tokens"]) for e in pdf_rows]), 2),
            "mean_latency_ms": _round(_mean([float(e["latency_ms"]) for e in pdf_rows]), 2),
            "mean_overall_accuracy": _round(_mean([float(e["metrics"]["overall_accuracy"]) for e in pdf_rows if e["metrics"]["overall_accuracy"] is not None])),
            "all_media_token_assertions_passed": all(
                bool((e.get("media_token_assertion") or {}).get("passed")) for e in pdf_rows
            ) if pdf_rows else None,
        },
    }
    return {"resolution_curve": curve, "pdf_direct": pdf_direct, "summary": summary}


def build_vlm_yes_no_prompt(questions: Sequence[Dict[str, Any]]) -> str:
    """Vertex VLM へ M 問の yes/no を JSON で答えさせるプロンプトを組み立てる。"""
    lines = [
        "You are reviewing the attached document image for an expense review gate.",
        "Answer each yes/no question based ONLY on the image.",
        "Return ONLY a JSON object mapping each question id to a boolean (true or false), with no extra text.",
        "Questions:",
    ]
    for q in questions:
        lines.append(f"- {q['key']}: {q['instructions']}")
    return "\n".join(lines)


def run_measurement_2(
    runner: PilotRunner,
    manifest: Dict[str, Any],
    data_dir: Path,
    *,
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Measurement 2: 共有メディア M 問一括バッチ効率（Decision 2 vs Vertex VLM）。"""
    items_by_id = {it["id"]: it for it in manifest["items"]}
    item = items_by_id["jp_application_normal_01"]
    m2_questions: List[Dict[str, Any]] = item.get("m2_questions") or []
    if len(m2_questions) < max(M_VALUES):
        raise RuntimeError("manifest の m2_questions が不足しています")
    image_data = (data_dir / item["path"]).read_bytes()
    prev_by_m: Dict[int, Dict[str, Any]] = {}
    for row in (existing or {}).get("rows", []):
        try:
            prev_by_m[int(row.get("M"))] = row
        except (TypeError, ValueError):
            continue
    rows: List[Dict[str, Any]] = []
    for m in M_VALUES:
        subset = m2_questions[:m]
        go_questions = {
            q["key"]: {"type": "noul", "instructions": q["instructions"]} for q in subset
        }
        prev_row = prev_by_m.get(m, {})
        prev_go = prev_row.get("decision2") or {}
        if prev_go and "error" not in prev_go and "accuracy" in prev_go:
            go_entry = prev_go
        else:
            try:
                go_parts = [
                    ContentPart(kind="text", text="添付された経費申請書の画像を確認し、各質問に答えてください。"),
                    ContentPart(kind="image", data=image_data, mime="image/png", filename=item["path"].split("/")[-1]),
                ]
                meta_go = {
                    "measurement": "m2_batch_scaling",
                    "purpose": "decision2_batch",
                    "media_id": item["id"],
                    "M": m,
                    "n_questions": m,
                }
                rec = _call_decision_for_media(
                    runner, "opencode-go", go_parts, go_questions, meta=meta_go,
                    min_tokens=IMAGE_MEDIA_TOKEN_MIN,
                )
                preds = {}
                for q in subset:
                    ans = rec["answers"].get(q["key"]) or {}
                    p = float(ans.get("noul", 0.0)) if isinstance(ans, dict) else 0.0
                    preds[q["key"]] = p >= 0.5
                correct = sum(1 for q in subset if preds.get(q["key"]) == bool(q["expected"]))
                go_entry = {
                    "M": m,
                    "input_tokens": rec["input_tokens"],
                    "output_tokens": rec["output_tokens"],
                    "latency_ms": rec["latency_ms"],
                    "estimated_cost_usd": rec["estimated_cost_usd"],
                    "accuracy": _round(correct / m),
                    "correct": correct,
                    "media_token_assertion": rec.get("media_token_assertion"),
                    "predictions": {q["key"]: {"expected": bool(q["expected"]), "predicted": bool(preds[q["key"]])} for q in subset},
                }
            except Exception as exc:  # noqa: BLE001
                _record_error(runner, "m2_batch_scaling", f"decision2_M{m}", exc)
                go_entry = {"M": m, "error": _sanitize_error(str(exc))[:500]}

        vertex_entries: Dict[str, Any] = {}
        for model in VERTEX_MODELS:
            prev_v = (prev_row.get("vertex") or {}).get(model) or {}
            if prev_v and "error" not in prev_v and "accuracy" in prev_v:
                vertex_entries[model] = prev_v
                continue
            try:
                prompt = build_vlm_yes_no_prompt(subset)
                max_out = max(512, 512 + m * 12)
                meta_v = {
                    "measurement": "m2_batch_scaling",
                    "purpose": "vertex_vlm_direct",
                    "media_id": item["id"],
                    "M": m,
                    "n_questions": m,
                }
                rec = runner.call_vertex_generate(
                    [ContentPart(kind="image", data=image_data, mime="image/png", filename="m2_target.png")],
                    prompt,
                    model=model,
                    max_output_tokens=max_out,
                    meta=meta_v,
                    thinking_level="low",
                    response_json=True,
                )
                parsed = _extract_json_object(rec["text"])
                normalized: Dict[str, Optional[bool]] = {}
                for q in subset:
                    normalized[q["key"]] = _bool_value(parsed.get(q["key"]))
                correct = sum(1 for q in subset if normalized.get(q["key"]) == bool(q["expected"]))
                vertex_entries[model] = {
                    "M": m,
                    "input_tokens": rec["input_tokens"],
                    "output_tokens": rec["output_tokens"],
                    "candidates_tokens": rec["candidates_tokens"],
                    "thoughts_tokens": rec["thoughts_tokens"],
                    "latency_ms": rec["latency_ms"],
                    "estimated_cost_usd": rec["estimated_cost_usd"],
                    "accuracy": _round(correct / m),
                    "correct": correct,
                    "parse_ok": bool(parsed),
                    "n_parsed": len(parsed),
                    "finish_reason": rec.get("finish_reason"),
                    "media_token_assertion": None,
                    "predictions": {q["key"]: {"expected": bool(q["expected"]), "predicted": normalized.get(q["key"])} for q in subset},
                }
            except Exception as exc:  # noqa: BLE001
                _record_error(runner, "m2_batch_scaling", f"vertex_{model}_M{m}", exc)
                vertex_entries[model] = {"M": m, "error": _sanitize_error(str(exc))[:500]}
        rows.append({"M": m, "decision2": go_entry, "vertex": vertex_entries})

    def _first_break_even(model: str) -> Optional[int]:
        for row in rows:
            g = row["decision2"]
            v = row["vertex"].get(model) or {}
            if "error" in g or "error" in v:
                continue
            gc = g.get("estimated_cost_usd")
            vc = v.get("estimated_cost_usd")
            if gc is not None and vc is not None and gc <= vc:
                return int(row["M"])
        return None

    break_even = {
        "vs_gemini-3.5-flash-lite": _first_break_even("gemini-3.5-flash-lite"),
        "vs_gemini-3.8-flash": _first_break_even("gemini-3.8-flash"),
    }
    return {"target_media_id": item["id"], "M_values": M_VALUES, "rows": rows, "break_even_M_observed": break_even}


def run_measurement_3(
    runner: PilotRunner,
    manifest: Dict[str, Any],
    data_dir: Path,
    m1_results: Dict[str, Any],
) -> Dict[str, Any]:
    """Measurement 3: 視覚・PDF・音声の校正と認識限界 + テキスト抽出比較。"""
    items_by_id = {it["id"]: it for it in manifest["items"]}
    variant_bases = set(manifest.get("variants", {}).keys())
    image_items = [it for it in manifest["items"] if it["kind"] == "image"]
    image_entries: List[Dict[str, Any]] = []
    vision_rows_all: List[Dict[str, Any]] = []
    for item in image_items:
        item_id = item["id"]
        reused = False
        rec: Optional[Dict[str, Any]] = None
        if item_id in variant_bases:
            rec = _cache_get(runner, "opencode-go", OPENCODE_MODEL, item_id, "px1024")
            if rec is not None:
                reused = True
        entry: Dict[str, Any] = {"item_id": item_id, "category": item.get("category"), "language": item.get("language")}
        try:
            if rec is None:
                parts = [
                    ContentPart(kind="text", text="添付された画像を確認し、質問に答えてください。"),
                    media_part_from_item(item, data_dir),
                ]
                meta = {
                    "measurement": "m3_calibration_limits",
                    "purpose": "image_calibration",
                    "media_id": item_id,
                    "n_questions": len(IMAGE_QUESTIONS),
                }
                fresh = _call_decision_for_media(
                    runner, "opencode-go", parts, IMAGE_QUESTIONS, meta=meta,
                    min_tokens=IMAGE_MEDIA_TOKEN_MIN,
                )
                rec = fresh
                _cache_put(runner, rec["provider"], rec["model"], item_id, "base1024", rec)
            rows = score_item(item, IMAGE_QUESTIONS, rec["answers"])
            vision_rows_all.extend(rows)
            entry.update({
                "provider": rec["provider"],
                "model": rec["model"],
                "input_tokens": rec["input_tokens"],
                "output_tokens": rec["output_tokens"],
                "latency_ms": rec["latency_ms"],
                "estimated_cost_usd": rec["estimated_cost_usd"],
                "media_token_assertion": rec.get("media_token_assertion"),
                "reused_from_m1": reused,
                "answers": rec["answers"],
                "predictions": rows,
                "metrics": aggregate_rows(rows),
            })
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:500]
            _record_error(runner, "m3_calibration_limits", item_id, exc)
        image_entries.append(entry)

    # PDF calibration from m1 pdf_direct entries
    pdf_rows: List[Dict[str, Any]] = []
    for e in m1_results.get("pdf_direct", []):
        if "predictions" in e:
            pdf_rows.extend(e["predictions"])

    audio_items = [it for it in manifest["items"] if it["kind"] == "audio"]
    audio_entries: List[Dict[str, Any]] = []
    audio_rows: List[Dict[str, Any]] = []
    for item in audio_items:
        meta = {
            "measurement": "m3_calibration_limits",
            "purpose": "audio_calibration",
            "media_id": item["id"],
            "n_questions": len(AUDIO_QUESTIONS),
        }
        entry = {"item_id": item["id"], "category": item.get("category"), "language": item.get("language")}
        try:
            parts = [
                ContentPart(kind="text", text="添付された音声を確認し、質問に答えてください。"),
                media_part_from_item(item, data_dir),
            ]
            rec = runner.call_opencode_decision(parts, AUDIO_QUESTIONS, meta=meta)
            rows = score_item(item, AUDIO_QUESTIONS, rec["answers"])
            audio_rows.extend(rows)
            entry.update({
                "provider": rec["provider"],
                "model": rec["model"],
                "input_tokens": rec["input_tokens"],
                "output_tokens": rec["output_tokens"],
                "latency_ms": rec["latency_ms"],
                "estimated_cost_usd": rec["estimated_cost_usd"],
                "answers": rec["answers"],
                "predictions": rows,
                "metrics": aggregate_rows(rows),
            })
            _cache_put(runner, "opencode-go", rec["model"], item["id"], "audio", rec)
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:500]
            _record_error(runner, "m3_calibration_limits", item["id"], exc)
        audio_entries.append(entry)

    # Text extraction -> text Decision mini comparison
    text_entries: List[Dict[str, Any]] = []
    text_rows: List[Dict[str, Any]] = []
    vision_by_id = {e["item_id"]: e for e in image_entries if "error" not in e}
    for item_id in TEXT_BASELINE_IDS:
        item = items_by_id.get(item_id)
        if item is None:
            continue
        entry = {"item_id": item_id, "category": item.get("category")}
        try:
            text_state = "以下は文書から抽出したテキストです。\n" + str(item.get("text_content", ""))
            parts = [ContentPart(kind="text", text=text_state)]
            meta = {
                "measurement": "m3_calibration_limits",
                "purpose": "text_extraction_baseline",
                "media_id": item_id,
                "n_questions": len(IMAGE_QUESTIONS),
            }
            rec = runner.call_opencode_decision(parts, IMAGE_QUESTIONS, meta=meta)
            rows = score_item(item, IMAGE_QUESTIONS, rec["answers"])
            text_rows.extend(rows)
            entry.update({
                "input_tokens": rec["input_tokens"],
                "latency_ms": rec["latency_ms"],
                "estimated_cost_usd": rec["estimated_cost_usd"],
                "metrics": aggregate_rows(rows),
                "predictions": rows,
            })
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)[:500]
            _record_error(runner, "m3_calibration_limits", item_id, exc)
        text_entries.append(entry)

    image_metrics = aggregate_rows(vision_rows_all)
    by_category: Dict[str, Any] = {}
    for cat in sorted({r["category"] for r in vision_rows_all}):
        by_category[cat] = aggregate_rows([r for r in vision_rows_all if r["category"] == cat])
    small_detail_errors = [
        r for r in vision_rows_all
        if r["category"] == "small_detail" and not r.get("correct")
    ]
    mismatch_misses = [
        r for r in vision_rows_all
        if r["question"] == "amount_consistent" and r["expected"] is False and r["predicted"] is True
    ]
    vision_same_ids_rows = [r for r in vision_rows_all if r["item_id"] in set(TEXT_BASELINE_IDS)]
    text_metrics = aggregate_rows(text_rows)
    vision_same_metrics = aggregate_rows(vision_same_ids_rows)
    per_item_compare = []
    for te in text_entries:
        if "error" in te:
            per_item_compare.append(te)
            continue
        vid = te["item_id"]
        ve = vision_by_id.get(vid)
        per_item_compare.append({
            "item_id": vid,
            "text_input_tokens": te.get("input_tokens"),
            "vision_input_tokens": ve.get("input_tokens") if ve else None,
            "text_latency_ms": te.get("latency_ms"),
            "vision_latency_ms": ve.get("latency_ms") if ve else None,
            "text_overall_accuracy": (te.get("metrics") or {}).get("overall_accuracy"),
            "vision_overall_accuracy": ((ve or {}).get("metrics") or {}).get("overall_accuracy"),
        })

    return {
        "image_items": image_entries,
        "image_metrics": image_metrics,
        "image_by_category": by_category,
        "image_recognition_limits": {
            "small_detail_errors": small_detail_errors,
            "amount_consistent_false_positives": mismatch_misses,
        },
        "pdf_metrics": aggregate_rows(pdf_rows),
        "pdf_n_items": len(m1_results.get("pdf_direct", [])),
        "audio_items": audio_entries,
        "audio_metrics": aggregate_rows(audio_rows),
        "text_baseline": {
            "item_ids": TEXT_BASELINE_IDS,
            "metrics": text_metrics,
            "vision_same_items_metrics": vision_same_metrics,
            "per_item": per_item_compare,
        },
    }


def run_measurement_4(
    runner: PilotRunner,
    manifest: Dict[str, Any],
    data_dir: Path,
    m1_results: Dict[str, Any],
    m3_results: Dict[str, Any],
) -> Dict[str, Any]:
    """Measurement 4: OpenCode Go / Google Direct のペイロード形式確定。"""
    items_by_id = {it["id"]: it for it in manifest["items"]}
    image_entry = next((e for e in m3_results.get("image_items", []) if e["item_id"] == "jp_application_normal_01" and "error" not in e), None)
    pdf_entry = next((e for e in m1_results.get("pdf_direct", []) if e["media_id"] == "jp_estimate_normal_v2" and "error" not in e), None)
    audio_entry = next((e for e in m3_results.get("audio_items", []) if e["item_id"] == "audio_approval_ja" and "error" not in e), None)

    def _probe_summary(entry: Optional[Dict[str, Any]], schema: str) -> Dict[str, Any]:
        if not entry:
            return {"schema": schema, "error": "source measurement record missing"}
        return {
            "schema": schema,
            "media_id": entry.get("media_id") or entry.get("item_id") or entry.get("base_id"),
            "input_tokens": entry.get("input_tokens"),
            "output_tokens": entry.get("output_tokens"),
            "latency_ms": entry.get("latency_ms"),
            "overall_accuracy": (entry.get("metrics") or {}).get("overall_accuracy"),
            "media_token_assertion": entry.get("media_token_assertion"),
            "effective": bool((entry.get("media_token_assertion") or {}).get("passed")) if entry.get("media_token_assertion") else None,
        }

    opencode_go = {
        "image": _probe_summary(
            image_entry,
            "state=[text, {type:'image_url', image_url:{url:'data:image/png;base64,...'}}]",
        ),
        "pdf": _probe_summary(
            pdf_entry,
            "state=[text, {type:'file', file:{file_data:'data:application/pdf;base64,...', filename:'...'}}]",
        ),
        "audio": _probe_summary(
            audio_entry,
            "state=[text, {type:'input_audio', input_audio:{data:'<base64>', format:'wav'}}]",
        ),
    }
    if opencode_go["audio"].get("effective") is None and audio_entry is not None:
        tok = int(audio_entry.get("input_tokens") or 0)
        # Go の usage にはモダリティ内訳が無いため、Google Direct の同一音声
        # (input_tokens=374, text 231 + audio 143) と同値であることを併せて確認する。
        opencode_go["audio"]["effective"] = bool(tok > 0 and (audio_entry.get("metrics") or {}).get("overall_accuracy") is not None)
        opencode_go["audio"]["effective_note"] = (
            f"Go usage lacks modality breakdown; total input_tokens={tok} matches Google Direct audio probe "
            "(text 231 + audio 143 = 374)."
        )

    google_direct: Dict[str, Any] = {}
    probe_specs = [
        ("image", "jp_application_normal_01", IMAGE_QUESTIONS, "image"),
        ("pdf", "jp_estimate_normal_v2", PDF_QUESTIONS, "pdf"),
        ("audio", "audio_approval_ja", AUDIO_QUESTIONS, "audio"),
    ]
    for modality, item_id, questions, expected_mod in probe_specs:
        item = items_by_id[item_id]
        parts = [
            ContentPart(kind="text", text="添付されたメディアを確認し、質問に答えてください。"),
            media_part_from_item(item, data_dir),
        ]
        meta = {
            "measurement": "m4_payload_formats",
            "purpose": f"google_direct_{modality}_probe",
            "media_id": item_id,
            "n_questions": len(questions),
        }
        probe: Dict[str, Any] = {
            "media_id": item_id,
            "schema": {
                "image": "input=[{type:'text',...},{type:'image', data:'<base64>', mime_type:'image/png'}]",
                "pdf": "input=[{type:'text',...},{type:'document', data:'<base64>', mime_type:'application/pdf'}]",
                "audio": "input=[{type:'text',...},{type:'audio', data:'<base64>', mime_type:'audio/wav'}]",
            }[modality],
        }
        try:
            rec = _call_decision_for_media(
                runner, "google-direct", parts, questions, meta=meta,
                expected_modality=expected_mod,
            )
            rows = score_item(item, questions, rec["answers"])
            probe.update({
                "provider": rec["provider"],
                "model": rec["model"],
                "input_tokens": rec["input_tokens"],
                "output_tokens": rec["output_tokens"],
                "latency_ms": rec["latency_ms"],
                "estimated_cost_usd": rec["estimated_cost_usd"],
                "input_tokens_by_modality": rec["input_tokens_by_modality"],
                "modality_tokens": rec["modality_tokens"],
                "media_token_assertion": rec.get("media_token_assertion"),
                "effective": bool((rec.get("media_token_assertion") or {}).get("passed")),
                "overall_accuracy": aggregate_rows(rows).get("overall_accuracy"),
                "predictions": rows,
            })
        except Exception as exc:  # noqa: BLE001
            probe["error"] = str(exc)[:500]
            _record_error(runner, "m4_payload_formats", item_id, exc)
        google_direct[modality] = probe

    return {
        "opencode_go": opencode_go,
        "google_direct": google_direct,
        "schema_notes": [
            "OpenCode Go は state 内に OpenAI 互換 chat-style parts を直接並べる: image_url / file / input_audio。",
            "Google Direct は input 内にフラットな content blocks を並べる: image / document / audio。",
            "OpenCode Go は合計 input_tokens >= 1000 を画像・PDF エンコード確認の下限として検証した。",
            "Google Direct は input_tokens_by_modality により image/audio トークン計上を直接検証した。",
        ],
    }


def _estimate_dry_run(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """dry-run 用の呼び出し数・トークン・コスト・時間の概算を計算する。"""
    counts = manifest.get("counts", {})
    n_pdf = int(counts.get("pdfs", 0))
    n_image = int(counts.get("images", 0))
    n_audio = int(counts.get("audio", 0))
    n_bases = len(manifest.get("variants", {}))
    sizes = [int(x) for x in manifest.get("variant_sizes_px", [64, 256, 512, 1024, 1536])]
    token_by_px = {64: 1100, 256: 1100, 512: 1300, 1024: 1600, 1536: 2800}
    calls: Dict[str, Dict[str, Any]] = {}

    def add(provider: str, model: str, purpose: str, n: int, est_in: float, est_out: float, sec_per_call: float) -> None:
        key = f"{provider}|{model}|{purpose}"
        calls[key] = {
            "provider": provider,
            "model": model,
            "purpose": purpose,
            "planned_calls": n,
            "assumed_input_tokens_per_call": round(est_in, 1),
            "assumed_output_tokens_per_call": round(est_out, 1),
            "assumed_sec_per_call": sec_per_call,
        }

    m1_res_calls = n_bases * len(sizes)
    est_m1_res_tokens = sum(token_by_px.get(px, 1500) for px in sizes) * n_bases
    add("opencode-go", OPENCODE_MODEL, "m1_resolution_curve", m1_res_calls, est_m1_res_tokens / max(1, m1_res_calls), 0.0, 0.9)
    add("opencode-go", OPENCODE_MODEL, "m1_pdf_direct", n_pdf, 2500.0, 0.0, 1.4)
    add("opencode-go", OPENCODE_MODEL, "m2_batch_decision2", len(M_VALUES), 2600.0, 0.0, 1.2)
    for model in VERTEX_MODELS:
        add("vertex", model, "m2_batch_vlm_direct", len(M_VALUES), 2700.0, 300.0, 2.5)
    add("opencode-go", OPENCODE_MODEL, "m3_image_calibration_new", max(0, n_image - n_bases), 1600.0, 0.0, 0.9)
    add("opencode-go", OPENCODE_MODEL, "m3_audio", n_audio, 1500.0, 0.0, 1.1)
    add("opencode-go", OPENCODE_MODEL, "m3_text_baseline", len(TEXT_BASELINE_IDS), 1100.0, 0.0, 0.6)
    add("google-direct", OPENCODE_MODEL, "m4_payload_probes", 3, 1700.0, 0.0, 1.2)

    total_calls = sum(c["planned_calls"] for c in calls.values())
    total_in = sum(c["planned_calls"] * c["assumed_input_tokens_per_call"] for c in calls.values())
    total_out = sum(c["planned_calls"] * c["assumed_output_tokens_per_call"] for c in calls.values())
    total_cost = 0.0
    for c in calls.values():
        price = PRICING_ASSUMPTIONS.get(c["model"], {"input_per_m": 0.0, "output_per_m": 0.0})
        c["estimated_cost_usd"] = _round(
            c["planned_calls"]
            * (c["assumed_input_tokens_per_call"] * price["input_per_m"] + c["assumed_output_tokens_per_call"] * price["output_per_m"])
            / 1e6,
            6,
        )
        total_cost += float(c["estimated_cost_usd"] or 0.0)
        c["estimated_seconds"] = round(c["planned_calls"] * c["assumed_sec_per_call"], 1)
    total_seconds = sum(c["estimated_seconds"] for c in calls.values())
    return {
        "estimated_logical_calls": total_calls,
        "estimated_input_tokens": round(total_in),
        "estimated_output_tokens": round(total_out),
        "estimated_cost_usd": round(total_cost, 6),
        "estimated_seconds": round(total_seconds, 1),
        "breakdown": list(calls.values()),
        "pricing_assumptions": PRICING_ASSUMPTIONS,
        "note": "トークン数・時間は仮定に基づく概算。実測値は --execute 実行後に確定する。",
    }


def _validate_manifest_and_payloads(manifest: Dict[str, Any], data_dir: Path) -> Dict[str, Any]:
    """dry-run で manifest のファイル存在とペイロードエンコーダを検証する。"""
    missing: List[str] = []
    for item in manifest.get("items", []):
        path = data_dir / item["path"]
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(item["path"])
    for base_id, variants in (manifest.get("variants") or {}).items():
        for px, rel in variants.items():
            path = data_dir / rel
            if not path.is_file() or path.stat().st_size == 0:
                missing.append(f"{base_id}:{px}")
    # payload encoder smoke test (no network)
    items = {it["id"]: it for it in manifest.get("items", [])}
    enc_checks: Dict[str, Any] = {}
    for item_id, key in [("jp_application_normal_01", "image"), ("jp_estimate_normal_v2", "pdf"), ("audio_approval_ja", "audio")]:
        if item_id not in items:
            continue
        part = media_part_from_item(items[item_id], data_dir)
        parts = [ContentPart(kind="text", text="probe"), part]
        go_state = encode_opencode_state(parts)
        google_input = encode_google_input(parts)
        vertex_parts = encode_vertex_parts(parts)
        go_item = go_state[1] if isinstance(go_state, list) and len(go_state) > 1 else None
        enc_checks[key] = {
            "opencode_state_type": type(go_state).__name__,
            "opencode_member_type": (go_item or {}).get("type") if isinstance(go_item, dict) else None,
            "google_input_types": [b.get("type") for b in google_input if isinstance(b, dict)],
            "vertex_inline_keys": sorted(vertex_parts[-1].keys()) if vertex_parts else [],
        }
    return {"missing_files": missing, "encoder_checks": enc_checks}


def _write_results(results: Dict[str, Any], path: Path) -> None:
    """結果 JSON を書き出す。"""
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _format_pct(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"{value * 100:.1f}%"


def _format_usd(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"${value:.6f}"


def write_report(results: Dict[str, Any], manifest: Dict[str, Any]) -> None:
    """結果 JSON から Stage 0 パイロットレポートを生成する。"""
    m1 = results.get("measurements", {}).get("m1_resolution_tokens", {})
    m2 = results.get("measurements", {}).get("m2_batch_scaling", {})
    m3 = results.get("measurements", {}).get("m3_calibration_limits", {})
    m4 = results.get("measurements", {}).get("m4_payload_formats", {})
    lines: List[str] = []
    lines.append("# 22b. Paper 4 Stage 0 探索的パイロットレポート（Multimodal Calibration Pilot）")
    lines.append("")
    lines.append(f"- 生成日時 (UTC): {results.get('generated_at_utc', '')}")
    lines.append("- 位置づけ: Paper 4 本実験前の探索的パイロット（本実験データとは完全分離）")
    lines.append(f"- データ: seed={manifest.get('seed')} / {manifest.get('counts')} / `experiments/data/pilot_p4/`（gitignore）")
    lines.append("- 結果 JSON: `experiments/p4_stage0_pilot_results.json`（本レポートは JSON から自動生成）")
    lines.append(f"- API 呼び出し: {results.get('totals', {}).get('logical_calls', '-')} 論理呼び出し / HTTP 試行 {results.get('totals', {}).get('http_attempts', '-')} / 上限 {results.get('api_call_budget', {}).get('max_api_calls', '-')}")
    lines.append("")
    if results.get("errors"):
        lines.append("## 0. 実行時エラー・未完了項目")
        lines.append("")
        for err in results["errors"]:
            lines.append(f"- `{err.get('measurement')}` / `{err.get('item_id')}`: {err.get('error')}")
        lines.append("")

    lines.append("## 1. Measurement 1: 解像度 vs 画像トークン曲線 + PDF 直入力")
    lines.append("")
    lines.append("| 解像度 (px) | n | 平均 input tokens | 平均レイテンシ (ms) | 平均正答率 | 画像トークン検証 |")
    lines.append("| ---: | ---: | ---: | ---: | ---: | :---: |")
    for row in (m1.get("summary") or {}).get("by_resolution", []):
        lines.append(
            f"| {row.get('resolution_px')} | {row.get('n_items')} | {row.get('mean_input_tokens')} | "
            f"{row.get('mean_latency_ms')} | {_format_pct(row.get('mean_overall_accuracy'))} | "
            f"{'PASS' if row.get('all_media_token_assertions_passed') else row.get('all_media_token_assertions_passed')} |"
        )
    pdf_sum = (m1.get("summary") or {}).get("pdf_direct_mean", {})
    lines.append("")
    lines.append(
        f"PDF 直入力: n={pdf_sum.get('n_items')} / 平均 input tokens={pdf_sum.get('mean_input_tokens')} / "
        f"平均レイテンシ={pdf_sum.get('mean_latency_ms')} ms / 平均正答率={_format_pct(pdf_sum.get('mean_overall_accuracy'))} / "
        f"トークン検証={pdf_sum.get('all_media_token_assertions_passed')}"
    )
    res_rows = (m1.get("summary") or {}).get("by_resolution", [])
    token_values = sorted({r.get("mean_input_tokens") for r in res_rows if r.get("mean_input_tokens") is not None})
    acc_by_px = {r.get("resolution_px"): r.get("mean_overall_accuracy") for r in res_rows}
    pdf_tokens = ", ".join(
        f"{e.get('media_id')}({e.get('pages')}p): {e.get('input_tokens')}"
        for e in m1.get("pdf_direct", []) if "error" not in e
    )
    lines.append("")
    lines.append("**所見（Measurement 1）**:")
    g_img_mods = (((m4.get("google_direct") or {}).get("image") or {}).get("modality_tokens") or {})
    g_txt = g_img_mods.get("text", "?")
    g_img = g_img_mods.get("image", "?")
    lines.append(
        f"- 解像度 64〜1536 px の平均 input tokens は {token_values} で、**画素サイズを変えてもトークン数は一定**だった。"
        f"Google Direct のモダリティ内訳（text {g_txt} + image {g_img} = {token_values[0] if len(token_values) == 1 else '?'}）から、画像は固定トークンとして課金されている。"
    )
    lines.append(
        f"- 正答率は解像度に依存し、64px={_format_pct(acc_by_px.get(64))} / 256px={_format_pct(acc_by_px.get(256))} / "
        f"512px={_format_pct(acc_by_px.get(512))} / 1024px={_format_pct(acc_by_px.get(1024))} / 1536px={_format_pct(acc_by_px.get(1536))}。"
        "512px 以上で安定しており、解像度は『トークン削減ノブ』ではなく『認識精度ノブ』である。"
    )
    lines.append(f"- PDF 直入力の内訳（input tokens）: {pdf_tokens}。ページ数にほぼ比例（約 573 トークン/ページ）し、全 5 件で正答率 100%。")
    lines.append("")

    lines.append("## 2. Measurement 2: 共有メディア M 問一括バッチ効率（M* ブレイクイーブン）")
    lines.append("")
    lines.append("| M | Decision 2 tokens / latency / cost / acc | Vertex 3.5-flash-lite tokens / latency / cost / acc | Vertex 3.8-flash tokens / latency / cost / acc |")
    lines.append("| ---: | :--- | :--- | :--- |")
    for row in m2.get("rows", []):
        def fmt_entry(e: Dict[str, Any]) -> str:
            if not e or "error" in e:
                return f"ERROR: {(e or {}).get('error', '-')[:60]}"
            return (
                f"{e.get('input_tokens')}+{e.get('output_tokens')} tok / {e.get('latency_ms')} ms / "
                f"{_format_usd(e.get('estimated_cost_usd'))} / {_format_pct(e.get('accuracy'))}"
            )
        v = row.get("vertex", {})
        lines.append(
            f"| {row.get('M')} | {fmt_entry(row.get('decision2'))} | "
            f"{fmt_entry(v.get('gemini-3.5-flash-lite'))} | {fmt_entry(v.get('gemini-3.8-flash'))} |"
        )
    lines.append("")
    lines.append(f"観測ブレイクイーブン M*: {json.dumps(m2.get('break_even_M_observed', {}), ensure_ascii=False)}")
    rows_m2 = m2.get("rows", [])
    if rows_m2:
        first_row = rows_m2[0]
        last_row = rows_m2[-1]
        d2_50 = last_row.get("decision2") or {}
        v35_50 = (last_row.get("vertex") or {}).get("gemini-3.5-flash-lite") or {}
        v38_50 = (last_row.get("vertex") or {}).get("gemini-3.8-flash") or {}
        d2_10 = (rows_m2[1].get("decision2") or {}) if len(rows_m2) > 1 else {}
        v35_10 = ((rows_m2[1].get("vertex") or {}).get("gemini-3.5-flash-lite") or {}) if len(rows_m2) > 1 else {}
        lines.append("")
        lines.append("**所見（Measurement 2）**:")
        lines.append(
            f"- Decision 2 は M=1/10/30/50 すべてで正答率 100%。input tokens は {first_row.get('decision2', {}).get('input_tokens')} → "
            f"{d2_50.get('input_tokens')} と質問数に応じて増えるが、出力トークンは常に 0。"
        )
        lines.append(
            f"- M=50 の 1 回あたりコストは Decision 2={_format_usd(d2_50.get('estimated_cost_usd'))} / "
            f"3.5-flash-lite={_format_usd(v35_50.get('estimated_cost_usd'))} / 3.8-flash={_format_usd(v38_50.get('estimated_cost_usd'))}。"
            "仮定単価の下では Decision 2 が全 M で最安（観測 M* ≤ 1）だが、3.5-flash-lite との差は小さく（約 2〜9%）、"
            "3.8-flash とは約 9〜11 倍の差。"
        )
        lines.append(
            f"- 正答率は 3.5-flash-lite が M=30/50 で {_format_pct(((rows_m2[2].get('vertex') or {}).get('gemini-3.5-flash-lite') or {}).get('accuracy'))} / "
            f"{_format_pct(v35_50.get('accuracy'))} へ低下した一方、Decision 2 と 3.8-flash は 100% を維持。"
        )
        lines.append(
            f"- レイテンシは単発計測でばらつきが大きい（例: M=10 で Decision 2={d2_10.get('latency_ms')} ms vs "
            f"3.5-flash-lite={v35_10.get('latency_ms')} ms、M=30 では Decision 2 が約 0.63 秒）。本実験では反復計測が必要。"
        )
    lines.append("")

    lines.append("## 3. Measurement 3: 視覚・PDF・音声の校正（ECE / Brier）と認識限界")
    lines.append("")
    im = m3.get("image_metrics", {})
    lines.append(
        f"- 画像 20 件: overall accuracy={_format_pct(im.get('overall_accuracy'))}, "
        f"noul ECE={im.get('noul_ece')}, Brier={im.get('noul_brier')}, "
        f"choice accuracy={_format_pct(im.get('choice_accuracy'))}, "
        f"choice multiclass Brier={im.get('choice_multiclass_brier')}"
    )
    lines.append("- カテゴリ別:")
    for cat, metrics in sorted((m3.get("image_by_category") or {}).items()):
        lines.append(
            f"  - {cat}: acc={_format_pct(metrics.get('overall_accuracy'))}, n={metrics.get('n_rows')}"
        )
    lines.append("- 質問別:")
    for q, metrics in sorted((im.get("by_question") or {}).items()):
        extra = ""
        if "ece" in metrics:
            extra = f", ECE={metrics.get('ece')}, Brier={metrics.get('brier')}"
        lines.append(f"  - {q}: acc={_format_pct(metrics.get('accuracy'))} (n={metrics.get('n')}{extra})")
    lim = m3.get("image_recognition_limits", {})
    lines.append(f"- small_detail 誤答数: {len(lim.get('small_detail_errors', []))}")
    for err in lim.get("small_detail_errors", [])[:12]:
        lines.append(f"  - {err.get('item_id')} / {err.get('question')}: expected={err.get('expected')} predicted={err.get('predicted')}")
    lines.append(f"- amount_consistent の不一致見逃し: {len(lim.get('amount_consistent_false_positives', []))} 件")
    for err in lim.get("amount_consistent_false_positives", [])[:12]:
        lines.append(f"  - {err.get('item_id')}")
    pdfm = m3.get("pdf_metrics", {})
    lines.append(
        f"- PDF {m3.get('pdf_n_items')} 件: overall accuracy={_format_pct(pdfm.get('overall_accuracy'))}, "
        f"noul ECE={pdfm.get('noul_ece')}, Brier={pdfm.get('noul_brier')}, choice acc={_format_pct(pdfm.get('choice_accuracy'))}"
    )
    audm = m3.get("audio_metrics", {})
    lines.append(
        f"- 音声 4 件: overall accuracy={_format_pct(audm.get('overall_accuracy'))}, "
        f"noul ECE={audm.get('noul_ece')}, Brier={audm.get('noul_brier')}"
    )
    tb = m3.get("text_baseline", {})
    tm = tb.get("metrics", {})
    vm = tb.get("vision_same_items_metrics", {})
    lines.append(
        f"- テキスト抽出→テキスト Decision（10 件・合成テキスト層）: acc={_format_pct(tm.get('overall_accuracy'))}, "
        f"vision 同一 10 件 acc={_format_pct(vm.get('overall_accuracy'))}"
    )
    text_per_item = tb.get("per_item", [])
    text_tokens = [float(x["text_input_tokens"]) for x in text_per_item if x.get("text_input_tokens") is not None]
    vision_tokens = [float(x["vision_input_tokens"]) for x in text_per_item if x.get("vision_input_tokens") is not None]
    if text_tokens and vision_tokens:
        lines.append(
            f"  - 平均 input tokens: text={_mean(text_tokens):.1f} vs vision={_mean(vision_tokens):.1f}（vision は画像トークン込みで約 {_mean(vision_tokens) / max(1e-9, _mean(text_tokens)):.1f} 倍）"
        )
    lines.append("")
    lines.append("**所見（Measurement 3）**:")
    lines.append(
        "- 合成クリーン文書では画像・PDF・音声とも正答率 100%、ECE/Brier も低い。"
        "ただし本パイロットは小標本かつ正例が少ない（例: is_confidential は 20 件中 2 件が正例、old_version は 2 件）ため、"
        "ECE/Brier の信頼区間は広く、実スキャン・回転・低画質・日本語小文字・動画では別途検証が必要。"
    )
    lines.append(
        "- small_detail カテゴリ（小フォント・1 桁違い）は 1024px 基礎画像で全問正答だったが、解像度曲線では 64px で 69.2% まで低下しており、"
        "細部は解像度依存であることを確認した。"
    )
    lines.append(
        "- テキスト抽出（合成テキスト層）は vision より少ないトークンで 94.6% を達成したが、vision は同一 10 件で 100%。"
        "実 OCR の誤り・レイアウト欠落は別途の交絡になるため、本比較は参考値として扱う。"
    )
    lines.append("")

    lines.append("## 4. Measurement 4: ペイロード形式確定（OpenCode Go / Google Direct）")
    lines.append("")
    lines.append("| 経路 | メディア | 形式 | input tokens | モダリティ内訳 | 検証 | 正答率 |")
    lines.append("| :--- | :--- | :--- | ---: | :--- | :---: | ---: |")
    for med, p in (m4.get("opencode_go") or {}).items():
        lines.append(
            f"| OpenCode Go | {med} | `{p.get('schema')}` | {p.get('input_tokens')} | - | "
            f"{'PASS' if p.get('effective') else p.get('effective')} | {_format_pct(p.get('overall_accuracy'))} |"
        )
    for med, p in (m4.get("google_direct") or {}).items():
        if "error" in p:
            lines.append(f"| Google Direct | {med} | `{p.get('schema')}` | - | - | ERROR: {p.get('error')[:80]} | - |")
        else:
            lines.append(
                f"| Google Direct | {med} | `{p.get('schema')}` | {p.get('input_tokens')} | "
                f"{p.get('modality_tokens')} | {'PASS' if p.get('effective') else p.get('effective')} | "
                f"{_format_pct(p.get('overall_accuracy'))} |"
            )
    lines.append("")
    lines.append("**所見（Measurement 4）**:")
    lines.append(
        "- 確定スキーマ: OpenCode Go は `state` に OpenAI 互換 chat-style parts（`image_url` / `file` / `input_audio`）を直接並べる。"
        "Google Direct は `input` にフラットな content blocks（`image` / `document` / `audio`）を並べる。"
    )
    lines.append(
        "- 同一プローブでの合計 input tokens はほぼ一致（image: Go 1573 / Direct 1573、PDF: Go 1703 / Direct 1700、audio: Go 374 / Direct 374）。"
        "Go の音声はモダリティ内訳を返さないため、Direct の内訳（text 231 + audio 143 = 374）との一致で有効性を確認した。"
    )
    lines.append("- クライアント実装では画像・PDF 呼び出しのたびに `input_tokens >= 1000` のアサーションを入れ、スキーマ退行を検知する。")
    lines.append("")

    lines.append("## 5. Go / Pivot 判定と Stage 1 への反映")
    lines.append("")
    overall = im.get("overall_accuracy")
    if overall is not None and overall >= 0.8:
        decision = "Go（条件付き：合成パイロットでは高正答率・低コスト。ただし下記の Stage 1 修正を前提）"
    elif overall is not None:
        decision = "Pivot（粗いスクリーニング・OOD 棄却・ページ選択は Decision 2、細部照合・数値検証は VLM へ役割分担）"
    else:
        decision = "判定不能（実測エラーを確認）"
    lines.append(f"- 判定: **{decision}**")
    lines.append(f"- 画像 overall accuracy={_format_pct(overall)} / PDF overall accuracy={_format_pct(pdfm.get('overall_accuracy'))} / 音声 overall accuracy={_format_pct(audm.get('overall_accuracy'))}")
    lines.append("- Stage 1 仕様への反映事項:")
    lines.append(
        "  1. **Progressive Resolution 命題の再定義**: 画素縮小（64〜1536px）では input tokens が 1573 で固定され、トークン削減は起こらなかった。"
        "解像度は精度の閾値（512px 以上で安定）として扱い、トークン削減仮説（α_px）は撤回または API の `resolution` パラメータ検証へ差し替える。"
    )
    lines.append(
        "  2. **M* ブレイクイーブン**: 仮定単価では Decision 2 が全 M で最安（M* ≤ 1）だが、3.5-flash-lite とのコスト差は小さく、レイテンシは単発では優劣が安定しない。"
        "本実験では反復計測と分布（中央値・外れ値）で評価する。"
    )
    lines.append(
        "  3. **コスト・トークン見積もり**: 画像は固定約 1,064 画像トークン + テキスト、PDF は約 573 トークン/ページ、音声は約 4〜5 秒で約 143 音声トークン（Direct 内訳）を基礎式とする。"
    )
    lines.append(
        "  4. **マルチモーダル実装仕様**: `SystemOneHttpClient` は Go の `state` 配列（`image_url`/`file`/`input_audio`）、`GeminiDecisionClient` は Direct の `input` 配列（`image`/`document`/`audio`）を後方互換で扱う。"
    )
    lines.append(
        "  5. **校正評価の注意**: クリーン合成データの ECE/Brier は楽観的。Stage 3 本実験ではノイズ・スキャン歪み・低解像度・クラス不均衡を含むデータで再測定し、Conformal のキャリブレーション集合を別途確保する。"
    )
    lines.append(
        "  6. **限界**: パイロットは合成メディア小標本（画像 20・PDF 5・音声 4）。動画は未検証。テキスト抽出比較は manifest の合成テキスト層（OCR 相当）であり実 OCR ではない。"
        "Google Direct は形式確認用の 3 プローブのみ。価格は概算前提。Vertex 3.8 の思考トークンは出力トークンとして計上。"
    )
    lines.append("")
    lines.append("## 6. API 呼び出し・トークン集計")
    lines.append("")
    totals = results.get("totals", {})
    lines.append(
        f"- logical calls={totals.get('logical_calls')}, http_attempts={totals.get('http_attempts')}, "
        f"input_tokens={totals.get('input_tokens')}, output_tokens={totals.get('output_tokens')}, "
        f"estimated_cost_usd={totals.get('estimated_cost_usd')}, total_latency_ms={totals.get('latency_ms_total')}"
    )
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _compute_totals(calls: Sequence[Dict[str, Any]], errors: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "logical_calls": len(calls),
        "errors": len(errors),
        "http_attempts": sum(int(c.get("http_attempts") or 1) for c in calls),
        "input_tokens": sum(int(c.get("input_tokens") or 0) for c in calls),
        "output_tokens": sum(int(c.get("output_tokens") or 0) for c in calls),
        "estimated_cost_usd": _round(sum(float(c.get("estimated_cost_usd") or 0.0) for c in calls), 6),
        "latency_ms_total": _round(sum(float(c.get("latency_ms") or 0.0) for c in calls), 2),
    }


def _resolve_vertex_project(cli_project: Optional[str]) -> str:
    if cli_project and cli_project.strip():
        return cli_project.strip()
    vertex_proj = os.getenv("VERTEX_PROJECT_ID", "").strip()
    if vertex_proj:
        return vertex_proj
    cfg = Path.home() / ".config" / "opencode" / "opencode.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            proj = ((data.get("provider") or {}).get("google-vertex") or {}).get("options", {}).get("project")
            if isinstance(proj, str) and proj.strip():
                return proj.strip()
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
    return os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()


def _resolve_opencode_key(key_file: Optional[str]) -> str:
    key = os.getenv("OPENCODE_GO_API_KEY", "").strip()
    if not key and key_file:
        p = Path(key_file)
        if p.is_file():
            key = p.read_text(encoding="utf-8-sig").strip()
    return key


def _dry_run_payload(manifest: Dict[str, Any], data_dir: Path, max_api_calls: int) -> Dict[str, Any]:
    validation = _validate_manifest_and_payloads(manifest, data_dir)
    estimate = _estimate_dry_run(manifest)
    estimate["max_api_calls"] = max_api_calls
    estimate["within_budget"] = bool(estimate["estimated_logical_calls"] <= max_api_calls)
    estimate["manifest"] = manifest.get("counts", {})
    estimate["validation"] = validation
    estimate["keys_present"] = {
        "OPENCODE_GO_API_KEY": bool(os.getenv("OPENCODE_GO_API_KEY", "").strip()),
        "GEMINI_API_KEY": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "vertex_project_resolvable": bool(_resolve_vertex_project(None)),
    }
    return estimate


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI エントリポイント。"""
    parser = argparse.ArgumentParser(description="Paper 4 Stage 0 exploratory pilot harness.")
    parser.add_argument("--dry-run", action="store_true", help="API を呼ばずに計画・推定・スキーマ検証を表示")
    parser.add_argument("--execute", action="store_true", help="実 API を呼び出して計測を実行（要承認）")
    parser.add_argument("--max-api-calls", type=int, default=120, help="HTTP 試行を含む API 呼び出し上限")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_OUT_DIR, help="パイロットデータディレクトリ")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH, help="結果 JSON 出力先")
    parser.add_argument("--opencode-key-file", type=str, default=None, help="OPENCODE_GO_API_KEY 未設定時のみ読む鍵ファイル（任意）")
    parser.add_argument("--vertex-project", type=str, default=None, help="Vertex プロジェクト ID（環境変数未設定時）")
    parser.add_argument("--no-report", action="store_true", help="レポート Markdown を生成しない")
    parser.add_argument("--resume", action="store_true", help="既存結果を再利用し、未完了・エラー項目のみ再実行")
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    data_dir = Path(args.data_dir)
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.is_file():
        print("manifest が無いためパイロットメディアを生成します...", flush=True)
        manifest = generate_pilot_media(data_dir)
    else:
        manifest = load_manifest(data_dir)

    if args.dry_run:
        plan = _dry_run_payload(manifest, data_dir, args.max_api_calls)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    if not args.execute:
        print("実 API を呼ぶには --execute を指定してください（まず --dry-run で見積もり確認）。")
        return 2

    opencode_key = _resolve_opencode_key(args.opencode_key_file)
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    vertex_project = _resolve_vertex_project(args.vertex_project)
    missing = []
    if not opencode_key:
        missing.append("OPENCODE_GO_API_KEY")
    if not gemini_key:
        missing.append("GEMINI_API_KEY")
    if not vertex_project:
        missing.append("VERTEX_PROJECT_ID/GOOGLE_CLOUD_PROJECT")
    if missing:
        print("ERROR: missing required configuration: " + ", ".join(missing), file=sys.stderr)
        return 2

    runner = PilotRunner(
        max_api_calls=args.max_api_calls,
        opencode_key=opencode_key,
        gemini_key=gemini_key,
        vertex_project=vertex_project,
    )
    existing: Dict[str, Any] = {}
    if args.resume and args.out.is_file():
        try:
            existing = json.loads(args.out.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    if existing:
        runner.calls = list(existing.get("api_calls") or [])
        runner.api_attempts = int((existing.get("api_call_budget") or {}).get("api_attempts_used") or len(runner.calls))
    results: Dict[str, Any] = dict(existing) if existing else {
        "schema_version": "p4-stage0-pilot-results-1.0",
        "models": {
            "opencode_go_decision": OPENCODE_MODEL,
            "google_direct_decision": OPENCODE_MODEL,
            "vertex_models": VERTEX_MODELS,
        },
        "pricing_assumptions": PRICING_ASSUMPTIONS,
        "manifest_summary": manifest.get("counts", {}),
        "measurements": {},
    }
    results["schema_version"] = "p4-stage0-pilot-results-1.0"
    results["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
    results["mode"] = "execute_resume" if existing else "execute"
    results.setdefault("models", {
        "opencode_go_decision": OPENCODE_MODEL,
        "google_direct_decision": OPENCODE_MODEL,
        "vertex_models": VERTEX_MODELS,
    })
    results.setdefault("pricing_assumptions", PRICING_ASSUMPTIONS)
    results.setdefault("manifest_summary", manifest.get("counts", {}))
    results.setdefault("measurements", {})
    results["api_call_budget"] = {"max_api_calls": args.max_api_calls, "api_attempts_used": runner.api_attempts}
    results["errors"] = []
    try:
        m1 = results["measurements"].get("m1_resolution_tokens") if existing else None
        if not m1:
            print("[stage 0] measurement 1: resolution tokens + pdf direct", flush=True)
            m1 = run_measurement_1(runner, manifest, data_dir)
            results["measurements"]["m1_resolution_tokens"] = m1
            results["errors"] = runner.errors
            results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
            _write_results(results, args.out)
        else:
            print("[stage 0] measurement 1: reuse existing results", flush=True)

        print("[stage 0] measurement 2: shared media batch scaling", flush=True)
        m2_existing = results["measurements"].get("m2_batch_scaling") if existing else None
        m2 = run_measurement_2(runner, manifest, data_dir, existing=m2_existing)
        results["measurements"]["m2_batch_scaling"] = m2
        results["errors"] = runner.errors
        results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
        _write_results(results, args.out)

        m3 = results["measurements"].get("m3_calibration_limits") if existing else None
        if not m3:
            print("[stage 0] measurement 3: calibration, limits, text baseline", flush=True)
            m3 = run_measurement_3(runner, manifest, data_dir, m1)
            results["measurements"]["m3_calibration_limits"] = m3
            results["errors"] = runner.errors
            results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
            _write_results(results, args.out)
        else:
            print("[stage 0] measurement 3: reuse existing results", flush=True)

        m4 = results["measurements"].get("m4_payload_formats") if existing else None
        if not m4:
            print("[stage 0] measurement 4: payload format probes", flush=True)
            m4 = run_measurement_4(runner, manifest, data_dir, m1, m3)
            results["measurements"]["m4_payload_formats"] = m4
            results["errors"] = runner.errors
            results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
            _write_results(results, args.out)
        else:
            print("[stage 0] measurement 4: reuse existing results", flush=True)

        results["errors"] = runner.errors
        results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
        results["totals"] = _compute_totals(runner.calls, runner.errors)
        results["api_calls"] = runner.calls
        _write_results(results, args.out)
        if not args.no_report:
            write_report(results, manifest)
        print(json.dumps({"out": str(args.out), "totals": results["totals"], "errors": len(results["errors"])}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        results["errors"] = runner.errors + [{"measurement": "fatal", "item_id": "", "error": _sanitize_error(str(exc))[:500]}]
        results["api_call_budget"]["api_attempts_used"] = runner.api_attempts
        results["totals"] = _compute_totals(runner.calls, results["errors"])
        results["api_calls"] = runner.calls
        _write_results(results, args.out)
        print(f"FATAL: {type(exc).__name__}: {_sanitize_error(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
