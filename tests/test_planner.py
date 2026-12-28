import pytest

from speaker_sync.planner import Plan, Speaker, plan_alignment


def test_two_adjustable_speakers_delay_the_earlier_one():
    plan = plan_alignment([Speaker("earc", 0.0, True), Speaker("cast", 87.0, True, delay_ms=20)])
    assert plan.new_delay_ms == {"earc": 87, "cast": 20}          # the slower Cast speaker is the base
    assert plan.residual_ms == {"earc": 0.0, "cast": 0.0} and plan.notes == []


def test_fixed_speaker_is_the_base_and_the_adjustable_one_is_delayed_to_it():
    plan = plan_alignment([Speaker("amp", 300.0, False), Speaker("cast", 120.0, True)])
    assert plan.new_delay_ms == {"cast": 180}
    assert plan.residual_ms["amp"] == 0.0 and plan.residual_ms["cast"] == 0.0


def test_adjustable_speaker_later_than_the_base_gets_its_existing_delay_reduced():
    plan = plan_alignment([Speaker("amp", 300.0, False), Speaker("cast", 500.0, True, delay_ms=200)])
    assert plan.new_delay_ms == {"cast": 0}
    assert plan.residual_ms["cast"] == 0.0


def test_cannot_go_below_zero_and_reports_what_is_left():
    plan = plan_alignment([Speaker("amp", 300.0, False), Speaker("cast", 500.0, True, delay_ms=50)])
    assert plan.new_delay_ms == {"cast": 0}
    assert plan.residual_ms["cast"] == 150.0
    assert "150 ms late" in plan.notes[0]


def test_delay_is_capped_at_the_protocol_maximum():
    plan = plan_alignment([Speaker("amp", 9000.0, False), Speaker("cast", 0.0, True, max_delay_ms=5000)])
    assert plan.new_delay_ms == {"cast": 5000}
    assert plan.residual_ms["cast"] == -4000.0 and "early" in plan.notes[0]


def test_two_fixed_speakers_cannot_be_aligned_to_each_other():
    plan = plan_alignment([Speaker("amp", 300.0, False), Speaker("tv", 150.0, False), Speaker("cast", 100.0, True)])
    assert plan.new_delay_ms == {"cast": 200}                      # aligned to the later fixed speaker
    assert plan.residual_ms["tv"] == -150.0
    assert any("tv cannot be delayed" in n for n in plan.notes)


def test_three_adjustable_speakers_meet_at_the_slowest():
    plan = plan_alignment([Speaker("a", 0.0, True), Speaker("b", 40.0, True), Speaker("c", 100.0, True)])
    assert plan.new_delay_ms == {"a": 100, "b": 60, "c": 0}
    assert all(abs(v) < 1e-9 for v in plan.residual_ms.values())


def test_within_tolerance_makes_no_noise():
    plan = plan_alignment([Speaker("a", 0.0, True), Speaker("b", 3.0, True)], tolerance_ms=5.0)
    assert plan.notes == []


def test_needs_two_speakers():
    with pytest.raises(ValueError):
        plan_alignment([Speaker("a", 0.0, True)])
