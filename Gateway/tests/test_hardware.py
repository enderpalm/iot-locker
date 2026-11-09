from hardware import camera_should_wake, led_should_be_on


def test_camera_wakes_only_for_a_person_with_parcels_waiting():
    assert camera_should_wake(True, {7}, paused=False, session_done=False)
    assert not camera_should_wake(False, {7}, paused=False, session_done=False)   # nobody there
    assert not camera_should_wake(True, set(), paused=False, session_done=False)  # nothing waiting


def test_camera_stays_asleep_while_paused_or_after_final_attempt():
    assert not camera_should_wake(True, {7}, paused=True, session_done=False)
    assert not camera_should_wake(True, {7}, paused=False, session_done=True)


def test_led_only_when_camera_awake_and_dark():
    assert led_should_be_on(True, 10.0, 50)
    assert not led_should_be_on(True, 200.0, 50)
    assert not led_should_be_on(False, 10.0, 50)
    assert led_should_be_on(True, None, 50)    # no light sensor: light the face anyway
