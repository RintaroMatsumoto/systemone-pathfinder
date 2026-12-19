"""非対称 Conformal Risk Control の互換 re-export（実体は systemone_pathfinder.conformal_core）。

v0.9.0 で純粋コアを ``systemone_pathfinder.conformal_core`` へ抽出した。
既存の Paper 4 / Gatekeeper コード・テストは本モジュールの同名シンボルをそのまま使える。
"""

from __future__ import annotations

from systemone_pathfinder.conformal_core import (
    ConformalThreshold,
    InsufficientCalibrationError,
    assert_calibration_size,
    empirical_far,
    evaluate_threshold,
    fit_conformal_threshold,
    max_admissible_false_approvals,
    n_min,
)

__all__ = [
    "ConformalThreshold",
    "InsufficientCalibrationError",
    "assert_calibration_size",
    "empirical_far",
    "evaluate_threshold",
    "fit_conformal_threshold",
    "max_admissible_false_approvals",
    "n_min",
]
