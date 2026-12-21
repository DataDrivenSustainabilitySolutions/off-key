"""Pure-NumPy CPU multivariate sliding-window anomaly scorers.

These zero-weight baselines score ``[context, features]`` windows causally by
fitting on ``window[:-1]`` and evaluating the latest tick ``window[-1]``.
They detect cross-sensor correlation breaks on CPU today and share the exact
``POST /v1/infer`` contract future GPU transformer scorers implement.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from off_key_core.schemas.forecast import MAX_BATCH_SIZE, MAX_CONTEXT_LENGTH

from .base import LoadedWindowScorer, ModelSpec, Progress

_MIN_STD = 1e-6
_RESIDUAL_FLOOR = 0.05
_COVARIANCE_SHRINKAGE = 0.05


def _prepare_window(
    window: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Standardize causal reference ``window[:-1]`` and target ``window[-1]``.

    Returns ``(ref_z, last_z, observed_mask)`` or ``None`` if not enough data.
    """
    if window.ndim != 2 or window.shape[0] < 4 or window.shape[1] < 1:
        return None
    ref = window[:-1].astype(np.float64, copy=True)
    last = window[-1].astype(np.float64, copy=True)
    observed = np.isfinite(last)
    if not np.any(observed):
        return None

    width = ref.shape[1]
    for col in range(width):
        finite = np.isfinite(ref[:, col])
        fill = float(np.median(ref[finite, col])) if np.any(finite) else 0.0
        ref[~finite, col] = fill

    mean = np.mean(ref, axis=0)
    std = np.std(ref, axis=0)
    scale = np.where(std > _MIN_STD, std, 1.0)
    ref_z = (ref - mean) / scale
    last_z = np.where(observed, (last - mean) / scale, 0.0)
    return ref_z, last_z, observed


class _PcaReconstructionScorer:
    """Low-rank PCA reconstruction residual scorer on standardized windows."""

    def score_windows(
        self, windows: Sequence[np.ndarray]
    ) -> tuple[np.ndarray, list[list[float]] | None]:
        scores: list[float] = []
        attributions: list[list[float]] = []
        for window in windows:
            width = window.shape[1] if window.ndim == 2 else 0
            prepared = _prepare_window(window)
            if prepared is None:
                scores.append(0.0)
                attributions.append([0.0] * width)
                continue
            ref_z, last_z, observed = prepared
            if width == 1:
                val = float(abs(last_z[0])) if observed[0] else 0.0
                scores.append(val)
                attributions.append([val])
                continue

            _, singular_values, vt = np.linalg.svd(ref_z, full_matrices=False)
            energy = singular_values**2
            total_energy = float(np.sum(energy))
            if total_energy <= 1e-12:
                feat = np.where(observed, np.abs(last_z), 0.0)
            else:
                cumulative = np.cumsum(energy) / total_energy
                k = int(np.searchsorted(cumulative, 0.90) + 1)
                k = max(1, min(k, width - 1, vt.shape[0]))
                basis = vt[:k]
                ref_resid = ref_z - (ref_z @ basis.T) @ basis
                resid_rms = np.sqrt(np.mean(ref_resid**2, axis=0))
                resid_scale = np.maximum(resid_rms, _RESIDUAL_FLOOR)
                last_resid = last_z - (last_z @ basis.T) @ basis
                per_feat_resid = np.abs(last_resid) / resid_scale
                combined = np.sqrt(per_feat_resid**2 + (0.5 * last_z) ** 2)
                feat = np.where(observed, combined, 0.0)
            score = float(np.sqrt(np.mean(feat[observed] ** 2)))
            scores.append(score if math.isfinite(score) else 0.0)
            attributions.append(
                [float(v) if math.isfinite(v) else 0.0 for v in feat.tolist()]
            )
        return np.asarray(scores, dtype=np.float64), attributions


class _MahalanobisScorer:
    """Regularized Mahalanobis distance scorer with diagonal shrinkage."""

    def score_windows(
        self, windows: Sequence[np.ndarray]
    ) -> tuple[np.ndarray, list[list[float]] | None]:
        scores: list[float] = []
        attributions: list[list[float]] = []
        for window in windows:
            width = window.shape[1] if window.ndim == 2 else 0
            prepared = _prepare_window(window)
            if prepared is None:
                scores.append(0.0)
                attributions.append([0.0] * width)
                continue
            ref_z, last_z, observed = prepared
            idx = np.flatnonzero(observed)
            n_obs = int(idx.size)
            ref_sub = ref_z[:, idx]
            z_sub = last_z[idx]
            denom = max(ref_sub.shape[0] - 1, 1)
            cov = (ref_sub.T @ ref_sub) / denom
            cov_reg = (
                1.0 - _COVARIANCE_SHRINKAGE
            ) * cov + _COVARIANCE_SHRINKAGE * np.eye(n_obs, dtype=np.float64)
            try:
                prec_z = np.linalg.solve(cov_reg, z_sub)
            except np.linalg.LinAlgError:
                prec_z = np.linalg.pinv(cov_reg) @ z_sub
            d2 = max(0.0, float(z_sub @ prec_z))
            score = math.sqrt(d2 / n_obs)
            contrib_sub = np.sqrt(np.maximum(0.0, np.abs(z_sub * prec_z)))
            feat = np.zeros(width, dtype=np.float64)
            feat[idx] = contrib_sub
            scores.append(score if math.isfinite(score) else 0.0)
            attributions.append(
                [float(v) if math.isfinite(v) else 0.0 for v in feat.tolist()]
            )
        return np.asarray(scores, dtype=np.float64), attributions


class PcaReconstructionProvider:
    """Built-in CPU PCA reconstruction scorer for multivariate windows."""

    def __init__(self) -> None:
        self.spec = ModelSpec(
            id="multivariate/pca-reconstruction",
            family="multivariate",
            label="PCA Reconstruction (CPU multivariate)",
            licence="built-in",
            levels=(),
            max_context=MAX_CONTEXT_LENGTH,
            max_horizon=1,
            task="score_window",
            device="cpu",
            multivariate=True,
            max_batch=MAX_BATCH_SIZE,
            download_bytes=0,
            revision="built-in",
        )

    def is_downloaded(self, cache_dir: Path) -> bool:
        return True

    def download(self, cache_dir: Path, progress: Progress) -> None:
        progress(1.0)

    def load(self, cache_dir: Path) -> LoadedWindowScorer:
        return _PcaReconstructionScorer()


class MahalanobisDistanceProvider:
    """Built-in CPU regularized Mahalanobis distance scorer for multivariate windows."""

    def __init__(self) -> None:
        self.spec = ModelSpec(
            id="multivariate/mahalanobis-distance",
            family="multivariate",
            label="Mahalanobis Distance (CPU multivariate)",
            licence="built-in",
            levels=(),
            max_context=MAX_CONTEXT_LENGTH,
            max_horizon=1,
            task="score_window",
            device="cpu",
            multivariate=True,
            max_batch=MAX_BATCH_SIZE,
            download_bytes=0,
            revision="built-in",
        )

    def is_downloaded(self, cache_dir: Path) -> bool:
        return True

    def download(self, cache_dir: Path, progress: Progress) -> None:
        progress(1.0)

    def load(self, cache_dir: Path) -> LoadedWindowScorer:
        return _MahalanobisScorer()


def window_scorer_providers() -> list[
    PcaReconstructionProvider | MahalanobisDistanceProvider
]:
    return [PcaReconstructionProvider(), MahalanobisDistanceProvider()]
