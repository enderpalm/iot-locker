from inference import decide

KNOWN = {7: [[1.0, 0.0, 0.0]], 8: [[0.0, 1.0, 0.0], [0.6, 0.8, 0.0]], 9: [[1.0, 0.0, 0.0]]}


def test_nobody_waiting_means_no_match():
    assert decide([1.0, 0.0, 0.0], set(), KNOWN, 0.6) == (None, 0.0, False, 0)


def test_best_waiting_owner_wins():
    best, score, match, compared = decide([0.6, 0.8, 0.0], {7, 8}, KNOWN, 0.6)
    assert (best, match, compared) == (8, True, 2) and score == 1.0


def test_owner_without_waiting_parcel_is_ignored():
    # 9 is a perfect match but has nothing waiting, so only 8 is compared
    best, _, match, _ = decide([1.0, 0.0, 0.0], {8}, KNOWN, 0.6)
    assert best == 8 and match is True   # cos(face, [0.6, 0.8, 0]) = 0.6, right at the threshold


def test_below_threshold_is_not_a_match():
    best, score, match, _ = decide([0.0, 0.0, 1.0], {7, 8}, KNOWN, 0.6)
    assert match is False and score < 0.6


def test_waiting_owner_not_enrolled_is_not_compared():
    assert decide([1.0, 0.0, 0.0], {42}, KNOWN, 0.6) == (None, 0.0, False, 0)
