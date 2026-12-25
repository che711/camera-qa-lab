from stand.video.analyze.order import OrderCheck, check_order


def test_repeated_numbers_count_once():
    assert check_order([4, 4, 5, 6, 6, 6, 7]) == OrderCheck(seen=4, skipped=0, backwards=0)


def test_numbers_start_over_after_586():
    assert check_order([585, 586, 0, 1]) == OrderCheck(seen=4, skipped=0, backwards=0)


def test_counts_skipped_numbers():
    assert check_order([1, 2, 6, 7]) == OrderCheck(seen=4, skipped=3, backwards=0)


def test_notices_step_back():
    assert check_order([10, 11, 9, 10, 11]).backwards == 1
    assert check_order([0, 586]).backwards == 1


def test_misread_number_is_not_in_order():
    assert check_order([10, 300, 11, 12]).backwards == 1
    assert check_order([10, 200, 11, 12]).backwards == 1


def test_no_tags():
    assert check_order([]) == OrderCheck(seen=0, skipped=0, backwards=0)
