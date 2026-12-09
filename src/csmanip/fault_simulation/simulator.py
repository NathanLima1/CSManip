from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

import numpy as np
import pandas as pd

FaultType = Literal["mcar", "mar", "mnar", "block"]
MNARMode = Literal["high", "low", "extreme"]


@dataclass
class FaultResult:
    """Resultado da simulação de falhas em uma série temporal."""

    corrupted: pd.Series | np.ndarray
    mask: np.ndarray  # True onde a falha foi injetada
    fault_type: FaultType
    seed: int | None

    @property
    def missing_rate(self) -> float:
        total = self.mask.size
        return float(self.mask.sum() / total) if total > 0 else 0.0


def _to_float_array(data: pd.Series | np.ndarray | Sequence[float]) -> tuple[np.ndarray, pd.Index | None, bool]:
    """
    Converte entrada para array float64 e preserva índice se for pd.Series.
    """
    if isinstance(data, pd.Series):
        return data.to_numpy(dtype=float, copy=True), data.index, True
    arr = np.asarray(data, dtype=float)
    if arr.ndim != 1:
        raise ValueError(f"Esperada série unidimensional (1D), mas recebeu shape={arr.shape}.")
    return arr.copy(), None, False


def _restore_output(arr: np.ndarray, index: pd.Index | None, is_series: bool) -> pd.Series | np.ndarray:
    """
    Devolve pd.Series com índice original ou np.ndarray.
    """
    if is_series:
        return pd.Series(arr, index=index)
    return arr


def _validate_rate(rate: float) -> None:
    if not (0.0 <= rate <= 1.0):
        raise ValueError(f"`rate` deve estar entre 0.0 e 1.0, recebido: {rate}.")


def apply_mcar_faults(
    data: pd.Series | np.ndarray | Sequence[float],
    rate: float = 0.1,
    seed: int | None = 42,
) -> FaultResult:
    """
    Missing Completely At Random (MCAR): falhas uniformes independentes.
    """
    _validate_rate(rate)
    arr, index, is_series = _to_float_array(data)
    rng = np.random.default_rng(seed)

    valid = ~np.isnan(arr)
    mask = np.zeros(arr.shape, dtype=bool)
    if rate > 0.0 and valid.any():
        draws = rng.random(arr.shape) < rate
        mask = draws & valid

    corrupted = arr.copy()
    corrupted[mask] = np.nan
    return FaultResult(
        corrupted=_restore_output(corrupted, index, is_series),
        mask=mask,
        fault_type="mcar",
        seed=seed,
    )


def apply_block_faults(
    data: pd.Series | np.ndarray | Sequence[float],
    rate: float = 0.2,
    block_size: int = 7,
    seed: int | None = 42,
) -> FaultResult:
    """
    Falhas em blocos contínuos (ex.: pane de sensor ou estação por vários dias).
    """
    _validate_rate(rate)
    if block_size < 1:
        raise ValueError(f"`block_size` deve ser >= 1, recebido: {block_size}.")

    arr, index, is_series = _to_float_array(data)
    rng = np.random.default_rng(seed)
    n = arr.size
    mask = np.zeros(n, dtype=bool)

    if n == 0 or rate == 0.0:
        return FaultResult(
            corrupted=_restore_output(arr, index, is_series),
            mask=mask,
            fault_type="block",
            seed=seed,
        )

    target_missing = int(round(rate * n))
    num_blocks = max(1, round(target_missing / block_size))
    max_start = max(0, n - block_size)

    starts = rng.integers(0, max_start + 1, size=num_blocks) if max_start > 0 else np.zeros(num_blocks, dtype=int)
    for start in starts:
        end = min(n, int(start) + block_size)
        mask[start:end] = True
        if mask.sum() >= target_missing:
            break

    # Garante que não ultrapasse muito a taxa alvo caso múltiplos blocos se sobreponham
    if mask.sum() > target_missing and target_missing > 0:
        active_idx = np.flatnonzero(mask)
        extra = active_idx[target_missing:]
        mask[extra] = False

    mask &= ~np.isnan(arr)
    corrupted = arr.copy()
    corrupted[mask] = np.nan
    return FaultResult(
        corrupted=_restore_output(corrupted, index, is_series),
        mask=mask,
        fault_type="block",
        seed=seed,
    )


def apply_mar_faults(
    data: pd.Series | np.ndarray | Sequence[float],
    auxiliary: pd.Series | np.ndarray | Sequence[float],
    rate: float = 0.15,
    high_aux: bool = True,
    seed: int | None = 42,
) -> FaultResult:
    """
    Missing At Random (MAR): probabilidade de falha depende de uma variável auxiliar
    observada (ex.: precipitação alta causando falha em outro sensor).
    """
    _validate_rate(rate)
    arr, index, is_series = _to_float_array(data)
    aux, _, _ = _to_float_array(auxiliary)
    if aux.shape != arr.shape:
        raise ValueError("`auxiliary` deve ter o mesmo tamanho de `data`.")

    rng = np.random.default_rng(seed)
    valid = ~np.isnan(arr) & ~np.isnan(aux)
    mask = np.zeros(arr.shape, dtype=bool)

    if rate > 0.0 and valid.any():
        aux_valid = aux[valid]
        # Normaliza [0, 1] para gerar pesos de probabilidade suaves
        span = float(np.ptp(aux_valid))
        if span > 0:
            scores = (aux - np.nanmin(aux_valid)) / span
        else:
            scores = np.full(arr.shape, 0.5, dtype=float)
        scores = np.clip(scores, 0.0, 1.0)
        if not high_aux:
            scores = 1.0 - scores

        mean_score = float(scores[valid].mean())
        scale = rate / mean_score if mean_score > 0 else rate
        probs = np.clip(scores * scale, 0.0, 1.0)
        mask = (rng.random(arr.shape) < probs) & valid

    corrupted = arr.copy()
    corrupted[mask] = np.nan
    return FaultResult(
        corrupted=_restore_output(corrupted, index, is_series),
        mask=mask,
        fault_type="mar",
        seed=seed,
    )


def apply_mnar_faults(
    data: pd.Series | np.ndarray | Sequence[float],
    rate: float = 0.15,
    mode: MNARMode = "high",
    seed: int | None = 42,
) -> FaultResult:
    """
    Missing Not At Random (MNAR): a falha depende do próprio valor da série
    (ex.: valores extremos ou picos não registrados).
    """
    _validate_rate(rate)
    if mode not in ("high", "low", "extreme"):
        raise ValueError(f"`mode` inválido: {mode}. Use 'high', 'low' ou 'extreme'.")

    arr, index, is_series = _to_float_array(data)
    rng = np.random.default_rng(seed)
    valid = ~np.isnan(arr)
    mask = np.zeros(arr.shape, dtype=bool)

    if rate > 0.0 and valid.any():
        vals = arr[valid]
        med = float(np.median(vals))
        mad = float(np.median(np.abs(vals - med)))
        scale_ref = mad if mad > 0 else float(np.std(vals))

        if scale_ref == 0:
            weights = np.ones(arr.shape, dtype=float)
        elif mode == "high":
            weights = np.maximum(0.0, (arr - med) / scale_ref)
        elif mode == "low":
            weights = np.maximum(0.0, (med - arr) / scale_ref)
        else:  # "extreme"
            weights = np.abs(arr - med) / scale_ref

        # Combina componente uniforme (0.2) com peso do valor (0.8) para evitar zero absoluto
        w_valid = weights[valid]
        w_max = float(w_valid.max()) if w_valid.size > 0 else 0.0
        norm_w = (weights / w_max) if w_max > 0 else np.zeros(arr.shape, dtype=float)
        combined = 0.2 + 0.8 * np.clip(norm_w, 0.0, 1.0)

        mean_c = float(combined[valid].mean())
        probs = np.clip(combined * (rate / mean_c if mean_c > 0 else rate), 0.0, 1.0)
        mask = (rng.random(arr.shape) < probs) & valid

    corrupted = arr.copy()
    corrupted[mask] = np.nan
    return FaultResult(
        corrupted=_restore_output(corrupted, index, is_series),
        mask=mask,
        fault_type="mnar",
        seed=seed,
    )


class FaultSimulator:
    """Fachada configurável para aplicar cenários de falha de forma reproduzível."""

    def __init__(
        self,
        fault_type: FaultType = "mcar",
        rate: float = 0.1,
        seed: int | None = 42,
        block_size: int = 7,
        mnar_mode: MNARMode = "high",
        high_aux: bool = True,
    ) -> None:
        self.fault_type = fault_type
        self.rate = rate
        self.seed = seed
        self.block_size = block_size
        self.mnar_mode = mnar_mode
        self.high_aux = high_aux

    def apply(
        self,
        data: pd.Series | np.ndarray | Sequence[float],
        auxiliary: pd.Series | np.ndarray | Sequence[float] | None = None,
    ) -> FaultResult:
        if self.fault_type == "mcar":
            return apply_mcar_faults(data, rate=self.rate, seed=self.seed)
        if self.fault_type == "block":
            return apply_block_faults(
                data, rate=self.rate, block_size=self.block_size, seed=self.seed
            )
        if self.fault_type == "mnar":
            return apply_mnar_faults(
                data, rate=self.rate, mode=self.mnar_mode, seed=self.seed
            )
        if self.fault_type == "mar":
            if auxiliary is None:
                raise ValueError("`auxiliary` é obrigatório quando `fault_type='mar'`.")
            return apply_mar_faults(
                data,
                auxiliary=auxiliary,
                rate=self.rate,
                high_aux=self.high_aux,
                seed=self.seed,
            )
        raise ValueError(f"Tipo de falha não suportado: {self.fault_type}")