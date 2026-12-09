from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

import numpy as np
import pandas as pd
from scipy import stats

DriftMethod = Literal["windows", "rolling", "change_points"]
SeverityLevel = Literal["none", "moderate", "high"]


@dataclass
class DriftReport:
    """Resultado da análise de drift temporal em uma série."""

    method: DriftMethod
    summary: pd.DataFrame
    drift_detected: bool
    drifted_periods: list[Any] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


def _prepare_series(
    data: pd.Series | np.ndarray | Sequence[float],
    index: Sequence[Any] | None = None,
) -> pd.Series:
    """Converte entrada 1D para pd.Series numérica preservando índice temporal."""
    if isinstance(data, pd.Series):
        series = pd.to_numeric(data.copy(), errors="coerce")
        if index is not None:
            series.index = index
        return series

    arr = np.asarray(data, dtype=float)
    if arr.ndim != 1:
        raise ValueError(f"Esperada série unidimensional (1D), mas recebeu shape={arr.shape}.")

    idx = pd.RangeIndex(len(arr)) if index is None else index
    return pd.Series(arr, index=idx)


def _compute_psi(
    reference: np.ndarray,
    current: np.ndarray,
    bins: int = 10,
    eps: float = 1e-6,
) -> float:
    """
    Calcula o Population Stability Index (PSI) entre distribuição de referência e atual.
    Referência prática: < 0.10 sem mudança relevante, 0.10–0.25 moderada, > 0.25 forte.
    """
    ref = reference[~np.isnan(reference)]
    cur = current[~np.isnan(current)]
    if ref.size < 5 or cur.size < 5:
        return 0.0

    quantiles = np.linspace(0.0, 1.0, bins + 1)
    edges = np.unique(np.quantile(ref, quantiles))
    if edges.size < 2:
        return 0.0

    edges = edges.astype(float).copy()
    edges[0] -= eps
    edges[-1] += eps

    ref_counts, _ = np.histogram(ref, bins=edges)
    cur_counts, _ = np.histogram(cur, bins=edges)

    ref_pct = np.clip(ref_counts / max(int(ref_counts.sum()), 1), eps, 1.0)
    cur_pct = np.clip(cur_counts / max(int(cur_counts.sum()), 1), eps, 1.0)

    return float(np.sum((cur_pct - ref_pct) * np.log(cur_pct / ref_pct)))


def _compare_segments(
    ref_vals: np.ndarray,
    cur_vals: np.ndarray,
    ref_missing_rate: float,
    cur_missing_rate: float,
    psi_bins: int = 10,
) -> dict[str, float]:
    """Compara dois segmentos numéricos quanto a média, dispersão, distribuição e faltantes."""
    r = ref_vals[~np.isnan(ref_vals)]
    c = cur_vals[~np.isnan(cur_vals)]

    if r.size == 0 or c.size == 0:
        return {
            "ref_mean": float(np.nanmean(r)) if r.size else np.nan,
            "cur_mean": float(np.nanmean(c)) if c.size else np.nan,
            "mean_shift": np.nan,
            "ref_std": float(np.nanstd(r)) if r.size else np.nan,
            "cur_std": float(np.nanstd(c)) if c.size else np.nan,
            "std_ratio": np.nan,
            "ks_stat": np.nan,
            "ks_pvalue": np.nan,
            "psi": np.nan,
            "ref_missing_rate": ref_missing_rate,
            "cur_missing_rate": cur_missing_rate,
            "missing_shift": cur_missing_rate - ref_missing_rate,
        }

    ref_mean = float(np.mean(r))
    cur_mean = float(np.mean(c))
    ref_std = float(np.std(r, ddof=1)) if r.size > 1 else 0.0
    cur_std = float(np.std(c, ddof=1)) if c.size > 1 else 0.0

    ks_res = stats.ks_2samp(r, c)
    psi_val = _compute_psi(r, c, bins=psi_bins)

    return {
        "ref_mean": ref_mean,
        "cur_mean": cur_mean,
        "mean_shift": cur_mean - ref_mean,
        "ref_std": ref_std,
        "cur_std": cur_std,
        "std_ratio": (cur_std / ref_std) if ref_std > 0 else np.nan,
        "ks_stat": float(ks_res.statistic),
        "ks_pvalue": float(ks_res.pvalue),
        "psi": psi_val,
        "ref_missing_rate": ref_missing_rate,
        "cur_missing_rate": cur_missing_rate,
        "missing_shift": cur_missing_rate - ref_missing_rate,
    }


def detect_window_drift(
    data: pd.Series | np.ndarray | Sequence[float],
    n_windows: int = 5,
    reference_window: int = 0,
    psi_threshold: float = 0.2,
    alpha: float = 0.05,
    psi_bins: int = 10,
    index: Sequence[Any] | None = None,
) -> DriftReport:
    """
    Divide a série em `n_windows` blocos sequenciais e compara cada janela
    contra uma janela de referência (por padrão, a primeira janela).
    """
    if n_windows < 2:
        raise ValueError(f"`n_windows` deve ser >= 2, recebido: {n_windows}.")
    if not (0 <= reference_window < n_windows):
        raise ValueError(f"`reference_window` fora do intervalo [0, {n_windows - 1}].")

    series = _prepare_series(data, index=index)
    splits = np.array_split(np.arange(len(series)), n_windows)

    ref_idx = splits[reference_window]
    ref_arr = series.iloc[ref_idx].to_numpy(dtype=float)
    ref_miss = float(np.isnan(ref_arr).mean()) if ref_arr.size else 0.0

    rows: list[dict[str, Any]] = []
    drifted_periods: list[Any] = []

    for w_id, idx_slice in enumerate(splits):
        sub = series.iloc[idx_slice]
        cur_arr = sub.to_numpy(dtype=float)
        cur_miss = float(np.isnan(cur_arr).mean()) if cur_arr.size else 0.0

        metrics = _compare_segments(
            ref_arr,
            cur_arr,
            ref_missing_rate=ref_miss,
            cur_missing_rate=cur_miss,
            psi_bins=psi_bins,
        )

        is_ref = w_id == reference_window
        has_drift = (
            not is_ref
            and (
                (not np.isnan(metrics["psi"]) and metrics["psi"] >= psi_threshold)
                or (not np.isnan(metrics["ks_pvalue"]) and metrics["ks_pvalue"] < alpha)
            )
        )

        if has_drift:
            period_label = f"window_{w_id} ({sub.index[0]} .. {sub.index[-1]})"
            drifted_periods.append(period_label)

        rows.append(
            {
                "window": w_id,
                "is_reference": is_ref,
                "start": sub.index[0] if len(sub) > 0 else None,
                "end": sub.index[-1] if len(sub) > 0 else None,
                "n_obs": int(len(sub)),
                **metrics,
                "drift_detected": has_drift,
            }
        )

    summary = pd.DataFrame(rows)
    return DriftReport(
        method="windows",
        summary=summary,
        drift_detected=len(drifted_periods) > 0,
        drifted_periods=drifted_periods,
        metadata={
            "n_windows": n_windows,
            "reference_window": reference_window,
            "psi_threshold": psi_threshold,
            "alpha": alpha,
        },
    )


def detect_rolling_drift(
    data: pd.Series | np.ndarray | Sequence[float],
    window_size: int = 365,
    step: int = 30,
    baseline_size: int | None = None,
    psi_threshold: float = 0.2,
    psi_bins: int = 10,
    index: Sequence[Any] | None = None,
) -> DriftReport:
    """
    Avalia drift em janelas deslizantes ao longo da série comparadas a uma base inicial.
    Ideal para monitorar séries diárias/mensais longas.
    """
    if window_size < 5:
        raise ValueError(f"`window_size` deve ser >= 5, recebido: {window_size}.")
    if step < 1:
        raise ValueError(f"`step` deve ser >= 1, recebido: {step}.")

    series = _prepare_series(data, index=index)
    n = len(series)
    base_len = baseline_size if baseline_size is not None else min(window_size, n)
    if base_len < 5 or base_len > n:
        raise ValueError("`baseline_size` inválido para o tamanho da série.")

    base_arr = series.iloc[:base_len].to_numpy(dtype=float)
    base_miss = float(np.isnan(base_arr).mean())

    rows: list[dict[str, Any]] = []
    drifted_periods: list[Any] = []

    for start in range(0, max(1, n - window_size + 1), step):
        end = min(n, start + window_size)
        sub = series.iloc[start:end]
        cur_arr = sub.to_numpy(dtype=float)
        cur_miss = float(np.isnan(cur_arr).mean())

        metrics = _compare_segments(
            base_arr,
            cur_arr,
            ref_missing_rate=base_miss,
            cur_missing_rate=cur_miss,
            psi_bins=psi_bins,
        )

        has_drift = bool(not np.isnan(metrics["psi"]) and metrics["psi"] >= psi_threshold)
        period_label = f"{sub.index[0]} .. {sub.index[-1]}"
        if has_drift:
            drifted_periods.append(period_label)

        rows.append(
            {
                "start": sub.index[0],
                "end": sub.index[-1],
                "n_obs": int(len(sub)),
                **metrics,
                "drift_detected": has_drift,
            }
        )

    summary = pd.DataFrame(rows)
    return DriftReport(
        method="rolling",
        summary=summary,
        drift_detected=len(drifted_periods) > 0,
        drifted_periods=drifted_periods,
        metadata={
            "window_size": window_size,
            "step": step,
            "baseline_size": base_len,
            "psi_threshold": psi_threshold,
        },
    )


def detect_change_points(
    data: pd.Series | np.ndarray | Sequence[float],
    min_segment_size: int = 30,
    z_threshold: float = 2.0,
    psi_threshold: float = 0.2,
    psi_bins: int = 10,
    index: Sequence[Any] | None = None,
) -> DriftReport:
    """
    Busca pontos candidatos de mudança de nível (via máxima diferença normalizada de médias
    entre prefixo e sufixo) e avalia o contraste estatístico/distribucional no ponto de corte.
    """
    if min_segment_size < 5:
        raise ValueError(f"`min_segment_size` deve ser >= 5, recebido: {min_segment_size}.")

    series = _prepare_series(data, index=index)
    arr = series.to_numpy(dtype=float)
    n = arr.size

    if n < 2 * min_segment_size:
        raise ValueError(
            f"Série muito curta ({n}) para `min_segment_size={min_segment_size}`."
        )

    best_score = -1.0
    best_split: int | None = None

    for split in range(min_segment_size, n - min_segment_size + 1):
        left = arr[:split]
        right = arr[split:]
        l_valid = left[~np.isnan(left)]
        r_valid = right[~np.isnan(right)]
        if l_valid.size < 5 or r_valid.size < 5:
            continue

        pooled_std = float(np.sqrt(0.5 * (np.var(l_valid, ddof=1) + np.var(r_valid, ddof=1))))
        if pooled_std <= 0:
            continue

        diff = abs(float(np.mean(right)) - float(np.mean(left))) / pooled_std
        # Penalização leve nas extremidades para evitar cortes artificiais muito próximos às bordas
        weight = np.sqrt((l_valid.size * r_valid.size) / (l_valid.size + r_valid.size))
        score = diff * weight

        if score > best_score:
            best_score = score
            best_split = split

    if best_split is None:
        summary = pd.DataFrame()
        return DriftReport(
            method="change_points",
            summary=summary,
            drift_detected=False,
            drifted_periods=[],
            metadata={"min_segment_size": min_segment_size},
        )

    left_s = series.iloc[:best_split]
    right_s = series.iloc[best_split:]
    l_arr = left_s.to_numpy(dtype=float)
    r_arr = right_s.to_numpy(dtype=float)

    metrics = _compare_segments(
        l_arr,
        r_arr,
        ref_missing_rate=float(np.isnan(l_arr).mean()),
        cur_missing_rate=float(np.isnan(r_arr).mean()),
        psi_bins=psi_bins,
    )

    ref_std = metrics["ref_std"]
    z_shift = (
        abs(metrics["mean_shift"]) / ref_std
        if (ref_std is not None and not np.isnan(ref_std) and ref_std > 0)
        else 0.0
    )
    has_drift = bool(
        z_shift >= z_threshold
        or (not np.isnan(metrics["psi"]) and metrics["psi"] >= psi_threshold)
    )

    change_point_label = series.index[best_split]
    summary = pd.DataFrame(
        [
            {
                "split_index": int(best_split),
                "change_point": change_point_label,
                "left_start": left_s.index[0],
                "left_end": left_s.index[-1],
                "right_start": right_s.index[0],
                "right_end": right_s.index[-1],
                "candidate_score": float(best_score),
                "z_shift": float(z_shift),
                **metrics,
                "drift_detected": has_drift,
            }
        ]
    )

    return DriftReport(
        method="change_points",
        summary=summary,
        drift_detected=has_drift,
        drifted_periods=[change_point_label] if has_drift else [],
        metadata={
            "min_segment_size": min_segment_size,
            "z_threshold": z_threshold,
            "psi_threshold": psi_threshold,
        },
    )


class TemporalDriftDetector:
    """Fachada configurável para detecção de drift temporal no CSManip."""

    def __init__(
        self,
        method: DriftMethod = "windows",
        n_windows: int = 5,
        reference_window: int = 0,
        window_size: int = 365,
        step: int = 30,
        baseline_size: int | None = None,
        min_segment_size: int = 30,
        z_threshold: float = 2.0,
        psi_threshold: float = 0.2,
        alpha: float = 0.05,
        psi_bins: int = 10,
    ) -> None:
        self.method = method
        self.n_windows = n_windows
        self.reference_window = reference_window
        self.window_size = window_size
        self.step = step
        self.baseline_size = baseline_size
        self.min_segment_size = min_segment_size
        self.z_threshold = z_threshold
        self.psi_threshold = psi_threshold
        self.alpha = alpha
        self.psi_bins = psi_bins

    def detect(
        self,
        data: pd.Series | np.ndarray | Sequence[float],
        index: Sequence[Any] | None = None,
    ) -> DriftReport:
        if self.method == "windows":
            return detect_window_drift(
                data=data,
                n_windows=self.n_windows,
                reference_window=self.reference_window,
                psi_threshold=self.psi_threshold,
                alpha=self.alpha,
                psi_bins=self.psi_bins,
                index=index,
            )
        if self.method == "rolling":
            return detect_rolling_drift(
                data=data,
                window_size=self.window_size,
                step=self.step,
                baseline_size=self.baseline_size,
                psi_threshold=self.psi_threshold,
                psi_bins=self.psi_bins,
                index=index,
            )
        if self.method == "change_points":
            return detect_change_points(
                data=data,
                min_segment_size=self.min_segment_size,
                z_threshold=self.z_threshold,
                psi_threshold=self.psi_threshold,
                psi_bins=self.psi_bins,
                index=index,
            )
        raise ValueError(f"Método de drift não suportado: {self.method}")