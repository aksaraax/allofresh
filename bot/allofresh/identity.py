"""Indonesian person-name generation for AlloFresh account registration."""

from __future__ import annotations

import random
from dataclasses import dataclass

# Realistic Indonesian given names (male), >= 25 entries.
FIRST_MALE: list[str] = [
    "Budi", "Andi", "Rizky", "Agus", "Dwi", "Eko", "Fajar", "Hendra",
    "Irwan", "Joko", "Bayu", "Dimas", "Gilang", "Rian", "Teguh", "Yoga",
    "Arif", "Bagus", "Dani", "Faisal", "Hadi", "Ilham", "Krisna", "Putra",
    "Reza", "Satria", "Taufik", "Wahyu", "Yusuf", "Zaki",
]

# Realistic Indonesian given names (female), >= 25 entries.
FIRST_FEMALE: list[str] = [
    "Siti", "Dewi", "Rina", "Putri", "Ayu", "Indah", "Lestari", "Maya",
    "Nur", "Fitri", "Ratna", "Sari", "Wulan", "Yuni", "Anisa", "Citra",
    "Diana", "Endah", "Gita", "Hesti", "Ika", "Kartika", "Lita", "Mega",
    "Novi", "Rahma", "Tari", "Vina", "Wati", "Zahra",
]

# Common Indonesian family/second names, >= 25 entries.
LAST: list[str] = [
    "Pratama", "Wijaya", "Santoso", "Nugroho", "Halim", "Saputra",
    "Lestari", "Maulana", "Ramadhan", "Kurniawan", "Setiawan", "Hidayat",
    "Gunawan", "Permana", "Suryadi", "Wibowo", "Hartono", "Firmansyah",
    "Siregar", "Nasution", "Hutapea", "Sihombing", "Purnomo", "Utomo",
    "Prasetyo", "Wahyudi", "Yulianto", "Mahendra", "Anggraini", "Susanto",
]


def random_name(gender: str = "any", rng: random.Random | None = None) -> tuple[str, str]:
    """Return a random (firstname, lastname). gender in {male, female, any}."""
    r = rng if rng is not None else random
    g = gender
    if g == "any":
        g = r.choice(["male", "female"])
    first_pool = FIRST_MALE if g == "male" else FIRST_FEMALE
    first = r.choice(first_pool)
    last = r.choice(LAST)
    return (first.capitalize(), last.capitalize())


def resolve_name(
    mode: str,
    first: str,
    last: str,
    gender: str = "any",
    rng: random.Random | None = None,
) -> tuple[str, str]:
    """Return a custom name when supplied, otherwise a random one."""
    if mode == "custom" and first.strip():
        return (first.strip(), last.strip())
    return random_name(gender, rng)


@dataclass
class Person:
    """A generated person with first and last name."""

    firstname: str
    lastname: str

    @property
    def full_name(self) -> str:
        """Full name, trailing space trimmed when lastname is empty."""
        return f"{self.firstname} {self.lastname}".rstrip()


def random_person(gender: str = "any", rng: random.Random | None = None) -> Person:
    """Build a Person from a random name."""
    first, last = random_name(gender, rng)
    return Person(first, last)
