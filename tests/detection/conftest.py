import pytest

from stand.detection import page


@pytest.fixture(autouse=True)
def no_photos(monkeypatch):
    """The report must not download photos during the tests."""
    monkeypatch.setenv(page.PICTURES, page.LINKS)
