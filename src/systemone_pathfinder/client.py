"""/v1/systemone プロトコル準拠のデシジョンモデルクライアント。

マルチモーダル拡張（Paper 4）:
- ``ContentPart``（text / image / pdf / audio / video）を追加。
- ``DecisionClient.decide(state, questions)`` は ``str | Sequence[ContentPart]`` を受け取れる。
- ``SystemOneHttpClient`` は OpenCode Go ``/inference/go/systemone/v1/systemone`` の
  確定スキーマ（``state`` 内 ``image_url`` / ``file`` / ``input_audio``）へエンコードする。
- 画像・PDF を含む呼び出しでは ``input_tokens >= media_token_min``（既定 1,000）を必ず検証し、
  欠落時は ``MediaTokenAssertionError`` で停止する（黙ってテキスト扱いにしない）。
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, Sequence, Union

logger = logging.getLogger(__name__)

ContentKind = Literal["text", "image", "pdf", "audio", "video"]
_VALID_KINDS = ("text", "image", "pdf", "audio", "video")
DEFAULT_MEDIA_TOKEN_MIN = 1000


def _as_int(value: Any) -> int:
    """Convert a token count from an API response to int, defaulting to 0."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class MediaTokenAssertionError(RuntimeError):
    """画像・PDF のメディアトークンが下限未満（スキーマ退行・無視）を検知した例外。"""


@dataclass(frozen=True)
class ContentPart:
    """マルチモーダル入力の 1 パーツ。

    Attributes:
        kind: ``text`` / ``image`` / ``pdf`` / ``audio`` / ``video``。
        text: ``kind == "text"`` のときの本文。
        data: メディアの生バイト列（``bytes``）。クライアント境界で base64 化する。
        mime_type: MIME タイプ（既定は種類ごとの値）。
        filename: PDF などのファイル名（任意）。
        resolution: Google Direct へ透過できる実験的フィールド（Stage 0 未検証）。
    """

    kind: ContentKind
    text: Optional[str] = None
    data: Optional[bytes] = None
    mime_type: Optional[str] = None
    filename: Optional[str] = None
    resolution: Optional[Union[int, str]] = None

    def __post_init__(self) -> None:
        if self.kind not in _VALID_KINDS:
            raise ValueError(f"Unsupported content part kind: {self.kind!r}")
        if self.kind == "text":
            if self.text is None:
                raise ValueError("ContentPart(kind='text') requires text")
            if self.data is not None:
                raise ValueError("ContentPart(kind='text') must not carry binary data")
        else:
            if not isinstance(self.data, (bytes, bytearray)):
                raise ValueError(f"ContentPart(kind={self.kind!r}) requires bytes data")
            if isinstance(self.data, bytearray):
                object.__setattr__(self, "data", bytes(self.data))
            if self.text is not None:
                raise ValueError(f"ContentPart(kind={self.kind!r}) must not carry text")

    @classmethod
    def text_part(cls, text: str) -> "ContentPart":
        """テキストパーツを生成する。"""
        return cls(kind="text", text=str(text))

    @classmethod
    def image(
        cls,
        data: bytes,
        mime_type: str = "image/png",
        filename: Optional[str] = None,
        resolution: Optional[Union[int, str]] = None,
    ) -> "ContentPart":
        """画像パーツを生成する。"""
        return cls(kind="image", data=data, mime_type=mime_type, filename=filename, resolution=resolution)

    @classmethod
    def pdf(
        cls,
        data: bytes,
        filename: Optional[str] = None,
        mime_type: str = "application/pdf",
        resolution: Optional[Union[int, str]] = None,
    ) -> "ContentPart":
        """PDF パーツを生成する。"""
        return cls(kind="pdf", data=data, mime_type=mime_type, filename=filename, resolution=resolution)

    @classmethod
    def audio(
        cls,
        data: bytes,
        mime_type: str = "audio/wav",
        filename: Optional[str] = None,
    ) -> "ContentPart":
        """音声パーツを生成する。"""
        return cls(kind="audio", data=data, mime_type=mime_type, filename=filename)

    @classmethod
    def video(
        cls,
        data: bytes,
        mime_type: str = "video/mp4",
        filename: Optional[str] = None,
    ) -> "ContentPart":
        """動画パーツを生成する（Stage 0 未検証の実験的パススルー）。"""
        return cls(kind="video", data=data, mime_type=mime_type, filename=filename)

    def __repr__(self) -> str:
        """バイナリ本体を出さない短い表現。"""
        if self.kind == "text":
            preview = (self.text or "")[:24]
            return f"ContentPart(kind='text', text={preview!r}...)"
        size = len(self.data or b"")
        return (
            f"ContentPart(kind={self.kind!r}, bytes={size}, mime_type={self.mime_type!r}, "
            f"filename={self.filename!r})"
        )


StateInput = Union[str, Sequence[ContentPart]]


def normalize_state_parts(state: StateInput) -> List[ContentPart]:
    """``str | Sequence[ContentPart]`` を ``List[ContentPart]`` へ正規化する。"""
    if isinstance(state, str):
        return [ContentPart.text_part(state)]
    if isinstance(state, (bytes, bytearray)):
        raise TypeError("state must be str or a sequence of ContentPart")
    parts = list(state)
    for part in parts:
        if not isinstance(part, ContentPart):
            raise TypeError(f"Expected ContentPart, got {type(part).__name__}")
    return parts


def state_to_text(state: StateInput) -> str:
    """モック・キーワード判定用に state をテキストへ射影する。"""
    if isinstance(state, str):
        return state
    chunks: List[str] = []
    for part in normalize_state_parts(state):
        if part.kind == "text":
            chunks.append(part.text or "")
        else:
            chunks.append(f"[{part.kind}]")
    return "\n".join(chunks)


def content_kinds(state: StateInput) -> List[str]:
    """state に含まれるパーツ種別の一覧（重複なし・順序維持）を返す。"""
    if isinstance(state, str):
        return ["text"]
    seen: List[str] = []
    for part in normalize_state_parts(state):
        if part.kind not in seen:
            seen.append(part.kind)
    return seen


@dataclass(frozen=True)
class SystemOneResponse:
    """System One API の単一リクエスト結果。"""

    answers: Dict[str, Dict[str, Any]]
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    input_tokens_by_modality: Dict[str, int] = field(default_factory=dict)


class DecisionClient(Protocol):
    """デシジョンモデル呼び出しの抽象プロトコル。

    ``state`` は後方互換の ``str`` と、マルチモーダル入力 ``Sequence[ContentPart]`` の
    両方を受け取る。
    """

    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """状態と質問辞書を受け取り、構造化判定結果を返す。"""
        ...


class SystemOneHttpClient:
    """HTTP POST (/v1/systemone) 経由で Strands Decider / Jev / クラウド Decision を呼ぶクライアント。"""

    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str = "",
        timeout_sec: float = 5.0,
        bypass_proxy: bool = True,
        media_token_min: int = DEFAULT_MEDIA_TOKEN_MIN,
        user_agent: str = "systemone-pathfinder/0.4.1",
    ) -> None:
        self._url = f"{endpoint.rstrip('/')}/v1/systemone"
        self._model = model
        self._api_key = api_key
        self._timeout_sec = timeout_sec
        self._media_token_min = media_token_min
        self._user_agent = user_agent
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if bypass_proxy
            else urllib.request.build_opener()
        )

    def health_check(self) -> bool:
        """エンドポイントの /health 疎通を確認する。"""
        health_url = self._url.rsplit("/v1/systemone", 1)[0] + "/health"
        req = urllib.request.Request(health_url, method="GET")
        try:
            with self._opener.open(req, timeout=min(self._timeout_sec, 3.0)) as resp:
                return 200 <= resp.status < 300
        except urllib.error.URLError as exc:
            logger.warning("Health check failed for %s: %s", health_url, exc)
            return False

    @staticmethod
    def encode_state(state: StateInput) -> Any:
        """OpenCode Go ``state``（chat-style parts）を Stage 0 確定スキーマでエンコードする。"""
        if isinstance(state, str):
            return state
        parts = normalize_state_parts(state)
        if not parts:
            raise ValueError("state sequence must not be empty")
        if all(p.kind == "text" for p in parts):
            return "\n".join(p.text or "" for p in parts)
        items: List[Any] = []
        for part in parts:
            if part.kind == "text":
                items.append(part.text or "")
            elif part.kind == "image":
                b64 = base64.b64encode(part.data or b"").decode("ascii")
                mime = part.mime_type or "image/png"
                items.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                })
            elif part.kind == "pdf":
                b64 = base64.b64encode(part.data or b"").decode("ascii")
                mime = part.mime_type or "application/pdf"
                file_obj: Dict[str, Any] = {"file_data": f"data:{mime};base64,{b64}"}
                if part.filename:
                    file_obj["filename"] = part.filename
                items.append({"type": "file", "file": file_obj})
            elif part.kind == "audio":
                b64 = base64.b64encode(part.data or b"").decode("ascii")
                fmt = (part.mime_type or "audio/wav").split("/")[-1].lower()
                if fmt in ("x-wav", "wave", "vnd.wave"):
                    fmt = "wav"
                items.append({"type": "input_audio", "input_audio": {"data": b64, "format": fmt}})
            elif part.kind == "video":
                b64 = base64.b64encode(part.data or b"").decode("ascii")
                mime = part.mime_type or "video/mp4"
                items.append({
                    "type": "video_url",
                    "video_url": {"url": f"data:{mime};base64,{b64}"},
                })
            else:  # pragma: no cover - __post_init__ で排除済み
                raise ValueError(f"Unsupported content part kind: {part.kind}")
        if len(items) == 1:
            return items[0]
        return items

    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """POST /v1/systemone を実行して判定結果を返す。

        Args:
            state: 評価対象のコンテキスト文字列、または ``Sequence[ContentPart]``。
            questions: choice / noul / score 質問の辞書。

        Returns:
            SystemOneResponse オブジェクト。

        Raises:
            MediaTokenAssertionError: 画像/PDF を含むのに input_tokens が下限未満のとき。
            RuntimeError: 通信エラーまたは不正レスポンス時。
        """
        encoded_state = self.encode_state(state)
        payload = json.dumps(
            {"model": self._model, "state": encoded_state, "questions": questions},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if self._user_agent:
            headers["User-Agent"] = self._user_agent

        req = urllib.request.Request(self._url, data=payload, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with self._opener.open(req, timeout=self._timeout_sec) as resp:
                body = resp.read().decode("utf-8")
                data = json.loads(body)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"SystemOne API request failed ({self._url}): {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        answers = data.get("answers", {})
        if not isinstance(answers, dict):
            raise RuntimeError(f"Unexpected response format from {self._url}: {data}")

        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        input_tokens = _as_int(
            usage.get("total_input_tokens") or usage.get("input_tokens") or usage.get("prompt_tokens")
        )
        output_tokens = _as_int(
            usage.get("total_output_tokens") or usage.get("output_tokens") or usage.get("completion_tokens")
        )

        kinds = content_kinds(state)
        if self._media_token_min > 0 and ("image" in kinds or "pdf" in kinds):
            if input_tokens < self._media_token_min:
                raise MediaTokenAssertionError(
                    f"Media token assertion failed: input_tokens={input_tokens} < "
                    f"{self._media_token_min} (kinds={kinds})"
                )

        logger.debug("SystemOne decide completed in %.1f ms (%d questions)", latency_ms, len(questions))
        return SystemOneResponse(
            answers=answers,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


class MockDecisionClient:
    """オフライン検証および単体テスト用のモッククライアント。"""

    def __init__(
        self,
        scorer: Callable[[str, Dict[str, Any]], Dict[str, Any]] | None = None,
        simulated_latency_ms: float = 0.5,
    ) -> None:
        self._scorer = scorer
        self._simulated_latency_ms = simulated_latency_ms
        self.call_count = 0

    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """ルールベースまたはカスタム関数で疑似確率を返す。"""
        self.call_count += 1
        state_text = state_to_text(state)
        answers: Dict[str, Dict[str, Any]] = {}
        for q_id, q_spec in questions.items():
            if self._scorer is not None:
                answers[q_id] = self._scorer(state_text, q_spec)
                continue

            q_type = q_spec.get("type", "choice")
            if q_type == "choice":
                criteria: Dict[str, str] = q_spec.get("criteria", {})
                scores = self._keyword_overlap_scores(state_text, criteria)
                best_key = max(scores, key=lambda k: scores[k]) if scores else ""
                answers[q_id] = {
                    "choice": best_key,
                    "confidence": scores.get(best_key, 0.0),
                    "probabilities": scores,
                }
            elif q_type == "noul":
                prob = self._default_noul_score(state_text, q_spec)
                answers[q_id] = {"probability": prob, "confidence": prob}
            else:
                answers[q_id] = {"score": 0.5, "confidence": 0.5}

        return SystemOneResponse(answers=answers, latency_ms=self._simulated_latency_ms)

    @staticmethod
    def _keyword_overlap_scores(state: str, criteria: Dict[str, str]) -> Dict[str, float]:
        """state 内のクエリ語句と criteria 説明文の簡易一致度から確率分布を作る。"""
        if not criteria:
            return {}
        state_lower = state.lower()
        raw: Dict[str, float] = {}
        for key, desc in criteria.items():
            tokens = [t for t in desc.lower().replace("/", " ").replace("_", " ").split() if len(t) >= 2]
            hits = sum(1 for t in tokens if t in state_lower)
            raw[key] = 0.05 + hits * 0.45
        total = sum(raw.values())
        return {k: v / total for k, v in raw.items()}

    @staticmethod
    def _default_noul_score(state: str, q_spec: Dict[str, Any]) -> float:
        """noul 質問に対する簡易スコアを返す。"""
        instructions = str(q_spec.get("instructions", "")).lower()
        state_lower = state.lower()
        tokens = [t for t in instructions.split() if len(t) >= 3]
        if not tokens:
            return 0.5
        hits = sum(1 for t in tokens if t in state_lower)
        return min(0.95, 0.1 + 0.3 * hits)
