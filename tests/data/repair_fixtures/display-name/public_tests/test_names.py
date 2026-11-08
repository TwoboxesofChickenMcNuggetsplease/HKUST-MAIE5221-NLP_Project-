from names import normalize_name


def test_trims_and_preserves_title_case() -> None:
    assert normalize_name("  Ada Lovelace  ") == "Ada Lovelace"
