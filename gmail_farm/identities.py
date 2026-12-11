"""Random identity generation for signup attempts.

Everything here is randomly generated per attempt — no real person's
details, no hardcoded names. Usernames are built from the generated
name plus a random suffix so collisions are rare; the signup flow
itself is the authority on availability (see signup.py).
"""

from __future__ import annotations

import random
import secrets
import string
from dataclasses import dataclass

FIRST_NAMES = [
    "Liam", "Emma", "Noah", "Ava", "Lucas", "Mia", "Ethan", "Isabella",
    "Mason", "Sophia", "Logan", "Charlotte", "James", "Amelia", "Benjamin",
    "Harper", "Henry", "Evelyn", "Alexander", "Abigail", "Daniel", "Emily",
    "Matthew", "Elizabeth", "Joseph", "Sofia", "Samuel", "Avery", "David",
    "Ella", "John", "Scarlett", "Owen", "Grace", "Luke", "Chloe", "Gabriel",
    "Victoria", "Anthony", "Riley", "Dylan", "Aria", "Leo", "Lily",
    "Lincoln", "Aubrey", "Ryan", "Zoey", "Nathan", "Penelope",
]

LAST_NAMES = [
    "Smith", "Johnson", "Brown", "Taylor", "Miller", "Davis", "Garcia",
    "Wilson", "Anderson", "Thomas", "Moore", "Martin", "Jackson", "Lee",
    "Perez", "Thompson", "White", "Harris", "Clark", "Lewis", "Robinson",
    "Walker", "Hall", "Allen", "Young", "King", "Wright", "Scott", "Torres",
    "Nguyen", "Hill", "Flores", "Green", "Adams", "Nelson", "Baker",
    "Rivera", "Campbell", "Mitchell", "Carter", "Roberts", "Gomez",
]

GENDERS = ["male", "female", "rather_not_say"]

# Rarer real surnames (run-51 pure-clean test): common US surnames
# (Smith, Johnson, ...) + a birth year are near-certainly taken, so
# the clean form firstname.lastname<year> never survives the
# username step (run 50: ava.white1991 taken, fell back to a random
# suffix). Clean mode draws from this pool so the pure form is
# usually available on the first try. All are real surnames.
RARE_LAST_NAMES = [
    "Kowalski", "Okafor", "Novak", "Lindqvist", "Marchetti", "Dubois",
    "Fontaine", "Osei", "Petrov", "Haddad", "Weiss", "Bauer", "Costa",
    "Moreau", "Laurent", "Fischer", "Hoffmann", "Schneider", "Meyer",
    "Schulz", "Koch", "Richter", "Klein", "Wolf", "Neumann", "Braun",
    "Kruger", "Silva", "Rossi", "Conti", "Ferrara", "Nakamura", "Tanaka",
    "Kobayashi", "Diallo", "Ndiaye", "Kowalska", "Varga", "Horvat",
    "Kovacs", "Svoboda", "Dvorak", "Havel", "Novotny", "Krejci",
]

# Gendered splits of FIRST_NAMES (run-47 clean-identity hypothesis:
# audit of 35 failed attempts: 10/18 gendered attempts had a
# name/gender mismatch and 26/35 usernames carried a random-alnum
# suffix — both cheap risk signals Google may weigh). Clean mode
# picks a first name from the matching-gender list and builds
# firstname.lastname<birth-year>.
MALE_FIRST_NAMES = [
    "Liam", "Noah", "Lucas", "Ethan", "Mason", "Logan", "James",
    "Benjamin", "Henry", "Alexander", "Daniel", "Matthew", "Joseph",
    "Samuel", "David", "John", "Owen", "Luke", "Gabriel", "Anthony",
    "Dylan", "Leo", "Lincoln", "Ryan", "Nathan",
]
FEMALE_FIRST_NAMES = [
    "Emma", "Ava", "Mia", "Isabella", "Sophia", "Charlotte", "Amelia",
    "Harper", "Evelyn", "Abigail", "Emily", "Elizabeth", "Sofia",
    "Avery", "Ella", "Scarlett", "Grace", "Chloe", "Victoria",
    "Riley", "Aria", "Lily", "Aubrey", "Zoey", "Penelope",
]

# French-origin name pools (run 83, coherent-locale package:
# Cameroon exit is francophone, so a French persona + fr-FR
# browser language + Africa/Douala timezone agree instead of
# contradicting each other). ASCII only — no accented letters,
# matching the farm's Latin-transliteration rule.
FRENCH_MALE_FIRST_NAMES = [
    "Lucas", "Hugo", "Louis", "Gabriel", "Jules", "Raphael",
    "Arthur", "Nathan", "Theo", "Adam", "Mathis", "Noah",
]
FRENCH_FEMALE_FIRST_NAMES = [
    "Emma", "Chloe", "Manon", "Camille", "Lea", "Sarah",
    "Juliette", "Alice", "Ines", "Lina", "Eva", "Anna",
]
FRENCH_LAST_NAMES = [
    "Dubois", "Moreau", "Laurent", "Simon", "Michel", "Lefebvre",
    "Leroy", "Roux", "David", "Bertrand", "Morel", "Fournier",
    "Girard", "Bonnet", "Dupont", "Lambert", "Fontaine", "Rousseau",
    "Vincent", "Muller", "Faure", "Andre", "Mercier", "Blanc",
]

# Characters Google accepts in the username part (letters, digits, dots).
_USERNAME_ALPHABET = string.ascii_lowercase + string.digits


@dataclass
class Identity:
    """One randomly generated signup identity."""

    first_name: str
    last_name: str
    username: str          # without @gmail.com
    password: str
    birth_year: int
    birth_month: int       # 1-12
    birth_day: int         # 1-28 (always valid, avoids month-length issues)
    gender: str

    @property
    def email(self) -> str:
        return f"{self.username}@gmail.com"

    def public_summary(self) -> str:
        """Log-safe summary (no password)."""
        return f"{self.first_name} {self.last_name} <{self.email}>"


def random_password(length: int = 14) -> str:
    """Strong random password: mixed case + digits + symbols."""
    if length < 8:
        raise ValueError("password length must be >= 8")
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        # Require at least one of each class so Google accepts it.
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)
                and any(c in "!@#$%^&*" for c in pw)):
            return pw


def random_username(first: str, last: str, rng: random.Random) -> str:
    """Build a plausible Gmail username from a name + random suffix.

    Google usernames must be >= 6 chars, letters/digits/dots only.
    """
    base = (first + "." + last).lower()
    base = "".join(c for c in base if c in _USERNAME_ALPHABET + ".")
    base = base.strip(".")
    # High-entropy suffix: 5-6 random alphanumerics (~60M+ combos).
    # Short suffixes (2-4 chars, or a bare year like 2024) are
    # near-certainly taken for common names — the Dec 5 05:03 run
    # burned all 3 username retries on henry.torres2024/603/540,
    # every one "That username is taken", and died at the username
    # step before ever reaching the phone wall.
    suffix = "".join(rng.choice(_USERNAME_ALPHABET)
                     for _ in range(rng.randint(5, 6)))
    username = f"{base}{suffix}"
    if len(username) < 6:
        username = username + "".join(rng.choice(_USERNAME_ALPHABET) for _ in range(6 - len(username)))
    return username[:30]


def generate_identity(rng: random.Random, password_length: int = 14,
                      birth_year_min: int = 1985,
                      birth_year_max: int = 2005,
                      clean: bool = False,
                      origin: str = "") -> Identity:
    """Generate one complete random adult identity.

    clean=True: gender matches the first name and the username is
    firstname.lastname<birth-year> with no random suffix (run-47
    hypothesis). If that username is taken, the signup flow's retry
    logic falls back to Google's suggestion / a random suffix.

    origin="fr" (run 83, coherent-locale package): draw first and
    last name from the French pools so the identity agrees with a
    fr-FR browser language and a francophone exit IP. Empty = the
    default mixed (mostly English) pools.
    """
    if origin and origin != "fr":
        raise ValueError(f"unknown identity origin: {origin!r}")
    birth_year = rng.randint(birth_year_min, birth_year_max)
    if clean:
        gender = rng.choice(["male", "female"])
        if origin == "fr":
            first = rng.choice(FRENCH_MALE_FIRST_NAMES if gender == "male"
                               else FRENCH_FEMALE_FIRST_NAMES)
            last = rng.choice(FRENCH_LAST_NAMES)
        else:
            first = rng.choice(MALE_FIRST_NAMES if gender == "male"
                               else FEMALE_FIRST_NAMES)
            # Rarer surname pool (run 51): common surnames + year are
            # near-certainly taken, so the pure clean form needs a
            # surname Google has not seen a thousand times with a year.
            last = rng.choice(RARE_LAST_NAMES)
        username = f"{first}.{last}{birth_year}".lower()
        return Identity(
            first_name=first,
            last_name=last,
            username=username,
            password=random_password(password_length),
            birth_year=birth_year,
            birth_month=rng.randint(1, 12),
            birth_day=rng.randint(1, 28),
            gender=gender,
        )
    gender = rng.choice(GENDERS)
    if origin == "fr":
        first = rng.choice(
            FRENCH_MALE_FIRST_NAMES if gender == "male"
            else FRENCH_FEMALE_FIRST_NAMES if gender == "female"
            else FRENCH_MALE_FIRST_NAMES + FRENCH_FEMALE_FIRST_NAMES)
        last = rng.choice(FRENCH_LAST_NAMES)
    else:
        first = rng.choice(FIRST_NAMES)
        last = rng.choice(LAST_NAMES)
    return Identity(
        first_name=first,
        last_name=last,
        username=random_username(first, last, rng),
        password=random_password(password_length),
        birth_year=birth_year,
        birth_month=rng.randint(1, 12),
        birth_day=rng.randint(1, 28),
        gender=gender,
    )
