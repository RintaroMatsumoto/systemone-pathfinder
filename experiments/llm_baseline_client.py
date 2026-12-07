"""実験専用: 先行研究ベースライン（汎用生成 LLM JSON 確率推定）クライアント。

本モジュールは実験比較（Exp 1〜Exp 4）の統制対照群として `experiments/` 配下にのみ配置し、
パッケージ本体（`src/systemone_pathfinder/`）のネイティブ System 1 専用設計とは分離する。

対応モード:
- Dense JSON モード（既定）: 全選択肢の確率分布を JSON 出力
- Sparse Top-k モード（`sparse_top_k=5` 等）: LATTICE / PageIndex 型の先行研究と同じく、
  大規模分岐（B > sparse_top_k）で上位 k 件の有望候補キーとスコアのみを返却させる公平比較用
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict

from systemone_pathfinder.calibration import clip_prob
from systemone_pathfinder.client import SystemOneResponse

logger = logging.getLogger(__name__)


class GeminiGenerativeBaselineClient:
    """Google Gemini `generateContent` + JSON 出力による汎用 LLM 確率推定クライアント。"""

    _MAX_RETRIES = 6
    _RETRYABLE_STATUS_CODES = (429, 503)

    def __init__(
        self,
        api_key: str = "",
        model: str = "gemini-3.5-flash-lite",
        endpoint: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_sec: float = 30.0,
        use_vertex: bool | None = None,
        vertex_project: str | None = None,
        sparse_top_k: int | None = None,
    ) -> None:
        if use_vertex is None:
            use_vertex = os.getenv("USE_VERTEX_LLM", "").strip() == "1"
        self._use_vertex = use_vertex
        resolved_project = (
            vertex_project
            if vertex_project is not None
            else os.getenv("VERTEX_PROJECT_ID", "").strip()
        )
        if self._use_vertex and not resolved_project:
            raise ValueError("USE_VERTEX_LLM=1 requires VERTEX_PROJECT_ID environment variable.")
        self._vertex_project = resolved_project
        self._vertex_token = ""
        self._vertex_token_ts = 0.0
        if not self._use_vertex and not api_key:
            raise ValueError("GeminiGenerativeBaselineClient requires GEMINI_API_KEY unless USE_VERTEX_LLM=1.")
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint.rstrip("/")
        if self._use_vertex:
            self._url = (
                f"https://aiplatform.googleapis.com/v1/projects/{self._vertex_project}"
                f"/locations/global/publishers/google/models/{self._model}:generateContent"
            )
        else:
            self._url = f"{self._endpoint}/models/{self._model}:generateContent"
        self._timeout_sec = timeout_sec
        self._sparse_top_k = sparse_top_k
        self.parse_failures = 0
        self.last_parse_failed = False

    def _get_vertex_token(self, force_refresh: bool = False) -> str:
        now = time.monotonic()
        if force_refresh or not self._vertex_token or (now - self._vertex_token_ts) > 2400.0:
            self._vertex_token = subprocess.check_output(
                ["gcloud", "auth", "application-default", "print-access-token"],
                shell=True,
                text=True,
            ).strip()
            self._vertex_token_ts = now
        return self._vertex_token

    def health_check(self) -> bool:
        """API キーまたは Vertex ADC とモデル名が設定されているか確認する。"""
        return bool((self._api_key or (self._use_vertex and self._vertex_project)) and self._model)

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """generateContent API で JSON 確率分布を生成し、SystemOneResponse 互換で返す。"""
        prompt = self._build_prompt(state, questions, sparse_top_k=self._sparse_top_k)
        payload = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.0,
                    "responseMimeType": "application/json",
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")

        data: Dict[str, Any] = {}
        latency_ms = 0.0
        for attempt in range(self._MAX_RETRIES + 1):
            headers = {"Content-Type": "application/json"}
            if self._use_vertex:
                headers["Authorization"] = f"Bearer {self._get_vertex_token()}"
            else:
                headers["x-goog-api-key"] = self._api_key
            req = urllib.request.Request(
                self._url,
                data=payload,
                headers=headers,
                method="POST",
            )
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.perf_counter() - t0) * 1000.0
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if self._use_vertex and exc.code == 401 and attempt < self._MAX_RETRIES:
                    self._get_vertex_token(force_refresh=True)
                    continue
                if exc.code in self._RETRYABLE_STATUS_CODES and attempt < self._MAX_RETRIES:
                    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_body, re.IGNORECASE)
                    backoff_sec = min(70.0, float(m.group(1)) + 1.5) if m else min(64.0, float(2 ** (attempt + 1)))
                    logger.warning(
                        "Gemini generateContent HTTP %d (attempt %d/%d); retrying in %.1fs",
                        exc.code,
                        attempt + 1,
                        self._MAX_RETRIES + 1,
                        backoff_sec,
                    )
                    time.sleep(backoff_sec)
                    continue
                raise RuntimeError(f"Gemini generateContent HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt < self._MAX_RETRIES:
                    backoff_sec = min(32.0, float(2 ** (attempt + 1)))
                    logger.warning(
                        "Gemini generateContent transient error (%s, attempt %d/%d); retrying in %.1fs",
                        exc,
                        attempt + 1,
                        self._MAX_RETRIES + 1,
                        backoff_sec,
                    )
                    time.sleep(backoff_sec)
                    continue
                raise RuntimeError(f"Gemini generateContent request failed: {exc}") from exc

        raw_text = ""
        candidates = data.get("candidates", [])
        if isinstance(candidates, list) and candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            if isinstance(parts, list):
                raw_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

        usage = data.get("usageMetadata", {})
        input_tokens = 0
        output_tokens = 0
        if isinstance(usage, dict):
            input_tokens = int(usage.get("promptTokenCount", 0) or 0)
            output_tokens = int(usage.get("candidatesTokenCount", 0) or 0)

        answers, failed = self._parse_answers(raw_text, questions)
        self.last_parse_failed = failed
        if failed:
            self.parse_failures += 1

        return SystemOneResponse(
            answers=answers,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    @staticmethod
    def _build_prompt(
        state: str,
        questions: Dict[str, Dict[str, Any]],
        sparse_top_k: int | None = None,
    ) -> str:
        spec_lines: list[str] = []
        for q_id, q_spec in questions.items():
            q_type = q_spec.get("type", "noul")
            inst = q_spec.get("instructions", "")
            if q_type == "choice":
                criteria = q_spec.get("criteria", {})
                crit_str = json.dumps(criteria, ensure_ascii=False)
                if sparse_top_k is not None and len(criteria) > sparse_top_k:
                    spec_lines.append(
                        f'- "{q_id}" (type=choice): {inst}\n'
                        f"  criteria={crit_str}\n"
                        f'  Return ONLY the top {sparse_top_k} most relevant keys as '
                        f'{{"probabilities": {{<key>: <float in [0,1]>}}}} (omit irrelevant keys).'
                    )
                else:
                    spec_lines.append(
                        f'- "{q_id}" (type=choice): {inst}\n'
                        f"  criteria={crit_str}\n"
                        f'  Return {{"probabilities": {{<key>: <float in [0,1] summing to 1.0>}}}}'
                    )
            else:
                spec_lines.append(
                    f'- "{q_id}" (type=noul): {inst}\n'
                    f'  Return {{"noul": <calibrated probability float in [0.0, 1.0]>}}'
                )

        return (
            "You are a calibrated probability estimator. Do NOT explain or write prose.\n"
            "Respond ONLY with a valid JSON object mapping each question_id to its probability object.\n\n"
            f"=== STATE ===\n{state}\n\n"
            "=== QUESTIONS ===\n"
            + "\n".join(spec_lines)
            + "\n\nOutput valid JSON only:"
        )

    @staticmethod
    def _parse_answers(
        raw_text: str,
        questions: Dict[str, Dict[str, Any]],
    ) -> tuple[Dict[str, Dict[str, Any]], bool]:
        cleaned = raw_text.strip()
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
        if fence:
            cleaned = fence.group(1)
        else:
            brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if brace:
                cleaned = brace.group(0)

        parse_failed = False
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            parsed = {}
            parse_failed = True

        if not isinstance(parsed, dict):
            parsed = {}
            parse_failed = True
        elif "answers" in parsed and isinstance(parsed["answers"], dict):
            parsed = parsed["answers"]

        answers: Dict[str, Dict[str, Any]] = {}
        single_question = len(questions) == 1
        for q_id, q_spec in questions.items():
            q_type = q_spec.get("type", "noul")
            item = parsed.get(q_id)
            if q_type == "choice":
                criteria: Dict[str, str] = q_spec.get("criteria", {})
                if not criteria:
                    answers[q_id] = {"choice": "", "confidence": 0.0, "probabilities": {}}
                    continue
                # 柔軟なアンラップ:
                # 1) {q_id: {"probabilities": {c_k: p}}} or {q_id: {c_k: p}}
                # 2) {"probabilities": {q_id: {c_k: p}}}
                # 3) 単一質問時に {"probabilities": {c_k: p}} or {c_k: p}
                raw_probs: Any = {}
                if isinstance(item, dict):
                    raw_probs = item.get("probabilities", item)
                elif isinstance(parsed.get("probabilities"), dict):
                    prob_obj = parsed["probabilities"]
                    if isinstance(prob_obj.get(q_id), dict):
                        raw_probs = prob_obj[q_id]
                    elif single_question:
                        raw_probs = prob_obj
                elif single_question:
                    raw_probs = parsed

                if not isinstance(raw_probs, dict):
                    raw_probs = {}
                    parse_failed = True

                probs: Dict[str, float] = {}
                valid_entries = 0
                for key in criteria:
                    if key in raw_probs:
                        try:
                            val = float(raw_probs[key])
                            probs[key] = clip_prob(val, 1e-6)
                            valid_entries += 1
                            continue
                        except (TypeError, ValueError):
                            pass
                    probs[key] = 1e-5

                if valid_entries == 0:
                    parse_failed = True
                    n = len(criteria)
                    probs = {k: 1.0 / n for k in criteria}
                else:
                    total = sum(probs.values()) or 1.0
                    probs = {k: v / total for k, v in probs.items()}

                best = max(probs, key=probs.get)
                answers[q_id] = {
                    "choice": best,
                    "confidence": probs[best],
                    "probabilities": probs,
                }
            else:
                p_val = 0.5
                found = False
                if item is None and single_question:
                    item = parsed
                if isinstance(item, (int, float)):
                    p_val = float(item)
                    found = True
                elif isinstance(item, dict):
                    for key in ("noul", "probability", "confidence", "score"):
                        if key in item and item[key] is not None:
                            try:
                                p_val = float(item[key])
                                found = True
                                break
                            except (TypeError, ValueError):
                                pass
                if not found:
                    parse_failed = True
                safe_p = clip_prob(p_val, 1e-6)
                answers[q_id] = {"noul": safe_p, "probability": safe_p, "confidence": safe_p}

        return answers, parse_failed
