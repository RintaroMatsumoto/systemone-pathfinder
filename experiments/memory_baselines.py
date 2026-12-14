# -*- coding: utf-8 -*-
"""M-07: 記憶キュレーションのベースライン実装（モック可能・ネットワーク不要でテスト可能）。

- LocalLLMDecisionClient: llama-server（OpenAI 互換 /v1/chat/completions）で JSON 判定する小型 LLM。
- RuleDecisionClient: LEDGER 風の明示ルール（モデル呼び出しなし）で noul に答える。
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from systemone_pathfinder.client import SystemOneResponse

_CONFIDENTIAL = ("極秘", "機密", "社外秘", "給与", "健康診断", "診断書", "買収", "懲戒")


@dataclass
class LocalLLMConfig:
    """llama-server 接続設定（thinking は既定 OFF: docs/18 の追記ログ参照）。"""

    base_url: str = "http://127.0.0.1:8084"
    model: str = "Qwen3.5-4B"
    api_key: str = ""
    timeout_sec: float = 60.0
    max_tokens: int = 512
    enable_thinking: bool = False


class LocalLLMDecisionClient:
    """小型 LLM を JSON 構造化判定として使う DecisionClient。

    ネットワークは `_chat()` に集約し、テストでは transport を差し替える。
    """

    def __init__(
        self,
        config: Optional[LocalLLMConfig] = None,
        transport: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        """初期化する。

        Args:
            config: 接続設定。
            transport: リクエスト辞書を受け取り OpenAI 互換レスポンスを返す関数（テスト用）。
        """
        self._cfg = config or LocalLLMConfig()
        self._transport = transport or self._http_chat
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.last_payload: Optional[Dict[str, Any]] = None

    def _http_chat(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib.request.Request(
            self._cfg.base_url.rstrip("/") + "/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._opener.open(req, timeout=self._cfg.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _chat(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self._cfg.model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": self._cfg.max_tokens,
            "chat_template_kwargs": {"enable_thinking": self._cfg.enable_thinking},
        }
        self.last_payload = payload
        return self._transport(payload)

    @staticmethod
    def _parse_json(text: str) -> Optional[Dict[str, Any]]:
        s = (text or "").strip()
        s = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?|\n?```$", "", s).strip()
        try:
            data = json.loads(s)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", s, re.S)
            if m:
                try:
                    data = json.loads(m.group(0))
                    return data if isinstance(data, dict) else None
                except json.JSONDecodeError:
                    return None
        return None

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """質問群を 1 回のチャットで JSON 回答させる。"""
        q_lines = "\n".join(
            f"- {qid} ({spec.get('type', 'noul')}): {spec.get('instructions', '')}"
            for qid, spec in questions.items()
        )
        user = (
            "You are a strict JSON decision engine. Answer every question about the context.\n"
            "For 'noul' questions return the probability that the answer is YES (0.0-1.0).\n\n"
            f"Context:\n{state[:4000]}\n\nQuestions:\n{q_lines}\n\n"
            'Return JSON only, e.g. {"q1": 0.87, "q2": 0.12}'
        )
        messages = [
            {"role": "system", "content": "Return only compact JSON with numeric probabilities. No prose."},
            {"role": "user", "content": user},
        ]
        answers: Dict[str, Dict[str, Any]] = {}
        usage_in = usage_out = 0
        for attempt in range(2):
            data = self._chat(messages)
            usage = data.get("usage") or {}
            usage_in += int(usage.get("prompt_tokens") or 0)
            usage_out += int(usage.get("completion_tokens") or 0)
            content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
            parsed = self._parse_json(content)
            if parsed is not None:
                for qid in questions:
                    val = parsed.get(qid)
                    try:
                        p = min(1.0, max(0.0, float(val)))
                    except (TypeError, ValueError):
                        p = 0.5
                    answers[qid] = {"noul": p, "probability": p, "confidence": p}
                return SystemOneResponse(
                    answers=answers, latency_ms=0.0, input_tokens=usage_in, output_tokens=usage_out
                )
            messages.append({"role": "assistant", "content": content[:200]})
            messages.append({"role": "user", "content": "That was not valid JSON. Return only the JSON object."})
        for qid in questions:
            answers[qid] = {"noul": 0.5, "probability": 0.5, "confidence": 0.5}
        return SystemOneResponse(answers=answers, latency_ms=0.0, input_tokens=usage_in, output_tokens=usage_out)


class RuleDecisionClient:
    """LEDGER 風の明示ルールで答える DecisionClient（モデル呼び出しなし）。"""

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """キーワードと版番号だけで noul に答える。"""
        answers: Dict[str, Dict[str, Any]] = {}
        for qid, spec in questions.items():
            inst = str(spec.get("instructions", ""))
            if "KEPT" in inst:
                m = re.search(r"Doc (\d+)", inst)
                doc_text = self._doc_lines(state).get(int(m.group(1)), "") if m else state
                p = 0.05 if any(w in doc_text for w in _CONFIDENTIAL) else 0.8
            else:
                names = re.findall(r"'([^']+)'", inst)
                if len(names) >= 2:
                    va = self._version_of(state, names[0])
                    vb = self._version_of(state, names[1])
                    if va == vb:
                        p = 0.5
                    else:
                        p = 0.9 if va < vb else 0.1
                else:
                    p = 0.5
            answers[qid] = {"noul": p, "probability": p, "confidence": abs(p - 0.5) * 2}
        return SystemOneResponse(answers=answers, latency_ms=0.0)

    @staticmethod
    def _doc_lines(state: str) -> Dict[int, str]:
        """state の「- Doc i (id): text」行をインデックス→本文に分解する。"""
        return {int(m.group(1)): m.group(2) for m in re.finditer(r"^- Doc (\d+) \([^)]*\): (.*)$", state, re.M)}

    @staticmethod
    def _version_of(state: str, title: str) -> int:
        """state 内のタイトル近傍から版番号を推定する（第N版 / _vN / NNNN）。"""
        idx = state.find(title)
        window = state[idx : idx + 300] if idx >= 0 else ""
        for text, pattern in ((window, r"第(\d+)版"), (title, r"_v(\d+)"), (window, r"_v(\d+)")):
            m = re.search(pattern, text)
            if m:
                return int(m.group(1))
        return 0
