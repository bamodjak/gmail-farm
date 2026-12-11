"""Identity generation: shape, randomness, password strength."""
import random
import string

import pytest

from gmail_farm.identities import generate_identity, random_password

_USERNAME_CHARS = set(string.ascii_lowercase + string.digits + ".")


def test_generate_identity_shape():
    ident = generate_identity(random.Random(42))
    assert ident.first_name and ident.last_name
    assert ident.email == f"{ident.username}@gmail.com"
    assert 6 <= len(ident.username) <= 30
    assert set(ident.username) <= _USERNAME_CHARS
    assert len(ident.password) == 14
    assert 1985 <= ident.birth_year <= 2005
    assert 1 <= ident.birth_month <= 12
    assert 1 <= ident.birth_day <= 28
    assert ident.gender in ("male", "female", "rather_not_say")


def test_birth_year_range_respected():
    for _ in range(50):
        ident = generate_identity(random.Random(),
                                  birth_year_min=1990, birth_year_max=1995)
        assert 1990 <= ident.birth_year <= 1995


def test_usernames_mostly_unique():
    rng = random.Random(1)
    names = {generate_identity(rng).username for _ in range(200)}
    assert len(names) > 180  # collisions are rare by design


def test_password_has_all_classes():
    for _ in range(50):
        pw = random_password(14)
        assert any(c.islower() for c in pw)
        assert any(c.isupper() for c in pw)
        assert any(c.isdigit() for c in pw)
        assert any(c in "!@#$%^&*" for c in pw)


def test_password_too_short():
    with pytest.raises(ValueError):
        random_password(7)


def test_public_summary_hides_password():
    ident = generate_identity(random.Random(7))
    assert ident.password not in ident.public_summary()
    assert ident.email in ident.public_summary()


def test_french_origin_draws_from_french_pools():
    from gmail_farm.identities import (
        FRENCH_FEMALE_FIRST_NAMES,
        FRENCH_LAST_NAMES,
        FRENCH_MALE_FIRST_NAMES,
    )
    rng = random.Random(83)
    for _ in range(30):
        ident = generate_identity(rng, origin="fr")
        assert ident.last_name in FRENCH_LAST_NAMES
        assert ident.first_name in (
            FRENCH_MALE_FIRST_NAMES + FRENCH_FEMALE_FIRST_NAMES)
        assert ident.first_name.isascii() and ident.last_name.isascii()
    # Clean mode too: gender-matched French first name.
    for _ in range(30):
        ident = generate_identity(rng, origin="fr", clean=True)
        pool = (FRENCH_MALE_FIRST_NAMES if ident.gender == "male"
                else FRENCH_FEMALE_FIRST_NAMES)
        assert ident.first_name in pool
        assert ident.last_name in FRENCH_LAST_NAMES


def test_unknown_origin_rejected():
    with pytest.raises(ValueError):
        generate_identity(random.Random(1), origin="xx")
