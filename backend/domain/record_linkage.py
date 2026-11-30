"""Fellegi–Sunter agreement weights with finite Laplace-smoothed odds."""
from hashlib import sha256
import json
import math

from core.errors import DomainError
from domain.comparison_fields import (
    FEATURES,
    FIELD_NAMES,
    PartialClaim,
    encoding,
    normalize,
    partial_encoding,
)

# A non-negative log-likelihood ratio means the candidate clears the original
# admission threshold used by the full-evidence comparison.
PASS_GATE = 0.0
SUPERVISOR_GATE = 3.5


def estimate_weights(history):
    match = [row for row in history if row["same_person"]]
    nonmatch = [row for row in history if not row["same_person"]]
    if min(len(match), len(nonmatch)) < 10:
        raise DomainError(409, "Linkage history needs ten confirmed and ten rejected examples")
    ratios = []
    for name in FEATURES:
        m = (1 + sum(row[name] for row in match)) / (2 + len(match))
        u = (1 + sum(row[name] for row in nonmatch)) / (2 + len(nonmatch))
        ratios.append((math.log((1 - m) / (1 - u)), math.log(m / u)))
    return ratios


def _score(weights, agreement):
    # A blank field (None) is skipped: it contributes no agreement weight.
    return sum(0.0 if same is None else parts[int(same)]
               for parts, same in zip(weights, agreement, strict=True))


def _fingerprint(history):
    return sha256(json.dumps(history, sort_keys=True).encode()).hexdigest()


def _candidate_record(entry, score, agreement):
    return {
        "code": entry["code"],
        "log_likelihood_ratio": round(score, 6),
        "needs_attestation": score < SUPERVISOR_GATE or not all(same is not False for same in agreement),
    }


def select(evidence, people, history):
    """Full-evidence ranking kept for the legacy comparison queue."""
    weights = estimate_weights(history)
    ranked = []
    for entry in people:
        agreement = encoding(evidence, entry)
        score = _score(weights, agreement)
        if score >= PASS_GATE:
            ranked.append(_candidate_record(entry, score, agreement))
    ranked.sort(key=lambda person: (-person["log_likelihood_ratio"], person["code"]))
    return ranked[:8], _fingerprint(history)


def partial_select(evidence: PartialClaim, people, history):
    """Rank candidates using only provided fields; blank fields are skipped."""
    weights = estimate_weights(history)
    ranked, all_scores = [], []
    for entry in people:
        agreement = partial_encoding(evidence, entry)
        score = _score(weights, agreement)
        all_scores.append({"entry": entry, "score": score, "agreement": agreement})
        if score >= PASS_GATE:
            ranked.append(_candidate_record(entry, score, agreement))
    ranked.sort(key=lambda person: (-person["log_likelihood_ratio"], person["code"]))
    return ranked[:8], _fingerprint(history), all_scores


def _posterior(weights, prior_scores):
    """Normalise exp(log-odds) into a posterior over plausible candidates."""
    finite = [item for item in prior_scores if item["score"] >= PASS_GATE]
    if not finite:
        return []
    ceiling = max(item["score"] for item in finite)
    weights_exp = [math.exp(item["score"] - ceiling) for item in finite]
    total = sum(weights_exp)
    return [{**item, "posterior": value / total} for item, value in zip(finite, weights_exp, strict=True)]


def expected_information_gain(evidence: PartialClaim, people, history):
    """For each blank field, compute the expected reduction in posterior entropy.

    Answers are anticipated purely from the original group roster and the
    Fellegi–Sunter weights estimated on the labelled sample, so the question
    expected to separate identities most is chosen without asking anything yet.
    """
    weights = estimate_weights(history)
    posterior = _posterior(weights, [
        {"entry": entry, "score": _score(weights, partial_encoding(evidence, entry))}
        for entry in people
    ])
    current_entropy = -sum(item["posterior"] * math.log(item["posterior"]) for item in posterior)
    options = []
    for index, field in enumerate(FIELD_NAMES):
        if getattr(evidence, field) is not None or not posterior:
            continue
        # Group candidates by the normalised value the field would answer with.
        buckets = {}
        for item in posterior:
            attendee = item["entry"]
            key = normalize(attendee[field]) if field != "contact_suffix" else attendee[field]
            buckets.setdefault(key, []).append(item)
        conditional_entropy = 0.0
        for members in buckets.values():
            mass = sum(member["posterior"] for member in members)
            bucket_entropy = -sum(
                (member["posterior"] / mass) * math.log(member["posterior"] / mass)
                for member in members
            )
            conditional_entropy += mass * bucket_entropy
        options.append({
            "field": field,
            "expected_gain": round(max(current_entropy - conditional_entropy, 0.0), 6),
        })
    # Highest information first, then the fixed field order for deterministic ties.
    options.sort(key=lambda option: (-option["expected_gain"], FIELD_NAMES.index(option["field"])))
    return options
