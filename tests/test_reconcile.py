"""The comparison rule used to reconcile source systems with the lakehouse."""

from decimal import Decimal

from ingestion.reconcile import Check, number, report


def test_equal_numbers_reconcile():
    assert Check("rows", Decimal(5), Decimal(5)).ok


def test_a_missing_cent_is_a_difference():
    check = Check("money", Decimal("100.00"), Decimal("99.99"))
    assert not check.ok
    assert check.difference == Decimal("-0.01")


def test_empty_sums_count_as_zero():
    assert number(None) == 0


def test_report_marks_differences():
    text = report([Check("good", Decimal(1), Decimal(1)), Check("bad", Decimal(1), Decimal(2))])
    assert "OK good" in text
    assert "!! bad" in text
