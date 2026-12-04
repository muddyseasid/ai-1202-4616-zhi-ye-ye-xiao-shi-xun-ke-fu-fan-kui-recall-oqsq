from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Dict, List, Sequence, Tuple

from nighttutor.curriculum_store.contracts import NightCourseCatalogItem
from nighttutor.feedback_decay.contracts import (
    NightCourseGuardrailSummary,
    NightCourseResolvedSignal,
    NightCourseSignalEvent,
    NightCourseTelemetryPoint,
)

_NGT_PRI_UNIT = "ratio"
_NGT_ALT_UNIT = "pct"
_NGT_ALT_SCALE = Decimal("0.0100000000")

# 退选记录半衰期：既要让旧退选随时间回落，又不能衰减过快以致老课
# 仅凭时间就把历史退选“洗白”、反超没有退选记录的新课。3 天是夜校
# 一个排课周期内的折中值。
NGT_DROPOFF_HALF_LIFE_H = 72.0

# 到达时刻比采样时刻晚超过该阈值即视为“补录晚到”的退选记录：它在到达
# 时刻之前不参与排序，到达后按采样年龄衰减计入重算风险。
NGT_BACKFILL_LAG_H = 24.0


def ngt_convert_to_canonical_unit(ngt_val: float, ngt_unit: str) -> Tuple[float, str]:
    ngt_cu = ngt_unit.strip()
    ngt_dv = Decimal(str(ngt_val))
    if ngt_cu == _NGT_PRI_UNIT:
        ngt_q = ngt_dv.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        return float(ngt_q), _NGT_PRI_UNIT
    if ngt_cu == _NGT_ALT_UNIT:
        ngt_c = (ngt_dv * _NGT_ALT_SCALE).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        return float(ngt_c), _NGT_PRI_UNIT
    raise ValueError(f"NGT_UNSUPPORTED_UNIT: {ngt_cu}")


def ngt_welford_standardize(ngt_vals: Dict[str, float], ngt_eps: float = 1e-9) -> Dict[str, float]:
    if not ngt_vals:
        return {}
    ngt_keys = sorted(ngt_vals)
    ngt_n = 0
    ngt_mu = 0.0
    ngt_m2 = 0.0
    for ngt_k in ngt_keys:
        ngt_x = float(ngt_vals[ngt_k])
        ngt_n += 1
        ngt_d1 = ngt_x - ngt_mu
        ngt_mu += ngt_d1 / ngt_n
        ngt_d2 = ngt_x - ngt_mu
        ngt_m2 += ngt_d1 * ngt_d2
    ngt_var = max(0.0, ngt_m2 / ngt_n)
    ngt_den = math.sqrt(ngt_var + ngt_eps)
    return {ngt_k: (float(ngt_vals[ngt_k]) - ngt_mu) / ngt_den for ngt_k in ngt_keys}


def ngt_arrival_lag_hours(ngt_samp_iso: str, ngt_arr_iso: str) -> float:
    ngt_t0 = datetime.fromisoformat(ngt_samp_iso.replace("Z", "+00:00"))
    ngt_t1 = datetime.fromisoformat(ngt_arr_iso.replace("Z", "+00:00"))
    return max(0.0, (ngt_t1 - ngt_t0).total_seconds() / 3600.0)


def ngt_is_backfilled(ngt_obs: NightCourseTelemetryPoint) -> bool:
    return ngt_arrival_lag_hours(ngt_obs.ngt_sampled_at, ngt_obs.ngt_arrived_at) >= NGT_BACKFILL_LAG_H


def ngt_event_age_hours(ngt_samp_iso: str, ngt_at: str) -> float:
    ngt_t0 = datetime.fromisoformat(ngt_samp_iso.replace("Z", "+00:00"))
    ngt_t1 = datetime.fromisoformat(ngt_at.replace("Z", "+00:00"))
    return max(0.0, (ngt_t1 - ngt_t0).total_seconds() / 3600.0)


def ngt_time_decay(
    ngt_samp_iso: str,
    ngt_at: str,
    ngt_hl_h: float = NGT_DROPOFF_HALF_LIFE_H,
) -> float:
    ngt_age = ngt_event_age_hours(ngt_samp_iso, ngt_at)
    return math.exp(-math.log(2.0) * ngt_age / max(1.0, float(ngt_hl_h)))


def ngt_compute_srm_guardrail(
    ngt_readings: Sequence[NightCourseTelemetryPoint],
    ngt_at: str,
) -> NightCourseGuardrailSummary:
    _ = (ngt_readings, ngt_at)
    return NightCourseGuardrailSummary()


def ngt_is_eligible_at(
    ngt_obs: NightCourseTelemetryPoint,
    ngt_at: str,
) -> bool:
    """双时点可见性：采样时刻与到达时刻都必须不晚于评估时刻，防止未来穿越。"""
    return ngt_obs.ngt_sampled_at <= ngt_at and ngt_obs.ngt_arrived_at <= ngt_at


def ngt_build_event(
    ngt_obs: NightCourseTelemetryPoint,
    ngt_canon: float,
    ngt_at: str,
    ngt_hl_h: float,
    ngt_backfill: bool = False,
) -> NightCourseSignalEvent:
    ngt_age = ngt_event_age_hours(ngt_obs.ngt_sampled_at, ngt_at)
    ngt_dec = math.exp(-math.log(2.0) * ngt_age / max(1.0, float(ngt_hl_h)))
    ngt_evid = "|".join(
        (
            ngt_obs.course_id,
            ngt_obs.ngt_sampled_at,
            ngt_obs.ngt_arrived_at,
            ngt_obs.ngt_schema_ver,
            f"{float(ngt_obs.ngt_obs_val):.6f}",
            ngt_obs.ngt_obs_unit,
        )
    )
    return NightCourseSignalEvent(
        ngt_event_id=ngt_evid,
        course_id=ngt_obs.course_id,
        ngt_canon_val=ngt_canon,
        ngt_sampled_at=ngt_obs.ngt_sampled_at,
        ngt_arrived_at=ngt_obs.ngt_arrived_at,
        ngt_age_h=ngt_age,
        ngt_decay=ngt_dec,
        ngt_contribution=ngt_canon * ngt_dec,
        ngt_schema_ver=ngt_obs.ngt_schema_ver,
        ngt_backfill=ngt_backfill,
    )


def ngt_resolve_point_in_time_signals(
    class_items: Sequence[NightCourseCatalogItem],
    ngt_readings: Sequence[NightCourseTelemetryPoint],
    ngt_at: str,
    ngt_hl_h: float = NGT_DROPOFF_HALF_LIFE_H,
) -> Tuple[Dict[str, NightCourseResolvedSignal], List[NightCourseSignalEvent], int, int, int]:
    """按双时点重算每门课的累计退选风险。

    风险 = 目录基线 + Σ(每笔历史退选值 × 按记录年龄的指数衰减)。因此：
    - 同一门课的多笔退选逐笔累加计入风险，而不是只看最新一条；
    - 记录越旧，衰减后的贡献越小，风险平滑回落到目录基线，而非归零；
    - 采样或到达晚于评估时刻的读数一律排除，补录记录在到达前不会影响排序。

    返回 (逐课信号, 生效事件明细, 因非法单位被排除的读数数, 因未来穿越被排除的读数数, 补录事件数)。
    """
    ngt_events_by_course: Dict[str, List[NightCourseSignalEvent]] = {}
    ngt_raw_sum: Dict[str, float] = {}
    ngt_late_courses: set = set()
    ngt_excluded_n = 0
    ngt_late_n = 0
    for ngt_obs in ngt_readings:
        if not ngt_is_eligible_at(ngt_obs, ngt_at):
            ngt_late_n += 1
            ngt_late_courses.add(ngt_obs.course_id)
            continue
        try:
            ngt_cv, _ = ngt_convert_to_canonical_unit(ngt_obs.ngt_obs_val, ngt_obs.ngt_obs_unit)
        except ValueError:
            ngt_excluded_n += 1
            continue
        ngt_events_by_course.setdefault(ngt_obs.course_id, []).append(
            ngt_build_event(ngt_obs, ngt_cv, ngt_at, ngt_hl_h, ngt_backfill=ngt_is_backfilled(ngt_obs))
        )
        ngt_raw_sum[ngt_obs.course_id] = ngt_raw_sum.get(ngt_obs.course_id, 0.0) + ngt_cv

    ngt_risk_nums: Dict[str, float] = {}
    ngt_st: Dict[str, Dict[str, object]] = {}
    ngt_all_events: List[NightCourseSignalEvent] = []
    for class_item in sorted(class_items, key=lambda x: x.course_id):
        ngt_cid = class_item.course_id
        ngt_base = float(class_item.dropoff_penalty)
        ngt_evs = ngt_events_by_course.get(ngt_cid, [])
        if ngt_evs:
            ngt_dropoff_sum = sum(e.ngt_contribution for e in ngt_evs)
            ngt_raw = ngt_raw_sum.get(ngt_cid, 0.0)
            ngt_retained = (ngt_dropoff_sum / ngt_raw) if ngt_raw > 0.0 else 1.0
            ngt_latest = max(ngt_evs, key=lambda e: (e.ngt_sampled_at, e.ngt_arrived_at))
            ngt_st[ngt_cid] = {
                "canon": ngt_raw,
                "risk": ngt_base + ngt_dropoff_sum,
                "src": "telemetry_live",
                "schema": ngt_latest.ngt_schema_ver,
                "fb": "",
                "decay": ngt_retained,
                "base": ngt_base,
                "n": len(ngt_evs),
                "sum": ngt_dropoff_sum,
                "age": min(e.ngt_age_h for e in ngt_evs),
                "retained": ngt_retained,
                "backfill": sum(1 for e in ngt_evs if e.ngt_backfill),
            }
            ngt_all_events.extend(ngt_evs)
        else:
            ngt_fbr = (
                "NGT_TELEMETRY_LATE_FALLBACK"
                if ngt_cid in ngt_late_courses
                else "NGT_CATALOG_NOMINAL_FALLBACK"
            )
            ngt_st[ngt_cid] = {
                "canon": ngt_base,
                "risk": ngt_base,
                "src": "catalog_fallback",
                "schema": "nominal",
                "fb": ngt_fbr,
                "decay": 1.0,
                "base": ngt_base,
                "n": 0,
                "sum": 0.0,
                "age": 0.0,
                "retained": 1.0,
                "backfill": 0,
            }
        ngt_risk_nums[ngt_cid] = float(ngt_st[ngt_cid]["risk"])

    ngt_zmap = ngt_welford_standardize(ngt_risk_nums)
    ngt_res: Dict[str, NightCourseResolvedSignal] = {}
    for ngt_iid in sorted(ngt_risk_nums):
        ngt_row = ngt_st[ngt_iid]
        ngt_res[ngt_iid] = NightCourseResolvedSignal(
            course_id=ngt_iid,
            ngt_canon_val=float(ngt_row["canon"]),
            ngt_obs_unit=_NGT_PRI_UNIT,
            ngt_zscore=ngt_zmap.get(ngt_iid, 0.0),
            ngt_src_kind=str(ngt_row["src"]),
            ngt_schema_ver=str(ngt_row["schema"]),
            ngt_fb_reason=str(ngt_row["fb"]),
            ngt_decay=float(ngt_row["decay"]),
            ngt_baseline_val=float(ngt_row["base"]),
            ngt_event_n=int(ngt_row["n"]),
            # 所有满足双时点的退选都计入风险；晚到记录在到达前不会进入。
            ngt_arrived_n=int(ngt_row["n"]),
            ngt_dropoff_sum=float(ngt_row["sum"]),
            ngt_latest_age_h=float(ngt_row["age"]),
            ngt_retained_ratio=float(ngt_row["retained"]),
            ngt_risk_val=float(ngt_row["risk"]),
            ngt_backfill_n=int(ngt_row["backfill"]),
        )
    ngt_all_events.sort(key=lambda e: (e.course_id, e.ngt_sampled_at, e.ngt_arrived_at, e.ngt_event_id))
    ngt_backfill_n = sum(1 for e in ngt_all_events if e.ngt_backfill)
    return ngt_res, ngt_all_events, ngt_excluded_n, ngt_late_n, ngt_backfill_n
