"""Decide what delay each adjustable speaker should get, given when each one's sound reached the microphone.

Speakers whose protocol has no delay setting (DLNA, native Cast) are fixed: they are the base the others
are aligned to. Speakers that have one (Sendspin, AirPlay, Squeezelite) are adjustable. A Sendspin delay can
only add time (0 to max_delay_ms), so an adjustable speaker that is later than the base gets the delay it
already has reduced, never below zero; whatever cannot be fixed is reported as residual error.

Pure functions, no Music Assistant imports, so they are unit tested.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Speaker:
    id: str
    arrival_ms: float          # when its sound reached the microphone, on any common clock
    adjustable: bool
    delay_ms: int = 0          # the delay it is configured with now
    max_delay_ms: int = 5000   # Sendspin's static delay range is 0 to 5000


@dataclass
class Plan:
    target_arrival_ms: float
    new_delay_ms: dict[str, int] = field(default_factory=dict)       # adjustable speakers only
    residual_ms: dict[str, float] = field(default_factory=dict)      # predicted lag (+) or lead (-) vs the target, all speakers
    notes: list[str] = field(default_factory=list)


def plan_alignment(speakers: list[Speaker], tolerance_ms: float = 5.0) -> Plan:
    """Align every adjustable speaker to the base. See the module docstring for the rules."""
    if len(speakers) < 2:
        raise ValueError("Need at least two speakers to align")
    fixed = [s for s in speakers if not s.adjustable]
    base_pool = fixed or speakers          # no fixed speaker: the slowest one is the base
    base = max(base_pool, key=lambda s: s.arrival_ms)
    target = base.arrival_ms
    plan = Plan(target_arrival_ms=target)

    for s in speakers:
        if not s.adjustable:
            plan.residual_ms[s.id] = round(s.arrival_ms - target, 1)
            if s.id != base.id and abs(s.arrival_ms - target) > tolerance_ms:
                plan.notes.append(f"{s.id} cannot be delayed and plays {abs(s.arrival_ms - target):.0f} ms "
                                  f"{'earlier' if s.arrival_ms < target else 'later'} than {base.id}; nothing can fix that")
            continue
        wanted = s.delay_ms + (target - s.arrival_ms)
        new = int(round(min(max(wanted, 0), s.max_delay_ms)))
        plan.new_delay_ms[s.id] = new
        predicted_arrival = s.arrival_ms + (new - s.delay_ms)
        plan.residual_ms[s.id] = round(predicted_arrival - target, 1)
        if abs(plan.residual_ms[s.id]) > tolerance_ms:
            side = "late" if plan.residual_ms[s.id] > 0 else "early"
            plan.notes.append(f"{s.id} will still be {abs(plan.residual_ms[s.id]):.0f} ms {side}: "
                              f"its delay is already at its {'minimum' if side == 'late' else 'maximum'}")
    return plan
