"""System 1 Pathfinder: Zero-index tree/graph search, Beta SPRT, and Burnashev-Zigangirov binary search."""

from .akinator import AkinatorResult, AkinatorSearcher, Hypothesis
from .binary_bayes import BinarySearchResult, ProbabilisticBinarySearch
from .calibration import (
    apply_binary_temperature_scaling,
    apply_temperature_scaling,
    clip_prob,
    compute_brier_score,
    compute_ece,
    prob_to_cost,
)
from .client import DecisionClient, MockDecisionClient, SystemOneHttpClient, SystemOneResponse
from .config import PathfinderConfig, ProviderName, load_config
from .heuristics import keyword_overlap_heuristic
from .providers import (
    BedrockDecisionClient,
    GeminiDecisionClient,
    OpenAICompatibleDecisionClient,
    create_client,
)
from .sprt import SPRTMode, SPRTMonitor, SPRTStatus
from .stats import bootstrap_ci, clopper_pearson_ci, mcnemar_exact_test, wilcoxon_signed_rank_test
from .tree_search import (
    FileSystemTreeAdapter,
    FoundTarget,
    Pathfinder,
    ScoringMode,
    SearchResult,
    TreeAdapter,
    TreeNode,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "AkinatorResult",
    "AkinatorSearcher",
    "BedrockDecisionClient",
    "BinarySearchResult",
    "DecisionClient",
    "FileSystemTreeAdapter",
    "FoundTarget",
    "GeminiDecisionClient",
    "Hypothesis",
    "MockDecisionClient",
    "OpenAICompatibleDecisionClient",
    "Pathfinder",
    "PathfinderConfig",
    "ProbabilisticBinarySearch",
    "ProviderName",
    "SPRTMode",
    "SPRTMonitor",
    "SPRTStatus",
    "ScoringMode",
    "SearchResult",
    "SystemOneHttpClient",
    "SystemOneResponse",
    "TreeAdapter",
    "TreeNode",
    "apply_binary_temperature_scaling",
    "apply_temperature_scaling",
    "bootstrap_ci",
    "clip_prob",
    "clopper_pearson_ci",
    "compute_brier_score",
    "compute_ece",
    "create_client",
    "keyword_overlap_heuristic",
    "load_config",
    "mcnemar_exact_test",
    "prob_to_cost",
    "wilcoxon_signed_rank_test",
]
