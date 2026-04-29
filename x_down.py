#!/usr/bin/env python3
"""
Twitter/X Media Downloader
==========================
Downloads videos, images, GIFs, and audio from Twitter/X post URLs
using yt-dlp for reliable, high-quality media extraction.

Setup:
    pip install yt-dlp requests requests-oauthlib

Usage:
    # Single URL (interactive prompt):
    python x_down.py

    # Single URL (command-line argument):
    python x_down.py -u "https://x.com/user/status/123456789"

    # Multiple URLs:
    python x_down.py -u "https://x.com/..." "https://x.com/..."

    # Batch download from a text file (one URL per line):
    python x_down.py --batch urls.txt

    # Download + reupload to your own account:
    python x_down.py -u "https://x.com/..." --upload --text "Optional post text"

Credential env vars for --upload:
    X_API_KEY / TWITTER_API_KEY
    X_API_SECRET / TWITTER_API_SECRET
    X_ACCESS_TOKEN / TWITTER_ACCESS_TOKEN
    X_ACCESS_TOKEN_SECRET / TWITTER_ACCESS_TOKEN_SECRET
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Dependency checks
# ---------------------------------------------------------------------------
try:
    import yt_dlp
except ImportError:
    print("[ERROR] yt-dlp is not installed.")
    print("        Run: pip install yt-dlp")
    sys.exit(1)

try:
    import requests
except ImportError:
    requests = None

try:
    from requests_oauthlib import OAuth1
except ImportError:
    OAuth1 = None

HAS_GALLERY_DL = False
try:
    import gallery_dl  # type: ignore  # noqa: F401
    HAS_GALLERY_DL = True
except ImportError:
    try:
        subprocess.run(["python", "-m", "gallery_dl", "--version"], capture_output=True, check=False)
        HAS_GALLERY_DL = True
    except FileNotFoundError:
        pass

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TWITTER_DOMAINS = {
    "twitter.com",
    "x.com",
    "www.twitter.com",
    "www.x.com",
    "mobile.twitter.com",
    "mobile.x.com",
    "m.twitter.com",
    "m.x.com",
}

FORMAT_BEST_VIDEO = "bestvideo+bestaudio/best"
FORMAT_AUDIO_ONLY = "bestaudio/best"

DEFAULT_OUTPUT_DIR = Path("./twitter_downloads")

UPLOAD_ENDPOINT = "https://upload.twitter.com/1.1/media/upload.json"
CREATE_TWEET_ENDPOINTS = (
    "https://api.x.com/2/tweets",
    "https://api.twitter.com/2/tweets",
)

CHUNK_SIZE = 1024 * 1024  # 1 MB chunks for API APPEND
MAX_MEDIA_PER_TWEET = 4

_TWEET_ID_PATTERNS = (
    r"/status(?:es)?/(\d+)",
    r"/i/web/status/(\d+)",
)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class DownloadResult:
    url: str
    tweet_id: str
    username: str
    output_dir: Path
    files: list[Path]
    success: bool
    error: str | None = None


class UploadError(Exception):
    """Raised when upload or tweet creation fails."""


# ---------------------------------------------------------------------------
# URL / path helpers
# ---------------------------------------------------------------------------

def _normalize_domain(netloc: str) -> str:
    return netloc.lower().split(":", 1)[0]


def _is_supported_domain(netloc: str) -> bool:
    host = _normalize_domain(netloc)
    if host in TWITTER_DOMAINS:
        return True
    return host.endswith(".twitter.com") or host.endswith(".x.com")


def extract_tweet_id(url: str) -> str | None:
    """Extract numeric tweet ID from common Twitter/X URL variants."""
    for pattern in _TWEET_ID_PATTERNS:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def extract_username(url: str) -> str:
    """
    Extract username when possible.
    For i/web links, falls back to unknown_user.
    """
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return "unknown_user"

    # /<user>/status/<id>
    if len(parts) >= 3 and parts[1] == "status":
        username = parts[0]
    # /i/web/status/<id> (no explicit username in URL)
    elif parts[0] in {"i", "web"}:
        return "unknown_user"
    else:
        username = parts[0]

    username = username.lstrip("@")
    username = re.sub(r"[^A-Za-z0-9_]", "", username)
    return username or "unknown_user"


def is_valid_twitter_url(url: str) -> bool:
    """Return True for Twitter/X status URLs that include a tweet ID."""
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme in {"http", "https"}
            and _is_supported_domain(parsed.netloc)
            and bool(extract_tweet_id(url))
        )
    except Exception:
        return False


def build_output_dir(base_dir: Path, username: str) -> Path:
    """
    Create per-user output folder:
        <base_dir>/<username>/
    """
    folder = base_dir / username
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def file_already_exists(directory: Path, username: str) -> bool:
    """Return True if at least one media file for this user already exists."""
    return any(directory.glob(f"{username}_*.*"))


def list_downloaded_media(directory: Path, username: str) -> list[Path]:
    """List downloaded files for a user, sorted by filename."""
    return sorted(p for p in directory.glob(f"{username}_*.*") if p.is_file())


# ---------------------------------------------------------------------------
# yt-dlp download options / hooks
# ---------------------------------------------------------------------------

_last_filename: str = ""


def _progress_hook(d: dict) -> None:
    """Compact progress output hook for yt-dlp."""
    global _last_filename
    status = d.get("status")

    if status == "downloading":
        filename = Path(d.get("filename", "unknown")).name
        if filename != _last_filename:
            print(f"\n  >> Downloading: {filename}")
            _last_filename = filename

        downloaded = d.get("downloaded_bytes", 0)
        total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
        speed = d.get("speed") or 0
        eta = d.get("eta") or 0

        if total > 0:
            pct = min(downloaded / total, 1)
            filled = int(40 * pct)
            bar = "#" * filled + "-" * (40 - filled)
            size_mb = total / 1_048_576
            dl_mb = downloaded / 1_048_576
            spd_kb = speed / 1_024 if speed else 0
            print(
                f"\r  [{bar}] {dl_mb:.1f}/{size_mb:.1f} MB @ {spd_kb:.0f} KB/s ETA {eta}s   ",
                end="",
                flush=True,
            )
        else:
            dl_mb = downloaded / 1_048_576
            print(f"\r  Downloaded {dl_mb:.1f} MB ...", end="", flush=True)

    elif status == "finished":
        filename = Path(d.get("filename", "unknown")).name
        print(f"\r  [DONE] Saved: {filename}" + " " * 30)

    elif status == "error":
        print("\r  [ERROR] Error while downloading.")


def build_ydl_options(output_dir: Path, username: str, audio_only: bool = False) -> dict:
    """
    Build yt-dlp options with required high-quality format selection.
    """
    fmt = FORMAT_AUDIO_ONLY if audio_only else FORMAT_BEST_VIDEO
    outtmpl = str(output_dir / f"{username}_%(autonumber)03d.%(ext)s")

    opts = {
        "format": fmt,
        "format_sort": ["res:2160"],
        "outtmpl": outtmpl,
        "noplaylist": True,
        "merge_output_format": "mp4",
        "quiet": False,
        "no_warnings": False,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 60,
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        "progress_hooks": [_progress_hook],
    }

    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=False)
    except FileNotFoundError:
        print("\n[WARNING] FFmpeg not found; best-quality merging/conversion may fail.")
        print("          Install FFmpeg from: https://ffmpeg.org/download.html")

    if audio_only:
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        ]

    return opts


# ---------------------------------------------------------------------------
# Upload helpers
# ---------------------------------------------------------------------------

def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def _build_oauth() -> OAuth1:
    if requests is None or OAuth1 is None:
        raise UploadError(
            "Upload dependencies are missing. Run: pip install requests requests-oauthlib"
        )

    api_key = _first_env("X_API_KEY", "TWITTER_API_KEY", "CONSUMER_KEY")
    api_secret = _first_env("X_API_SECRET", "TWITTER_API_SECRET", "CONSUMER_SECRET")
    access_token = _first_env("X_ACCESS_TOKEN", "TWITTER_ACCESS_TOKEN", "ACCESS_TOKEN")
    access_secret = _first_env(
        "X_ACCESS_TOKEN_SECRET",
        "TWITTER_ACCESS_TOKEN_SECRET",
        "ACCESS_TOKEN_SECRET",
    )

    missing = []
    if not api_key:
        missing.append("X_API_KEY")
    if not api_secret:
        missing.append("X_API_SECRET")
    if not access_token:
        missing.append("X_ACCESS_TOKEN")
    if not access_secret:
        missing.append("X_ACCESS_TOKEN_SECRET")

    if missing:
        raise UploadError(
            "Missing upload credentials: "
            + ", ".join(missing)
            + " (or TWITTER_* aliases)."
        )

    return OAuth1(api_key, api_secret, access_token, access_secret)


def _request_with_retries(
    session: "requests.Session",
    method: str,
    url: str,
    *,
    max_attempts: int = 5,
    **kwargs,
) -> "requests.Response":
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.request(method, url, timeout=120, **kwargs)
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == max_attempts:
                raise UploadError(f"Network error during API call: {exc}") from exc
            sleep_s = min(2**attempt, 12)
            print(f"  [RETRY] Network issue ({exc}); retrying in {sleep_s}s...")
            time.sleep(sleep_s)
            continue

        if resp.status_code == 429:
            reset_at = resp.headers.get("x-rate-limit-reset")
            wait_s = 15
            if reset_at and reset_at.isdigit():
                wait_s = max(1, int(reset_at) - int(time.time()) + 1)
            if attempt == max_attempts:
                raise UploadError(
                    f"Rate limited by X API after {max_attempts} attempts."
                )
            print(f"  [RATE LIMIT] Waiting {wait_s}s before retry...")
            time.sleep(wait_s)
            continue

        if 500 <= resp.status_code < 600:
            if attempt == max_attempts:
                body = resp.text[:300]
                raise UploadError(f"Server error {resp.status_code}: {body}")
            sleep_s = min(2**attempt, 12)
            print(f"  [RETRY] Server error {resp.status_code}; retrying in {sleep_s}s...")
            time.sleep(sleep_s)
            continue

        return resp

    if last_exc:
        raise UploadError(str(last_exc))
    raise UploadError("Unknown request failure.")


def _json_or_text(resp: "requests.Response") -> dict:
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text}


def _media_category_for(mime_type: str) -> str:
    if mime_type == "image/gif":
        return "tweet_gif"
    if mime_type.startswith("image/"):
        return "tweet_image"
    return "tweet_video"


def _wait_for_media_processing(session: "requests.Session", media_id: str) -> None:
    while True:
        resp = _request_with_retries(
            session,
            "GET",
            UPLOAD_ENDPOINT,
            params={"command": "STATUS", "media_id": media_id},
        )
        if resp.status_code >= 400:
            payload = _json_or_text(resp)
            raise UploadError(f"STATUS failed ({resp.status_code}): {payload}")

        payload = resp.json()
        info = payload.get("processing_info")
        if not info:
            return

        state = info.get("state")
        if state == "succeeded":
            return
        if state == "failed":
            err = info.get("error") or {}
            raise UploadError(
                f"Media processing failed: {err.get('name', 'unknown')} - {err.get('message', err)}"
            )

        wait_s = int(info.get("check_after_secs", 3))
        print(f"  [UPLOAD] Processing media... checking again in {wait_s}s.")
        time.sleep(max(1, wait_s))


def upload_media_chunked(session: "requests.Session", file_path: Path) -> str:
    """
    Upload one media file via INIT/APPEND/FINALIZE (+ STATUS polling when needed).
    Returns media_id_string.
    """
    if not file_path.exists():
        raise UploadError(f"File not found for upload: {file_path}")

    file_size = file_path.stat().st_size
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    category = _media_category_for(mime_type)

    init_resp = _request_with_retries(
        session,
        "POST",
        UPLOAD_ENDPOINT,
        data={
            "command": "INIT",
            "total_bytes": str(file_size),
            "media_type": mime_type,
            "media_category": category,
        },
    )
    if init_resp.status_code >= 400:
        payload = _json_or_text(init_resp)
        raise UploadError(f"INIT failed ({init_resp.status_code}): {payload}")

    init_data = init_resp.json()
    media_id = str(init_data.get("media_id_string") or init_data.get("media_id"))
    if not media_id or media_id == "None":
        raise UploadError(f"INIT response missing media_id: {init_data}")

    with file_path.open("rb") as fh:
        segment = 0
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            append_resp = _request_with_retries(
                session,
                "POST",
                UPLOAD_ENDPOINT,
                data={
                    "command": "APPEND",
                    "media_id": media_id,
                    "segment_index": str(segment),
                },
                files={"media": ("blob", chunk)},
            )
            if append_resp.status_code >= 400:
                payload = _json_or_text(append_resp)
                raise UploadError(
                    f"APPEND failed at segment {segment} ({append_resp.status_code}): {payload}"
                )
            segment += 1

    finalize_resp = _request_with_retries(
        session,
        "POST",
        UPLOAD_ENDPOINT,
        data={"command": "FINALIZE", "media_id": media_id},
    )
    if finalize_resp.status_code >= 400:
        payload = _json_or_text(finalize_resp)
        raise UploadError(f"FINALIZE failed ({finalize_resp.status_code}): {payload}")

    finalize_data = finalize_resp.json()
    if finalize_data.get("processing_info"):
        _wait_for_media_processing(session, media_id)

    return media_id


def create_tweet_with_media(
    session: "requests.Session",
    media_ids: list[str],
    mention_username: str,
    user_text: str | None,
) -> str:
    # Build the caption: "User Text \n\n Credits belongs to @username"
    credit_line = f"\n\nCredits belongs to @{mention_username}" if mention_username != "unknown_user" else ""
    
    text = (user_text or "").strip()
    if not text:
        text = "Check this out!"
        
    text += credit_line
    
    # Twitter char limit check (simplified)
    if len(text) > 280:
        text = text[:277] + "..."

    payload = {
        "text": text,
        "media": {"media_ids": media_ids},
    }

    last_error: str | None = None
    for endpoint in CREATE_TWEET_ENDPOINTS:
        resp = _request_with_retries(
            session,
            "POST",
            endpoint,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
        )
        if resp.status_code >= 400:
            body = _json_or_text(resp)
            last_error = f"Create tweet failed on {endpoint} ({resp.status_code}): {body}"
            continue

        data = resp.json()
        tweet_id = (data.get("data") or {}).get("id")
        if not tweet_id:
            last_error = f"Tweet created but ID missing in response from {endpoint}: {data}"
            continue
        return str(tweet_id)

    raise UploadError(last_error or "Create tweet failed on all API endpoints.")


def upload_downloaded_media(
    files: Iterable[Path],
    username: str,
    user_text: str | None = None,
) -> str:
    files = [f for f in files if f.is_file()]
    if not files:
        raise UploadError("No files available to upload.")

    if len(files) > MAX_MEDIA_PER_TWEET:
        print(
            f"  [INFO] X allows up to {MAX_MEDIA_PER_TWEET} media items per tweet; "
            f"using first {MAX_MEDIA_PER_TWEET} files."
        )
        files = files[:MAX_MEDIA_PER_TWEET]

    oauth = _build_oauth()
    assert requests is not None  # checked in _build_oauth
    session = requests.Session()
    session.auth = oauth
    session.headers.update({"User-Agent": "x-downloader/2.0"})

    media_ids: list[str] = []
    for idx, path in enumerate(files, start=1):
        print(f"  [UPLOAD] ({idx}/{len(files)}) {path.name}")
        media_id = upload_media_chunked(session, path)
        media_ids.append(media_id)

    created_tweet_id = create_tweet_with_media(session, media_ids, username, user_text)
    return created_tweet_id


# ---------------------------------------------------------------------------
# Download a single tweet
# ---------------------------------------------------------------------------

def _handle_image_fallback(url: str, output_dir: Path, username: str) -> list[Path]:
    """Fallback to gallery-dl if yt-dlp cannot extract media."""
    if not HAS_GALLERY_DL:
        return []
    
    print("  >> yt-dlp found no media stream; trying gallery-dl fallback...")
    cmd = [
        "python", "-m", "gallery_dl",
        "--directory", str(output_dir),
        "--filename", f"{username}_{{num:03d}}.{{extension}}",
        "--range", "1-10",
        url
    ]
    result = subprocess.run(cmd, check=False)
    
    if result.returncode == 0 and any(output_dir.glob(f"{username}_*")):
        return list_downloaded_media(output_dir, username)
    return []


def download_tweet_media(
    url: str,
    base_output_dir: Path,
    audio_only: bool = False,
    skip_existing: bool = True,
) -> DownloadResult:
    """
    Download all media from a single tweet URL.
    Keeps existing workflow but stores files under:
        <base_output>/<tweet_id>/<tweet_id>_<index>.<ext>
    """
    if not is_valid_twitter_url(url):
        return DownloadResult(
            url=url,
            tweet_id="unknown",
            username="unknown_user",
            output_dir=base_output_dir,
            files=[],
            success=False,
            error="Invalid Twitter/X URL",
        )

    tweet_id = extract_tweet_id(url) or "unknown"
    username = extract_username(url)
    output_dir = build_output_dir(base_output_dir, username)
 
    print(f"\n{'-' * 60}")
    print(f"  Username  : {username}")
    print(f"  Tweet ID  : {tweet_id}")
    print(f"  URL       : {url}")
    print(f"  Save to   : {output_dir}")
    print(f"  Mode      : {'audio-only' if audio_only else 'best video+audio'}")
    print(f"{'-' * 60}")
 
    if skip_existing and file_already_exists(output_dir, username):
        existing = list_downloaded_media(output_dir, username)
        print(f"  [SKIP] Existing media found for user {username}.")
        return DownloadResult(
            url=url,
            tweet_id=tweet_id,
            username=username,
            output_dir=output_dir,
            files=existing,
            success=True,
        )

    ydl_opts = build_ydl_options(output_dir, username, audio_only=audio_only)
    before = set(p.name for p in list_downloaded_media(output_dir, username))

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info is None:
                return DownloadResult(
                    url=url,
                    tweet_id=tweet_id,
                    username=username,
                    output_dir=output_dir,
                    files=[],
                    success=False,
                    error="Could not extract media info (private/deleted/no media).",
                )

            entries = info.get("entries") or []
            media_count = len(entries) if entries else 1
            title = info.get("title") or info.get("description") or "(no title)"
            print(f"  Title     : {title[:90]}")
            print(f"  Media     : {media_count} item(s) detected")
            print()

            ydl.download([url])

    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc)
        lowered = msg.lower()
        if "private" in lowered or "login required" in lowered:
            err = "Tweet is private or requires login."
        elif "not found" in lowered or "404" in lowered:
            err = "Tweet not found (deleted or invalid)."
        elif "timeout" in lowered or "network" in lowered:
            err = "Network/download timeout while fetching media."
        else:
            err = f"yt-dlp error: {msg}"

        fallback_files = _handle_image_fallback(url, output_dir, username)
        if fallback_files:
            print("  [SUCCESS] Media downloaded via gallery-dl fallback.")
            return DownloadResult(
                url=url,
                tweet_id=tweet_id,
                username=username,
                output_dir=output_dir,
                files=fallback_files,
                success=True,
            )

        return DownloadResult(
            url=url,
            tweet_id=tweet_id,
            username=username,
            output_dir=output_dir,
            files=[],
            success=False,
            error=err,
        )

    except yt_dlp.utils.ExtractorError as exc:
        return DownloadResult(
            url=url,
            tweet_id=tweet_id,
            username=username,
            output_dir=output_dir,
            files=[],
            success=False,
            error=f"Extractor error: {exc}",
        )

    except OSError as exc:
        return DownloadResult(
            url=url,
            tweet_id=tweet_id,
            username=username,
            output_dir=output_dir,
            files=[],
            success=False,
            error=f"File system error: {exc}",
        )

    except KeyboardInterrupt:
        print("\n\n  [INTERRUPTED] Download cancelled by user.")
        sys.exit(130)

    after_files = list_downloaded_media(output_dir, username)
    new_files = [p for p in after_files if p.name not in before] or after_files
    if not new_files:
        return DownloadResult(
            url=url,
            tweet_id=tweet_id,
            username=username,
            output_dir=output_dir,
            files=[],
            success=False,
            error="No media files were saved for this tweet.",
        )

    print(f"\n  [SUCCESS] Downloaded {len(new_files)} file(s) to: {output_dir}\n")
    return DownloadResult(
        url=url,
        tweet_id=tweet_id,
        username=username,
        output_dir=output_dir,
        files=new_files,
        success=True,
    )


# ---------------------------------------------------------------------------
# Batch helpers
# ---------------------------------------------------------------------------

def load_urls_from_file(filepath: str) -> list[str]:
    path = Path(filepath)
    if not path.exists():
        print(f"[ERROR] Batch file not found: {filepath}")
        sys.exit(1)

    urls: list[str] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                urls.append(stripped)

    if not urls:
        print(f"[ERROR] No URLs found in '{filepath}'.")
        sys.exit(1)

    return urls


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="twitter_media_downloader",
        description=(
            "Download videos, images, GIFs and audio from Twitter/X posts "
            "using highest-quality extraction."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "-u",
        "--url",
        nargs="+",
        metavar="URL",
        help="One or more Twitter/X post URLs to download.",
    )
    parser.add_argument(
        "--batch",
        metavar="FILE",
        help="Path to a text file with one Twitter/X URL per line.",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="DIR",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Base output directory (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Extract and save audio only.",
    )
    parser.add_argument(
        "--no-skip",
        action="store_true",
        help="Re-download even if files already exist.",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Upload downloaded media and publish a new tweet.",
    )
    parser.add_argument(
        "--text",
        default="",
        help="Optional text to include when posting uploaded media.",
    )
    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    base_output_dir = Path(args.output)
    skip_existing = not args.no_skip

    urls: list[str] = []
    if args.batch:
        urls.extend(load_urls_from_file(args.batch))
    if args.url:
        urls.extend(args.url)

    interactive_mode = not args.batch and not args.url
    if not urls:
        print("=" * 60)
        print("  Twitter/X Media Downloader")
        print("=" * 60)
        print("  Enter one or more tweet URLs (press Enter twice when done):")
        print()
        while True:
            try:
                line = input("  URL: ").strip()
            except EOFError:
                break
            if not line:
                if urls:
                    break
                print("  (No URL entered - please paste a tweet URL.)")
                continue
            urls.append(line)

    if not urls:
        print("[ERROR] No URLs provided. Exiting.")
        sys.exit(1)

    # Optional prompt toggle for upload in interactive mode
    if interactive_mode:
        if not args.upload:
            try:
                choice = input("  Upload downloaded media to your account? [y/N]: ").strip().lower()
                if choice in {"y", "yes"}:
                    args.upload = True
            except EOFError:
                pass
        
        if args.upload:
            try:
                print("\n  Enter the caption for your post (press Enter for default):")
                args.text = input("  Caption: ").strip()
            except EOFError:
                pass

    # De-duplicate while preserving order
    seen: set[str] = set()
    unique_urls: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            unique_urls.append(u)

    total = len(unique_urls)
    successes = 0
    failures = 0
    uploads_ok = 0
    uploads_failed = 0

    print(f"\n{'=' * 60}")
    print(f"  Starting processing for {total} tweet(s)")
    print(f"  Output dir : {base_output_dir.resolve()}")
    print(f"  Download   : {'audio-only' if args.audio_only else FORMAT_BEST_VIDEO}")
    print(f"  Upload     : {'enabled' if args.upload else 'disabled'}")
    print(f"{'=' * 60}")

    for idx, url in enumerate(unique_urls, start=1):
        print(f"\n[{idx}/{total}]")
        result = download_tweet_media(
            url=url,
            base_output_dir=base_output_dir,
            audio_only=args.audio_only,
            skip_existing=skip_existing,
        )

        if not result.success:
            failures += 1
            print(f"  [ERROR] {result.error or 'Unknown error'}")
            continue

        successes += 1

        if args.upload:
            print("  [UPLOAD] Starting media upload...")
            try:
                new_tweet_id = upload_downloaded_media(
                    files=result.files,
                    username=result.username,
                    user_text=args.text,
                )
                uploads_ok += 1
                print(f"  [UPLOAD SUCCESS] Created tweet ID: {new_tweet_id}")
            except UploadError as exc:
                uploads_failed += 1
                print(f"  [UPLOAD ERROR] {exc}")
            except Exception as exc:
                uploads_failed += 1
                print(f"  [UPLOAD ERROR] Unexpected failure: {exc}")

    print(f"\n{'=' * 60}")
    print(f"  Download summary: {successes} succeeded | {failures} failed | {total} total")
    if args.upload:
        print(f"  Upload summary  : {uploads_ok} succeeded | {uploads_failed} failed")
    print(f"  Files saved to  : {base_output_dir.resolve()}")
    print(f"{'=' * 60}\n")

    exit_code = 0
    if failures > 0:
        exit_code = 1
    elif args.upload and uploads_failed > 0:
        exit_code = 1

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
