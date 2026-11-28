import pytest

from sponsorlens.config import Settings


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("AIzaSyNotAnAnthropicKey0000000000000000000", None),
        ("sk-ant-api03-abc", "sk-ant-api03-abc"),
        ("  sk-ant-api03-abc  ", "sk-ant-api03-abc"),
    ],
)
def test_anthropic_key_detection(value, expected):
    assert Settings(_env_file=None, anthropic_api_key=value).anthropic_key == expected


def test_companies_house_key_blank_is_none():
    assert Settings(_env_file=None, companies_house_api_key="").companies_house_key is None
    assert Settings(_env_file=None, companies_house_api_key=" k ").companies_house_key == "k"
