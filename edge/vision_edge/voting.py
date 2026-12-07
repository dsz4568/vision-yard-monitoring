"""Licence-plate read scoring and multi-read voting.

A single vehicle passage produces dozens of OCR reads: blurred frames, partial
plates, reflections. Taking the first read (or the single most confident one)
is surprisingly unreliable. This module:

1. scores every read as ``ocr_conf * plate_conf * readability`` so a read is
   only as trustworthy as its weakest stage,
2. rejects reads below a quality gate,
3. merges near-identical texts (edit distance <= 1) into clusters,
4. picks the cluster with the highest summed score, then resolves the final
   string with a score-weighted, per-character vote inside that cluster.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

_ALNUM = re.compile(r"[^A-Z0-9]")


def normalize(text: str) -> str:
    """Upper-case and strip everything that is not A-Z or 0-9."""
    return _ALNUM.sub("", text.upper())


@dataclass(frozen=True)
class PlateRead:
    text: str
    ocr_conf: float  # OCR model confidence for the whole string, 0..1
    plate_conf: float = 1.0  # plate detector confidence, 0..1
    readability: float = 1.0  # classifier: is the crop sharp/unoccluded, 0..1

    @property
    def score(self) -> float:
        return self.ocr_conf * self.plate_conf * self.readability

    @property
    def normalized(self) -> str:
        return normalize(self.text)


@dataclass
class VoteResult:
    plate: str | None
    confidence: float  # share of total accepted score supporting the result
    support: int  # number of reads in the winning cluster
    accepted: int  # reads that passed the quality gate
    rejected: int  # reads dropped by the gate
    candidates: dict[str, float] = field(default_factory=dict)


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def _char_vote(reads: list[PlateRead]) -> str:
    """Score-weighted per-position vote across reads of the modal length."""
    lengths: dict[int, float] = defaultdict(float)
    for r in reads:
        lengths[len(r.normalized)] += r.score
    length = max(lengths, key=lengths.__getitem__)
    same_len = [r for r in reads if len(r.normalized) == length]
    out = []
    for i in range(length):
        votes: dict[str, float] = defaultdict(float)
        for r in same_len:
            votes[r.normalized[i]] += r.score
        out.append(max(votes, key=votes.__getitem__))
    return "".join(out)


def vote(
    reads: list[PlateRead],
    min_score: float = 0.25,
    min_length: int = 4,
    max_length: int = 9,
) -> VoteResult:
    accepted = [
        r for r in reads if r.score >= min_score and min_length <= len(r.normalized) <= max_length
    ]
    rejected = len(reads) - len(accepted)
    if not accepted:
        return VoteResult(None, 0.0, 0, 0, rejected)

    # Greedy clustering: strongest reads become cluster centres.
    clusters: list[list[PlateRead]] = []
    for r in sorted(accepted, key=lambda r: r.score, reverse=True):
        for cluster in clusters:
            if levenshtein(cluster[0].normalized, r.normalized) <= 1:
                cluster.append(r)
                break
        else:
            clusters.append([r])

    total = sum(r.score for r in accepted)
    weights = [sum(r.score for r in c) for c in clusters]
    best = max(range(len(clusters)), key=weights.__getitem__)
    winner = clusters[best]
    plate = _char_vote(winner)
    return VoteResult(
        plate=plate,
        confidence=round(weights[best] / total, 4),
        support=len(winner),
        accepted=len(accepted),
        rejected=rejected,
        candidates={c[0].normalized: round(w, 4) for c, w in zip(clusters, weights)},
    )


def first_read(reads: list[PlateRead]) -> str | None:
    """Baseline: what a naive system sends - the first read it got."""
    return reads[0].normalized if reads else None


def best_single(reads: list[PlateRead]) -> str | None:
    """Baseline: the single read with the highest OCR confidence."""
    return max(reads, key=lambda r: r.ocr_conf).normalized if reads else None
