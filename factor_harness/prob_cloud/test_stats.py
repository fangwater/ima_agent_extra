from __future__ import annotations

import math
import unittest

import numpy as np

from factor_harness.prob_cloud.stats import (
    aggregate_monthly, block_bootstrap_pvalue, crps_empirical, daily_mean, det_contrast,
    fit_full, fit_full_row_constrained, fit_rank1, fit_shared, holm, intersection_union_p, positive_loading, q_scale,
)


def _design(n: int = 4000, seed: int = 0, corr: float = 0.3):
    rng = np.random.default_rng(seed)
    a = rng.normal(size=n)
    b = corr * a + math.sqrt(1 - corr * corr) * rng.normal(size=n)
    X = np.column_stack([a, b])
    C = np.column_stack([np.ones(n), rng.normal(size=n)])
    return C, X, rng


class SolverTest(unittest.TestCase):
    def test_rank1_recovers_rank1_truth(self) -> None:
        C, X, rng = _design()
        M = np.outer([1.0, 2.0], [0.3, 0.6])
        Y = C @ np.array([[0.1, -0.1], [0.2, 0.0]]) + X @ M + 0.01 * rng.normal(size=(len(X), 2))
        f = fit_rank1(C, X, Y, lam=1e-6)
        np.testing.assert_allclose(f.M, M, atol=2e-3)
        self.assertLess(abs(det_contrast(f.M)), 1e-12)

    def test_rank1_can_represent_zero_first_window(self) -> None:
        C, X, rng = _design(seed=1)
        M = np.outer([1.0, -0.5], [0.0, 0.8])
        Y = X @ M + C @ np.zeros((2, 2)) + 0.01 * rng.normal(size=(len(X), 2))
        f = fit_rank1(C, X, Y, lam=1e-6)
        np.testing.assert_allclose(f.M, M, atol=2e-3)

    def test_rank1_matches_full_when_truth_is_rank1(self) -> None:
        C, X, rng = _design(seed=2)
        M = np.outer([0.5, 1.5], [1.0, 0.4])
        Y = X @ M + rng.normal(size=(len(X), 2))
        f1, ff = fit_rank1(C, X, Y, lam=1.0), fit_full(C, X, Y, lam=1.0)
        r1 = ((Y - f1.predict(C, X)) ** 2).sum()
        rf = ((Y - ff.predict(C, X)) ** 2).sum()
        self.assertGreaterEqual(r1, rf - 1e-6)           # nested: full fits at least as well in-sample
        self.assertLess((r1 - rf) / rf, 2e-3)            # but gains nothing material

    def test_rank1_matrix_is_identified_across_starts(self) -> None:
        """Round-2 P0-1: the estimand is M itself; (a, b) scaling/sign is free but M must not depend on starts."""
        C, X, rng = _design(seed=3)
        M = np.array([[0.4, 0.1], [0.1, 0.4]])
        Y = X @ M + 0.1 * rng.normal(size=(len(X), 2))
        f_a = fit_rank1(C, X, Y, lam=0.5, seed=0, n_starts=1)
        f_b = fit_rank1(C, X, Y, lam=0.5, seed=7, n_starts=4)
        np.testing.assert_allclose(f_a.M, f_b.M, atol=1e-6)


class RowConstraintTest(unittest.TestCase):
    def test_row_constraint_holds_and_others_free(self) -> None:
        C, X, rng = _design(seed=9)
        M = np.array([[0.5, 0.3], [0.2, 0.6]])
        Y = X @ M + 0.05 * rng.normal(size=(len(X), 2))
        c = 1 / np.sqrt(np.array([5.0, 15.0]))
        f = fit_full_row_constrained(C, X, Y, 1e-6, 0, c)
        self.assertAlmostEqual(float(c @ f.M[0]), 0.0, places=12)
        self.assertAlmostEqual(positive_loading(f.M)[0], 0.0, places=12)
        # when the truth already satisfies the restriction, the constrained fit recovers it
        M0 = np.array([[1 / np.sqrt(15), -1 / np.sqrt(5)], [0.2, 0.6]])
        Y0 = X @ M0 + 0.01 * rng.normal(size=(len(X), 2))
        f0 = fit_full_row_constrained(C, X, Y0, 1e-6, 0, c)
        np.testing.assert_allclose(f0.M, M0, atol=2e-3)


class CounterexampleTest(unittest.TestCase):
    def test_round1_amplitude_counterexample(self) -> None:
        """Short (1,2) and long (2,4): identical shape, double strength -> Q = 0, B3 explains."""
        M = np.array([[1.0, 2.0], [2.0, 4.0]])
        self.assertEqual(det_contrast(M, window_lengths=(1, 1)), 0.0)
        C, X, rng = _design(seed=4)
        Y = X @ M * 0.05 + rng.normal(size=(len(X), 2))
        f3 = fit_rank1(C, X, Y, lam=1.0)
        self.assertLess(abs(det_contrast(f3.M)), 1e-10)

    def test_round2_h1_null_h2_strong(self) -> None:
        """Equal strength, opposite shapes: rank-1 best approximation == shared loading (no H1 gain)."""
        C, X, rng = _design(n=20000, seed=5, corr=0.0)
        M = np.array([[2.0, 1.0], [1.0, 2.0]]) * 0.1
        Y = X @ M + 0.2 * rng.normal(size=(len(X), 2))
        f2, f3, f1 = fit_shared(C, X, Y, 1.0), fit_rank1(C, X, Y, 1.0), fit_full(C, X, Y, 1.0)
        sse = lambda f: ((Y - f.predict(C, X)) ** 2).sum()
        self.assertLess((sse(f2) - sse(f3)) / sse(f3), 1e-3)     # H1: nothing
        self.assertGreater((sse(f3) - sse(f1)) / sse(f1), 0.05)  # H2: large
        self.assertGreater(det_contrast(f1.M, (1, 1)), 0)

    def test_weak_denominator_q_is_stable(self) -> None:
        """Ratio rho explodes when k1 loading ~ 0; the determinant does not."""
        Ma = np.array([[0.020, 0.010], [0.001, 0.010]])
        Mb = np.array([[0.020, 0.010], [-0.001, 0.010]])
        self.assertLess(abs(det_contrast(Ma, (1, 1)) - det_contrast(Mb, (1, 1))), 1e-4)

    def test_q_scale_constant_drift_has_no_shape(self) -> None:
        """Constant per-day drift m: E[z_k] = m sqrt(|k|) -> on q scale both columns equal."""
        m = 0.1
        Mz = np.array([[m * math.sqrt(5), m * math.sqrt(15)]])
        np.testing.assert_allclose(q_scale(Mz, (5, 15)), [[m, m]])

    def test_positive_loading(self) -> None:
        M = np.array([[math.sqrt(5), -math.sqrt(15) * 2]])
        self.assertAlmostEqual(positive_loading(M)[0], -1.0)

    def test_monthly_aggregation_not_det_of_mean(self) -> None:
        """Two rank-1 monthly matrices whose average is full rank: mean of dets stays 0."""
        M1, M2 = np.outer([1, 0], [1, 0]), np.outer([0, 1], [0, 1])
        self.assertNotEqual(det_contrast((M1 + M2) / 2, (1, 1)), 0.0)
        self.assertEqual(aggregate_monthly([det_contrast(M1, (1, 1)), det_contrast(M2, (1, 1))], [1, 1]), 0.0)


class ScoringTest(unittest.TestCase):
    def test_crps_matches_brute_force(self) -> None:
        rng = np.random.default_rng(0)
        eps = rng.standard_t(5, size=301)
        y = rng.normal(size=50)
        mu = rng.normal(size=50) * 0.1
        sc = np.exp(rng.normal(size=50) * 0.2)
        fast = crps_empirical(y, mu, sc, eps)
        for i in range(50):
            x = mu[i] + sc[i] * eps
            brute = np.mean(np.abs(x - y[i])) - 0.5 * np.mean(np.abs(x[:, None] - x[None, :]))
            self.assertAlmostEqual(fast[i], brute, places=10)

    def test_crps_normal_limit(self) -> None:
        from scipy.stats import norm

        eps = norm.ppf((np.arange(1, 20001) - 0.5) / 20000)
        y = np.array([0.0, 1.0, -2.0])
        exact = y * (2 * norm.cdf(y) - 1) + 2 * norm.pdf(y) - 1 / math.sqrt(math.pi)
        np.testing.assert_allclose(crps_empirical(y, 0.0, 1.0, eps), exact, atol=1e-3)

    def test_daily_mean(self) -> None:
        u, m = daily_mean(np.array([1.0, 3.0, 10.0]), np.array([0, 0, 1]))
        self.assertEqual(u.tolist(), [0, 1])
        self.assertEqual(m.tolist(), [2.0, 10.0])


class InferenceTest(unittest.TestCase):
    def test_holm(self) -> None:
        np.testing.assert_allclose(holm([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06])

    def test_iu(self) -> None:
        self.assertEqual(intersection_union_p(0.01, 0.2, 0.03, 0.04), 0.2)

    def test_block_bootstrap_size_under_null(self) -> None:
        rng = np.random.default_rng(1)
        rej = 0
        for s in range(200):
            x = rng.normal(size=150)
            rej += block_bootstrap_pvalue(x, block=10, n_boot=199, seed=s)[0] < 0.05
        self.assertLess(rej / 200, 0.10)

    def test_block_bootstrap_power(self) -> None:
        rng = np.random.default_rng(2)
        p, _ = block_bootstrap_pvalue(rng.normal(0.5, 1, size=200), block=10, n_boot=499)
        self.assertLess(p, 0.01)


if __name__ == "__main__":
    unittest.main()
