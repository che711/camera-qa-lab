import pytest

from stand.detection import history, page


@pytest.fixture(autouse=True)
def no_photos(monkeypatch):
    """The report must not download photos during the tests."""
    monkeypatch.setenv(page.PICTURES, page.LINKS)


@pytest.fixture(autouse=True)
def no_mlflow(monkeypatch):
    """The checks made by the tests must not get into the real history: nobody listens there."""
    monkeypatch.setenv(history.ADDRESS, "http://127.0.0.1:9")
