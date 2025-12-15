# Instagram Media Backup Tool

A Python tool to backup photos, videos, stories, reels, and highlights from Instagram accounts.

## Features

- Download posts (photos and videos, including carousels)
- Download reels
- Download stories (requires authentication)
- Download highlights
- Skip already downloaded files
- Resume interrupted downloads
- Rate limiting to avoid blocks
- Support for public profiles and followed accounts
- **Full GUI application** with modern dark theme

## Installation

```bash
pip install -r requirements.txt
```

## Usage

### GUI Application (Recommended)

Launch the graphical interface:

```bash
python instagram_backup_gui.py
```

![GUI Screenshot](screenshot.png)

The GUI provides:
- Easy authentication setup (session ID or cookies file)
- Checkboxes to select content types (posts, reels, stories, highlights)
- Progress tracking with activity log
- Dark/Light theme support
- Stop button to cancel downloads
- Quick access to output folder

### Command Line - Basic usage (public profiles)

```bash
python instagram_backup.py natgeo
```

### With authentication (for followed/private accounts)

To backup accounts you follow or access stories, you need to provide your Instagram session:

1. Log into Instagram in your browser
2. Open Developer Tools (F12)
3. Go to Application > Cookies > instagram.com
4. Find `sessionid` and copy its value

```bash
python instagram_backup.py username --session-id YOUR_SESSION_ID
```

### Using exported cookies file

You can export cookies from your browser using extensions like "EditThisCookie" and save as JSON:

```bash
python instagram_backup.py username --cookies cookies.json
```

### Options

```
usage: instagram_backup.py [-h] [-o OUTPUT] [--session-id SESSION_ID]
                           [--cookies COOKIES] [--no-posts] [--no-reels]
                           [--no-stories] [--no-highlights] [--max-posts MAX_POSTS]
                           [--delay DELAY] [--no-skip-existing] [-v]
                           username

Options:
  -o, --output          Output directory (default: ./instagram_backup)
  --session-id          Instagram session ID cookie
  --cookies             Path to cookies JSON file
  --no-posts            Skip downloading posts
  --no-reels            Skip downloading reels
  --no-stories          Skip downloading stories
  --no-highlights       Skip downloading highlights
  --max-posts           Maximum number of posts to download
  --delay               Delay between downloads in seconds (default: 2.0)
  --no-skip-existing    Re-download existing files
  -v, --verbose         Enable verbose logging
```

### Examples

```bash
# Backup only posts
python instagram_backup.py natgeo --no-reels --no-stories --no-highlights

# Backup with 100 post limit
python instagram_backup.py natgeo --max-posts 100

# Custom output directory
python instagram_backup.py natgeo -o ~/Pictures/instagram_backup

# Slower downloads to avoid rate limits
python instagram_backup.py natgeo --delay 5.0
```

## Output Structure

```
instagram_backup/
└── username/
    ├── user_info.json
    ├── posts/
    │   ├── username_20240101_123456_postid.jpg
    │   └── username_20240101_123456_postid.mp4
    ├── reels/
    │   └── username_20240102_234567_reelid.mp4
    ├── stories/
    │   └── username_20240103_345678_storyid.jpg
    └── highlights/
        └── highlight_name/
            └── username_20240104_456789_itemid.jpg
```

## Notes

- Instagram may rate limit or block requests if you download too quickly. Use the `--delay` option to slow down.
- Stories require authentication and you must follow the account.
- GraphQL query hashes may change if Instagram updates their API - the tool may need updates.
- For personal backup purposes only. Respect copyright and Instagram's Terms of Service.
