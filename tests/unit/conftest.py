"""Shared fixtures for the offline unit tests.

Nothing here touches the network: every HTTP call goes through
`FakeRequests`, which `fake_http` installs in place of the module's
`requests` (curl_cffi or plain requests).
"""

import json

import pytest

import src.twitter_video_dl.twitter_video_dl as tvdl_module


class FakeResponse:
    """Stands in for a curl_cffi / requests response object."""

    def __init__(
        self,
        status_code=200,
        text="",
        json_data=None,
        json_error=False,
        chunks=(),
    ):
        self.status_code = status_code
        self.text = text
        self._json_data = json_data
        self._json_error = json_error
        self._chunks = list(chunks)
        self.chunk_size = "unset"
        self.closed = False

    def json(self):
        if self._json_error:
            raise json.JSONDecodeError("Expecting value", self.text, 0)
        return self._json_data

    def iter_content(self, chunk_size=None):
        self.chunk_size = chunk_size
        return iter(self._chunks)

    def close(self):
        self.closed = True


class FakeSession:
    """Stands in for `requests.Session()` / `curl_cffi.requests.Session()`."""

    def __init__(self, owner, **kwargs):
        self.owner = owner
        self.kwargs = kwargs
        self.headers = {}

    def get(self, url, **kwargs):
        return self.owner.get(url, **kwargs)


class FakeRequests:
    """Replays queued responses and records every call made through it."""

    def __init__(self):
        self.responses = []
        self.calls = []
        self.sessions = []

    def queue(self, *responses):
        self.responses.extend(responses)

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)

    def Session(self, **kwargs):  # noqa: N802 - mirrors the real API's name
        session = FakeSession(self, **kwargs)
        self.sessions.append(session)
        return session


@pytest.fixture
def tvdl():
    return tvdl_module


@pytest.fixture
def fake_http(monkeypatch):
    fake = FakeRequests()
    monkeypatch.setattr(tvdl_module, "requests", fake)
    return fake


@pytest.fixture
def settings(monkeypatch):
    """Set module-level settings (normally read from settings.json) for one test."""

    def _set(**values):
        for name, value in values.items():
            monkeypatch.setattr(tvdl_module, name, value)

    return _set
