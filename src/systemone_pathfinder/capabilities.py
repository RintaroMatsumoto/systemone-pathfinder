"""デシジョンモデル・親エージェントの能力宣言（Capability Registry）と 4 象限ルーティング。

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）。
テキスト専用／マルチモーダル対応のデシジョンモデルと、テキスト専用／VLM の親エージェントが
混在する環境で、UI/UX の混乱・誤送信・二重 VLM 課金を防ぐための共通判断レイヤーを提供する。
"""

from __future__ import annotations

import importlib.util
import ipaddress
import os
import shutil
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple
from urllib.parse import urlparse

from .client import ContentPart, content_kinds
from .config import PathfinderConfig

Modality = Literal["text", "image", "pdf", "audio", "video"]
EscalationRecommendation = Literal["caller", "internal", "none"]
QuadrantId = Literal[
    "Q1_TEXT_DECIDER__TEXT_LLM",
    "Q2_TEXT_DECIDER__VLM_CALLER",
    "Q3_MM_DECIDER__TEXT_LLM",
    "Q4_MM_DECIDER__VLM_CALLER",
]

VALID_MODALITIES: Tuple[str, ...] = ("text", "image", "pdf", "audio", "video")
NON_TEXT_MODALITIES: Tuple[str, ...] = ("image", "pdf", "audio", "video")


@dataclass(frozen=True)
class ModelCapabilities:
    """単一デシジョンモデルの能力プロファイル。"""

    provider: str
    model: str
    modalities: Tuple[str, ...]
    local_only: bool
    supports_batch_questions: bool = True
    recommended_query_language: Literal["en_or_bilingual", "any"] = "any"
    min_image_long_edge_px: int = 0
    notes: str = ""

    @property
    def is_multimodal(self) -> bool:
        """テキスト以外のモダリティ（image/pdf/audio/video）を 1 つ以上サポートするか。"""
        return any(m in NON_TEXT_MODALITIES for m in self.modalities)

    def supports(self, modality: str) -> bool:
        """指定モダリティをサポートするか。"""
        return modality.strip().lower() in self.modalities

    def to_dict(self) -> Dict[str, Any]:
        """JSON シリアライズ用辞書へ変換する（秘密情報を含めない）。"""
        return {
            "provider": self.provider,
            "model": self.model,
            "modalities": list(self.modalities),
            "is_multimodal": self.is_multimodal,
            "local_only": self.local_only,
            "supports_batch_questions": self.supports_batch_questions,
            "recommended_query_language": self.recommended_query_language,
            "min_image_long_edge_px": self.min_image_long_edge_px,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ModalityCheckResult:
    """リクエスト添付モダリティの事前検証結果。"""

    supported: bool
    required_modalities: Tuple[str, ...]
    unsupported_modalities: Tuple[str, ...]
    reason: str = ""
    hint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """JSON シリアライズ用辞書へ変換する。"""
        return {
            "supported": self.supported,
            "required_modalities": list(self.required_modalities),
            "unsupported_modalities": list(self.unsupported_modalities),
            "reason": self.reason,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class QuadrantProfile:
    """Decider × 親 LLM の 4 象限分類と推奨 UX ルーティング。"""

    quadrant: QuadrantId
    decider_multimodal: bool
    caller_multimodal: bool
    recommended_gate_escalation_mode: EscalationRecommendation
    strict_privacy_ready: bool
    summary_ja: str
    summary_en: str
    routing_rules: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        """JSON シリアライズ用辞書へ変換する。"""
        return {
            "quadrant": self.quadrant,
            "decider_multimodal": self.decider_multimodal,
            "caller_multimodal": self.caller_multimodal,
            "recommended_gate_escalation_mode": self.recommended_gate_escalation_mode,
            "strict_privacy_ready": self.strict_privacy_ready,
            "summary_ja": self.summary_ja,
            "summary_en": self.summary_en,
            "routing_rules": list(self.routing_rules),
        }


def _extract_endpoint_host(endpoint: str) -> str:
    """エンドポイント文字列から正規化済みホスト名/IP を取り出す。"""
    raw = endpoint.strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    return host


def is_private_lan_endpoint(endpoint: str) -> bool:
    """ループバック以外のプライベート LAN / Tailscale / `.local` エンドポイントかを判定する。"""
    host = _extract_endpoint_host(endpoint)
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return False
    if host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return False
    if ip.is_private or ip.is_link_local:
        return True
    # Tailscale / RFC 6598 CGNAT (100.64.0.0/10)
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return False


def _read_local_only_override() -> Optional[bool]:
    """明示的な環境変数 ``DECIDER_LOCAL_ONLY`` を読み取る（未設定時は None）。"""
    raw = os.getenv("DECIDER_LOCAL_ONLY", "").strip().lower()
    if not raw:
        return None
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


def is_local_endpoint(provider: str, endpoint: str) -> bool:
    """接続先がローカル閉域（外部送信なし）かを判定する。

    既定では loopback（127.0.0.1 / localhost / ::1）のみを安全側でローカル扱いとする。
    信頼する LAN / Tailscale マシンをローカル閉域として扱う場合は環境変数
    ``DECIDER_LOCAL_ONLY=true`` を明示設定する（セキュリティ保護のため、
    ``DECIDER_LOCAL_ONLY=true`` はプライベート LAN / ``.local`` エンドポイントのみに
    適用され、公開インターネット上のクラウドホストは常に ``False`` となる）。
    """
    p = provider.strip().lower()
    if p == "mock":
        return True
    override = _read_local_only_override()
    if override is False:
        return False
    ep = endpoint.strip().lower()
    if not ep:
        return p == "systemone"
    host = _extract_endpoint_host(ep)
    if host == "localhost":
        return True
    try:
        if host and ipaddress.ip_address(host).is_loopback:
            return True
    except ValueError:
        pass
    if (
        "://127.0.0.1" in ep
        or "://localhost" in ep
        or "://[::1]" in ep
        or ep.startswith("127.0.0.1")
        or ep.startswith("localhost")
    ):
        return True
    if override is True and is_private_lan_endpoint(endpoint):
        return True
    return False


def parse_modalities_csv(raw: Optional[str]) -> Tuple[str, ...]:
    """カンマ区切りモダリティ文字列を正規化タプルへ変換する。"""
    if not raw or not raw.strip():
        return ()
    out: List[str] = []
    for tok in raw.split(","):
        m = tok.strip().lower()
        if m in VALID_MODALITIES and m not in out:
            out.append(m)
    if out and "text" not in out:
        out.insert(0, "text")
    return tuple(out)


def infer_model_capabilities(
    provider: str,
    model: str,
    endpoint: str = "",
    *,
    modalities_override: Optional[Sequence[str]] = None,
) -> ModelCapabilities:
    """プロバイダ・モデル名・エンドポイントから能力プロファイルを推論する。

    環境変数 ``DECIDER_MODALITIES``（または ``modalities_override``）が与えられた場合は
    その宣言を優先し、将来の新モデルにもコード変更なしで追従する。
    """
    prov = provider.strip().lower()
    mdl = model.strip()
    mdl_lower = mdl.lower()
    local_only = is_local_endpoint(prov, endpoint)

    override_tuple: Tuple[str, ...] = ()
    if modalities_override is not None:
        cleaned = [str(m).strip().lower() for m in modalities_override if str(m).strip().lower() in VALID_MODALITIES]
        if cleaned and "text" not in cleaned:
            cleaned.insert(0, "text")
        override_tuple = tuple(dict.fromkeys(cleaned))
    else:
        env_raw = os.getenv("DECIDER_MODALITIES", "").strip()
        if env_raw:
            override_tuple = parse_modalities_csv(env_raw)

    if prov == "mock":
        mods = override_tuple or ("text", "image", "pdf", "audio")
        return ModelCapabilities(
            provider=prov,
            model=mdl or "mock",
            modalities=mods,
            local_only=True,
            supports_batch_questions=True,
            recommended_query_language="any",
            min_image_long_edge_px=512 if "image" in mods else 0,
            notes="Offline deterministic mock decider for CI and dry-run verification.",
        )

    if "gpt-6-luna-decision" in mdl_lower:
        # Paper 5 v1.1 R4 実測: text-only 成功、1024px 単一画像は受理 (input_tokens=1199)。
        # 512px 画像は input_tokens 431/893 で 1,000 アサーション未満、2 頁 PDF は HTTP 400。
        mods = override_tuple or ("text", "image")
        return ModelCapabilities(
            provider=prov,
            model=mdl,
            modalities=mods,
            local_only=local_only,
            supports_batch_questions=True,
            recommended_query_language="any",
            min_image_long_edge_px=1024 if "image" in mods else 0,
            notes=(
                "Cross-vendor calibrated System 1 decider (OpenCode Go /v1/systemone). v1.1 R4 diagnosis: "
                "text-only accepted; 1024px single image accepted (input_tokens=1199); 512px small images returned "
                "input_tokens 431/893 (<1000 media-token assertion); 2-page PDF returned HTTP 400. Default is "
                "text+image with 1024px floor and no PDF; override DECIDER_MODALITIES explicitly if needed."
            ),
        )

    if any(k in mdl_lower for k in ("gemini-decision-2", "decision-2")):
        mods = override_tuple or ("text", "image", "pdf", "audio", "video")
        return ModelCapabilities(
            provider=prov,
            model=mdl,
            modalities=mods,
            local_only=local_only,
            supports_batch_questions=True,
            recommended_query_language="any",
            min_image_long_edge_px=512 if "image" in mods else 0,
            notes="Multimodal calibrated System 1 decider (512px floor for images; video is experimental passthrough).",
        )

    if any(k in mdl_lower for k in ("strands-decider", "e2b", "laya")):
        mods = override_tuple or ("text",)
        return ModelCapabilities(
            provider=prov,
            model=mdl,
            modalities=mods,
            local_only=local_only,
            supports_batch_questions=True,
            recommended_query_language="en_or_bilingual",
            min_image_long_edge_px=512 if "image" in mods else 0,
            notes="Local/compact text-only decider. Use English or bilingual queries; never send raw images directly.",
        )

    if any(k in mdl_lower for k in ("gemini-decision-1", "jev")):
        mods = override_tuple or ("text",)
        return ModelCapabilities(
            provider=prov,
            model=mdl,
            modalities=mods,
            local_only=local_only,
            supports_batch_questions=True,
            recommended_query_language="any",
            min_image_long_edge_px=512 if "image" in mods else 0,
            notes="Text-only calibrated System 1 decider.",
        )

    # 未知モデル: 安全側（テキストのみ）を既定とし、DECIDER_MODALITIES で明示拡張可能
    mods = override_tuple or ("text",)
    return ModelCapabilities(
        provider=prov,
        model=mdl or "unknown",
        modalities=mods,
        local_only=local_only,
        supports_batch_questions=True,
        recommended_query_language="any",
        min_image_long_edge_px=512 if "image" in mods else 0,
        notes="Unknown model defaulted to text-only for safety; set DECIDER_MODALITIES to declare media support.",
    )


def check_request_modalities(
    caps: ModelCapabilities,
    parts: Sequence[ContentPart],
) -> ModalityCheckResult:
    """リクエスト内の添付モダリティを送信前に検証し、非対応なら fail-closed 情報を返す。"""
    kinds = content_kinds(parts)
    required = tuple(sorted(kinds)) if kinds else ("text",)
    unsupported = tuple(k for k in required if not caps.supports(k))
    if not unsupported:
        return ModalityCheckResult(
            supported=True,
            required_modalities=required,
            unsupported_modalities=(),
        )
    joined = ",".join(unsupported)
    return ModalityCheckResult(
        supported=False,
        required_modalities=required,
        unsupported_modalities=unsupported,
        reason=f"unsupported_modality:{joined}:model={caps.model}",
        hint=(
            f"現在の判定モデル ({caps.model}) は [{joined}] に非対応です。"
            "マルチモーダルモデル（gemini-decision-2 / gpt-6-luna-decision）へ切り替えるか、"
            "ローカル OCR / 親 VLM でテキスト抽出してから渡してください。"
        ),
    )


def detect_local_ocr_engine() -> str:
    """外部依存を追加せず、環境に導入済みのローカル OCR エンジンを検知する。"""
    if shutil.which("tesseract"):
        return "tesseract"
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        return "rapidocr_onnxruntime"
    if importlib.util.find_spec("rapidocr") is not None:
        return "rapidocr"
    return ""


def is_internal_system2_configured() -> bool:
    """Gatekeeper 内部 Layer 2（System 2 VLM）の接続設定が存在するか確認する。"""
    endpoint = os.getenv("GATE_SYSTEM2_ENDPOINT", "").strip()
    model = os.getenv("GATE_SYSTEM2_MODEL", "").strip()
    return bool(endpoint and model)


def resolve_quadrant(
    caps: ModelCapabilities,
    *,
    caller_modalities: Sequence[str] = ("text",),
    system2_configured: bool = False,
    local_ocr_available: bool = False,
) -> QuadrantProfile:
    """Decider × 親 LLM の 4 象限分類と、混乱しないための推奨ルーティングを返す。"""
    caller_set = {str(m).strip().lower() for m in caller_modalities}
    caller_mm = any(m in NON_TEXT_MODALITIES for m in caller_set)
    decider_mm = caps.is_multimodal
    strict_ready = bool(caps.local_only and (local_ocr_available or not decider_mm))

    if not decider_mm and not caller_mm:
        return QuadrantProfile(
            quadrant="Q1_TEXT_DECIDER__TEXT_LLM",
            decider_multimodal=False,
            caller_multimodal=False,
            recommended_gate_escalation_mode="internal" if system2_configured else "none",
            strict_privacy_ready=bool(caps.local_only),
            summary_ja=(
                "【Q1: テキスト専用 Decider × テキスト専用 LLM】テキスト探索・ソート・仕訳・記憶整理に最適。"
                "画像/PDF はローカル OCR 抽出または fail-closed（DEFER）で安全に扱います。"
            ),
            summary_en=(
                "Q1 (Text Decider x Text Caller): Ideal for text search/sort/triage/memory. "
                "Media attachments require local OCR extraction or fail closed to DEFER."
            ),
            routing_rules=(
                "テキスト系の検索・整理・記憶管理はそのまま Decider で実行する。",
                "画像・PDF・音声を含む承認リクエストは事前モダリティガードで検知し、ローカル OCR が無ければ DEFER する。",
                "小型ローカルモデル利用時は英語または日英併記クエリを使う。"
                if caps.recommended_query_language == "en_or_bilingual"
                else "自然文クエリでそのまま利用可能。",
            ),
        )

    if not decider_mm and caller_mm:
        return QuadrantProfile(
            quadrant="Q2_TEXT_DECIDER__VLM_CALLER",
            decider_multimodal=False,
            caller_multimodal=True,
            recommended_gate_escalation_mode="caller",
            strict_privacy_ready=bool(caps.local_only),
            summary_ja=(
                "【Q2: テキスト専用 Decider × 親 VLM】大量テキスト処理と仕訳は Decider、"
                "画像・PDF の視認は親 VLM が担当する分担構成です。"
            ),
            summary_en=(
                "Q2 (Text Decider x VLM Caller): Delegate bulk text search/triage/memory to Decider; "
                "caller VLM inspects media or extracts text before calling Decider."
            ),
            routing_rules=(
                "テキストファイルの探索・ソート・Pre-RAG・記憶整理は Decider に任せる。",
                "画像・PDF は Decider へ直接送らず、親 VLM で確認するかローカル OCR テキストを渡す。",
                "承認ゲートの要精査案件は escalation_mode='caller' で親 VLM へ戻す。",
            ),
        )

    if decider_mm and not caller_mm:
        if system2_configured:
            return QuadrantProfile(
                quadrant="Q3_MM_DECIDER__TEXT_LLM",
                decider_multimodal=True,
                caller_multimodal=False,
                recommended_gate_escalation_mode="internal",
                strict_privacy_ready=strict_ready,
                summary_ja=(
                    "【Q3: マルチモーダル Decider × テキスト専用 LLM】画像・PDF・音声の一次審査は Decider が直接実行。"
                    "親 LLM は画像を読めないため、要精査時は内部 VLM（escalation_mode='internal'）でテキスト根拠を返すのが推奨です。"
                ),
                summary_en=(
                    "Q3 (Multimodal Decider x Text Caller): Decider screens media directly in Layer 1.5; "
                    "use escalation_mode='internal' so the configured internal VLM bridges text rationales back to the text caller."
                ),
                routing_rules=(
                    "承認ゲート（gate_evaluate, live=true）は添付 PNG/PDF/WAV をそのまま Layer 1.5 へ渡せる（画像は長辺 512px 以上）。",
                    "要精査時は設定済みの内部 VLM（escalation_mode='internal'）がテキスト根拠を返す。",
                    "機密文書は strict_privacy モード＋ローカル閉域設定のみ外部送信ゼロを保証する（クラウド Decider は自動遮断）。",
                ),
            )
        return QuadrantProfile(
            quadrant="Q3_MM_DECIDER__TEXT_LLM",
            decider_multimodal=True,
            caller_multimodal=False,
            recommended_gate_escalation_mode="none",
            strict_privacy_ready=strict_ready,
            summary_ja=(
                "【Q3: マルチモーダル Decider × テキスト専用 LLM（内部 VLM 未設定）】画像・PDF・音声の一次審査は Decider が直接実行。"
                "親 LLM は画像を読めず内部 VLM も未設定のため、escalation_mode='none'（要精査時は安全側 DEFER で人間確認）を推奨します。"
            ),
            summary_en=(
                "Q3 (Multimodal Decider x Text Caller, no internal VLM): Decider screens media directly in Layer 1.5; "
                "use escalation_mode='none' (fail-closed DEFER to human review) or configure GATE_SYSTEM2_* to enable 'internal'."
            ),
            routing_rules=(
                "承認ゲート（gate_evaluate, live=true）は添付 PNG/PDF/WAV をそのまま Layer 1.5 へ渡せる（画像は長辺 512px 以上）。",
                "内部 VLM（GATE_SYSTEM2_*）が未設定のため escalation_mode='none' で要精査案件を安全側 DEFER（人間確認）へ回す。",
                "内部 VLM を自動連携したい場合は .env に GATE_SYSTEM2_ENDPOINT / GATE_SYSTEM2_MODEL を設定する。",
                "機密文書は strict_privacy モード＋ローカル閉域設定のみ外部送信ゼロを保証する（クラウド Decider は自動遮断）。",
            ),
        )

    return QuadrantProfile(
        quadrant="Q4_MM_DECIDER__VLM_CALLER",
        decider_multimodal=True,
        caller_multimodal=True,
        recommended_gate_escalation_mode="caller",
        strict_privacy_ready=strict_ready,
        summary_ja=(
            "【Q4: マルチモーダル Decider × 親 VLM（最強ハイブリッド）】Layer 1.5 で高速・安価に一括ゲートし、"
            "怪しい案件だけ escalation_mode='caller' で親 VLM へ差し戻すことで二重 VLM 課金を防ぎます。"
        ),
        summary_en=(
            "Q4 (Multimodal Decider x VLM Caller): Decider runs fast Layer 1.5 batch screening; "
            "default escalation_mode='caller' hands only ambiguous/OOD cases back to the caller VLM to avoid double-VLM billing."
        ),
        routing_rules=(
            "gate_evaluate(live=true, escalation_mode='caller') で Layer 1.5 まで高速審査し、caller_handoff.needed=true の案件だけ親 VLM が添付画像を精査する。",
            "独立した監査ログが必要な業務のみ escalation_mode='internal' を明示指定する。",
            "画像は長辺 512px 以上を維持し、複数ページ資料は PNG 分割ではなく PDF 直入力を優先する。",
        ),
    )


def build_capability_report(
    cfg: PathfinderConfig,
    *,
    stage3_cfg: Optional[PathfinderConfig] = None,
    caller_modalities: Sequence[str] = ("text",),
    healthy: Optional[bool] = None,
    stage3_healthy: Optional[bool] = None,
    loaded_profiles: Sequence[str] = ("core", "memory", "gate"),
) -> Dict[str, Any]:
    """ツール・CLI・MCP から共通利用できる能力診断レポート辞書を生成する（秘密情報なし）。"""
    decider_caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
    stage3_caps = (
        infer_model_capabilities(stage3_cfg.provider, stage3_cfg.model, stage3_cfg.endpoint)
        if stage3_cfg is not None
        else None
    )
    ocr_engine = detect_local_ocr_engine()
    sys2_configured = is_internal_system2_configured()
    private_lan = is_private_lan_endpoint(cfg.endpoint)
    local_override = _read_local_only_override()
    local_network_hint = (
        "LAN / プライベートアドレス上のエンドポイントを検知しました。"
        "信頼する自前マシンであれば .env に DECIDER_LOCAL_ONLY=true を設定すると"
        "ローカル閉域（local_only=True / strict_privacy）として認識されます。"
        if (private_lan and not decider_caps.local_only and local_override is None)
        else ""
    )
    quadrant = resolve_quadrant(
        decider_caps,
        caller_modalities=caller_modalities,
        system2_configured=sys2_configured,
        local_ocr_available=bool(ocr_engine),
    )
    return {
        "decider": {
            **decider_caps.to_dict(),
            "healthy": healthy,
            "private_lan_detected": private_lan,
            "local_only_override": local_override,
        },
        "stage3_hybrid": {
            "enabled": stage3_caps is not None,
            **(stage3_caps.to_dict() if stage3_caps is not None else {}),
            "healthy": stage3_healthy,
        },
        "environment": {
            "caller_modalities": list(dict.fromkeys(str(m).strip().lower() for m in caller_modalities)),
            "local_ocr_engine": ocr_engine or None,
            "internal_system2_configured": sys2_configured,
            "loaded_mcp_profiles": list(loaded_profiles),
            "private_lan_detected": private_lan,
            "local_network_hint": local_network_hint or None,
        },
        "routing": quadrant.to_dict(),
        "tool_boundaries": {
            "search_and_bisect": (
                "ragless-tree-search (v0.10.1: unindexed text & native visual PNG/PDF leaf search via "
                "include_media='auto' with automatic leaf-only visual SPRT; natural-language git/log bisect)"
            ),
            "sort_triage_prerag": (
                "decision-organizer (v0.10.1: content-based sort + A-vs-B wizard, Open-Set visual/text triage "
                "with Plan-Bound Single-Use Token + TOCTOU checks via triage_files(apply=false) -> "
                "apply_triage_moves(plan_token=...), RLock atomic single-use claim, apply=true disabled by default, "
                "1-command Undo, Pre-RAG curation, and shell mv/Move-Item deny first-line guidance)"
            ),
            "agent_memory": (
                "memory-hygiene (v0.10.1: conditional_v010 Stage 2 purification + topic-disjoint/anchor-disjoint batching, "
                "asymmetric Conformal Selective Archiving with max_archive_risk=0.50 safety floor & L0 fail-closed, "
                "Hybrid Conformal Escalation (keep_only monotone preservation / full_archive_calibrated E2E single "
                "calibration / full_archive_alpha_split research control) via EscalationClient, confidential cloud-S2 "
                "block & strict_privacy fail-closed, memory_calibrate schema v2 onboarding, dry_run default, and "
                "irreversible derived_from DAG purge_memory)"
            ),
            "multimodal_approval_gate": (
                "decision-gatekeeper (v0.10.1: PNG/JPG/PDF/audio/video approval gate with ad-hoc L0 criteria preview via "
                "gate_evaluate(criteria=...), natural-language bundle init via gate_init_bundle, Conformal "
                "calibration & L2 promotion via gate_calibrate, Trust Certificates, and reversible gate_teach/gate_undo)"
            ),
        },
        "triage_safety": {
            "version": "0.10.1",
            "plan_bound_single_use_token": True,
            "toctou_checks": True,
            "unpreviewed_apply_disabled_default": True,
            "plan_token_atomic_claim": True,
            "plan_token_lock": "threading.RLock",
            "default_token_ttl_sec": 900,
        },
        "memory_hygiene": {
            "version": "0.10.1",
            "conditional_curation": True,
            "default_policy_mode": "conditional_v010",
            "supported_policy_modes": ["legacy_v080", "conditional_v090", "conditional_v010"],
            "default_escalation_mode": "none",
            "escalation_modes": [
                "none",
                "keep_only",
                "full_archive_calibrated",
                "full_archive_alpha_split",
            ],
            "escalation_providers": [
                "systemone",
                "gemini_decision",
                "mock",
                "gemini_generate",
                "openai_compat",
            ],
            "escalation_client_protocol": "EscalationClient.escalate(request) -> EscalationResponse",
            "escalation_custom_callable": True,
            "escalation_decision_client_adapter": True,
            "keep_only_zero_recalibration_guarantee": True,
            "full_archive_e2e_calibration": True,
            "full_archive_alpha_split": True,
            "confidential_cloud_escalation_blocked": True,
            "strict_privacy_fail_closed": True,
            "stage2_topic_disjoint_batching": True,
            "stage2_untagged_anchor_disjoint_packing": True,
            "stage2_api_error_hold_reason": "stage2_api_error",
            "calibration_scope_compatibility_via_scope": True,
            "calibration_schema_version": "2",
            "default_max_archive_risk": 0.50,
            "memory_calibrate": True,
            "multimodal_memory": bool(decider_caps.is_multimodal),
            "include_media_modes": {
                "auto": "attach media only when the decider is multimodal; text-only deciders fall back and report skipped_media",
                "true": "force-attach media; a text-only decider with declared capabilities safely skips and reports skipped_media",
                "false": "text-only memory (default, backward compatible)",
            },
            "purge_memory": True,
            "derived_from_dag_cascade": True,
            "dry_run_default": True,
            "image_min_long_edge_px": 512,
            "summary": (
                "Stage 2 purified conditional_v010 memory hygiene with topic-disjoint/anchor-disjoint batching, "
                "asymmetric Conformal Selective Archiving (max_archive_risk=0.50 safety floor, L0 fail-closed), "
                "optional Hybrid Conformal Escalation via EscalationClient (keep_only / full_archive_calibrated / "
                "full_archive_alpha_split research), confidential cloud-S2 block and strict_privacy fail-closed, "
                "memory_calibrate schema v2 builder, dry-run default, and irreversible purge_memory DAG cascade."
            ),
        },
        "visual_search": {
            "version": "0.10.1",
            "decider_native_vision": decider_caps.supports("image") and decider_caps.supports("pdf"),
            "image_min_long_edge_px": decider_caps.min_image_long_edge_px,
            "visual_triage_thresholds": {"tau_accept": 0.95, "tau_reject": 0.05},
            "visual_sprt_leaf_only_default": True,
            "tools": {
                "search_tree": "native_visual" if decider_caps.is_multimodal else "text_only_fallback",
                "sort_documents": "native_visual" if decider_caps.is_multimodal else "text_only_fallback",
                "triage_files": "native_visual" if decider_caps.is_multimodal else "text_only_fallback",
                "curate_for_rag": "native_visual" if decider_caps.is_multimodal else "text_only_fallback",
            },
            "include_media_modes": {
                "auto": "load media only when decider is multimodal; text-only deciders safely skip and report skipped_media",
                "true": "force-load media (text-only decider will fail closed at the modality guard / backend)",
                "false": "skip media and report skipped_media (default for backward compatibility)",
            },
            "text_only_boundary": (
                "With a text-only decider (e.g. strands-decider-e2b), PNG/PDF are never sent natively; "
                "include_media='auto' keeps text-only loading, reports skipped_media, and requires local OCR "
                "or a parent VLM / multimodal decider for visual content."
            ),
        },
        "ux_summary": quadrant.summary_ja,
    }
