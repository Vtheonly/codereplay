"""Tests for the string helpers."""

from __future__ import annotations

from src.core.strings import slugify, title_case


def test_slugify_basic() -> None:
    assert slugify("Hello, World!") == "hello-world"


def test_slugify_custom_separator() -> None:
    assert slugify("Hello World", separator="_") == "hello_world"


def test_slugify_empty() -> None:
    assert slugify("") == ""


def test_title_case_basic() -> None:
    assert title_case("hello world") == "Hello World"


def test_title_case_single_word() -> None:
    assert title_case("hello") == "Hello"
