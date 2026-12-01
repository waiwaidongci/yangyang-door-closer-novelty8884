"""Learn a door-closing novelty envelope from commissioned bench devices."""
import numpy as np
from sklearn.metrics import pairwise_distances_argmin_min
from sklearn.preprocessing import RobustScaler
from sklearn.svm import OneClassSVM

from src.domain.numeric import matrix, number


CHANNELS = ("closing_ms", "rebound_deg", "latch_force_n")


def evaluate(rows, params):
    bench = matrix(rows, CHANNELS)
    reference = np.array(sorted(
        (i for i, row in enumerate(rows) if row["baseline"]),
        key=lambda i: rows[i]["id"],
    ), dtype=int)
    inspection = np.array([i for i, row in enumerate(rows) if not row["baseline"]], dtype=int)
    if len(reference) < 25 or len(inspection) < 3:
        raise ValueError("At least 25 reference closers and three incoming closers are required.")
    calibration_mask = np.arange(len(reference)) % 5 != 0
    fit = reference[calibration_mask]
    control = reference[~calibration_mask]
    if len(np.unique(bench[fit], axis=0)) < 8:
        raise ValueError("Reference closers have insufficient distinct measurements.")

    scale = RobustScaler().fit(bench[fit])
    transformed = scale.transform(bench)
    gamma = 1 / (4 * len(CHANNELS))
    model = OneClassSVM(kernel="rbf", nu=params.nu, gamma=gamma, max_iter=12_000).fit(transformed[fit])
    if model.fit_status_ != 0:
        raise ValueError("The reference envelope did not converge. Check the reference closer bench data.")
    controls = model.decision_function(transformed[control])
    test = model.decision_function(transformed[inspection])
    nearest, distances = pairwise_distances_argmin_min(transformed[inspection], model.support_vectors_)
    support = fit[model.support_]

    return {
        "metrics": {
            "reference_acceptance": number(np.mean(controls >= 0)),
            "incoming_review_fraction": number(np.mean(test < 0)),
            "support_vector_count": len(support),
        },
        "diagnostics": {
            "commissioned_training_count": len(fit),
            "reference_control_count": len(control),
            "reference_control_margin": [number(value) for value in controls],
            "validation_plan": "deterministic one-in-five holdout sorted by reference closer ID",
            "gamma": gamma,
            "reference_medians": dict(zip(CHANNELS, map(number, scale.center_))),
            "reference_iqrs": dict(zip(CHANNELS, map(number, scale.scale_))),
        },
        "records": [
            {"id": rows[index]["id"], "novelty_margin": number(margin),
             "reference_closer_id": rows[support[anchor]]["id"],
             "reference_scaled_distance": number(distance),
             "bench_decision": "manual_retest" if margin < 0 else "inside_reference",
             "review": bool(margin < 0)}
            for index, margin, anchor, distance in zip(inspection, test, nearest, distances)
        ],
    }
