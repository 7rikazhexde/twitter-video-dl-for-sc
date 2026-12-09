"""Unit tests for the small helpers: URL/filename safety, debug logging,
the overwrite prompt, and the curl_cffi -> requests import fallback."""

import importlib.util
import io
import os
import sys

import pytest
import requests as std_requests

from tests.unit.conftest import FakeResponse

MODULE_PATH = os.path.join("src", "twitter_video_dl", "twitter_video_dl.py")


class TestImportFallback:
    def test_uses_curl_cffi_when_available(self, tvdl):
        assert tvdl.USE_CURL_CFFI is True
        assert tvdl.STREAM_CHUNK_SIZE is None

    def test_falls_back_to_requests_without_curl_cffi(self, monkeypatch):
        # A None entry in sys.modules makes `from curl_cffi import requests`
        # raise ImportError, as on a system without curl_cffi (iOS a-Shell).
        monkeypatch.setitem(sys.modules, "curl_cffi", None)
        spec = importlib.util.spec_from_file_location("tvdl_without_curl", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert module.USE_CURL_CFFI is False
        assert module.requests is std_requests
        assert module.STREAM_CHUNK_SIZE == 65536


class TestValidateTweetUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://x.com/user/status/1",
            "http://twitter.com/user/status/1",
            "https://mobile.x.com/user/status/1",
            "https://www.twitter.com/user/status/1",
        ],
    )
    def test_accepts_twitter_and_x_hosts(self, tvdl, url):
        tvdl.validate_tweet_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://x.com/user/status/1",
            "https://example.com/user/status/1",
            "https://x.com.evil.example/user/status/1",
            "file:///etc/passwd",
            "not a url",
        ],
    )
    def test_rejects_other_urls(self, tvdl, url):
        with pytest.raises(tvdl.TwitterVideoDLError, match="Refusing to fetch"):
            tvdl.validate_tweet_url(url)


class TestSanitizeFilename:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("video", "video"),
            ("  video  ", "video"),
            ("../../etc/passwd", "passwd"),
            ("/abs/path/name", "name"),
            ("-rf", "rf"),
            ("--help", "help"),
            ("", ""),
        ],
    )
    def test_reduces_to_a_safe_segment(self, tvdl, name, expected):
        assert tvdl.sanitize_filename(name) == expected


class TestSafeMediaPath:
    def test_prefixes_paths_that_look_like_flags(self, tvdl):
        assert tvdl.safe_media_path("-i.mp4") == "./-i.mp4"

    def test_leaves_other_paths_alone(self, tvdl):
        assert tvdl.safe_media_path("out/video.mp4") == "out/video.mp4"


class TestIterResponseContent:
    def test_skips_empty_chunks_and_passes_chunk_size(self, tvdl, monkeypatch):
        monkeypatch.setattr(tvdl, "STREAM_CHUNK_SIZE", 1234)
        response = FakeResponse(chunks=[b"ab", b"", b"cd"])

        assert list(tvdl.iter_response_content(response)) == [b"ab", b"cd"]
        assert response.chunk_size == 1234


class TestDeleteDebugLog:
    def test_does_nothing_when_debug_is_off(self, tvdl, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "debug.log").write_text("keep")

        tvdl.delete_debug_log(False)

        assert (tmp_path / "debug.log").exists()
        assert capsys.readouterr().out == ""

    def test_deletes_an_existing_log(self, tvdl, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "debug.log").write_text("old")

        tvdl.delete_debug_log(True)

        assert not (tmp_path / "debug.log").exists()
        assert "Debug log file deleted." in capsys.readouterr().out

    def test_reports_a_missing_log(self, tvdl, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)

        tvdl.delete_debug_log(True)

        assert "Debug log file does not exist." in capsys.readouterr().out


class TestDebugWriteLog:
    def test_writes_nothing_when_debug_is_off(self, tvdl, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        tvdl.debug_write_log("hello", False)

        assert not (tmp_path / "debug.log").exists()

    def test_appends_message_with_caller(self, tvdl, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        tvdl.debug_write_log("first", True)
        tvdl.debug_write_log("second", True)

        log = (tmp_path / "debug.log").read_text()
        assert "Function: test_appends_message_with_caller" in log
        assert log.index("first") < log.index("second")


class FakeStdin(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


class TestConfirmOverwrite:
    def test_overwrites_without_a_terminal(self, tvdl, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStdin(tty=False))

        assert tvdl.confirm_overwrite("out.mp4") is True
        assert "No interactive input available" in capsys.readouterr().out

    @pytest.mark.parametrize(("answer", "expected"), [(" Y ", True), ("n", False)])
    def test_follows_the_answer(self, tvdl, monkeypatch, answer, expected):
        monkeypatch.setattr(sys, "stdin", FakeStdin(tty=True))
        monkeypatch.setattr("builtins.input", lambda prompt: answer)

        assert tvdl.confirm_overwrite("out.mp4") is expected

    def test_asks_again_after_invalid_input(self, tvdl, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStdin(tty=True))
        answers = iter(["maybe", "y"])
        monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

        assert tvdl.confirm_overwrite("out.mp4") is True
        assert "Invalid input" in capsys.readouterr().out
