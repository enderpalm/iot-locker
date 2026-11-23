import math

from hardware import (
    MOTION_ALERT_COOLDOWN_S, MOTION_CONFIRM_S, MOTION_WINDOW_S, TICK_S,
    camera_should_wake, fill_light_should_be_on, focus_too_close, motion_alert_due,
)


def test_camera_wakes_only_for_a_person_with_parcels_waiting():
    assert camera_should_wake(True, {7}, paused=False, session_done=False)
    assert not camera_should_wake(False, {7}, paused=False, session_done=False)   # nobody there
    assert not camera_should_wake(True, set(), paused=False, session_done=False)  # nothing waiting


def test_camera_stays_asleep_while_paused_or_after_final_attempt():
    assert not camera_should_wake(True, {7}, paused=True, session_done=False)
    assert not camera_should_wake(True, {7}, paused=False, session_done=True)


NOW, DARK, BRIGHT = 100.0, 10.0, 200.0


def ticks(seconds: float, end=NOW):
    """PIR-active ticks (time, seconds covered) adding up to `seconds`, ending at `end`."""
    n = round(seconds / TICK_S)
    return [(end - i * TICK_S, TICK_S) for i in range(n)]


def test_motion_in_the_dark_for_long_enough_alerts():
    assert motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, DARK, alerted_this_visit=False, last_alert=-math.inf)


def test_short_glitch_does_not_alert():
    assert not motion_alert_due(ticks(MOTION_CONFIRM_S - 0.4), NOW, DARK, False, -math.inf)


def test_motion_outside_the_window_does_not_count():
    old = ticks(MOTION_CONFIRM_S, end=NOW - MOTION_WINDOW_S - 1)
    assert not motion_alert_due(old, NOW, DARK, False, -math.inf)


def test_no_alert_in_light_or_without_a_light_sensor():
    assert not motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, BRIGHT, False, -math.inf)
    assert not motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, None, False, -math.inf)


def test_once_per_visit_and_not_within_the_cooldown():
    assert not motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, DARK, alerted_this_visit=True, last_alert=-math.inf)
    assert not motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, DARK, False, last_alert=NOW - MOTION_ALERT_COOLDOWN_S + 1)
    assert motion_alert_due(ticks(MOTION_CONFIRM_S), NOW, DARK, False, last_alert=NOW - MOTION_ALERT_COOLDOWN_S)


def test_fill_light_wakes_in_dark_and_latches_without_strobe():
    assert not fill_light_should_be_on(awake=False, lux=DARK, was_on=False)     # camera asleep
    assert not fill_light_should_be_on(awake=True, lux=BRIGHT, was_on=False)    # room already bright
    assert not fill_light_should_be_on(awake=True, lux=None, was_on=False)      # no BH1750 reading yet
    assert fill_light_should_be_on(awake=True, lux=DARK, was_on=False)          # dark + camera awake -> ON
    assert fill_light_should_be_on(awake=True, lux=BRIGHT, was_on=True)         # latched ON even if lux rises
    assert not fill_light_should_be_on(awake=False, lux=DARK, was_on=True)      # turns OFF when camera sleeps


def test_focus_too_close_blocks_closeup_phone_replay():
    assert not focus_too_close(None, max_diopters=4.0)      # fixed-focus camera / unknown metadata
    assert not focus_too_close(2.0, max_diopters=4.0)       # real person at 50 cm
    assert not focus_too_close(4.0, max_diopters=4.0)       # boundary 25 cm
    assert focus_too_close(6.5, max_diopters=4.0)           # phone crammed at ~15 cm
    assert not focus_too_close(8.0, max_diopters=0.0)       # disabled when 0


