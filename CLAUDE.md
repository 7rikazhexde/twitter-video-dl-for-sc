# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Python project that downloads X (Twitter) videos as MP4 files without requiring API keys. It's forked from `inteoryx/twitter-video-dl` and adapted specifically for iOS Shortcuts integration, with additional features for images, GIFs, and browser extension support.

**Key differentiators from upstream:**

- iOS Shortcuts integration (primary use case)
- Mac browser extension support
- Chrome/Brave browser extension support
- Image downloading alongside videos (configurable)
- GIF conversion using FFmpeg
- Settings configuration via `src/twitter_video_dl/settings.json`

## Development Commands

### Using uv + just (Recommended)

```bash
just setup              # Setup development environment
just ruffcheck          # Check code with ruff
just rufffix            # Fix code issues automatically
just format             # Format code
just test               # Run all tests (unit + network; network needs settings.json image.save_option=true)
just test-unit          # Offline unit tests only (fast, no network)
just test-network       # Network tests only (talk to X for real)
just testmon            # Only the unit tests affected by changes (pytest-testmon)
just cov                # Unit tests + 100% coverage check + HTML reports in reports/
just pre-commit         # Run pre-commit hooks
just update             # Update dependencies
just prepare-release 0.2.13  # Prepare for release
```

### Using uv directly

```bash
uv sync --extra dev                                           # Install dependencies
uv run ruff check twitter-video-dl-for-sc.py twitter-video-dl-server.py src tests ci --fix
uv run ruff format twitter-video-dl-for-sc.py twitter-video-dl-server.py src tests ci
uv run pytest tests/                    # all tests
uv run pytest tests/unit                # offline unit tests
uv run pytest --testmon tests/unit      # only tests affected by changes
uv run pytest tests/unit --cov          # coverage (fails under 100%)
uv run pre-commit run --all-files
```

### Using pip + venv

```bash
source .venv/bin/activate  # Activate venv first
ruff check twitter-video-dl-for-sc.py twitter-video-dl-server.py src tests ci --fix
ruff format twitter-video-dl-for-sc.py twitter-video-dl-server.py src tests ci
pytest tests/
```

### Running the application

```bash
# With uv (recommended)
uv run python twitter-video-dl-for-sc.py <TWEET_URL> <OUTPUT_FILENAME>

# With filename
uv run python twitter-video-dl-for-sc.py https://twitter.com/i/status/1650804112987136000 my_video

# Without filename (auto-generated)
uv run python twitter-video-dl-for-sc.py https://twitter.com/i/status/1650804112987136000 ""
```

### Server mode (for browser extension)

```bash
uv run python twitter-video-dl-server.py
```

## Architecture

### Core Module Structure

```bash
src/twitter_video_dl/
├── twitter_video_dl.py    # Core video download logic
└── settings.json          # Configuration (gif, ffmpeg, image, debug)
```

### Entry Points

1. **CLI**: `twitter-video-dl-for-sc.py` - Main CLI entry point
2. **Server**: `twitter-video-dl-server.py` - HTTP server for browser extension

### API Approach

The application uses a dual-API strategy for maximum reliability:

1. **Syndication API (Primary)**: `cdn.syndication.twimg.com`
   - No authentication required
   - More stable and reliable
   - Supports regular videos, GIFs, and card-type videos (promoted/ad tweets)

2. **Fallback**: the tweet's own page
   - Used when the Syndication API request fails (raises); a successful response with no videos does not fall back
   - No bearer/guest token or extra API call needed - X server-renders the
     `TweetResultByRestId` GraphQL result directly into the tweet page as a
     Relay record, so the fallback just parses that out of the HTML
   - Uses curl-cffi with Chrome 110 browser impersonation to avoid TLS fingerprint blocking

### Key Functions in `twitter_video_dl.py`

**Syndication API (Primary Method):**

- `get_tweet_details_syndication(tweet_url)`: Fetches tweet data using Syndication API (no auth required)
- `extract_media_from_syndication(syndication_data)`: Extracts video/image URLs from Syndication API response
  - Supports regular videos from `mediaDetails`
  - Supports card-type videos from `card.binding_values.unified_card` (promoted/ad tweets)

**Fallback Method (embedded tweet page data):**

- `get_tweet_result_from_page(tweet_url)`: Fetches the tweet page and extracts the embedded `TweetResultByRestId` Relay result (no tokens needed)
  - X intermittently (seen from CI runners) renders the page with trimmed media entries - video entries without `video_info`, so no video URL. `has_trimmed_video_media()` detects that and the page is fetched again, up to `PAGE_FETCH_ATTEMPTS` (3) times in all; `fetch_tweet_result_from_page()` is the single fetch
- `extract_media_from_tweet_result(result)`: Extracts video/image URLs from that result
  - Supports regular videos from `media_entities2`
  - Supports card-type videos from `card.legacy.binding_values` (promoted/ad tweets)

**Shared media helpers** (both methods use the same media schema):

- `select_best_mp4_url(variants)`: Highest-bitrate `video/mp4` variant (a bitrate-less variant, as GIFs have, only as a fallback)
- `extract_video_media(media_items)`: `(video_urls, gif_flag)` for video/animated_gif entries
- `extract_video_media_from_unified_card(unified_card_str)`: Same, from a card's unified_card JSON

**Common Functions:**

- `download_video_for_sc(tweet_url, output_file, output_folder_path)`: Main entry point for shortcuts (tries Syndication API first, falls back to the embedded tweet page data)
- `download_videos(video_urls, ...)`: Downloads videos with optional GIF conversion via FFmpeg (`convert_mp4_to_gif()`; skipped if the download failed)
- `get_img(urls, ...)`: Downloads images if `image.save_option` is enabled
- `build_output_base()` / `download_file()`: Output naming (`output`, `output_1`, ... or `<name>_<n>`) and streaming a URL to disk, shared by the two above

### Configuration (`settings.json`)

```json
{
  "gif": {
    "convert_gif_flag": true    // Convert MP4 to GIF for animated tweets
  },
  "ffmpeg": {
    "loglevel": "error"         // FFmpeg verbosity
  },
  "image": {
    "save_option": true         // Save images alongside videos
  },
  "debug_option": true          // Write debug.log
}
```

**Important**: When running `just test`, ensure `image.save_option` is `true` for full test coverage (debug_option can be false for normal testing).

### Video Download Flow

**Primary Flow (Syndication API):**

1. Parse tweet URL to extract status ID
2. Fetch tweet data from Syndication API (`cdn.syndication.twimg.com/tweet-result?id={tweet_id}`)
3. Extract video URLs from response:
   - Regular videos: from `mediaDetails` array
   - Card-type videos: from `card.binding_values.unified_card.string_value` (promoted/ad tweets)
4. Select highest bitrate variant
5. Download video file
6. Optional: Convert MP4 to GIF for animated tweets
7. Optional: Download associated images

**Fallback Flow (embedded tweet page data):**

Used when the Syndication API request fails:

1. Normalize URL (twitter.com → x.com) and validate its host
2. Fetch the tweet page with curl-cffi (Chrome 110 impersonation)
3. Find the page's embedded `TweetResultByRestId` Relay record and parse its
   JSON-escaped `value` string
4. Extract video variants from `media_entities2` (or `card.legacy.binding_values`
   for promoted/ad tweets), selecting the highest bitrate
5. Optional: Convert MP4 to GIF for animated tweets
6. Optional: Download associated images

## Testing

Tests are located in `tests/` and use `pytest`.

### Offline unit tests (`tests/unit/`)

- No network: `conftest.py`'s `fake_http` fixture replaces the module's `requests` with `FakeRequests` (queued `FakeResponse`s), and ffmpeg (`subprocess.run`) is faked too
- Settings normally read from `settings.json` are set per test with the `settings` fixture (it monkeypatches the module globals)
- The CLI and server scripts are run with `runpy`
- **Coverage must stay at 100% (line + branch)**: `[tool.coverage.*]` in `pyproject.toml` sets `branch = true` and `fail_under = 100`. Add unit tests for every new branch, normal and error cases alike
- CI job `test-unit` runs them on Linux and Windows, Python 3.11-3.13; `.github/workflows/test-report.yml` publishes the coverage (pytest-cov) and test results (pytest-html) to GitHub Pages on every push to main
- `just testmon` (pytest-testmon) re-runs only the tests affected by changes. It keeps its data in `.testmondata` (git-ignored). Select tests by path (`tests/unit`), not with `-m`: with `-m`, testmon doesn't deselect anything

### Network tests (marked `network`)

These talk to X for real; test URLs are defined in `tests/test_data.toml`.

1. **`test_syndication_api.py`** - Syndication API (5 tests)
2. **`test_graphql_api.py`** - Fallback method (embedded tweet page data, 5 tests)
3. **`test_comprehensive_comparison.py`** - Both methods against all 17 test_data.toml cases

```bash
uv run pytest tests/unit          # offline unit tests
uv run pytest -m network          # network tests
uv run pytest tests/              # everything
```

**Test cleanup**: `teardown_function()` automatically removes `tests/output/` after each network test.

## Version Management

Version is stored in `pyproject.toml` and updated via:

```bash
just update-version 0.2.13
# Or manually:
uv run python ci/update_pyproject_version.py 0.2.13
```

## Pre-commit Hooks

Configured in `.pre-commit-config.yaml`:

- Trailing whitespace removal
- End-of-file fixer
- Line ending normalization (LF)
- TOML/YAML validation
- Ruff linting and formatting
- Auto-generate `requirements.txt` and `requirements-dev.txt` from `pyproject.toml`

## Common Development Patterns

### Adding support for new video formats

1. **For Syndication API** (recommended):
   - Update `extract_media_from_syndication()` to handle new JSON structure
   - Add parsing logic for new media types
   - Add test case to `tests/test_data.toml`

2. **For the fallback method**:
   - Update `extract_media_from_tweet_result()` to handle new JSON structure
   - Add test case to `tests/test_data.toml`

3. Add unit tests in `tests/unit/` so coverage stays at 100%
4. Run tests to verify: `uv run pytest tests/unit --cov` and `uv run pytest -m network`

### Handling API changes

**Syndication API changes:**

1. Update API endpoint URLs in `get_tweet_details_syndication()`
2. Adjust JSON parsing in `extract_media_from_syndication()`
3. Test with various tweet types

**Fallback (embedded tweet page data) changes:**

1. If X changes how it embeds the result, update `get_tweet_result_from_page()` (the `name:"TweetResultByRestId"` lookup and `RELAY_RESULT_PATTERN`)
2. Adjust JSON parsing in `extract_media_from_tweet_result()`
3. Update the fake page in `tests/unit/test_fetch.py` (`page_with_result()`) to match

### Adding configuration options

1. Add to `src/twitter_video_dl/settings.json`
2. Load in module using `json.load(open("./src/twitter_video_dl/settings.json"))`
3. Apply throughout codebase

## Known Limitations

- **Syndication API**: Some very old tweets or deleted tweets may not be accessible
- **Fallback method (embedded tweet page data)**:
  - Requires curl-cffi for TLS fingerprint handling (falls back to standard requests if unavailable)
  - Depends on X continuing to embed the `TweetResultByRestId` Relay result in the tweet page; if X changes that rendering approach, `get_tweet_result_from_page()`'s extraction pattern will need updating
- Browser extension only tested on Chrome/Brave
- iOS Shortcuts only tested on iPhone/iPad (not Mac)
- Requires FFmpeg for GIF conversion (not needed for iOS Shortcuts with a-Shell)
