import pytest
from providers.router import get_provider


def test_known_provider():
    provider = get_provider("email")
    assert provider is not None


def test_unknown_provider():
    with pytest.raises(ValueError):
        get_provider("sms")
