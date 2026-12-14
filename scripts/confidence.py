"""
confidence.py
=============
How sure a difference between two rates is: a player's opening duels lately against before, their KOST
against their teammates', their round wins on one map against the others. Only a difference that's
unlikely to be chance is worth acting on, so the Coach (coaching.py) shows one only when it's "clear"
or "likely", along with how many rounds, duels or clutches each side is over.

A rate is the hits over the tries (KOST rounds over rounds, opening duels won over opening duels...).
The rounds of one match aren't independent of each other (the same lobby, the same plan, the same
day), so a match is the unit: the spread is worked out from how much each match's hits differ from
what the rate predicts for its tries (the ratio estimator's linearized variance, clustered by match).
A share of tries (a percentage) is never given more certainty than counting each try on its own
would give it (with one hit and one miss added to each side, so 0 of 5 against 3 of 5 isn't certain).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

CLEAR, LIKELY = 1.96, 1.645  # how far apart in standard errors: about 95% and 90% sure it isn't chance
MIN_MATCHES = 3             # each side has tries in at least this many matches, or nothing is said


@dataclass(frozen=True)
class Rate:
    """Hits over tries, from `matches` matches."""

    hits: float
    tries: float
    matches: int

    @property
    def value(self) -> float | None:
        return self.hits / self.tries if self.tries else None


@dataclass(frozen=True)
class Difference:
    """Rate a against rate b, and how many standard errors apart they are (None: too little to say)."""

    a: Rate
    b: Rate
    z: float | None

    @property
    def gap(self) -> float:
        """a's rate minus b's (0 when either has no tries)."""
        return (self.a.value - self.b.value) if self.a.tries and self.b.tries else 0.0

    @property
    def confidence(self) -> str | None:
        """"clear", "likely", or None when the difference could well be chance."""
        size = abs(self.z or 0.0)
        return "clear" if size >= CLEAR else "likely" if size >= LIKELY else None


def compare(parts: Iterable[tuple[float, float, float, float]], share: bool = True,
            min_matches: int = MIN_MATCHES) -> Difference:
    """Rate a against rate b, from each match's (a's hits, a's tries, b's hits, b's tries): zeros for a side with
    no tries in that match, so a and b can be the same matches (you and your teammates), different ones (lately
    and before) or some of each (one map's rounds and the rest). `share`: a hit is one of the tries (a percentage),
    rather than a count per try (kills per round), which can't be checked try by try."""
    rows = [p for p in parts if p[1] or p[3]]
    a = Rate(sum(p[0] for p in rows), sum(p[1] for p in rows), sum(1 for p in rows if p[1]))
    b = Rate(sum(p[2] for p in rows), sum(p[3] for p in rows), sum(1 for p in rows if p[3]))
    if min(a.matches, b.matches) < max(min_matches, 1):
        return Difference(a, b, None)
    ra, rb = a.hits / a.tries, b.hits / b.tries
    spread = [(ya - ra * ma) / a.tries - (yb - rb * mb) / b.tries for ya, ma, yb, mb in rows]
    variance = len(rows) / (len(rows) - 1) * sum(e * e for e in spread)
    if share:
        variance = max(variance, _binomial(a) + _binomial(b))
    if variance <= 0:  # every match exactly on its rate: no spread to measure a count per try against
        return Difference(a, b, None)
    return Difference(a, b, (ra - rb) / math.sqrt(variance))


def _binomial(rate: Rate) -> float:
    """The variance of a share counting each try on its own, with a hit and a miss added (Agresti-Caffo)."""
    p = (rate.hits + 1) / (rate.tries + 2)
    return p * (1 - p) / (rate.tries + 2)
