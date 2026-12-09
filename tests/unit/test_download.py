"""Unit tests for saving media to disk and for `download_video_for_sc`, the
entry point the CLI, the server and iOS Shortcuts call. HTTP and ffmpeg
are faked."""

import os
import subprocess

import pytest

from tests.unit.conftest import FakeResponse


class TestBuildOutputBase:
    @pytest.mark.parametrize(
        ("file_name", "index", "count", "expected"),
        [
            ("", 1, 1, "output"),
            ("", 2, 3, "output_2"),
            ("clip", 1, 1, "clip"),
            ("clip", 3, 3, "clip_3"),
            ("..", 2, 2, ".._2"),
        ],
    )
    def test_names(self, tvdl, tmp_path, file_name, index, count, expected):
        assert tvdl.build_output_base(str(tmp_path), file_name, index, count) == str(
            tmp_path.resolve() / expected
        )

    def test_relative_folder_is_resolved(self, tvdl, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        assert tvdl.build_output_base("./out", "clip", 1, 1) == str(
            tmp_path.resolve() / "out" / "clip"
        )

    @pytest.mark.parametrize("file_name", ["../evil", "..", ".", "sub/clip", "/etc/x"])
    def test_refuses_paths_outside_the_folder(self, tvdl, tmp_path, file_name):
        with pytest.raises(tvdl.TwitterVideoDLError, match="outside the output"):
            tvdl.build_output_base(str(tmp_path), file_name, 1, 1)


class TestDownloadFile:
    def test_writes_the_body(self, tvdl, fake_http, tmp_path, capsys):
        response = FakeResponse(chunks=[b"ab", b"cd"])
        fake_http.queue(response)
        target = tmp_path / "a.mp4"

        assert tvdl.download_file("https://v/a.mp4", str(target), "Video") is True

        assert target.read_bytes() == b"abcd"
        assert response.closed
        assert fake_http.calls[0][1]["stream"] is True
        assert "Video" in capsys.readouterr().out

    def test_reports_a_failed_download(self, tvdl, fake_http, tmp_path, capsys):
        response = FakeResponse(status_code=404)
        fake_http.queue(response)
        target = tmp_path / "a.jpg"

        assert tvdl.download_file("https://p/a.jpg", str(target), "Image") is False

        assert not target.exists()
        assert response.closed
        assert "Failed to download image from https://p/a.jpg" in (
            capsys.readouterr().out
        )


class TestGetImg:
    def test_saves_numbered_images(self, tvdl, fake_http, tmp_path):
        fake_http.queue(FakeResponse(chunks=[b"1"]), FakeResponse(chunks=[b"2"]))
        out = tmp_path / "out"

        tvdl.get_img(["https://p/1", "https://p/2"], "", str(out))

        assert (out / "output_1.jpg").read_bytes() == b"1"
        assert (out / "output_2.jpg").read_bytes() == b"2"

    def test_sanitizes_the_file_name(self, tvdl, fake_http, tmp_path):
        fake_http.queue(FakeResponse(chunks=[b"x"]))

        tvdl.get_img(["https://p/1"], "../../-evil", str(tmp_path))

        assert (tmp_path / "evil.jpg").exists()

    def test_stops_when_overwrite_is_declined(
        self, tvdl, fake_http, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / "pic.jpg").write_bytes(b"old")
        monkeypatch.setattr(tvdl, "confirm_overwrite", lambda name: False)

        tvdl.get_img(["https://p/1"], "pic", str(tmp_path))

        assert (tmp_path / "pic.jpg").read_bytes() == b"old"
        assert fake_http.calls == []
        assert "Exit the program." in capsys.readouterr().out

    def test_overwrites_when_confirmed(self, tvdl, fake_http, tmp_path, monkeypatch):
        (tmp_path / "pic.jpg").write_bytes(b"old")
        monkeypatch.setattr(tvdl, "confirm_overwrite", lambda name: True)
        fake_http.queue(FakeResponse(chunks=[b"new"]))

        tvdl.get_img(["https://p/1"], "pic", str(tmp_path))

        assert (tmp_path / "pic.jpg").read_bytes() == b"new"


class FakeRun:
    """Records ffmpeg invocations. By default it "converts" like ffmpeg would:
    reads the input and writes the output file, then exits with 0."""

    def __init__(self):
        self.commands = []
        self.inputs = []
        self.returncode = 0
        self.writes_output = True

    def __call__(self, command):
        self.commands.append(command)
        with open(command[2], "rb") as f:
            self.inputs.append(f.read())
        if self.writes_output:
            with open(command[3], "wb") as f:
                f.write(b"GIF")
        return subprocess.CompletedProcess(command, self.returncode)


@pytest.fixture
def fake_ffmpeg(tvdl, monkeypatch):
    run = FakeRun()
    monkeypatch.setattr(tvdl.subprocess, "run", run)
    return run


class TestConvertMp4ToGif:
    def test_converts_and_removes_the_mp4(
        self, tvdl, settings, tmp_path, fake_ffmpeg, capsys
    ):
        settings(ffmpeg_loglevel="quiet")
        (tmp_path / "clip.mp4").write_bytes(b"MP4")

        assert tvdl.convert_mp4_to_gif(str(tmp_path / "clip")) is True

        assert fake_ffmpeg.inputs == [b"MP4"]
        assert (tmp_path / "clip.gif").read_bytes() == b"GIF"
        assert not (tmp_path / "clip.mp4").exists()
        assert "Convert Success" in capsys.readouterr().out

    def test_ffmpeg_never_sees_the_callers_path(
        self, tvdl, settings, tmp_path, fake_ffmpeg
    ):
        settings(ffmpeg_loglevel="quiet")
        (tmp_path / "-i evil.mp4").write_bytes(b"MP4")

        tvdl.convert_mp4_to_gif(str(tmp_path / "-i evil"))

        command = fake_ffmpeg.commands[0]
        assert command[0:2] == ["ffmpeg", "-i"]
        assert command[4:] == ["-loglevel", "quiet"]
        assert os.path.basename(command[2]) == "input.mp4"
        assert os.path.basename(command[3]) == "output.gif"
        assert str(tmp_path) not in " ".join(command)
        assert (tmp_path / "-i evil.gif").exists()

    @pytest.mark.parametrize(
        ("returncode", "writes_output"), [(1, True), (1, False), (0, False)]
    )
    def test_keeps_the_mp4_when_conversion_fails(
        self, tvdl, tmp_path, fake_ffmpeg, capsys, returncode, writes_output
    ):
        fake_ffmpeg.returncode = returncode
        fake_ffmpeg.writes_output = writes_output
        (tmp_path / "clip.mp4").write_bytes(b"MP4")

        assert tvdl.convert_mp4_to_gif(str(tmp_path / "clip")) is False

        assert (tmp_path / "clip.mp4").read_bytes() == b"MP4"
        assert not (tmp_path / "clip.gif").exists()
        assert "Convert Failed" in capsys.readouterr().out


class TestDownloadVideos:
    def test_single_video(self, tvdl, fake_http, settings, tmp_path, capsys):
        settings(image_save_option=False)
        fake_http.queue(FakeResponse(chunks=[b"v"]))

        tvdl.download_videos(["https://v/1"], "clip", str(tmp_path), False)

        assert (tmp_path / "clip.mp4").read_bytes() == b"v"
        assert "All videos(gifs) downloaded successfully." in capsys.readouterr().out

    def test_multiple_videos_with_images_message(
        self, tvdl, fake_http, settings, tmp_path, capsys
    ):
        settings(image_save_option=True)
        fake_http.queue(FakeResponse(chunks=[b"1"]), FakeResponse(chunks=[b"2"]))

        tvdl.download_videos(["https://v/1", "https://v/2"], "", str(tmp_path), False)

        assert (tmp_path / "output_1.mp4").exists()
        assert (tmp_path / "output_2.mp4").exists()
        assert "& images downloaded successfully." in capsys.readouterr().out

    def test_converts_gifs(self, tvdl, fake_http, settings, tmp_path, fake_ffmpeg):
        settings(convert_gif_flag=True)
        fake_http.queue(FakeResponse(chunks=[b"v"]))

        tvdl.download_videos(["https://v/1"], "anim", str(tmp_path), True)

        assert (tmp_path / "anim.gif").exists()
        assert not (tmp_path / "anim.mp4").exists()

    def test_keeps_mp4_when_gif_conversion_is_off(
        self, tvdl, fake_http, settings, tmp_path, fake_ffmpeg
    ):
        settings(convert_gif_flag=False)
        fake_http.queue(FakeResponse(chunks=[b"v"]))

        tvdl.download_videos(["https://v/1"], "anim", str(tmp_path), True)

        assert (tmp_path / "anim.mp4").exists()
        assert fake_ffmpeg.commands == []

    def test_no_conversion_after_a_failed_download(
        self, tvdl, fake_http, settings, tmp_path, fake_ffmpeg
    ):
        settings(convert_gif_flag=True)
        fake_http.queue(FakeResponse(status_code=500))

        tvdl.download_videos(["https://v/1"], "anim", str(tmp_path), True)

        assert fake_ffmpeg.commands == []
        assert list(tmp_path.iterdir()) == []

    def test_stops_when_overwrite_is_declined(
        self, tvdl, fake_http, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / "clip.mp4").write_bytes(b"old")
        monkeypatch.setattr(tvdl, "confirm_overwrite", lambda name: False)

        tvdl.download_videos(["https://v/1"], "clip", str(tmp_path), False)

        assert (tmp_path / "clip.mp4").read_bytes() == b"old"
        assert fake_http.calls == []
        assert "Exit the program." in capsys.readouterr().out


class Recorder:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result
        self.error = error

    def __call__(self, *args):
        self.calls.append(args)
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def pipeline(tvdl, monkeypatch, settings):
    """Replace every step download_video_for_sc calls with a recorder."""
    settings(debug_option=False, image_save_option=True)
    steps = {
        "delete_debug_log": Recorder(),
        "get_tweet_details_syndication": Recorder(result={"syndication": True}),
        "extract_media_from_syndication": Recorder(
            result=(["https://v/s"], False, ["https://p/s"])
        ),
        "get_tweet_result_from_page": Recorder(result={"page": True}),
        "extract_media_from_tweet_result": Recorder(result=(["https://v/p"], True, [])),
        "get_img": Recorder(),
        "download_videos": Recorder(),
    }
    for name, recorder in steps.items():
        monkeypatch.setattr(tvdl, name, recorder)
    return steps


class TestDownloadVideoForSc:
    def test_uses_the_syndication_api(self, tvdl, pipeline):
        tvdl.download_video_for_sc(
            "https://twitter.com/user/status/1", "../clip", "out"
        )

        assert pipeline["get_tweet_details_syndication"].calls == [
            ("https://x.com/user/status/1",)
        ]
        assert pipeline["get_tweet_result_from_page"].calls == []
        assert pipeline["get_img"].calls == [(["https://p/s"], "clip", "out")]
        assert pipeline["download_videos"].calls == [
            (["https://v/s"], "clip", "out", False)
        ]
        assert pipeline["delete_debug_log"].calls == [(False,)]

    def test_falls_back_to_the_tweet_page(
        self, tvdl, pipeline, settings, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        settings(debug_option=True)
        pipeline["get_tweet_details_syndication"].error = tvdl.TwitterVideoDLError(
            "down"
        )

        tvdl.download_video_for_sc("https://x.com/user/status/1")

        assert pipeline["get_tweet_result_from_page"].calls == [
            ("https://x.com/user/status/1",)
        ]
        assert pipeline["get_img"].calls == []  # the page result had no images
        assert pipeline["download_videos"].calls == [
            (["https://v/p"], "", "./output", True)
        ]
        assert (
            "Falling back to embedded tweet page data"
            in (tmp_path / "debug.log").read_text()
        )

    def test_skips_images_when_image_saving_is_off(self, tvdl, pipeline, settings):
        settings(image_save_option=False)

        tvdl.download_video_for_sc("https://x.com/user/status/1")

        assert pipeline["get_img"].calls == []

    def test_reports_a_tweet_without_videos(self, tvdl, pipeline, capsys):
        pipeline["extract_media_from_syndication"].result = ([], False, [])

        tvdl.download_video_for_sc("https://x.com/user/status/1")

        assert pipeline["download_videos"].calls == []
        assert "No videos found in tweet" in capsys.readouterr().out

    def test_rejects_urls_outside_x(self, tvdl, pipeline):
        with pytest.raises(tvdl.TwitterVideoDLError):
            tvdl.download_video_for_sc("https://example.com/user/status/1")

        assert pipeline["get_tweet_details_syndication"].calls == []
