"""The scoring rule used to grade silver against the simulator's answer key."""

from simulator.answer_key import report, score


def test_a_perfect_check():
    s = score("dupes", expected={"a", "b"}, found={"a", "b"})
    assert (s.expected, s.caught, s.missed, s.false_alarms) == (2, 2, 0, 0)
    assert s.perfect


def test_missed_and_false_alarms_are_counted_separately():
    s = score("dupes", expected={"a", "b", "c"}, found={"a", "x"})
    assert (s.caught, s.missed, s.false_alarms) == (1, 2, 1)
    assert not s.perfect


def test_a_check_that_should_find_nothing():
    """E.g. 'real payments lost': expected is empty, anything found is a false alarm."""
    assert score("lost", expected=set(), found=set()).perfect
    assert score("lost", expected=set(), found={"p1"}).false_alarms == 1


def test_report_marks_imperfect_checks():
    text = report([score("good", {"a"}, {"a"}), score("bad", {"a"}, set())])
    assert "OK good" in text
    assert "!! bad" in text
