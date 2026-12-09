"""Unit tests for choosing media URLs out of the Syndication API response and
the embedded tweet result (both share the same media schema)."""

import json

import pytest


def mp4(url, bitrate=None):
    variant = {"content_type": "video/mp4", "url": url}
    if bitrate is not None:
        variant["bitrate"] = bitrate
    return variant


def video(*variants, media_type="video"):
    return {"type": media_type, "video_info": {"variants": list(variants)}}


HLS = {"content_type": "application/x-mpegURL", "url": "https://v/playlist.m3u8"}


class TestSelectBestMp4Url:
    def test_picks_the_highest_bitrate(self, tvdl):
        variants = [HLS, mp4("low", 256), mp4("high", 2176), mp4("mid", 832)]
        assert tvdl.select_best_mp4_url(variants) == "high"

    def test_uses_a_bitrate_less_variant_for_gifs(self, tvdl):
        assert tvdl.select_best_mp4_url([mp4("gif")]) == "gif"
        assert tvdl.select_best_mp4_url([mp4("gif", 0)]) == "gif"

    def test_keeps_the_first_bitrate_less_variant(self, tvdl):
        assert tvdl.select_best_mp4_url([mp4("first", 0), mp4("second", 0)]) == "first"

    def test_prefers_a_real_bitrate_over_none(self, tvdl):
        assert tvdl.select_best_mp4_url([mp4("rated", 100), mp4("unrated")]) == "rated"

    @pytest.mark.parametrize("variants", [[], [HLS]])
    def test_returns_none_without_mp4(self, tvdl, variants):
        assert tvdl.select_best_mp4_url(variants) is None


class TestExtractVideoMedia:
    def test_collects_videos_and_flags_gifs(self, tvdl):
        media = [
            {"type": "photo", "media_url_https": "https://pbs/1.jpg"},
            video(mp4("v1", 100)),
            video(mp4("g1"), media_type="animated_gif"),
            video(HLS),  # no mp4 variant at all
            {"type": "video"},  # no video_info
        ]
        assert tvdl.extract_video_media(media) == (["v1", "g1"], True)

    def test_no_gif_flag_for_plain_videos(self, tvdl):
        assert tvdl.extract_video_media([video(mp4("v", 1))]) == (["v"], False)

    def test_empty(self, tvdl):
        assert tvdl.extract_video_media([]) == ([], False)


class TestExtractVideoMediaFromUnifiedCard:
    def test_reads_media_entities(self, tvdl):
        card = json.dumps({"media_entities": {"1": video(mp4("card", 9))}})
        assert tvdl.extract_video_media_from_unified_card(card) == (["card"], False)

    def test_without_media_entities(self, tvdl):
        assert tvdl.extract_video_media_from_unified_card("{}") == ([], False)

    def test_invalid_json(self, tvdl, settings, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        settings(debug_option=True)

        assert tvdl.extract_video_media_from_unified_card("{broken") == ([], False)
        assert (
            "Failed to parse unified_card JSON" in (tmp_path / "debug.log").read_text()
        )


def unified_card(*media):
    return json.dumps(
        {"media_entities": {str(i): m for i, m in enumerate(media, start=1)}}
    )


class TestExtractMediaFromSyndication:
    def test_videos_and_photos(self, tvdl, settings):
        settings(image_save_option=True)
        data = {
            "mediaDetails": [video(mp4("v", 10)), {"type": "photo"}],
            "photos": [{"url": "https://pbs/a.jpg"}, {"no_url": True}],
        }
        assert tvdl.extract_media_from_syndication(data) == (
            ["v"],
            False,
            ["https://pbs/a.jpg"],
        )

    def test_photos_ignored_when_image_saving_is_off(self, tvdl, settings):
        settings(image_save_option=False)
        data = {"photos": [{"url": "https://pbs/a.jpg"}]}
        assert tvdl.extract_media_from_syndication(data) == ([], False, [])

    def test_card_video_when_no_media_details(self, tvdl, settings):
        settings(image_save_option=False)
        data = {
            "card": {
                "binding_values": {
                    "unified_card": {
                        "string_value": unified_card(
                            video(mp4("ad", 5), media_type="animated_gif")
                        )
                    }
                }
            }
        }
        assert tvdl.extract_media_from_syndication(data) == (["ad"], True, [])

    def test_card_ignored_when_media_details_had_videos(self, tvdl, settings):
        settings(image_save_option=False)
        data = {
            "mediaDetails": [video(mp4("main", 1))],
            "card": {
                "binding_values": {
                    "unified_card": {"string_value": unified_card(video(mp4("ad", 5)))}
                }
            },
        }
        assert tvdl.extract_media_from_syndication(data)[0] == ["main"]

    def test_gif_flag_from_media_details_is_kept_with_a_card(self, tvdl, settings):
        settings(image_save_option=False)
        data = {
            # an animated_gif with no usable variant: flags GIF, yields no URL
            "mediaDetails": [video(HLS, media_type="animated_gif")],
            "card": {
                "binding_values": {
                    "unified_card": {"string_value": unified_card(video(mp4("ad", 5)))}
                }
            },
        }
        assert tvdl.extract_media_from_syndication(data) == (["ad"], True, [])

    @pytest.mark.parametrize(
        "card",
        [
            {},
            {"binding_values": {}},
            {"binding_values": {"unified_card": {}}},
            {"binding_values": {"unified_card": {"string_value": ""}}},
        ],
    )
    def test_card_without_unified_card(self, tvdl, settings, card):
        settings(image_save_option=False)
        assert tvdl.extract_media_from_syndication({"card": card}) == ([], False, [])


class TestExtractMediaFromTweetResult:
    def test_videos_and_photos(self, tvdl, settings):
        settings(image_save_option=True)
        result = {
            "media_entities2": [
                video(mp4("v", 10)),
                {"type": "photo", "media_url_https": "https://pbs/a.jpg"},
                {"type": "photo"},
            ]
        }
        assert tvdl.extract_media_from_tweet_result(result) == (
            ["v"],
            False,
            ["https://pbs/a.jpg"],
        )

    def test_photos_ignored_when_image_saving_is_off(self, tvdl, settings):
        settings(image_save_option=False)
        result = {
            "media_entities2": [
                {"type": "photo", "media_url_https": "https://pbs/a.jpg"}
            ]
        }
        assert tvdl.extract_media_from_tweet_result(result) == ([], False, [])

    def test_card_video(self, tvdl, settings):
        settings(image_save_option=False)
        result = {
            "card": {
                "legacy": {
                    "binding_values": [
                        {"key": "title", "value": {"string_value": "x"}},
                        {
                            "key": "unified_card",
                            "value": {
                                "string_value": unified_card(
                                    video(mp4("ad", 5), media_type="animated_gif")
                                )
                            },
                        },
                    ]
                }
            }
        }
        assert tvdl.extract_media_from_tweet_result(result) == (["ad"], True, [])

    @pytest.mark.parametrize(
        "result",
        [
            {},
            {"card": {"legacy": {"binding_values": [{"key": "title"}]}}},
            {"card": {"legacy": {"binding_values": [{"key": "unified_card"}]}}},
        ],
    )
    def test_no_media(self, tvdl, settings, result):
        settings(image_save_option=False)
        assert tvdl.extract_media_from_tweet_result(result) == ([], False, [])
