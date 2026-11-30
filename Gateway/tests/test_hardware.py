import math, struct

from hardware import (
    MOTION_ALERT_COOLDOWN_S, MOTION_CONFIRM_S, MOTION_WINDOW_S, TICK_S,
    camera_should_wake, fill_light_should_be_on, focus_too_close, motion_alert_due, parse_tof_frame, pir_update,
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


def test_pir_confirm_filters_short_walkby_and_holds_once_present():
    present, high_s, last_seen = False, 0.0, -math.inf
    # 2.0 s walk-by blip < 2.5 s confirm_s -> stays False, resets on LOW
    for i in range(10):
        present, high_s, last_seen = pir_update(True, 0.2, present, high_s, last_seen, 10.0 + i * 0.2, confirm_s=2.5, hold_s=5.0)
        assert not present
    present, high_s, last_seen = pir_update(False, 0.2, present, high_s, last_seen, 12.0, confirm_s=2.5, hold_s=5.0)
    assert not present and high_s == 0.0
    # Sustained 2.6 s stop -> flips True and holds for 5 s after going LOW
    for i in range(13):
        present, high_s, last_seen = pir_update(True, 0.2, present, high_s, last_seen, 20.0 + i * 0.2, confirm_s=2.5, hold_s=5.0)
    assert present
    present, high_s, last_seen = pir_update(False, 0.2, present, high_s, last_seen, 26.0, confirm_s=2.5, hold_s=5.0)
    assert present
    present, high_s, last_seen = pir_update(False, 0.2, present, high_s, last_seen, 27.5, confirm_s=2.5, hold_s=5.0)
    assert not present


def test_parse_tof_frame_rejects_weak_signal_and_bad_status():
    mk = lambda st, sig_mcps, mm: struct.pack(">B5xHHH", st << 3, int(sig_mcps * 128), 16, mm)
    assert parse_tof_frame(mk(11, 2.5, 420), min_sig=0.5) == 420   # strong valid target
    assert parse_tof_frame(mk(11, 0.14, 420), min_sig=0.5) is None # weak-signal spike when min_sig enabled
    assert parse_tof_frame(mk(11, 0.14, 420), min_sig=0.0) == 420  # allowed when min_sig=0
    assert parse_tof_frame(mk(8, 2.5, 20), min_sig=0.5) is None    # phase fail
    assert parse_tof_frame(mk(11, 2.5, 8190), min_sig=0.5) is None # out of range



