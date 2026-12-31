"""The demo clock never runs backwards when the host's wall clock is stepped back (time synchronisation).

Found in the final ASVS 5.0 verification: a Docker VM stepped its clock back ~0.1 s every ~30 s, so a message queued a
moment earlier could look not yet due (test_s17_integration: requeued 0 instead of 1). Only a demo reset moves it back.
"""

from __future__ import annotations

from datetime import timedelta

from app import clock


def test_a_wall_clock_step_back_never_makes_the_demo_clock_run_backwards(monkeypatch):
    monkeypatch.setattr(clock, "_latest", None)
    monkeypatch.setattr(clock, "_real_start", clock._real_start)
    before = clock.now()
    monkeypatch.setattr(clock, "_real_start", clock._real_start + timedelta(seconds=2))  # the host steps back 2 s
    held = clock.now()
    assert held >= before  # held still, not 2 s earlier
    monkeypatch.setattr(clock, "_real_start", clock._real_start - timedelta(seconds=5))  # time moves on again
    assert clock.now() > held


def test_a_demo_reset_still_starts_the_scenario_clock_again(monkeypatch):
    monkeypatch.setattr(clock, "_latest", None)
    monkeypatch.setattr(clock, "_real_start", clock._real_start - timedelta(hours=3))  # three hours into the demo
    late = clock.now()
    clock.reset()
    assert clock.now() < late - timedelta(hours=2)  # back at the scenario start
