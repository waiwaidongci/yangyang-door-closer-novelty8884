"""Unit tests for the stratified draw and the weighted miss-rate estimator."""
import math

import pytest

from src.domain.sampling import ALGORITHM, draw, estimate, frame_digest, passed_frame, stratify


def frame_rows(margins):
    return [{"id": f"item-{i:03d}", "novelty_margin": margin} for i, margin in enumerate(margins)]


def records_from(margins, flagged=()):
    return [
        {"id": f"item-{i:03d}", "novelty_margin": margin, "review": i in flagged}
        for i, margin in enumerate(margins)
    ]


def test_passed_frame_keeps_only_screen_passers_sorted():
    records = records_from([0.5, 0.1, 0.3], flagged={1})
    frame = passed_frame(records)
    assert [row["id"] for row in frame] == ["item-000", "item-002"]
    # The canonical frame is order-normalized, so its digest is input-order independent.
    assert frame_digest(passed_frame(list(reversed(records)))) == frame_digest(frame)


def test_stratify_orders_by_anomaly_and_balances_tiers():
    tiers = stratify(frame_rows([float(i) for i in range(10)]), 3)
    assert [len(tier) for tier in tiers] == [4, 3, 3]
    assert tiers[0][0]["novelty_margin"] == 0.0  # most anomalous tier first
    assert tiers[-1][-1]["novelty_margin"] == 9.0
    flat = [row["id"] for tier in tiers for row in tier]
    assert sorted(flat) == [f"item-{i:03d}" for i in range(10)]


def test_stratify_rejects_too_many_tiers():
    with pytest.raises(ValueError):
        stratify(frame_rows([0.1, 0.2]), 3)


def test_draw_is_seeded_and_equal_probability_within_tier():
    frame = frame_rows([0.05 * i for i in range(12)])
    strata, sample = draw(frame, 3, 2, 99)
    assert [tier["size"] for tier in strata] == [4, 4, 4]
    assert len(sample) == 6
    for tier in strata:
        assert tier["inclusion_prob"] == pytest.approx(2 / 4)
        picked = [row for row in sample if row["stratum"] == tier["stratum"]]
        assert len(picked) == 2
        assert all(row["weight"] == pytest.approx(2.0) for row in picked)
    assert draw(frame, 3, 2, 99)[1] == sample  # same seed, same sample


def test_draw_censuses_small_tiers():
    frame = frame_rows([0.1, 0.2, 0.3])
    strata, sample = draw(frame, 3, 5, 1)
    assert all(tier["sample_size"] == 1 for tier in strata)
    assert all(row["inclusion_prob"] == 1.0 for row in sample)


def test_estimate_matches_hand_computed_horvitz_thompson():
    strata = [
        {"stratum": 1, "size": 9, "sample_size": 2},
        {"stratum": 2, "size": 9, "sample_size": 2},
        {"stratum": 3, "size": 8, "sample_size": 2},
    ]
    results = [(1, 1), (1, 0), (2, 0), (2, 0), (3, 1), (3, 0)]
    report = estimate(strata, results)
    assert report["population"] == 26
    assert report["estimated_misses"] == pytest.approx(4.5 + 4.0)
    assert report["miss_rate"] == pytest.approx(8.5 / 26)
    # Variance of the HT total: 9^2*(1-2/9)*0.5/2 + 0 + 8^2*(1-2/8)*0.5/2
    expected_se = math.sqrt(15.75 + 12.0) / 26
    assert report["standard_error"] == pytest.approx(expected_se, abs=1e-6)
    assert report["strata"][0]["stratum_rate"] == 0.5


def test_estimate_requires_complete_receipts():
    strata = [{"stratum": 1, "size": 4, "sample_size": 2}]
    with pytest.raises(ValueError):
        estimate(strata, [(1, 1)])


def test_estimate_flags_single_draw_strata_as_not_estimable():
    strata = [{"stratum": 1, "size": 4, "sample_size": 1}]
    report = estimate(strata, [(1, 1)])
    assert report["miss_rate"] == 1.0
    assert report["standard_error"] is None
