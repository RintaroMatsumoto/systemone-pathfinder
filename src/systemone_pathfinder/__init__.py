"""System 1 Pathfinder v0.3.0: Zero-index search, content-based sort, Open-Set filing, and Pre-RAG curation."""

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
from .client import (
    ContentPart,
    DecisionClient,
    MediaTokenAssertionError,
    MockDecisionClient,
    StateInput,
    SystemOneHttpClient,
    SystemOneResponse,
)
from .config import PathfinderConfig, ProviderName, load_config
from .criterion_elicitor import CriterionElicitor, ElicitationResult
from .decision_filing import DecisionFiler, FilingAction, FilingPlan, FolderTreeAdapter, FolderView
from .decision_sort import (
    DecisionSorter,
    HodgeAnalysis,
    PairwiseEdge,
    SortItem,
    SortPlan,
    bradley_terry_mm,
    hodge_rank,
    kendall_tau,
    spearman_rho,
)
from .heuristics import keyword_overlap_heuristic
from .prerag_curator import CurationDecision, CurationPlan, PreRAGCurator, cluster_items_unsupervised
from .providers import GeminiDecisionClient, create_client
from .sprt import SPRTMode, SPRTMonitor, SPRTStatus
from .stats import bootstrap_ci, clopper_pearson_ci, mcnemar_exact_test, wilcoxon_signed_rank_test
from .tree_search import (
    AstSummaryTreeAdapter,
    FileSystemTreeAdapter,
    FoundTarget,
    Pathfinder,
    ScoringMode,
    SearchResult,
    TreeAdapter,
    TreeNode,
)
from .ux_ops import (
    ApplySummary,
    apply_filing_plan,
    format_curation_plan_friendly,
    format_filing_plan_friendly,
    format_sort_plan_friendly,
    load_directory_items,
    undo_last_transaction,
)

__version__ = "0.4.1"

__all__ = [
    "__version__",
    "AkinatorResult",
    "AkinatorSearcher",
    "ApplySummary",
    "AstSummaryTreeAdapter",
    "BinarySearchResult",
    "ContentPart",
    "CriterionElicitor",
    "CurationDecision",
    "CurationPlan",
    "DecisionClient",
    "DecisionFiler",
    "DecisionSorter",
    "ElicitationResult",
    "FileSystemTreeAdapter",
    "FilingAction",
    "FilingPlan",
    "FolderTreeAdapter",
    "FolderView",
    "FoundTarget",
    "GeminiDecisionClient",
    "HodgeAnalysis",
    "Hypothesis",
    "MediaTokenAssertionError",
    "MockDecisionClient",
    "PairwiseEdge",
    "Pathfinder",
    "PathfinderConfig",
    "PreRAGCurator",
    "ProbabilisticBinarySearch",
    "ProviderName",
    "SPRTMode",
    "SPRTMonitor",
    "SPRTStatus",
    "ScoringMode",
    "SearchResult",
    "SortItem",
    "SortPlan",
    "StateInput",
    "SystemOneHttpClient",
    "SystemOneResponse",
    "TreeAdapter",
    "TreeNode",
    "apply_binary_temperature_scaling",
    "apply_filing_plan",
    "apply_temperature_scaling",
    "bootstrap_ci",
    "bradley_terry_mm",
    "clip_prob",
    "clopper_pearson_ci",
    "cluster_items_unsupervised",
    "compute_brier_score",
    "compute_ece",
    "create_client",
    "format_curation_plan_friendly",
    "format_filing_plan_friendly",
    "format_sort_plan_friendly",
    "hodge_rank",
    "kendall_tau",
    "keyword_overlap_heuristic",
    "load_config",
    "load_directory_items",
    "mcnemar_exact_test",
    "prob_to_cost",
    "spearman_rho",
    "undo_last_transaction",
    "wilcoxon_signed_rank_test",
]
