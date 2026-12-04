from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class NightCourseTelemetryPoint:
    course_id: str
    ngt_obs_val: float
    ngt_obs_unit: str
    ngt_schema_ver: str
    ngt_sampled_at: str
    ngt_arrived_at: str
    ngt_exp_arm: str = ""
    ngt_arm_impr: int = 0
    ngt_arm_fail: int = 0

    def serialize_ngt_point(self) -> Dict[str, Any]:
        return {
            "course_id": self.course_id,
            "raw_value": self.ngt_obs_val,
            "unit": self.ngt_obs_unit,
            "schema_ver": self.ngt_schema_ver,
            "sampled_at": self.ngt_sampled_at,
            "ingested_at": self.ngt_arrived_at,
            "arm": self.ngt_exp_arm,
            "exposures": self.ngt_arm_impr,
            "failures": self.ngt_arm_fail,
        }


@dataclass(frozen=True)
class NightCourseResolvedSignal:
    """单门实训课的负反馈风险信号。

    `ngt_canon_val` 是**累计风险值**：目录基线 + 所有历史退选按记录年龄衰减后的求和，
    因此记录越旧越向 `ngt_baseline_val` 回落，而不是衰减到 0。
    """

    course_id: str
    ngt_canon_val: float
    ngt_obs_unit: str
    ngt_zscore: float
    ngt_src_kind: str
    ngt_schema_ver: str
    ngt_fb_reason: str = ""
    ngt_decay: float = 1.0
    ngt_baseline_val: float = 0.0
    ngt_event_n: int = 0
    ngt_arrived_n: int = 0
    ngt_dropoff_sum: float = 0.0
    ngt_latest_age_h: float = 0.0
    ngt_retained_ratio: float = 1.0
    ngt_risk_val: float = 0.0
    ngt_backfill_n: int = 0

    def serialize_ngt_signal(self) -> Dict[str, Any]:
        return {
            "course_id": self.course_id,
            "canonical_value": round(self.ngt_canon_val, 6),
            "baseline_value": round(self.ngt_baseline_val, 6),
            "risk_value": round(self.ngt_risk_val, 6),
            "unit": self.ngt_obs_unit,
            "z_score": round(self.ngt_zscore, 6),
            "source_kind": self.ngt_src_kind,
            "schema_ver": self.ngt_schema_ver,
            "fallback_reason": self.ngt_fb_reason,
            "decay_factor": round(self.ngt_decay, 6),
            "event_count": self.ngt_event_n,
            "arrived_count": self.ngt_arrived_n,
            "backfill_count": self.ngt_backfill_n,
            "decayed_dropoff_sum": round(self.ngt_dropoff_sum, 6),
            "latest_age_hours": round(self.ngt_latest_age_h, 6),
            "retained_ratio": round(self.ngt_retained_ratio, 6),
        }


@dataclass(frozen=True)
class NightCourseSignalEvent:
    """单笔已计入风险的历史退选/差评事件（含衰减后贡献）。"""

    ngt_event_id: str
    course_id: str
    ngt_canon_val: float
    ngt_sampled_at: str
    ngt_arrived_at: str
    ngt_age_h: float
    ngt_decay: float
    ngt_contribution: float
    ngt_schema_ver: str = ""
    ngt_backfill: bool = False

    def serialize_ngt_event(self) -> Dict[str, Any]:
        return {
            "event_id": self.ngt_event_id,
            "course_id": self.course_id,
            "canonical_value": round(self.ngt_canon_val, 6),
            "schema_ver": self.ngt_schema_ver,
            "sampled_at": self.ngt_sampled_at,
            "ingested_at": self.ngt_arrived_at,
            "age_hours": round(self.ngt_age_h, 6),
            "decay_factor": round(self.ngt_decay, 6),
            "decayed_contribution": round(self.ngt_contribution, 6),
            "backfilled": self.ngt_backfill,
        }


@dataclass(frozen=True)
class NightCourseGuardrailSummary:
    ngt_ctrl_n: int = 0
    ngt_trt_n: int = 0
    ngt_trt_fail: int = 0
    ngt_chi2: float = 0.0
    ngt_fail_rate: float = 0.0
    ngt_breached: bool = False
    ngt_breach_msg: str = ""

    def serialize_ngt_guardrail(self) -> Dict[str, Any]:
        return {
            "control_exposures": self.ngt_ctrl_n,
            "treatment_exposures": self.ngt_trt_n,
            "treatment_failures": self.ngt_trt_fail,
            "srm_chi2": round(self.ngt_chi2, 6),
            "failure_rate": round(self.ngt_fail_rate, 6),
            "breached": self.ngt_breached,
            "breach_reason": self.ngt_breach_msg,
        }


@dataclass(frozen=True)
class NightCourseSignalBundle:
    ngt_tel_gen: int
    ngt_active_schema: str
    ngt_signals: Dict[str, NightCourseResolvedSignal] = field(default_factory=dict)
    ngt_guardrail: NightCourseGuardrailSummary = field(default_factory=NightCourseGuardrailSummary)
    ngt_events: Tuple[NightCourseSignalEvent, ...] = field(default_factory=tuple)
    ngt_excluded_n: int = 0
    ngt_late_n: int = 0
    ngt_half_life_h: float = 0.0
    ngt_backfill_n: int = 0

    def serialize_ngt_bundle(self) -> Dict[str, Any]:
        return {
            "telemetry_generation": self.ngt_tel_gen,
            "active_schema": self.ngt_active_schema,
            "half_life_hours": round(self.ngt_half_life_h, 6),
            "included_event_count": len(self.ngt_events),
            "excluded_event_count": self.ngt_excluded_n,
            "late_event_count": self.ngt_late_n,
            "backfill_event_count": self.ngt_backfill_n,
            "signals": {k: v.serialize_ngt_signal() for k, v in sorted(self.ngt_signals.items())},
            "events": [e.serialize_ngt_event() for e in self.ngt_events],
            "guardrail": self.ngt_guardrail.serialize_ngt_guardrail(),
        }
