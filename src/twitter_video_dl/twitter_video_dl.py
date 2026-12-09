"""Download videos/images/GIFs from an X (Twitter) tweet URL.

Two independent ways to get a tweet's media, tried in order:

1. Syndication API (primary): `get_tweet_details_syndication()` +
   `extract_media_from_syndication()`. No auth, hits
   cdn.syndication.twimg.com directly.
2. Page-embedded data (fallback): `get_tweet_result_from_page()` +
   `extract_media_from_tweet_result()`. X server-renders the tweet page
   with its GraphQL TweetResultByRestId result already embedded as a
   Relay record, so this just parses that out - no bearer/guest token or
   extra API call needed.

`download_video_for_sc()` is the entry point that tries both and saves
the result; it's what the CLI, server, and iOS Shortcuts paths all call.
"""

import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

# Use curl-cffi instead of standard requests for TLS fingerprint handling
try:
    from curl_cffi import requests

    USE_CURL_CFFI = True
except ImportError:
    import requests

    USE_CURL_CFFI = False


class TwitterVideoDLError(RuntimeError):
    """Raised when a request/response from X doesn't look as expected.

    Using a real exception (instead of `assert`, which `python -O` strips
    entirely) means these checks always run, including in an optimized
    interpreter.
    """


# Hosts a tweet_url is allowed to resolve to before we ever fetch it. Without
# this, a caller (e.g. the unauthenticated local HTTP server) could pass any
# URL and have this process fetch it on their behalf (SSRF).
ALLOWED_TWEET_HOSTS = {
    "twitter.com",
    "www.twitter.com",
    "mobile.twitter.com",
    "x.com",
    "www.x.com",
    "mobile.x.com",
}


def validate_tweet_url(tweet_url):
    """Reject anything that isn't a twitter.com/x.com link before it's fetched."""
    parsed = urllib.parse.urlparse(tweet_url)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.hostname not in ALLOWED_TWEET_HOSTS
    ):
        raise TwitterVideoDLError(
            f"Refusing to fetch a non-twitter.com/x.com URL: {tweet_url}"
        )


def sanitize_filename(name):
    """Reduce a caller-supplied filename to a single safe path segment.

    - `os.path.basename` drops any directory components, so `file_name`
      can't escape `output_folder_path` (path injection / traversal).
    - Stripping a leading "-" means the resulting filename can never be
      mistaken for a flag by ffmpeg or another subprocess we pass it to
      (argument/command injection).
    """
    name = os.path.basename(name.strip())
    return name.lstrip("-")


with open("./src/twitter_video_dl/settings.json", "r") as f:
    data = json.load(f)

convert_gif_flag = data["gif"]["convert_gif_flag"]
ffmpeg_loglevel = data["ffmpeg"]["loglevel"]
image_save_option = data["image"]["save_option"]
debug_option = data["debug_option"]

# Default timeout (seconds) for all HTTP requests, so a stalled connection to
# X's servers can't block the process forever.
REQUEST_TIMEOUT = 30

# curl_cffi's iter_content() ignores chunk_size entirely; plain `requests`
# (fallback when curl_cffi isn't available, e.g. iOS a-Shell) defaults to
# chunk_size=1 - one byte at a time - so only set it for that fallback.
STREAM_CHUNK_SIZE = None if USE_CURL_CFFI else 65536


def iter_response_content(response):
    """Stream a response body in reasonably sized chunks regardless of which
    HTTP client (curl_cffi or plain requests) is backing it."""
    for chunk in response.iter_content(chunk_size=STREAM_CHUNK_SIZE):
        if chunk:
            yield chunk


def delete_debug_log(debug_option=False):
    if debug_option:
        if os.path.exists("debug.log"):
            os.remove("debug.log")
            print("Debug log file deleted.")
        else:
            print("Debug log file does not exist.")


def confirm_overwrite(output_file_name):
    """Ask whether to overwrite an existing file.

    When stdin isn't a TTY (CI, iOS Shortcuts, server mode, ...) there is no
    one to answer the prompt and input() would block forever, so default to
    overwriting instead.
    """
    if not sys.stdin.isatty():
        print(
            f"The file '{output_file_name}' already exists. "
            "No interactive input available, overwriting."
        )
        return True

    while True:
        response = (
            input(
                f"The file '{output_file_name}' already exists. Do you want to overwrite it? (y/n): "
            )
            .strip()
            .lower()
        )
        if response == "y":
            return True
        elif response == "n":
            return False
        else:
            print("Invalid input. Please enter 'y' or 'n'.")


def debug_write_log(message, debug_option=False):
    if debug_option:
        caller_frame = inspect.stack()[1]
        caller_function = caller_frame.function
        caller_lineno = caller_frame.lineno
        debug_message = (
            f"[DEBUG] Function: {caller_function}, Line: {caller_lineno}\n{message}\n"
        )

        with open("debug.log", "a") as log_file:
            log_file.write(debug_message)


def get_tweet_details_syndication(tweet_url):
    """Fetch tweet data from the (unauthenticated) Syndication API."""
    tweet_url = tweet_url.replace("https://twitter.com", "https://x.com")

    tweet_id = re.findall(r"(?<=status/)\d+", tweet_url)

    if not (tweet_id is not None and len(tweet_id) == 1):
        raise TwitterVideoDLError(
            f"Could not parse tweet id from your url. Tweet url: {tweet_url}"
        )

    tweet_id = tweet_id[0]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:84.0) Gecko/20100101 Firefox/84.0",
        "Accept": "*/*",
        "Accept-Language": "en-US, en, *;q=0.5",
    }

    api_urls = [
        f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&lang=en&token=0",
        f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}",
        f"https://syndication.twitter.com/srv/timeline-profile/screen-name/x?tweet_id={tweet_id}",
    ]

    for api_url in api_urls:
        debug_write_log(f"Trying API: {api_url}", debug_option)

        # TLS impersonation: cdn.syndication.twimg.com's bot detection is
        # stricter for datacenter IPs (e.g. CI runners) than residential ones.
        if USE_CURL_CFFI:
            response = requests.get(
                api_url,
                headers=headers,
                impersonate="chrome110",
                timeout=REQUEST_TIMEOUT,
            )
        else:
            response = requests.get(api_url, headers=headers, timeout=REQUEST_TIMEOUT)

        debug_write_log(f"API status: {response.status_code}", debug_option)
        debug_write_log(
            f"Response (first 500 chars): {response.text[:500]}", debug_option
        )

        if response.status_code == 200:
            try:
                data = response.json()
                if data and (isinstance(data, dict) and len(data) > 0):
                    debug_write_log("Got valid JSON response", debug_option)
                    debug_write_log(
                        json.dumps(data, indent=2, ensure_ascii=False)[:2000],
                        debug_option,
                    )
                    return data
            except json.JSONDecodeError:
                debug_write_log(f"Failed to parse JSON from {api_url}", debug_option)
                continue

    raise TwitterVideoDLError(
        f"Failed to get tweet details from any Syndication API endpoint. Tweet url: {tweet_url}"
    )


def select_best_mp4_url(variants):
    """Return the URL of the highest-bitrate video/mp4 variant.

    Animated GIFs are served as a single mp4 variant without a bitrate; such a
    variant is used only when no variant with a bitrate has been seen first.
    Returns None when there is no mp4 variant at all.
    """
    max_bitrate = 0
    best_url = None
    for variant in variants:
        if variant.get("content_type") != "video/mp4":
            continue
        bitrate = variant.get("bitrate", 0)
        if bitrate > max_bitrate:
            max_bitrate = bitrate
            best_url = variant.get("url")
        elif bitrate == 0 and best_url is None:
            best_url = variant.get("url")
    return best_url


def extract_video_media(media_items):
    """Return (video_urls, gif_flag) for the video/animated_gif entries of
    `media_items` - the media schema the Syndication API, the embedded tweet
    result and a card's unified_card all share."""
    video_urls = []
    gif_flag = False
    for media in media_items:
        media_type = media.get("type")
        if media_type not in ("video", "animated_gif"):
            continue
        if media_type == "animated_gif":
            gif_flag = True
        best_url = select_best_mp4_url(media.get("video_info", {}).get("variants", []))
        if best_url:
            video_urls.append(best_url)
    return video_urls, gif_flag


def extract_video_media_from_unified_card(unified_card_str):
    """Return (video_urls, gif_flag) from a card's unified_card JSON string
    (how promoted/ad tweets carry their media); ([], False) if it's invalid."""
    try:
        unified_card = json.loads(unified_card_str)
    except json.JSONDecodeError as e:
        debug_write_log(f"Failed to parse unified_card JSON: {e}", debug_option)
        return [], False
    return extract_video_media(unified_card.get("media_entities", {}).values())


def extract_media_from_syndication(syndication_data):
    """Extract (video_urls, gif_flag, image_urls) from a Syndication API response."""
    video_urls, gif_flag = extract_video_media(syndication_data.get("mediaDetails", []))

    # Extract videos from card (for promoted/ad tweets)
    if not video_urls:
        unified_card_str = (
            syndication_data.get("card", {})
            .get("binding_values", {})
            .get("unified_card", {})
            .get("string_value")
        )
        if unified_card_str:
            video_urls, card_gif_flag = extract_video_media_from_unified_card(
                unified_card_str
            )
            gif_flag = gif_flag or card_gif_flag

    image_urls = []
    if image_save_option:
        image_urls = [
            photo["url"]
            for photo in syndication_data.get("photos", [])
            if photo.get("url")
        ]

    debug_write_log(
        f"Extracted {len(video_urls)} videos and {len(image_urls)} images", debug_option
    )

    return video_urls, gif_flag, image_urls


# Matches the inlined Relay record holding the TweetResultByRestId result
# (see module docstring for why this exists instead of a token/API call).
RELAY_RESULT_PATTERN = re.compile(r'result:\$R\[\d+\]=\{kind:"Result\.Ok",value:"')


# How many times to fetch the tweet page when X serves a trimmed rendering
# (see has_trimmed_video_media()).
PAGE_FETCH_ATTEMPTS = 3


def has_trimmed_video_media(result):
    """Whether a video/GIF entry of the result lacks its `video_info`.

    X intermittently renders the tweet page with stripped-down media entries
    (only indices, media_url_https, original_info and type), seen from CI
    runners; such a result has no video URL at all, but fetching the page
    again normally returns the full one.
    """
    return any(
        media.get("type") in ("video", "animated_gif") and "video_info" not in media
        for media in result.get("media_entities2", [])
    )


def get_tweet_result_from_page(tweet_url):
    """Fetch the tweet page and pull out the embedded TweetResultByRestId
    GraphQL result that X's Relay-based frontend renders into the page.

    If the page came back with trimmed video media, fetch it again, up to
    PAGE_FETCH_ATTEMPTS times in all; the last result is returned either way.
    """
    validate_tweet_url(tweet_url)

    for attempt in range(1, PAGE_FETCH_ATTEMPTS + 1):
        result = fetch_tweet_result_from_page(tweet_url)
        if not has_trimmed_video_media(result):
            break
        debug_write_log(
            f"Tweet page had trimmed video media (attempt {attempt}/{PAGE_FETCH_ATTEMPTS})",
            debug_option,
        )
    return result


def fetch_tweet_result_from_page(tweet_url):
    """Fetch the tweet page once and parse its embedded TweetResultByRestId
    result. Callers validate `tweet_url` first."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:84.0) Gecko/20100101 Firefox/84.0",
        "Accept": "*/*",
        "Accept-Language": "en-US, en, *;q=0.5",
    }
    if USE_CURL_CFFI:
        session = requests.Session(impersonate="chrome110")
    else:
        session = requests.Session()
    session.headers.update(headers)

    response = session.get(tweet_url, timeout=REQUEST_TIMEOUT)
    debug_write_log(response.text, debug_option)

    if not (response.status_code == 200):
        raise TwitterVideoDLError(
            f"Failed to get tweet page. Status code: {response.status_code}. Tweet url: {tweet_url}"
        )

    text = response.text
    name_idx = text.find('name:"TweetResultByRestId"')
    if name_idx == -1:
        raise TwitterVideoDLError(
            f"Could not find an embedded TweetResultByRestId result on the tweet page. Tweet url: {tweet_url}"
        )

    # The result typically appears shortly after the request name in the
    # page's inlined Relay store script; search a bounded window after it.
    match = RELAY_RESULT_PATTERN.search(text, name_idx, name_idx + 4000)
    if not match:
        raise TwitterVideoDLError(
            f"Could not find a Result.Ok value for TweetResultByRestId. Tweet url: {tweet_url}"
        )

    # The value is a JS double-quoted string literal (JSON-escaped); walk it
    # by hand to find its unescaped closing quote, then decode it twice -
    # once to unescape the JS string literal, once to parse the JSON it holds.
    i = match.end()
    chars = []
    while text[i] != '"':
        if text[i] == "\\":
            chars.append(text[i : i + 2])
            i += 2
        else:
            chars.append(text[i])
            i += 1
    try:
        tweet_result_json = json.loads('"' + "".join(chars) + '"')
        tweet_result = json.loads(tweet_result_json)
    except json.JSONDecodeError as e:
        raise TwitterVideoDLError(
            f"Failed to parse the embedded TweetResultByRestId JSON. Tweet url: {tweet_url}. Error: {e}"
        ) from e

    result = (
        tweet_result.get("data", {})
        .get("tweet_result_by_rest_id", {})
        .get("result", {})
    )
    # Some tweets (e.g. age-restricted) wrap the real Tweet one level deeper.
    if result.get("__typename") != "Tweet" and "tweet" in result:
        result = result["tweet"]

    if not (result.get("__typename") == "Tweet"):
        raise TwitterVideoDLError(
            f"Embedded TweetResultByRestId result wasn't a Tweet (got {result.get('__typename')!r}). Tweet url: {tweet_url}"
        )

    return result


def extract_media_from_tweet_result(result):
    """Extract (video_urls, gif_flag, image_urls) from a parsed
    TweetResultByRestId result - same media schema as the Syndication API."""
    media_entities = result.get("media_entities2", [])
    video_urls, gif_flag = extract_video_media(media_entities)

    # Card-type tweets (promoted/ad tweets) carry their media inside
    # card.legacy.binding_values instead of media_entities2.
    if not video_urls:
        binding_values = (
            result.get("card", {}).get("legacy", {}).get("binding_values", [])
        )
        unified_card_str = next(
            (
                b.get("value", {}).get("string_value")
                for b in binding_values
                if b.get("key") == "unified_card"
            ),
            None,
        )
        if unified_card_str:
            video_urls, card_gif_flag = extract_video_media_from_unified_card(
                unified_card_str
            )
            gif_flag = gif_flag or card_gif_flag

    image_urls = []
    if image_save_option:
        image_urls = [
            media["media_url_https"]
            for media in media_entities
            if media.get("type") == "photo" and media.get("media_url_https")
        ]

    debug_write_log(
        f"Extracted {len(video_urls)} videos and {len(image_urls)} images from tweet result",
        debug_option,
    )

    return video_urls, gif_flag, image_urls


def build_output_base(output_folder_path, file_name, index, count):
    """Path (without extension) to save the `index`-th of `count` files to.

    An empty `file_name` falls back to "output"; with more than one file a
    "_<index>" suffix keeps them apart.

    The result is resolved and must lie directly inside `output_folder_path`:
    callers pass `sanitize_filename()` output, but this guarantees on its own
    that nothing is ever written outside the output folder.
    """
    stem = file_name or "output"
    if count > 1:
        stem = f"{stem}_{index}"
    folder = os.path.realpath(output_folder_path)
    base = os.path.realpath(os.path.join(folder, stem))
    if not base.startswith(folder + os.sep) or os.sep in base[len(folder) + 1 :]:
        raise TwitterVideoDLError(
            f"Refusing to write outside the output folder: {file_name!r}"
        )
    return base


def download_file(url, output_file_name, label):
    """Stream `url` into `output_file_name`. Returns whether it succeeded;
    `label` ("Image"/"Video") is only used in the messages printed."""
    response = requests.get(url, stream=True, timeout=REQUEST_TIMEOUT)
    try:
        if response.status_code == 200:
            with open(output_file_name, "wb") as f:
                for chunk in iter_response_content(response):
                    f.write(chunk)
            print(f"{label} {output_file_name} downloaded successfully.")
            return True

        print(
            f"Failed to download {label.lower()} from {url}. Status code: {response.status_code}"
        )
        print(
            f"If you are using the correct Twitter URL this suggests a bug in the script. Please open a GitHub issue and copy and paste this message. Tweet url: {url}"
        )
        return False
    finally:
        response.close()


def get_img(urls, file_name, output_folder_path):
    file_name = sanitize_filename(file_name)
    os.makedirs(output_folder_path, exist_ok=True)
    for i, url in enumerate(urls, start=1):
        filename = build_output_base(output_folder_path, file_name, i, len(urls))
        output_file_name = f"{filename}.jpg"

        if os.path.exists(output_file_name) and not confirm_overwrite(output_file_name):
            print("Exit the program.")
            return

        download_file(url, output_file_name, "Image")


def convert_mp4_to_gif(filename):
    """Convert `<filename>.mp4` to `<filename>.gif` with ffmpeg.

    ffmpeg only ever sees fixed file names in a private temporary directory,
    never a path built from caller input, so no file name can be read as an
    ffmpeg option. The mp4 is removed once the GIF is in place, and kept if
    the conversion fails. Returns whether it succeeded.
    """
    mp4_path = f"{filename}.mp4"
    gif_path = f"{filename}.gif"
    with tempfile.TemporaryDirectory() as work_dir:
        work_mp4 = os.path.join(work_dir, "input.mp4")
        work_gif = os.path.join(work_dir, "output.gif")
        shutil.copyfile(mp4_path, work_mp4)
        result = subprocess.run(
            ["ffmpeg", "-i", work_mp4, work_gif, "-loglevel", ffmpeg_loglevel]
        )
        if result.returncode != 0 or not os.path.exists(work_gif):
            print(f"Video Convert Failed(mp4 to gif), kept: {mp4_path}")
            return False
        shutil.move(work_gif, gif_path)

    os.remove(mp4_path)
    print(f"Video Convert Success(mp4 to gif): {gif_path}")
    return True


def download_videos(video_urls, output_file, output_folder_path, gif_ptn):
    output_file = sanitize_filename(output_file)
    os.makedirs(output_folder_path, exist_ok=True)

    for i, video_url in enumerate(video_urls, start=1):
        filename = build_output_base(
            output_folder_path, output_file, i, len(video_urls)
        )
        output_file_name = f"{filename}.mp4"

        if os.path.exists(output_file_name) and not confirm_overwrite(output_file_name):
            print("Exit the program.")
            return

        downloaded = download_file(video_url, output_file_name, "Video")

        if downloaded and gif_ptn and convert_gif_flag:
            convert_mp4_to_gif(filename)

    if image_save_option:
        print("All videos(gifs) & images downloaded successfully.")
    else:
        print("All videos(gifs) downloaded successfully.")


def download_video_for_sc(tweet_url, output_file="", output_folder_path="./output"):
    delete_debug_log(debug_option)

    tweet_url = tweet_url.replace("https://twitter.com", "https://x.com")
    validate_tweet_url(tweet_url)
    output_file = sanitize_filename(output_file)

    try:
        syndication_data = get_tweet_details_syndication(tweet_url)
        video_urls, gif_ptn, img_urls = extract_media_from_syndication(syndication_data)
    except Exception as e:
        debug_write_log(
            f"Syndication API failed: {e}. Falling back to embedded tweet page data.",
            debug_option,
        )
        tweet_result = get_tweet_result_from_page(tweet_url)
        video_urls, gif_ptn, img_urls = extract_media_from_tweet_result(tweet_result)

    if image_save_option and img_urls:
        get_img(img_urls, output_file, output_folder_path)

    if video_urls:
        download_videos(video_urls, output_file, output_folder_path, gif_ptn)
    else:
        print(f"No videos found in tweet: {tweet_url}")
        debug_write_log("No videos found in tweet", debug_option)
