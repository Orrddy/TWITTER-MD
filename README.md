# TWITTER-MD

**TWITTER-MD** is a fast, resilient X/Twitter media downloader and auto-curator built in Python. 

It allows you to batch download videos, images, and galleries from X (Twitter) using `yt-dlp` and `gallery-dl`, and features an optional built-in capability to automatically repost that media to your own account via the official Twitter API.

## Features
- **Reliable Extraction**: Uses `yt-dlp` as the primary engine for high-quality video extraction.
- **Gallery Fallback**: Intelligently switches to `gallery-dl` for image-only posts or carousels.
- **Clean Organization**: Automatically organizes downloaded media into `twitter_downloads/<username>` folders.
- **Auto-Post (Optional)**: Automatically upload and tweet the downloaded media to your own account with a custom caption and automatic credit to the original author.
- **Video Trimming**: Trim videos before downloading by specifying start and end times (HH:MM:SS or seconds).
- **Interactive Mode**: Easy to use interactive CLI prompt for single links.

## Prerequisites
- **Python 3.10+**
- **FFmpeg**: Required for merging video and audio streams. Ensure FFmpeg is installed and added to your system PATH.

## Installation

1. Clone the repository:
   ```bash
   git clone https://github.com/Orrddy/TWITTER-MD.git
   cd TWITTER-MD
   ```

2. Install the required Python packages:
   ```bash
   pip install yt-dlp gallery-dl requests requests-oauthlib
   ```

## Usage

### Basic Downloading
Run the script to start the interactive prompt:
```bash
python x_down.py
```

### Auto-Posting (Upload)
To use the upload feature, you must have a Twitter Developer account and provide your API keys. 

Set the following Environment Variables before running the script:
- `X_API_KEY`
- `X_API_SECRET`
- `X_ACCESS_TOKEN`
- `X_ACCESS_TOKEN_SECRET`

Then, run the script with the `--upload` flag, or use the interactive prompt when asked if you'd like to upload the downloaded media.

```bash
python x_down.py -u "https://x.com/username/status/123456789" --upload
```

*Note: Auto-posting requires your Developer account to be subscribed to the "Free" tier (which grants 1,500 monthly tweets).*
