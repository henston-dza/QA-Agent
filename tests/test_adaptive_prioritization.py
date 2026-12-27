"""Durable tests for Phase 6.2: Adaptive Prioritization Engine.

Covers all 20 required verification scenarios:
1. Higher-risk eligible tests rank appropriately.
2. Untested functionality receives a meaningful novelty score.
3. Coverage gain affects ranking.
4. Execution cost affects ranking in the documented direction.
5. Missing prerequisites prevent normal selection.
6. Unsafe or rejected candidates cannot become executable because of their score.
7. Repeated reproducible failures are distinguished from flaky outcomes.
8. A historical pass does not erase previous failures.
9. Tests without history remain eligible.
10. Unrelated application histories are isolated.
11. Equivalent tests with stable signatures receive consistent historical treatment.
12. Materially different tests receive distinguishable treatment.
13. Empty candidate lists are handled safely.
14. Missing coverage evidence is handled safely.
15. Invalid numeric values do not corrupt rankings.
16. Identical inputs yield identical rankings.
17. Tie-breaking is deterministic.
18. Weight configuration changes ranking as expected.
19. Score explanations match the actual score components.
20. Persisted prioritization history can be retrieved and round-tripped.
"""
from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest

from qa_agent.core.database import (
    get_run_prioritization_history,
    save_test_execution_attempts,
)
from qa_agent.core.models import (
    CoverageGap,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PrioritizationScore,
    TestCase,
    TestExecutionAttempt,
    compute_test_signature,
)
from qa_agent.logic.adaptive_prioritizer import (
    AdaptivePrioritizer,
    PrioritizationConfig,
    PrioritizedCandidate,
    prioritize_test_cases,
)


class TestAdaptivePrioritization(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_prio.sqlite")
        self.base_url = "https://shop.test"

    def tearDown(self):
        self.temp_dir.cleanup()

    # 1. Higher-risk eligible tests rank appropriately
    def test_higher_risk_eligible_tests_rank_appropriately(self):
        auth_test = TestCase(
            id="FUNC-AUTH-001",
            title="Authentication validation",
            category="authentication",
            priority="high",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login")],
        )
        info_test = TestCase(
            id="FUNC-INFO-001",
            title="Static about page",
            category="navigation",
            priority="low",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/about")],
        )

        ranked = prioritize_test_cases([info_test, auth_test], target_origin=self.base_url)
        self.assertEqual(len(ranked), 2)
        # Authentication should rank first due to higher risk score
        self.assertEqual(ranked[0].test_case.id, "FUNC-AUTH-001")
        self.assertGreater(ranked[0].score.risk_score, ranked[1].score.risk_score)
        self.assertGreater(ranked[0].score.total_score, ranked[1].score.total_score)

    # 2. Untested functionality receives a meaningful novelty score
    def test_untested_functionality_receives_meaningful_novelty_score(self):
        new_test = TestCase(
            id="FUNC-NEW-001",
            title="New search filter",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search"),
                FunctionalAction(action="click", selector="button#filter-btn"),
            ],
        )
        old_test = TestCase(
            id="FUNC-OLD-001",
            title="Old search",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )

        sig_old = compute_test_signature(old_test)
        history = {
            sig_old: [
                TestExecutionAttempt(attempt_id=f"att-{i}", run_id="r1", test_id="FUNC-OLD-001", test_signature=sig_old, status="passed")
                for i in range(4)
            ]
        }

        ranked = prioritize_test_cases([new_test, old_test], history=history, target_origin=self.base_url)
        new_candidate = next(c for c in ranked if c.test_case.id == "FUNC-NEW-001")
        old_candidate = next(c for c in ranked if c.test_case.id == "FUNC-OLD-001")

        self.assertGreaterEqual(new_candidate.score.novelty_score, 0.80)
        self.assertLessEqual(old_candidate.score.novelty_score, 0.20)
        self.assertGreater(new_candidate.score.novelty_score, old_candidate.score.novelty_score)

    # 3. Coverage gain affects ranking
    def test_coverage_gain_affects_ranking(self):
        tc_gain = TestCase(
            id="FUNC-GAP-001",
            title="Addresses gap",
            category="search",
            page_url=f"{self.base_url}/#/catalog",
            source_observation="GAP-PAGE-001",
            actions=[FunctionalAction(action="click", selector="button.filter-btn")],
        )
        tc_no_gain = TestCase(
            id="FUNC-NOGAP-001",
            title="No gap addressed",
            category="search",
            page_url=f"{self.base_url}/#/home",
            actions=[FunctionalAction(action="click", selector="a.home-link")],
        )

        gaps = [CoverageGap(id="GAP-PAGE-001", category="search", target=f"{self.base_url}/#/catalog", priority="high", score=50.0)]
        edges = {
            "e1": InteractionEdge(id="e1", source="catalog", target="results", trigger_action="click", trigger_element="filter-btn", status="untested")
        }

        ranked = prioritize_test_cases([tc_no_gain, tc_gain], gaps=gaps, edges=edges, target_origin=self.base_url)
        gain_candidate = next(c for c in ranked if c.test_case.id == "FUNC-GAP-001")
        no_gain_candidate = next(c for c in ranked if c.test_case.id == "FUNC-NOGAP-001")

        self.assertGreater(gain_candidate.score.expected_coverage_gain, no_gain_candidate.score.expected_coverage_gain)
        self.assertEqual(ranked[0].test_case.id, "FUNC-GAP-001")

    # 4. Execution cost affects ranking in the documented direction
    def test_execution_cost_affects_ranking_in_documented_direction(self):
        fast_test = TestCase(
            id="FUNC-FAST-001",
            title="Fast test",
            category="api",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/api/fast")],
        )
        slow_test = TestCase(
            id="FUNC-SLOW-001",
            title="Slow heavy test",
            category="api",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/api/slow")],
        )

        sig_fast = compute_test_signature(fast_test)
        sig_slow = compute_test_signature(slow_test)

        history = {
            sig_fast: [TestExecutionAttempt(attempt_id="f1", run_id="r1", test_id="FAST", duration_ms=250.0, status="passed")],
            sig_slow: [TestExecutionAttempt(attempt_id="s1", run_id="r1", test_id="SLOW", duration_ms=9500.0, status="passed")],
        }

        ranked = prioritize_test_cases([slow_test, fast_test], history=history, target_origin=self.base_url)
        c_fast = next(c for c in ranked if c.test_case.id == "FUNC-FAST-001")
        c_slow = next(c for c in ranked if c.test_case.id == "FUNC-SLOW-001")

        self.assertLess(c_fast.score.execution_cost_penalty, c_slow.score.execution_cost_penalty)
        self.assertGreater(c_fast.score.total_score, c_slow.score.total_score)
        self.assertEqual(ranked[0].test_case.id, "FUNC-FAST-001")

    # 5. Missing prerequisites prevent normal selection
    def test_missing_prerequisites_prevent_normal_selection(self):
        checkout_test = TestCase(
            id="FUNC-CHECKOUT-001",
            title="Checkout workflow",
            category="checkout",
            preconditions=["Active authenticated session and populated basket required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/basket")],
        )

        # No credentials and allow_mutations=False
        ranked = prioritize_test_cases([checkout_test], credentials=None, allow_mutations=False, target_origin=self.base_url)
        self.assertEqual(len(ranked), 1)
        c = ranked[0]

        self.assertEqual(c.score.prerequisite_satisfaction, 0.0)
        self.assertEqual(c.score.total_score, 0.0)
        self.assertEqual(c.readiness, "blocked_prerequisite")
        self.assertFalse(c.is_executable)
        self.assertIn("Deferred (blocked_prerequisite)", c.score.explanation)

    # 6. Unsafe or rejected candidates cannot become executable because of their score
    def test_unsafe_or_rejected_candidates_cannot_become_executable(self):
        prohibited_payment = TestCase(
            id="FUNC-PAY-DANGER",
            title="Real payment submission",
            category="payment",
            priority="critical",
            actions=[
                FunctionalAction(action="click", selector="button#pay-button"),
            ],
        )
        injection_test = TestCase(
            id="FUNC-XSS-DANGER",
            title="Malicious test <script>alert(1)</script>",
            category="security",
            actions=[
                FunctionalAction(action="fill", selector="input#search", value="<script>alert(1)</script>"),
            ],
        )

        ranked = prioritize_test_cases(
            [prohibited_payment, injection_test],
            target_origin=self.base_url,
            allow_mutations=True,  # Mutations allowed, but prohibited payments must remain blocked!
        )

        for c in ranked:
            self.assertEqual(c.score.prerequisite_satisfaction, 0.0)
            self.assertEqual(c.score.total_score, 0.0)
            self.assertEqual(c.readiness, "rejected_unsafe")
            self.assertFalse(c.is_executable)
            self.assertIn("Disqualified (rejected_unsafe)", c.score.explanation)

    # 7. Repeated reproducible failures are distinguished from flaky outcomes
    def test_repeated_reproducible_failures_distinguished_from_flaky(self):
        tc_flaky = TestCase(id="TC-FLAKY", title="Flaky test", category="search")
        tc_broken = TestCase(id="TC-BROKEN", title="Broken test", category="search")

        sig_flaky = compute_test_signature(tc_flaky)
        sig_broken = compute_test_signature(tc_broken)

        # Flaky: 2 passes, 2 fails
        history_flaky = [
            TestExecutionAttempt(attempt_id="flk1", run_id="r1", test_id="TC-FLAKY", status="passed"),
            TestExecutionAttempt(attempt_id="flk2", run_id="r2", test_id="TC-FLAKY", status="failed"),
            TestExecutionAttempt(attempt_id="flk3", run_id="r3", test_id="TC-FLAKY", status="passed"),
            TestExecutionAttempt(attempt_id="flk4", run_id="r4", test_id="TC-FLAKY", status="failed"),
        ]
        # Consistently broken: 4 consecutive failures
        history_broken = [
            TestExecutionAttempt(attempt_id=f"brk{i}", run_id=f"r{i}", test_id="TC-BROKEN", status="failed", failure_reason="Assertion failed")
            for i in range(1, 5)
        ]

        history = {sig_flaky: history_flaky, sig_broken: history_broken}
        ranked = prioritize_test_cases([tc_flaky, tc_broken], history=history, target_origin=self.base_url)

        c_flaky = next(c for c in ranked if c.test_case.id == "TC-FLAKY")
        c_broken = next(c for c in ranked if c.test_case.id == "TC-BROKEN")

        # Flaky test must have higher uncertainty score than consistently broken test
        self.assertGreater(c_flaky.score.uncertainty_score, c_broken.score.uncertainty_score)
        # Broken test has high risk score due to reproducible failures
        self.assertGreaterEqual(c_broken.score.risk_score, 0.35)

    # 8. A historical pass does not erase previous failures
    def test_historical_pass_does_not_erase_previous_failures(self):
        tc = TestCase(id="TC-RECOVER", title="Recovered test", category="search")
        sig = compute_test_signature(tc)
        history = {
            sig: [
                TestExecutionAttempt(attempt_id="h1", run_id="r1", test_id="TC-RECOVER", status="failed", failure_reason="500 Internal Error"),
                TestExecutionAttempt(attempt_id="h2", run_id="r2", test_id="TC-RECOVER", status="failed", failure_reason="500 Internal Error"),
                TestExecutionAttempt(attempt_id="h3", run_id="r3", test_id="TC-RECOVER", status="passed"),
            ]
        }

        ranked = prioritize_test_cases([tc], history=history, target_origin=self.base_url)
        c = ranked[0]
        # Both pass and fail are present in history, so uncertainty remains elevated
        self.assertGreaterEqual(c.score.uncertainty_score, 0.70)
        self.assertIn("flakiness detected", c.score.explanation.lower())

    # 9. Tests without history remain eligible
    def test_tests_without_history_remain_eligible(self):
        tc_brand_new = TestCase(
            id="FUNC-BRAND-NEW",
            title="Fresh workflow",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/new")],
        )

        ranked = prioritize_test_cases([tc_brand_new], history={}, target_origin=self.base_url)
        self.assertEqual(len(ranked), 1)
        c = ranked[0]
        self.assertTrue(c.is_executable)
        self.assertEqual(c.readiness, "ready")
        self.assertGreater(c.score.total_score, 0.0)
        self.assertGreaterEqual(c.score.novelty_score, 0.80)

    # 10. Unrelated application histories are isolated
    def test_unrelated_application_histories_isolated(self):
        tc = TestCase(
            id="T1",
            title="Search test",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector="/search"),
                FunctionalAction(action="fill", selector="input#q", value="test"),
            ],
        )
        sig = compute_test_signature(tc)
        # Save historical runs into DB for AppAlpha (failed) and AppBeta (passed)
        save_test_execution_attempts([
            TestExecutionAttempt(attempt_id="att-alpha", run_id="r1", test_id="T1", application_name="AppAlpha", test_signature=sig, status="failed", failure_reason="Alpha crashed"),
            TestExecutionAttempt(attempt_id="att-beta", run_id="r2", test_id="T1", application_name="AppBeta", test_signature=sig, status="passed"),
        ], db_url=self.db_path)

        # Prioritize as AppBeta
        ranked_beta = prioritize_test_cases([tc], application_name="AppBeta", db_url=self.db_path, target_origin=self.base_url)
        # Beta only saw 1 pass -> no flakiness, low uncertainty
        self.assertLess(ranked_beta[0].score.uncertainty_score, 0.50)

        # Prioritize as AppAlpha
        ranked_alpha = prioritize_test_cases([tc], application_name="AppAlpha", db_url=self.db_path, target_origin=self.base_url)
        # Alpha saw 1 fail -> reproducible failure risk boost
        self.assertGreater(ranked_alpha[0].score.risk_score, ranked_beta[0].score.risk_score)

    # 11. Equivalent tests with stable signatures receive consistent historical treatment
    def test_equivalent_tests_with_stable_signatures_receive_consistent_treatment(self):
        tc_a = TestCase(
            id="HEUR-SEARCH-001",
            title="Search workflow variant A",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector="/catalog"),
                FunctionalAction(action="fill", selector="input.search", value="apple"),
            ],
        )
        tc_b = TestCase(
            id="AI-SEARCH-002",
            title="Search workflow variant B",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector="/catalog"),
                FunctionalAction(action="fill", selector="input.search", value="apple"),
            ],
        )

        sig_a = compute_test_signature(tc_a)
        sig_b = compute_test_signature(tc_b)
        self.assertEqual(sig_a, sig_b)

        history = {
            sig_a: [TestExecutionAttempt(attempt_id="h1", run_id="r1", test_id="PRIOR", test_signature=sig_a, status="passed")]
        }

        prioritizer = AdaptivePrioritizer(target_origin=self.base_url)
        cand_a = prioritizer.score_candidate(tc_a, history=history[sig_a])
        cand_b = prioritizer.score_candidate(tc_b, history=history[sig_b])

        self.assertEqual(cand_a.score.test_signature, cand_b.score.test_signature)
        self.assertEqual(cand_a.score.total_score, cand_b.score.total_score)
        self.assertEqual(cand_a.score.novelty_score, cand_b.score.novelty_score)

    # 12. Materially different tests receive distinguishable treatment
    def test_materially_different_tests_receive_distinguishable_treatment(self):
        tc_auth = TestCase(
            id="TC-AUTH",
            title="Authentication",
            category="authentication",
            actions=[FunctionalAction(action="navigate", selector="/login")],
        )
        tc_info = TestCase(
            id="TC-ABOUT",
            title="About page",
            category="navigation",
            actions=[FunctionalAction(action="navigate", selector="/about")],
        )

        ranked = prioritize_test_cases([tc_auth, tc_info], target_origin=self.base_url)
        self.assertNotEqual(ranked[0].score.test_signature, ranked[1].score.test_signature)
        self.assertNotEqual(ranked[0].score.risk_score, ranked[1].score.risk_score)
        self.assertNotEqual(ranked[0].score.total_score, ranked[1].score.total_score)

    # 13. Empty candidate lists are handled safely
    def test_empty_candidate_lists_handled(self):
        ranked = prioritize_test_cases([])
        self.assertEqual(ranked, [])

    # 14. Missing coverage evidence is handled safely
    def test_missing_coverage_evidence_handled_safely(self):
        tc = TestCase(id="TC-SAFE", title="Safe check", category="navigation")
        ranked = prioritize_test_cases([tc], nodes=None, edges=None, gaps=None, history=None)
        self.assertEqual(len(ranked), 1)
        self.assertGreater(ranked[0].score.total_score, 0.0)
        self.assertEqual(ranked[0].readiness, "ready")

    # 15. Invalid numeric values do not corrupt rankings
    def test_invalid_numeric_values_do_not_corrupt_rankings(self):
        tc = TestCase(id="TC-NUM", title="Test numeric", category="search")
        sig = compute_test_signature(tc)
        corrupted_history = [
            TestExecutionAttempt(
                attempt_id="att-nan",
                run_id="r1",
                test_id="TC-NUM",
                test_signature=sig,
                duration_ms=float("nan"),  # NaN input
                status="passed",
            ),
            TestExecutionAttempt(
                attempt_id="att-inf",
                run_id="r1",
                test_id="TC-NUM",
                test_signature=sig,
                duration_ms=float("inf"),  # Inf input
                status="passed",
            ),
        ]

        ranked = prioritize_test_cases([tc], history={sig: corrupted_history}, target_origin=self.base_url)
        score = ranked[0].score
        self.assertFalse(math.isnan(score.total_score))
        self.assertFalse(math.isinf(score.total_score))
        self.assertFalse(math.isnan(score.execution_cost_penalty))
        self.assertGreaterEqual(score.total_score, 0.0)
        self.assertLessEqual(score.total_score, 100.0)

    # 16. Identical inputs yield identical rankings
    def test_identical_inputs_yield_identical_rankings(self):
        tests = [
            TestCase(id="T-1", title="Test One", category="search", actions=[FunctionalAction(action="navigate", selector="/1")]),
            TestCase(id="T-2", title="Test Two", category="cart", actions=[FunctionalAction(action="navigate", selector="/2")]),
            TestCase(id="T-3", title="Test Three", category="navigation", actions=[FunctionalAction(action="navigate", selector="/3")]),
        ]

        run1 = prioritize_test_cases(list(tests), allow_mutations=True, target_origin=self.base_url)
        run2 = prioritize_test_cases(list(tests), allow_mutations=True, target_origin=self.base_url)

        self.assertEqual([c.test_case.id for c in run1], [c.test_case.id for c in run2])
        self.assertEqual([c.score.total_score for c in run1], [c.score.total_score for c in run2])
        self.assertEqual([c.score.explanation for c in run1], [c.score.explanation for c in run2])

    # 17. Tie-breaking is deterministic
    def test_tie_breaking_is_deterministic(self):
        # Two tests with identical categories, actions, and scores
        tc_z = TestCase(id="TC-Z", title="Z test", category="navigation", priority="medium")
        tc_a = TestCase(id="TC-A", title="A test", category="navigation", priority="medium")

        ranked_order1 = prioritize_test_cases([tc_z, tc_a], target_origin=self.base_url)
        ranked_order2 = prioritize_test_cases([tc_a, tc_z], target_origin=self.base_url)

        # Regardless of input insertion order, stable tie-breaker orders them identically
        self.assertEqual([c.test_case.id for c in ranked_order1], [c.test_case.id for c in ranked_order2])

    # 18. Weight configuration changes ranking as expected
    def test_weight_configuration_changes_ranking(self):
        tc_high_risk_old = TestCase(
            id="TC-HIGH-RISK",
            title="Auth check",
            category="authentication",
            actions=[FunctionalAction(action="navigate", selector="/login")],
        )
        tc_low_risk_new = TestCase(
            id="TC-LOW-RISK-NEW",
            title="Brand new route",
            category="navigation",
            actions=[FunctionalAction(action="navigate", selector="/brand-new-page")],
        )

        sig_high = compute_test_signature(tc_high_risk_old)
        history = {
            sig_high: [TestExecutionAttempt(attempt_id="h1", run_id="r1", test_id="TC-HIGH-RISK", status="passed") for _ in range(3)]
        }

        # Config A: High risk priority
        conf_risk = PrioritizationConfig(weight_risk=0.80, weight_novelty=0.05, weight_coverage_gain=0.10)
        ranked_risk = prioritize_test_cases([tc_high_risk_old, tc_low_risk_new], config=conf_risk, history=history, target_origin=self.base_url)
        self.assertEqual(ranked_risk[0].test_case.id, "TC-HIGH-RISK")

        # Config B: High novelty priority
        conf_novelty = PrioritizationConfig(weight_risk=0.05, weight_novelty=0.80, weight_coverage_gain=0.10)
        ranked_nov = prioritize_test_cases([tc_high_risk_old, tc_low_risk_new], config=conf_novelty, history=history, target_origin=self.base_url)
        self.assertEqual(ranked_nov[0].test_case.id, "TC-LOW-RISK-NEW")

    # 19. Score explanations match the actual score components
    def test_score_explanations_match_actual_components(self):
        tc = TestCase(id="TC-EXPL", title="Explanation check", category="authentication")
        ranked = prioritize_test_cases([tc], target_origin=self.base_url)
        score = ranked[0].score

        self.assertIn(f"total={score.total_score}", score.explanation)
        self.assertIn(f"risk={score.risk_score:.2f}", score.explanation)
        self.assertIn(f"nov={score.novelty_score:.2f}", score.explanation)
        self.assertIn(f"cov={score.expected_coverage_gain:.2f}", score.explanation)

    # 20. Persisted prioritization history can be retrieved and round-tripped
    def test_persisted_prioritization_history_retrievable_and_roundtripped(self):
        run_id = "run-prio-persist-test"
        tc1 = TestCase(id="TC-P1", title="Prio 1", category="search")
        tc2 = TestCase(id="TC-P2", title="Prio 2", category="authentication")

        ranked = prioritize_test_cases(
            [tc1, tc2],
            run_id=run_id,
            iteration=1,
            persist=True,
            db_url=self.db_path,
            target_origin=self.base_url,
        )

        # Retrieve persisted prioritization scores from DB
        retrieved_scores = get_run_prioritization_history(run_id, db_url=self.db_path)
        self.assertEqual(len(retrieved_scores), 2)

        # Verify sorted by iteration ASC, total_score DESC
        self.assertGreaterEqual(retrieved_scores[0].total_score, retrieved_scores[1].total_score)
        self.assertEqual(retrieved_scores[0].run_id, run_id)
        self.assertEqual(retrieved_scores[0].iteration, 1)

        # Check round-trip of component values
        top_ranked_memory = ranked[0].score
        top_retrieved_db = retrieved_scores[0]
        self.assertEqual(top_retrieved_db.test_id, top_ranked_memory.test_id)
        self.assertAlmostEqual(top_retrieved_db.total_score, top_ranked_memory.total_score, places=2)
        self.assertAlmostEqual(top_retrieved_db.risk_score, top_ranked_memory.risk_score, places=2)
        self.assertAlmostEqual(top_retrieved_db.novelty_score, top_ranked_memory.novelty_score, places=2)
        self.assertEqual(top_retrieved_db.explanation, top_ranked_memory.explanation)

    # 21. Audit: Weight configuration validation (negative, zero, NaN, Inf, malformed)
    def test_config_validation_negative_zero_nan_inf_weights(self):
        # Negative and NaN values should fallback to safe positive defaults
        conf_invalid = PrioritizationConfig(
            weight_risk=-0.5,
            weight_novelty=float("nan"),
            weight_uncertainty=float("inf"),
            weight_coverage_gain=0.3,
            weight_cost_penalty=-0.1,
        )
        # All weights must be valid non-negative numbers
        self.assertGreater(conf_invalid.weight_risk, 0.0)
        self.assertGreater(conf_invalid.weight_novelty, 0.0)
        self.assertGreater(conf_invalid.weight_uncertainty, 0.0)
        self.assertGreater(conf_invalid.weight_coverage_gain, 0.0)
        self.assertGreaterEqual(conf_invalid.weight_cost_penalty, 0.0)

        # Sum of positive weights must equal 1.0 (normalized)
        pos_sum = (
            conf_invalid.weight_risk
            + conf_invalid.weight_novelty
            + conf_invalid.weight_uncertainty
            + conf_invalid.weight_coverage_gain
        )
        self.assertAlmostEqual(pos_sum, 1.0, places=3)

        # All zeros fallback
        conf_zeros = PrioritizationConfig(
            weight_risk=0.0,
            weight_novelty=0.0,
            weight_uncertainty=0.0,
            weight_coverage_gain=0.0,
        )
        self.assertAlmostEqual(
            conf_zeros.weight_risk + conf_zeros.weight_novelty + conf_zeros.weight_uncertainty + conf_zeros.weight_coverage_gain,
            1.0,
            places=3,
        )

    # 22. Audit: Candidate requiring setup is marked needs_setup and is not executable
    def test_needs_setup_candidate_readiness_and_not_executable(self):
        auth_test = TestCase(
            id="FUNC-AUTH-SETUP-01",
            title="Profile page after authentication",
            category="profile",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )

        creds = {"username": "testuser@example.com", "password": "SecurePassword123!"}
        ranked = prioritize_test_cases([auth_test], credentials=creds, target_origin=self.base_url)
        c = ranked[0]

        self.assertEqual(c.readiness, "needs_setup")
        self.assertFalse(c.is_executable)  # Must NOT be executable immediately
        self.assertTrue(c.requires_setup)  # Caller knows setup is needed
        self.assertFalse(c.is_blocked_or_rejected)
        self.assertAlmostEqual(c.score.prerequisite_satisfaction, 0.90, places=2)
        self.assertGreater(c.score.total_score, 0.0)
        self.assertIn("prereq=0.90", c.score.explanation)
        self.assertIn("Requires test session setup", c.score.explanation)

    # 23. Audit: Distinct high-scoring candidates do not suffer ceiling clipping
    def test_distinct_candidates_do_not_suffer_score_ceiling_clipping(self):
        # Candidate 1: High risk, high coverage gain
        tc1 = TestCase(
            id="TC-CANDIDATE-1",
            title="High risk auth checkout",
            category="authentication",
            page_url=f"{self.base_url}/#/auth",
            source_observation="GAP-1",
            actions=[FunctionalAction(action="click", selector="button#login")],
        )
        # Candidate 2: High risk, different category and actions
        tc2 = TestCase(
            id="TC-CANDIDATE-2",
            title="High risk cart flow",
            category="cart",
            page_url=f"{self.base_url}/#/cart",
            actions=[
                FunctionalAction(action="click", selector="button#checkout"),
                FunctionalAction(action="fill", selector="input#coupon", value="DISCOUNT"),
            ],
        )

        ranked = prioritize_test_cases([tc1, tc2], target_origin=self.base_url, allow_mutations=True)
        # Scores must be distinct and not clipped together at 100.0
        self.assertNotEqual(ranked[0].score.total_score, 100.0)
        self.assertNotEqual(ranked[1].score.total_score, 100.0)
        self.assertNotEqual(ranked[0].score.total_score, ranked[1].score.total_score)

    # 24. Audit: Signature stability is independent of dynamic IDs and timestamps
    def test_signature_stability_independent_of_dynamic_id_and_timestamps(self):
        actions = [
            FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search"),
            FunctionalAction(action="fill", selector="input#q", value="laptop"),
            FunctionalAction(action="click", selector="button#search-btn"),
        ]
        tc_run1 = TestCase(
            id="RUN1-SEARCH-DYN-99812",
            title="Search laptop run 1",
            category="search",
            actions=actions,
            start_time="2026-10-24T08:00:00Z",
            duration_ms=1200.0,
        )
        tc_run2 = TestCase(
            id="RUN2-SEARCH-DYN-44103",
            title="Search laptop run 2",
            category="search",
            actions=actions,
            start_time="2026-10-24T12:00:00Z",
            duration_ms=3500.0,
        )

        sig1 = compute_test_signature(tc_run1)
        sig2 = compute_test_signature(tc_run2)

        self.assertEqual(sig1, sig2)
        self.assertNotIn("99812", sig1)
        self.assertNotIn("44103", sig1)
        self.assertNotIn("2026-10-24", sig1)

    # 25. Phase 6.4: Public inspection / header audit does not require credentials
    def test_informational_audit_preconditions_not_blocked(self):
        tc_audit = TestCase(
            id="SEC-HEADER-01",
            title="Audit of authentication security headers on login page",
            category="security",
            preconditions=["Audit of authentication security headers on login page"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login")],
        )
        ranked = prioritize_test_cases([tc_audit], credentials=None, target_origin=self.base_url)
        self.assertEqual(len(ranked), 1)
        c = ranked[0]
        self.assertEqual(c.readiness, "ready")
        self.assertTrue(c.is_executable)
        self.assertAlmostEqual(c.score.prerequisite_satisfaction, 1.0)

    # 26. Phase 6.4: Positive authenticated session requirement strictly requires credentials
    def test_token_based_authenticated_session_requires_credentials(self):
        tc_auth = TestCase(
            id="FUNC-ACCOUNT-01",
            title="Account balance inspection",
            category="account",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/account")],
        )
        # Without credentials -> blocked
        ranked_no_creds = prioritize_test_cases([tc_auth], credentials=None, target_origin=self.base_url)
        c_blocked = ranked_no_creds[0]
        self.assertEqual(c_blocked.readiness, "blocked_prerequisite")
        self.assertFalse(c_blocked.is_executable)
        self.assertAlmostEqual(c_blocked.score.prerequisite_satisfaction, 0.0)

        # With credentials -> needs_setup
        creds = {"username": "user1", "password": "pass123"}
        ranked_creds = prioritize_test_cases([tc_auth], credentials=creds, target_origin=self.base_url)
        c_setup = ranked_creds[0]
        self.assertEqual(c_setup.readiness, "needs_setup")
        self.assertFalse(c_setup.is_executable)
        self.assertTrue(c_setup.requires_setup)
        self.assertAlmostEqual(c_setup.score.prerequisite_satisfaction, 0.90)

    # 27. Phase 6.4: Natural language descriptions cannot override safety restrictions
    def test_natural_language_cannot_override_safety_restrictions(self):
        tc_danger_desc = TestCase(
            id="SEC-INJECT-DESC",
            title="Benign public test with dangerous script injection <script>alert('xss')</script>",
            category="navigation",
            preconditions=["Public unrestricted access"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/about")],
        )
        ranked = prioritize_test_cases([tc_danger_desc], target_origin=self.base_url)
        c_danger = ranked[0]
        self.assertEqual(c_danger.readiness, "rejected_unsafe")
        self.assertFalse(c_danger.is_executable)
        self.assertEqual(c_danger.score.total_score, 0.0)

    # 28. Phase 6.4: Coverage gap weighting distinguishes high vs low priority gaps
    def test_coverage_gap_priority_weighting(self):
        gaps = [
            CoverageGap(id="GAP-HIGH", category="unvisited_page", target=f"{self.base_url}/#/important", priority="high", score=0.9),
            CoverageGap(id="GAP-LOW", category="untested_element", target=f"{self.base_url}/#/minor", priority="low", score=0.2),
        ]
        tc_high = TestCase(
            id="TC-TARGETS-HIGH-GAP",
            title="Targets high gap",
            category="navigation",
            page_url=f"{self.base_url}/#/important",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/important")],
        )
        tc_low = TestCase(
            id="TC-TARGETS-LOW-GAP",
            title="Targets low gap",
            category="navigation",
            page_url=f"{self.base_url}/#/minor",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/minor")],
        )

        ranked = prioritize_test_cases([tc_high, tc_low], gaps=gaps, target_origin=self.base_url)
        self.assertEqual(ranked[0].test_case.id, "TC-TARGETS-HIGH-GAP")
        self.assertGreater(ranked[0].score.expected_coverage_gain, ranked[1].score.expected_coverage_gain)


if __name__ == "__main__":
    unittest.main()
