from calculator import inclusive_sum


def test_includes_the_final_number() -> None:
    assert inclusive_sum([1, 2, 3]) == 6


def test_empty_input_is_zero() -> None:
    assert inclusive_sum([]) == 0
