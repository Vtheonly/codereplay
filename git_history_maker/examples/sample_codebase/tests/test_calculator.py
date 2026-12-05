"""Tests for the calculator module."""

from __future__ import annotations

import pytest

from src.core.calculator import Calculator


def test_add_returns_sum() -> None:
    calc = Calculator()
    assert calc.add(2, 3) == 5


def test_subtract_returns_difference() -> None:
    calc = Calculator()
    assert calc.subtract(10, 4) == 6


def test_multiply_returns_product() -> None:
    calc = Calculator()
    assert calc.multiply(3, 4) == 12


def test_divide_returns_quotient() -> None:
    calc = Calculator()
    assert calc.divide(10, 2) == 5


def test_divide_by_zero_raises() -> None:
    calc = Calculator()
    with pytest.raises(ValueError):
        calc.divide(1, 0)


def test_history_is_recorded() -> None:
    calc = Calculator()
    calc.add(1, 1)
    calc.multiply(2, 3)
    assert len(calc.history) == 2


def test_clear_resets_history() -> None:
    calc = Calculator()
    calc.add(1, 1)
    calc.clear()
    assert calc.history == []
