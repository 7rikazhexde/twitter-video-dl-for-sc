"""Unit tests for fetching tweet data: the Syndication API and the tweet page
with its embedded TweetResultByRestId result. All HTTP is faked."""

import json

import pytest

from tests.unit.conftest import FakeResponse

TWEET_URL = "https://x.com/user/status/1234567890"


class TestGetTweetDetailsSyndication:
    def test_returns_the_first_valid_response(self, tvdl, fake_http, settings):
        settings(USE_CURL_CFFI=True)
        fake_http.queue(FakeResponse(json_data={"id_str": "1234567890"}))

        assert tvdl.get_tweet_details_syndication(TWEET_URL) == {"id_str": "1234567890"}
        url, kwargs = fake_http.calls[0]
        assert "id=1234567890" in url
        assert kwargs["impersonate"] == "chrome110"
        assert kwargs["timeout"] == tvdl.REQUEST_TIMEOUT

    def test_without_curl_cffi_no_impersonation(self, tvdl, fake_http, settings):
        settings(USE_CURL_CFFI=False)
        fake_http.queue(FakeResponse(json_data={"id_str": "1"}))

        tvdl.get_tweet_details_syndication(TWEET_URL)

        assert "impersonate" not in fake_http.calls[0][1]

    def test_normalizes_twitter_com(self, tvdl, fake_http):
        fake_http.queue(FakeResponse(json_data={"ok": True}))

        tvdl.get_tweet_details_syndication("https://twitter.com/user/status/42")

        assert "id=42" in fake_http.calls[0][0]

    def test_tries_the_next_endpoint_after_a_bad_answer(self, tvdl, fake_http):
        fake_http.queue(
            FakeResponse(status_code=404),
            FakeResponse(json_error=True, text="<html>"),
            FakeResponse(json_data={"ok": True}),
        )

        assert tvdl.get_tweet_details_syndication(TWEET_URL) == {"ok": True}
        assert len(fake_http.calls) == 3

    @pytest.mark.parametrize("payload", [{}, [], None, [{"a": 1}]])
    def test_fails_when_no_endpoint_has_data(self, tvdl, fake_http, payload):
        fake_http.queue(*[FakeResponse(json_data=payload) for _ in range(3)])

        with pytest.raises(tvdl.TwitterVideoDLError, match="any Syndication API"):
            tvdl.get_tweet_details_syndication(TWEET_URL)

    @pytest.mark.parametrize(
        "url",
        [
            "https://x.com/user/status/invalid",
            "https://x.com/user",
            "https://x.com/a/status/1/b/status/2",
        ],
    )
    def test_rejects_urls_without_exactly_one_id(self, tvdl, fake_http, url):
        with pytest.raises(tvdl.TwitterVideoDLError, match="Could not parse tweet id"):
            tvdl.get_tweet_details_syndication(url)
        assert fake_http.calls == []


def page_with_result(payload, prefix="", suffix=""):
    """Build a tweet page that embeds `payload` the way X's Relay store does:
    as a JSON string inside a JS string literal."""
    js_string = json.dumps(json.dumps(payload))  # includes its own quotes
    return (
        '<script>window.__x={name:"TweetResultByRestId",variables:{}};'
        f"{prefix}"
        'result:$R[7]={kind:"Result.Ok",value:'
        f"{js_string}"
        f"}}{suffix}</script>"
    )


def tweet_payload(result):
    return {"data": {"tweet_result_by_rest_id": {"result": result}}}


class TestGetTweetResultFromPage:
    def test_parses_the_embedded_tweet(self, tvdl, fake_http, settings):
        settings(USE_CURL_CFFI=True)
        tweet = {"__typename": "Tweet", "text": 'quote " and \\ backslash'}
        fake_http.queue(FakeResponse(text=page_with_result(tweet_payload(tweet))))

        assert tvdl.get_tweet_result_from_page(TWEET_URL) == tweet
        session = fake_http.sessions[0]
        assert session.kwargs == {"impersonate": "chrome110"}
        assert "User-Agent" in session.headers

    def test_without_curl_cffi_plain_session(self, tvdl, fake_http, settings):
        settings(USE_CURL_CFFI=False)
        tweet = {"__typename": "Tweet"}
        fake_http.queue(FakeResponse(text=page_with_result(tweet_payload(tweet))))

        tvdl.get_tweet_result_from_page(TWEET_URL)

        assert fake_http.sessions[0].kwargs == {}

    def test_unwraps_a_nested_tweet(self, tvdl, fake_http):
        wrapped = {
            "__typename": "TweetWithVisibilityResults",
            "tweet": {"__typename": "Tweet", "rest_id": "1"},
        }
        fake_http.queue(FakeResponse(text=page_with_result(tweet_payload(wrapped))))

        assert tvdl.get_tweet_result_from_page(TWEET_URL)["rest_id"] == "1"

    def test_rejects_urls_outside_x(self, tvdl, fake_http):
        with pytest.raises(tvdl.TwitterVideoDLError, match="Refusing to fetch"):
            tvdl.get_tweet_result_from_page("https://example.com/user/status/1")
        assert fake_http.calls == []

    def test_http_error(self, tvdl, fake_http):
        fake_http.queue(FakeResponse(status_code=403))

        with pytest.raises(tvdl.TwitterVideoDLError, match="Status code: 403"):
            tvdl.get_tweet_result_from_page(TWEET_URL)

    def test_page_without_the_request(self, tvdl, fake_http):
        fake_http.queue(FakeResponse(text="<html>login required</html>"))

        with pytest.raises(
            tvdl.TwitterVideoDLError, match="Could not find an embedded"
        ):
            tvdl.get_tweet_result_from_page(TWEET_URL)

    def test_result_too_far_from_the_request_name(self, tvdl, fake_http):
        page = page_with_result(tweet_payload({}), prefix="x" * 5000)
        fake_http.queue(FakeResponse(text=page))

        with pytest.raises(tvdl.TwitterVideoDLError, match="Result.Ok value"):
            tvdl.get_tweet_result_from_page(TWEET_URL)

    def test_invalid_embedded_json(self, tvdl, fake_http):
        page = (
            'name:"TweetResultByRestId";'
            'result:$R[1]={kind:"Result.Ok",value:"{not json"}'
        )
        fake_http.queue(FakeResponse(text=page))

        with pytest.raises(tvdl.TwitterVideoDLError, match="Failed to parse"):
            tvdl.get_tweet_result_from_page(TWEET_URL)

    @pytest.mark.parametrize(
        "payload",
        [
            tweet_payload({"__typename": "TweetUnavailable"}),
            tweet_payload({"__typename": "TweetTombstone", "tweet": {}}),
            {"data": {}},
        ],
    )
    def test_result_that_is_not_a_tweet(self, tvdl, fake_http, payload):
        fake_http.queue(FakeResponse(text=page_with_result(payload)))

        with pytest.raises(tvdl.TwitterVideoDLError, match="wasn't a Tweet"):
            tvdl.get_tweet_result_from_page(TWEET_URL)


FULL_VIDEO = {
    "type": "video",
    "video_info": {
        "variants": [{"content_type": "video/mp4", "url": "v", "bitrate": 1}]
    },
}
# What X intermittently serves from CI runners: no video_info at all.
TRIMMED_VIDEO = {
    "type": "video",
    "indices": [0, 1],
    "media_url_https": "https://pbs/thumb.jpg",
    "original_info": {},
}


def tweet_page(*media):
    return FakeResponse(
        text=page_with_result(
            tweet_payload({"__typename": "Tweet", "media_entities2": list(media)})
        )
    )


class TestHasTrimmedVideoMedia:
    @pytest.mark.parametrize(
        ("media", "expected"),
        [
            ([], False),
            ([FULL_VIDEO], False),
            ([{"type": "photo", "media_url_https": "p"}], False),
            ([TRIMMED_VIDEO], True),
            ([FULL_VIDEO, {"type": "animated_gif"}], True),
        ],
    )
    def test_detects_video_entries_without_video_info(self, tvdl, media, expected):
        assert tvdl.has_trimmed_video_media({"media_entities2": media}) is expected


class TestTrimmedPageRetry:
    def test_fetches_again_after_a_trimmed_page(
        self, tvdl, fake_http, settings, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        settings(debug_option=True)
        fake_http.queue(tweet_page(TRIMMED_VIDEO), tweet_page(FULL_VIDEO))

        result = tvdl.get_tweet_result_from_page(TWEET_URL)

        assert result["media_entities2"] == [FULL_VIDEO]
        assert len(fake_http.calls) == 2
        assert len(fake_http.sessions) == 2  # a fresh session per attempt
        assert (
            "trimmed video media (attempt 1/3)" in (tmp_path / "debug.log").read_text()
        )

    def test_gives_up_after_the_last_attempt(self, tvdl, fake_http):
        fake_http.queue(*[tweet_page(TRIMMED_VIDEO) for _ in range(3)])

        result = tvdl.get_tweet_result_from_page(TWEET_URL)

        assert result["media_entities2"] == [TRIMMED_VIDEO]
        assert len(fake_http.calls) == tvdl.PAGE_FETCH_ATTEMPTS == 3

    def test_a_full_page_is_fetched_once(self, tvdl, fake_http):
        fake_http.queue(tweet_page(FULL_VIDEO))

        tvdl.get_tweet_result_from_page(TWEET_URL)

        assert len(fake_http.calls) == 1
