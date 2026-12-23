import pytest

from dastbedast.core.money import format_tomans, parse_toman_amount


@pytest.mark.parametrize("rials", [0, 5, -5, 45_670_068, -45_670_068, 12_000_000])
def test_what_is_displayed_can_be_typed_back(rials):
    assert parse_toman_amount(format_tomans(rials)) == rials


@pytest.mark.parametrize("bad", ["", "abc", "1.25", "1.x", "1.2.3", ".", "1.-5"])
def test_parse_toman_amount_rejects(bad):
    with pytest.raises(ValueError):
        parse_toman_amount(bad)
