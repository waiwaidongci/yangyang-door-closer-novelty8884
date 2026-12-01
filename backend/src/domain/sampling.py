"""Stratified equal-probability sampling and inclusion-probability-weighted estimation.

Approved batches are re-inspected by drawing the initial-screen passers (初筛通过件)
into anomaly tiers (按异常分划档). Within each tier every closer shares the same
inclusion probability (各档等概率抽取), so the passers' miss rate (漏检率) is
estimated with Horvitz-Thompson weights (按入样概率加权).
"""
import hashlib
import json
import math
import random

from src.domain.numeric import number


ALGORITHM = "stratified-equal-probability-v1"
ESTIMATOR = "horvitz-thompson"


def passed_frame(records):
    """Initial-screen passers of an approved run, ordered deterministically."""
    frame = [
        {"id": record["id"], "novelty_margin": float(record["novelty_margin"])}
        for record in records
        if not record["review"]
    ]
    frame.sort(key=lambda row: row["id"])
    return frame


def frame_digest(frame):
    payload = json.dumps(frame, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def stratify(frame, strata_count):
    """Contiguous anomaly tiers, most anomalous (lowest margin) tier first."""
    if not 1 <= strata_count <= len(frame):
        raise ValueError("Strata count must be between 1 and the passed-item count.")
    ordered = sorted(frame, key=lambda row: (row["novelty_margin"], row["id"]))
    base, extra = divmod(len(ordered), strata_count)
    tiers, start = [], 0
    for index in range(strata_count):
        stop = start + base + (1 if index < extra else 0)
        tiers.append(ordered[start:stop])
        start = stop
    return tiers


def draw(frame, strata_count, per_stratum, seed):
    """Seeded equal-probability draw within each tier. Re-running with the same
    frame and seed reproduces the sample, so the basis stays auditable."""
    rng = random.Random(seed)
    strata, sample = [], []
    for index, tier in enumerate(stratify(frame, strata_count), start=1):
        take = min(per_stratum, len(tier))
        chosen = set(rng.sample([row["id"] for row in tier], take))
        probability = number(take / len(tier))
        margins = [row["novelty_margin"] for row in tier]
        strata.append({
            "stratum": index,
            "size": len(tier),
            "sample_size": take,
            "inclusion_prob": probability,
            "margin_min": number(min(margins)),
            "margin_max": number(max(margins)),
        })
        for row in tier:
            if row["id"] in chosen:
                sample.append({
                    "item_id": row["id"],
                    "stratum": index,
                    "inclusion_prob": probability,
                    "weight": number(len(tier) / take),
                })
    return strata, sample


def estimate(strata, results):
    """Horvitz-Thompson miss-rate estimate over the passed population.

    `strata` are the stored basis tiers (size, sample_size). `results` maps each
    sampled item ID to its receipt outcome: 1 for a defect the initial screen
    missed (漏检), 0 for a confirmed pass. Every sampled item must be present.
    """
    population = sum(tier["size"] for tier in strata)
    estimated_misses = 0.0
    variance = 0.0
    estimable = True
    breakdown = []
    for tier in strata:
        size, take = tier["size"], tier["sample_size"]
        outcomes = [defective for stratum, defective in results if stratum == tier["stratum"]]
        if len(outcomes) != take:
            raise ValueError("Every sampled item needs a receipt before estimation.")
        weight = size / take
        misses = sum(outcomes)
        estimated_misses += misses * weight
        if take >= 2:
            mean = misses / take
            spread = sum((outcome - mean) ** 2 for outcome in outcomes) / (take - 1)
            variance += size**2 * (1 - take / size) * spread / take
        else:
            estimable = False
        breakdown.append({
            "stratum": tier["stratum"],
            "size": size,
            "sample_size": take,
            "misses": misses,
            "stratum_rate": number(misses / take),
            "weighted_misses": number(misses * weight),
        })
    return {
        "method": ESTIMATOR,
        "population": population,
        "sample_size": len(results),
        "estimated_misses": number(estimated_misses),
        "miss_rate": number(estimated_misses / population),
        "standard_error": number(math.sqrt(variance) / population) if estimable else None,
        "strata": breakdown,
    }
