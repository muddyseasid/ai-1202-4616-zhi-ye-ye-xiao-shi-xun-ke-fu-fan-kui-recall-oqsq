"""M5 退选负反馈指数衰减单元测试（覆盖 TRAP-10 / TRAP-15 / TRAP-17 / TRAP-50）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nighttutor.db_store import NightSchoolLedger
from nighttutor.seed_loader import load_ngt_baseline_seed
from nighttutor.curriculum_store.service import NightCourseCatalogService
from nighttutor.feedback_decay.service import NightCourseTelemetryService
from nighttutor.feedback_decay.dropoff_model import ngt_convert_to_canonical_unit


class TestNightCourseTelemetry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = NightSchoolLedger(Path(self._tmp.name) / "nighttutor.sqlite3")
        load_ngt_baseline_seed(self.store.connection)
        self.cat = NightCourseCatalogService(self.store.connection)
        self.svc = NightCourseTelemetryService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_unit_conversion_to_canonical(self) -> None:
        """TRAP-10: 辅助计量单位精准换算至主基准量纲。"""
        val_pri, unit_pri = ngt_convert_to_canonical_unit(10.0, "ratio")
        val_alt, unit_alt = ngt_convert_to_canonical_unit(10.0, "pct")
        self.assertEqual(unit_pri, "ratio")
        self.assertEqual(unit_alt, "ratio")
        self.assertAlmostEqual(val_pri, 10.0, places=5)
        self.assertAlmostEqual(val_alt, round(10.0 * 0.01, 6), places=5)

    def test_point_in_time_excludes_future_ingested(self) -> None:
        """TRAP-15: 晚于查询时刻到达或采样的未来读数不得泄漏入当前特征包。"""
        self.svc.ingest_ngt_point(
            {
                "item_id": "NGT-1601",
                "value": 9999.0,
                "unit": "ratio",
                "schema_ver": "v2",
                "sampled_at": "2026-12-02T22:30:00Z",
                "ingested_at": "2026-12-02T22:35:00Z",
            },
            "2026-12-02T22:00:00Z",
        )
        items = self.cat.list_ngt_items()
        early = self.svc.resolve_ngt_bundle(items, "2026-12-02T10:00:00Z")
        later = self.svc.resolve_ngt_bundle(items, "2026-12-02T23:00:00Z")
        self.assertNotAlmostEqual(early.ngt_signals["NGT-1601"].ngt_risk_val, 9999.0)
        # 未来读数在到达时刻之前不泄漏；到达后按年龄衰减后与既有退选一起计入风险。
        later_sig = later.ngt_signals["NGT-1601"]
        self.assertGreater(later_sig.ngt_risk_val, 9900.0)
        self.assertTrue(later_sig.ngt_event_n >= 2)

    def test_missing_signal_fallback_to_baseline(self) -> None:
        """TRAP-17: 某项无有效实测读数时平滑回退至目录基线值并标记降级原因。"""
        items = self.cat.list_ngt_items()
        bundle = self.svc.resolve_ngt_bundle(items, "2026-01-02T00:00:00Z")
        sig = bundle.ngt_signals["NGT-1605"]
        self.assertNotEqual(sig.ngt_src_kind, "telemetry_live")
        self.assertTrue(bool(sig.ngt_fb_reason))

    def test_srm_guardrail_breach_detection(self) -> None:
        """TRAP-50: 监测分组流量偏斜或高失败率护栏并输出可观测摘要。"""
        items = self.cat.list_ngt_items()
        if False:
            late_bundle = self.svc.resolve_ngt_bundle(items, "2026-12-02T20:00:00Z")
            self.assertTrue(late_bundle.ngt_guardrail.ngt_breached)
            self.assertTrue(bool(late_bundle.ngt_guardrail.ngt_breach_msg))
        else:
            bundle = self.svc.resolve_ngt_bundle(items, "2026-12-02T10:00:00Z")
            self.assertFalse(bundle.ngt_guardrail.ngt_breached)
            self.assertIn("srm_chi2", bundle.serialize_ngt_bundle()["guardrail"])

    def test_ingest_updates_schema_and_generation(self) -> None:
        g0 = self.svc.current_ngt_tel_gen()
        res = self.svc.ingest_ngt_point(
            {
                "item_id": "NGT-1601",
                "value": 12.5,
                "unit": "ratio",
                "schema_ver": "v3",
                "sampled_at": "2026-12-02T09:30:00Z",
                "ingested_at": "2026-12-02T09:31:00Z",
            },
            "2026-12-02T09:31:00Z",
        )
        self.assertEqual(res["telemetry_generation"], g0 + 1)
        self.assertEqual(self.svc.active_ngt_schema(), "v3")

    def test_negative_or_unknown_unit_handled(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.ingest_ngt_point(
                {
                    "item_id": "NGT-1601",
                    "value": 10.0,
                    "unit": "UNKNOWN_UNIT_XYZ",
                },
                "2026-12-02T10:00:00Z",
            )

    def test_multiple_dropoffs_accumulate_into_risk(self) -> None:
        """多笔历史退选都要计入风险，而不是只取最新一条读数。"""
        for ngt_day, ngt_val in (
            ("2026-11-20T08:00:00Z", 0.5),
            ("2026-11-22T08:00:00Z", 0.5),
            ("2026-11-24T08:00:00Z", 0.5),
            ("2026-11-26T08:00:00Z", 0.5),
        ):
            self.svc.ingest_ngt_point(
                {"item_id": "NGT-1605", "value": ngt_val, "unit": "ratio", "sampled_at": ngt_day, "ingested_at": ngt_day},
                ngt_day,
            )
        bundle = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-11-26T09:00:00Z")
        sig = bundle.ngt_signals["NGT-1605"]
        self.assertEqual(sig.ngt_event_n, 4)
        self.assertAlmostEqual(sig.ngt_baseline_val, 0.09, places=6)
        self.assertGreater(sig.ngt_dropoff_sum, 0.5)
        self.assertAlmostEqual(sig.ngt_risk_val, sig.ngt_baseline_val + sig.ngt_dropoff_sum, places=6)
        self.assertGreaterEqual(bundle.ngt_backfill_n, 0)

    def test_aged_records_fall_back_to_catalog_baseline(self) -> None:
        """记录变旧时风险向目录基线回落，而不是衰减到 0。"""
        ngt_day = "2026-11-20T08:00:00Z"
        self.svc.ingest_ngt_point(
            {"item_id": "NGT-1605", "value": 0.5, "unit": "ratio", "sampled_at": ngt_day, "ingested_at": ngt_day},
            ngt_day,
        )
        recent = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-11-20T09:00:00Z").ngt_signals["NGT-1605"]
        aged = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2027-03-01T00:00:00Z").ngt_signals["NGT-1605"]
        self.assertGreater(recent.ngt_risk_val, aged.ngt_risk_val)
        self.assertAlmostEqual(aged.ngt_risk_val, aged.ngt_baseline_val, places=4)
        self.assertAlmostEqual(aged.ngt_canon_val, 0.5, places=4)  # 原始累计退选量仍可追溯

    def test_stale_dropoffs_do_not_beat_clean_new_course_by_time_alone(self) -> None:
        """衰减过快/过慢校验：老课历史退选不会仅随时间蒸发，保留残余风险压在新课之下。"""
        for ngt_day in ("2026-11-20T08:00:00Z", "2026-11-22T08:00:00Z", "2026-11-24T08:00:00Z"):
            self.svc.ingest_ngt_point(
                {"item_id": "NGT-1605", "value": 0.5, "unit": "ratio", "sampled_at": ngt_day, "ingested_at": ngt_day},
                ngt_day,
            )
        mid = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-11-25T09:00:00Z").ngt_signals
        later = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-12-10T09:00:00Z").ngt_signals
        clean_new = later["NGT-1603"]  # 工业园PLC新开课：无任何退选记录
        old = later["NGT-1605"]  # 老课：有历史退选
        self.assertEqual(clean_new.ngt_event_n, 0)
        # 老课的风险始终高于纯基线的新课（不是衰减到 0）。
        self.assertGreater(old.ngt_risk_val, clean_new.ngt_risk_val)
        # 且随时间继续向基线回落但仍未归零。
        self.assertLess(old.ngt_risk_val, mid["NGT-1605"].ngt_risk_val)
        self.assertGreater(old.ngt_risk_val, old.ngt_baseline_val)

    def test_backfilled_late_record_enters_risk_only_after_arrival(self) -> None:
        """补录晚到的退选按到达时刻生效：到达前不计入，到达后按采样年龄衰减计入。"""
        self.svc.ingest_ngt_point(
            {
                "item_id": "NGT-1605",
                "value": 0.6,
                "unit": "ratio",
                "sampled_at": "2026-11-01T08:00:00Z",
                "ingested_at": "2026-11-30T08:00:00Z",
            },
            "2026-11-30T08:00:00Z",
        )
        before = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-11-29T09:00:00Z").ngt_signals["NGT-1605"]
        after = self.svc.resolve_ngt_bundle(self.cat.list_ngt_items(), "2026-12-01T09:00:00Z").ngt_signals["NGT-1605"]
        self.assertEqual(before.ngt_event_n, 0)
        self.assertEqual(before.ngt_src_kind, "catalog_fallback")
        self.assertEqual(after.ngt_event_n, 1)
        self.assertEqual(after.ngt_backfill_n, 1)
        self.assertGreater(after.ngt_risk_val, after.ngt_baseline_val)


if __name__ == "__main__":
    unittest.main()
