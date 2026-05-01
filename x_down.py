#!/usr/bin/env python3
"""
Twitter/X Media Downloader
===========================
Downloads videos, images, GIFs, and audio from Twitter/X post URLs
using yt-dlp for reliable, high-quality media extraction.

Setup:
    pip install yt-dlp requests

Usage:
    # Single URL (interactive prompt):
    python twitter_media_downloader.py

    # Single URL (command-line argument):
    python twitter_media_downloader.py -u "https://x.com/user/status/123456789"

    # Multiple URLs:
    python twitter_media_downloader.py -u "https://x.com/..." "https://x.com/..."

    # Custom output directory:
    python twitter_media_downloader.py -u "https://x.com/..." -o ./my_downloads

    # Audio-only mode:
    python twitter_media_downloader.py -u "https://x.com/..." --audio-only

    # Batch download from a text file (one URL per line):
    python twitter_media_downloader.py --batch urls.txt
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Dependency check — give a clean error before anything else fails
# ---------------------------------------------------------------------------
try:
    import yt_dlp
except ImportError:
    print("[ERROR] yt-dlp is not installed.")
    print("        Run:  pip install yt-dlp")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Supported Twitter/X domains
TWITTER_DOMAINS = {"twitter.com", "x.com", "www.twitter.com", "www.x.com"}

# yt-dlp format string that prefers the absolute best quality (video + audio
# merged), falls back gracefully if a combined stream is not available.
FORMAT_BEST_VIDEO = "bestvideo+bestaudio/best"
FORMAT_AUDIO_ONLY = "bestaudio/best"

# Default base output directory
DEFAULT_OUTPUT_DIR = Path("./twitter_downloads")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_time_to_seconds(time_str: str | None) -> float | None:
    """
    Convert HH:MM:SS, MM:SS, or SS string to a float of total seconds.
    Returns None if time_str is None or empty.
    """
    if not time_str:
        return None
    
    try:
        # Handle 'inf' or already float-like strings
        if time_str.lower() == "inf":
            return float("inf")
        
        parts = time_str.split(':')
        if len(parts) == 1:
            return float(parts[0])
        elif len(parts) == 2:
            # MM:SS
            return int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            # HH:MM:SS
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        else:
            return float(time_str)
    except (ValueError, TypeError):
        return None


def extract_tweet_id(url: str) -> str | None:
    """
    Pull the numeric tweet/status ID out of a Twitter/X URL.

    Supports formats:
        https://twitter.com/user/status/123456789
        https://x.com/user/status/123456789
        https://twitter.com/i/web/status/123456789
    """
    match = re.search(r"/status(?:es)?/(\d+)", url)
    return match.group(1) if match else None


def is_valid_twitter_url(url: str) -> bool:
    """Return True if the URL looks like a valid Twitter/X post link."""
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme in {"http", "https"}
            and parsed.netloc.lower() in TWITTER_DOMAINS
            and bool(extract_tweet_id(url))
        )
    except Exception:
        return False


def extract_username(url: str) -> str:
    """Extract the username from a Twitter/X URL."""
    match = re.search(r"(?:twitter\.com|x\.com)/([^/]+)/status/", url)
    return match.group(1) if match else "unknown"


def build_output_dir(base_dir: Path, username: str) -> Path:
    """
    Construct (and create) the folder that will hold a user's media.
    Structure:  <base_dir>/<username>/
    """
    folder = base_dir / username
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def file_already_exists(directory: Path, tweet_id: str) -> bool:
    """
    Return True when at least one file for this tweet already exists in
    the target directory (used for skip-if-present logic).
    """
    return any(directory.glob(f"{tweet_id}_*"))


def download_with_gallery_dl(url: str, output_dir: Path) -> bool:
    """
    Fallback to gallery-dl for image posts or carousels.
    Uses 'python -m gallery_dl' which is the most reliable way to run it.
    NOTE: gallery-dl may return exit code 1 even on success due to warning messages,
    so we count files in the output directory to verify success.
    """
    try:
        # Count existing files before download
        before = set(output_dir.glob("*")) if output_dir.exists() else set()

        cmd = [
            sys.executable,
            "-m", "gallery_dl",
            "--directory", str(output_dir),
            "--path-format", "{filename}.{extension}",
            url
        ]
        subprocess.run(cmd, capture_output=True, text=True)

        # Count files after download — success if new files appeared
        after = set(output_dir.glob("*")) if output_dir.exists() else set()
        new_files = after - before
        if new_files:
            for f in sorted(new_files):
                print(f"  ✔  Saved: {f.name}")
            return True
        return False
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Core download logic
# ---------------------------------------------------------------------------

def build_ydl_options(
    output_dir: Path,
    tweet_id: str,
    audio_only: bool = False,
    start_time: float | None = None,
    end_time: float | None = None,
) -> dict:
    """
    Build the yt-dlp options dictionary.

    Key choices:
    - format            → bestvideo+bestaudio/best  (or bestaudio for audio-only)
    - outtmpl           → <tweet_id>_%(autonumber)s.%(ext)s  (handles multi-media tweets)
    - merge_output_format → mp4  (ensures video+audio streams are merged into mp4)
    - noplaylist        → only the single tweet, never a playlist
    - writethumbnail    → False  (keeps output clean; set to True if you want thumbnails)
    - progress_hooks    → prints a clean progress line to stdout
    """
    fmt = FORMAT_AUDIO_ONLY if audio_only else FORMAT_BEST_VIDEO

    # Output template: tweet_<id>_001.mp4, tweet_<id>_002.jpg, etc.
    outtmpl = str(output_dir / f"{tweet_id}_%(autonumber)03d.%(ext)s")

    ydl_opts = {
        "format": fmt,
        "outtmpl": outtmpl,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "writethumbnail": False,
        "quiet": False,
        "no_warnings": False,
        "ffmpeg_location": os.environ.get("FFMPEG_PATH"),
        # Retries — helps with transient network hiccups
        "retries": 5,
        "fragment_retries": 5,
        # Progress display
        "progress_hooks": [_progress_hook],
        # Postprocessors: merge video+audio when separate streams are fetched
        "postprocessors": [
            {
                "key": "FFmpegVideoConvertor",
                "preferedformat": "mp4",
            }
        ],
    }

    # For audio-only, convert to mp3 automatically
    if audio_only:
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        ]

    # Trimming logic
    if start_time is not None or end_time is not None:
        s = start_time if start_time is not None else 0
        e = end_time if end_time is not None else "inf"
        
        # Use postprocessor_args to ensure ffmpeg handles the trim during/after download
        # This is often more reliable than download_sections for some formats
        ydl_opts["postprocessor_args"] = {
            "ffmpeg": ["-ss", str(s), "-to", str(e)]
        }
        
        # Still keep download_sections as a hint for yt-dlp
        ydl_opts["download_sections"] = [{
            "start_time": s,
            "end_time": e if e != "inf" else None,
            "title": "trimmed"
        }]
        ydl_opts["force_keyframes_at_cuts"] = True

    return ydl_opts


# -- Progress hook ----------------------------------------------------------

_last_filename: str = ""  # module-level state so the hook can detect file changes


def _progress_hook(d: dict) -> None:
    """
    yt-dlp calls this function repeatedly during a download.
    We print a concise, single-line progress indicator.
    """
    global _last_filename

    status = d.get("status")

    if status == "downloading":
        filename = Path(d.get("filename", "unknown")).name

        # Print a separator when a new file starts
        if filename != _last_filename:
            print(f"\n  ↓  Downloading: {filename}")
            _last_filename = filename

        downloaded = d.get("downloaded_bytes", 0)
        total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
        speed = d.get("speed") or 0
        eta = d.get("eta") or 0

        # Build a simple progress bar (40 chars wide)
        if total > 0:
            pct = downloaded / total
            filled = int(40 * pct)
            bar = "█" * filled + "░" * (40 - filled)
            size_mb = total / 1_048_576
            dl_mb = downloaded / 1_048_576
            spd_kb = speed / 1_024 if speed else 0
            print(
                f"\r  [{bar}] {dl_mb:.1f}/{size_mb:.1f} MB "
                f"@ {spd_kb:.0f} KB/s  ETA {eta}s   ",
                end="",
                flush=True,
            )
        else:
            dl_mb = downloaded / 1_048_576
            print(f"\r  Downloaded {dl_mb:.1f} MB ...", end="", flush=True)

    elif status == "finished":
        filename = Path(d.get("filename", "unknown")).name
        print(f"\r  ✔  Saved: {filename}" + " " * 30)  # clear leftover bar chars

    elif status == "error":
        print(f"\r  ✘  Error while downloading.                    ")


# ---------------------------------------------------------------------------
# Download a single tweet
# ---------------------------------------------------------------------------

def download_tweet_media(
    url: str,
    base_output_dir: Path,
    audio_only: bool = False,
    skip_existing: bool = True,
    start_time: float | None = None,
    end_time: float | None = None,
) -> bool:
    """
    Download all media from a single tweet URL.

    Returns True on success, False on any recoverable failure.
    """
    # ── Validate URL ────────────────────────────────────────────────────────
    if not is_valid_twitter_url(url):
        print(f"\n[ERROR] Not a valid Twitter/X post URL: {url}")
        print(
            "        Expected format:  "
            "https://twitter.com/<user>/status/<tweet_id>"
        )
        return False

    tweet_id = extract_tweet_id(url)  # guaranteed non-None after validation
    username = extract_username(url)
    output_dir = build_output_dir(base_output_dir, username)

    print(f"\n{'─' * 60}")
    print(f"  User      : @{username}")
    print(f"  Tweet ID  : {tweet_id}")
    print(f"  URL       : {url}")
    print(f"  Save to   : {output_dir}")
    print(f"  Mode      : {'audio-only' if audio_only else 'best video+audio'}")
    if start_time is not None or end_time is not None:
        s_display = f"{start_time}s" if start_time is not None else "0s"
        e_display = f"{end_time}s" if end_time is not None else "end"
        print(f"  Trim      : {s_display} to {e_display}")
    print(f"{'─' * 60}")

    # ── Skip if already downloaded ──────────────────────────────────────────
    if skip_existing and file_already_exists(output_dir, tweet_id):
        print(f"  ⏭  Files for tweet {tweet_id} already exist — skipping.")
        return True

    # ── Run yt-dlp ──────────────────────────────────────────────────────────
    ydl_opts = build_ydl_options(
        output_dir, 
        tweet_id, 
        audio_only=audio_only,
        start_time=start_time,
        end_time=end_time
    )

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

            if info is None:
                print("  [ERROR] Could not extract media info. "
                      "The tweet may be private, deleted, or contain no media.")
                return False

            # Show a brief summary before downloading
            title = info.get("title") or info.get("description") or "(no title)"
            n_entries = len(info.get("entries", [])) or 1
            print(f"  Title     : {title[:80]}")
            print(f"  Media     : {n_entries} item(s) found")
            print()

            # Now actually download
            ydl.download([url])

    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc)
        if "no video" in msg.lower() or "no media" in msg.lower():
            # Try gallery-dl fallback
            if download_with_gallery_dl(url, output_dir):
                print(f"  ✅  Done! Images saved via gallery-dl.")
                return True
            print(f"\n  [ERROR] No downloadable media found in this tweet.")
            print(f"  [TIP] If this is an image post, try installing gallery-dl:")
            print(f"        pip install gallery-dl")
        elif "private" in msg.lower():
            print(f"\n  [ERROR] This tweet is private or requires login.")
        elif "not found" in msg.lower() or "404" in msg:
            print(f"\n  [ERROR] Tweet not found (deleted or invalid URL).")
        else:
            print(f"\n  [ERROR] Download failed: {msg}")
        return False

    except yt_dlp.utils.ExtractorError as exc:
        print(f"\n  [ERROR] Extractor error: {exc}")
        return False

    except KeyboardInterrupt:
        print("\n\n  [INTERRUPTED] Download cancelled by user.")
        sys.exit(0)

    except OSError as exc:
        print(f"\n  [ERROR] File system error: {exc}")
        return False

    print(f"\n  ✅  Done! Files saved to: {output_dir}\n")
    return True


# ---------------------------------------------------------------------------
# Batch processing
# ---------------------------------------------------------------------------

def load_urls_from_file(filepath: str) -> list[str]:
    """
    Read tweet URLs from a plain-text file (one URL per line).
    Lines starting with '#' and blank lines are ignored.
    """
    path = Path(filepath)
    if not path.exists():
        print(f"[ERROR] Batch file not found: {filepath}")
        sys.exit(1)

    urls = []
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
            "at the highest available quality."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "-u", "--url",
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
        "-o", "--output",
        metavar="DIR",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Base output directory (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Extract and save audio only (as MP3 at 320 kbps).",
    )
    parser.add_argument(
        "--no-skip",
        action="store_true",
        help="Re-download even if files already exist.",
    )
    parser.add_argument(
        "--start",
        metavar="TIME",
        help="Start time for trimming (e.g. 00:00:10 or 10).",
    )
    parser.add_argument(
        "--end",
        metavar="TIME",
        help="End time for trimming (e.g. 00:00:20 or 20).",
    )
    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    base_output_dir = Path(args.output)
    skip_existing = not args.no_skip

    # ── Collect URLs ─────────────────────────────────────────────────────────
    # We'll store tasks as (url, start_time, end_time)
    tasks: list[tuple[str, float | None, float | None]] = []

    # Get global trim from CLI if provided
    cli_start = parse_time_to_seconds(args.start)
    cli_end = parse_time_to_seconds(args.end)

    if args.batch:
        for u in load_urls_from_file(args.batch):
            tasks.append((u, cli_start, cli_end))

    if args.url:
        for u in args.url:
            tasks.append((u, cli_start, cli_end))

    # ── Interactive mode — prompt the user if no URLs were provided ──────────
    if not tasks:
        print("=" * 60)
        print("  Twitter/X Media Downloader")
        print("=" * 60)
        print("  Enter tweet URLs one by one.")
        print("  Press Enter twice when done.")
        print()
        while True:
            try:
                line = input("  URL: ").strip()
            except EOFError:
                break
            if not line:
                if tasks:
                    break
                print("  (No URL entered — please paste a tweet URL.)")
                continue
            
            # Check for inline trim: "url 00:10-00:20"
            parts = line.split()
            url = parts[0]
            start, end = None, None
            
            if len(parts) > 1:
                trim_part = parts[1]
                if '-' in trim_part:
                    try:
                        t_start, t_end = trim_part.split('-', 1)
                        start = parse_time_to_seconds(t_start)
                        end = parse_time_to_seconds(t_end)
                    except ValueError:
                        pass
            
            # If no inline trim, ask explicitly
            if start is None and end is None:
                do_trim = input("    Trim this video? (y/N): ").strip().lower()
                if do_trim.startswith('y'):
                    t_start = input("    Start time (e.g. 00:00): ").strip()
                    t_end = input("    End time (e.g. 00:10): ").strip()
                    start = parse_time_to_seconds(t_start)
                    end = parse_time_to_seconds(t_end)
            
            tasks.append((url, start, end))

    if not tasks:
        print("[ERROR] No URLs provided. Exiting.")
        sys.exit(1)

    # ── Remove duplicates while preserving order ─────────────────────────────
    seen: set[str] = set()
    unique_tasks: list[tuple[str, float | None, float | None]] = []
    for t in tasks:
        url = t[0]
        if url not in seen:
            seen.add(url)
            unique_tasks.append(t)

    # ── Download ──────────────────────────────────────────────────────────────
    total = len(unique_tasks)
    successes = 0
    failures = 0

    print(f"\n{'=' * 60}")
    print(f"  Starting download of {total} tweet(s)")
    print(f"  Output dir : {base_output_dir.resolve()}")
    print(f"{'=' * 60}")

    for idx, (url, start, end) in enumerate(unique_tasks, start=1):
        print(f"\n[{idx}/{total}]", end="")
        ok = download_tweet_media(
            url,
            base_output_dir=base_output_dir,
            audio_only=args.audio_only,
            skip_existing=skip_existing,
            start_time=start,
            end_time=end,
        )
        if ok:
            successes += 1
        else:
            failures += 1

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{'=' * 60}")
    print(f"  Summary: {successes} succeeded  |  {failures} failed  |  {total} total")
    print(f"  Files saved to: {base_output_dir.resolve()}")
    print(f"{'=' * 60}\n")

    sys.exit(0 if failures == 0 else 1)


if __name__ == "__main__":
    main()
