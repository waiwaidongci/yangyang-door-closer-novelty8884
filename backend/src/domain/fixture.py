"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    baseline = int(i % 4 != 0)
    spring_shift = rng.normal(0, 1)
    closing = 5230 + 350 * spring_shift + rng.normal(0, 105)
    rebound = max(0.05, 2.15 - 0.52 * spring_shift + rng.normal(0, 0.31))
    force = 33.0 + 2.2 * spring_shift + rng.normal(0, 1.10)
    if not baseline and i % 12 == 0:
        closing += rng.uniform(930, 1680)
        rebound += rng.uniform(3.6, 5.7)
    return {"closing_ms": closing, "rebound_deg": rebound, "latch_force_n": force, "baseline": baseline}


def sample_rows():
    rng = np.random.default_rng(569)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"door-close-{i + 1:03d}", **values})
    return rows
