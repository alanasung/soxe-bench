import pytest

from soxe.device import Device


@pytest.fixture
def dev():
    with Device(11) as d:
        yield d
