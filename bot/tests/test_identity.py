"""Tests for the Indonesian identity generator."""

from __future__ import annotations

import random

from bot.allofresh.identity import (
    FIRST_FEMALE,
    FIRST_MALE,
    LAST,
    Person,
    random_name,
    random_person,
    resolve_name,
)


def test_determinism():
    """Same seed gives identical results."""
    assert random_name("any", random.Random(42)) == random_name("any", random.Random(42))


def test_gender_pools():
    """gender selects the matching first-name pool."""
    for _ in range(50):
        m_first, _ = random_name("male", random.Random())
        assert m_first in FIRST_MALE
        f_first, _ = random_name("female", random.Random())
        assert f_first in FIRST_FEMALE


def test_resolve_custom():
    assert resolve_name("custom", "Joko", "Widodo") == ("Joko", "Widodo")
    assert resolve_name("custom", "Joko", "") == ("Joko", "")


def test_resolve_custom_empty_falls_back():
    first, _ = resolve_name("custom", "", "X", rng=random.Random(1))
    assert first


def test_resolve_random():
    first, _ = resolve_name("random", "", "", rng=random.Random(1))
    assert first


def test_list_lengths():
    assert len(FIRST_MALE) >= 25
    assert len(FIRST_FEMALE) >= 25
    assert len(LAST) >= 25


def test_person_full_name():
    assert Person("Joko", "Widodo").full_name == "Joko Widodo"
    assert Person("Joko", "").full_name == "Joko"
    assert isinstance(random_person(rng=random.Random(3)), Person)
