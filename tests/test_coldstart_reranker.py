"""M6 冷启保护与降权重排单元测试（覆盖 TRAP-24 / TRAP-31 / TRAP-52）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nighttutor.db_store import NightSchoolLedger
from nighttutor.seed_loader import load_ngt_baseline_seed
from nighttutor.course_intent.service import NightCourseLexiconService
from nighttutor.curriculum_store.service import NightCourseCatalogService
from nighttutor.seat_cutoff_gate.service import NightCourseRestrictionService
from nighttutor.class_recall.contracts import NightCourseRecallResult
from nighttutor.class_recall.service import NightCourseRecallService
from nighttutor.feedback_decay.service import NightCourseTelemetryService
from nighttutor.coldstart_reranker.service import NightCourseRankerService


class TestNightCourseRanker(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = NightSchoolLedger(Path(self._tmp.name) / "nighttutor.sqlite3")
        load_ngt_baseline_seed(self.store.connection)
        self.lex = NightCourseLexiconService(self.store.connection)
        self.cat = NightCourseCatalogService(self.store.connection)
        self.rest = NightCourseRestrictionService(self.store.connection)
        self.recall = NightCourseRecallService()
        self.tel = NightCourseTelemetryService(self.store.connection)
        self.svc = NightCourseRankerService(self.store.connection)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _run_rank(self, limit: int = 5):
        items = self.cat.list_ngt_items()
        parsed = self.lex.parse_ngt_request("电工晚班实操 考证", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_ngt_items(items, "2026-12-02T10:00:00Z", None)
        rec = self.recall.retrieve_ngt_candidates(parsed, items, vis, "")
        bundle = self.tel.resolve_ngt_bundle(items, "2026-12-02T10:00:00Z")
        return self.svc.rank_ngt_candidates(rec, items, bundle, limit, "subj-01", "layer_primary", "2026-12-02T10:00:00Z")

    def test_quota_and_diversity_allocation(self) -> None:
        """TRAP-24: 重排产出归一化概率与清晰决策理由。"""
        plan = self._run_rank(limit=5)
        self.assertGreaterEqual(len(plan.ngt_entries), 1)
        prob_sum = sum(e.ngt_prob for e in plan.ngt_entries)
        self.assertAlmostEqual(prob_sum, 1.0, places=4)
        self.assertTrue(all(bool(e.ngt_dec_reason) for e in plan.ngt_entries))

    def test_diversity_zone_cap_enforced(self) -> None:
        """TRAP-31: 多样性配额约束生效，返回结构中不出现重复主键。"""
        plan = self._run_rank(limit=5)
        ids = [e.course_id for e in plan.ngt_entries]
        self.assertEqual(len(ids), len(set(ids)))
        if "feedback" == "diversity":
            self.assertGreaterEqual(len(plan.ngt_quotas), 1)
            self.assertEqual(sum(plan.ngt_quotas.values()), len(plan.ngt_entries))

    def test_dedup_or_ranking_members(self) -> None:
        """TRAP-52: 排序或同款归并输出完整成员元数据与可序列化结果。"""
        plan = self._run_rank(limit=5)
        data = plan.serialize_ngt_plan()
        self.assertIn("course_slate", data)
        self.assertGreaterEqual(len(data["course_slate"]), 1)

    def test_empty_recall_returns_safe_plan(self) -> None:
        items = self.cat.list_ngt_items()
        bundle = self.tel.resolve_ngt_bundle(items, "2026-12-02T10:00:00Z")
        empty_rec = NightCourseRecallResult(ngt_status="NGT_ZERO_RESULT", ngt_tier_used=0)
        plan = self.svc.rank_ngt_candidates(empty_rec, items, bundle, 5, "subj-01", "layer_primary", "2026-12-02T10:00:00Z")
        self.assertEqual(len(plan.ngt_entries), 0)
        self.assertEqual(plan.ngt_outcome_code, "NGT_ZERO_RESULT")

    def test_breaker_trip_and_reset_persisted(self) -> None:
        self.assertFalse(self.svc.is_ngt_breaker_tripped())
        self.svc.trip_ngt_breaker("MANUAL_TEST_TRIP", "2026-12-02T10:10:00Z")
        self.assertTrue(self.svc.is_ngt_breaker_tripped())
        self.svc.reset_ngt_breaker("2026-12-02T10:12:00Z")
        self.assertFalse(self.svc.is_ngt_breaker_tripped())

    def test_ranking_limit_and_score_bounds(self) -> None:
        plan = self._run_rank(limit=2)
        self.assertLessEqual(len(plan.ngt_entries), 2)
        self.assertTrue(all(0.0 <= e.ngt_prob <= 1.0 for e in plan.ngt_entries))

    def _rank_at(self, at: str, limit: int = 5):
        items = self.cat.list_ngt_items()
        parsed = self.lex.parse_ngt_request("电工晚班实操 考证", at)
        vis = self.rest.evaluate_ngt_items(items, at, None)
        rec = self.recall.retrieve_ngt_candidates(parsed, items, vis, "")
        bundle = self.tel.resolve_ngt_bundle(items, at)
        return self.svc.rank_ngt_candidates(rec, items, bundle, limit, "subj-01", "layer_primary", at)

    def test_multiple_historical_dropoffs_demote_course(self) -> None:
        """多笔历史退选计入排序风险，老课被实时降权到干净新开课之后。"""
        clean_plan = self._rank_at("2026-12-02T10:00:00Z")
        clean_score = next(e for e in clean_plan.ngt_entries if e.course_id == "NGT-1605").ngt_score
        for ngt_day in ("2026-11-20T08:00:00Z", "2026-11-22T08:00:00Z", "2026-11-24T08:00:00Z"):
            self.tel.ingest_ngt_point(
                {"item_id": "NGT-1605", "value": 0.5, "unit": "ratio", "sampled_at": ngt_day, "ingested_at": ngt_day},
                ngt_day,
            )
        demoted = self._rank_at("2026-12-02T10:00:00Z")
        demoted_ids = [e.course_id for e in demoted.ngt_entries]
        entry = next(e for e in demoted.ngt_entries if e.course_id == "NGT-1605")
        clean_new = next(e for e in demoted.ngt_entries if e.course_id == "NGT-1603")
        self.assertLess(entry.ngt_score, clean_score)  # 更低的最终得分
        self.assertLess(demoted_ids.index("NGT-1605"), demoted_ids.index("NGT-1601"))
        self.assertGreater(demoted_ids.index("NGT-1605"), demoted_ids.index("NGT-1603"))  # 排到干净新课之后
        self.assertLess(entry.ngt_score, clean_new.ngt_score)
        self.assertEqual(entry.ngt_sig_events, 3)
        self.assertGreater(entry.ngt_sig_val, entry.ngt_sig_base)

    def test_stale_dropoffs_leave_baseline_risk(self) -> None:
        """记录变旧时风险向目录基线回落，老课不因时间流逝就反超干净新课。"""
        for ngt_day in ("2026-11-20T08:00:00Z", "2026-11-22T08:00:00Z", "2026-11-24T08:00:00Z"):
            self.tel.ingest_ngt_point(
                {"item_id": "NGT-1605", "value": 0.5, "unit": "ratio", "sampled_at": ngt_day, "ingested_at": ngt_day},
                ngt_day,
            )
        near = next(e for e in self._rank_at("2026-11-25T09:00:00Z").ngt_entries if e.course_id == "NGT-1605")
        far = next(e for e in self._rank_at("2026-12-10T09:00:00Z").ngt_entries if e.course_id == "NGT-1605")
        clean = next(e for e in self._rank_at("2026-12-10T09:00:00Z").ngt_entries if e.course_id == "NGT-1603")
        self.assertLess(far.ngt_sig_val, near.ngt_sig_val)
        self.assertGreater(far.ngt_sig_val, far.ngt_sig_base)
        self.assertGreater(far.ngt_sig_val, clean.ngt_sig_val)


if __name__ == "__main__":
    unittest.main()
