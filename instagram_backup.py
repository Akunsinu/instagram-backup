#!/usr/bin/env python3
"""
Instagram Media Backup Tool
A Python tool to backup photos, videos, stories, and reels from Instagram accounts.
Works with public accounts or accounts you follow (when authenticated).
"""

import json
import os
import re
import sys
import time
import hashlib
import argparse
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, List, Any, Generator
from urllib.parse import urlparse, urlencode
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


class InstagramAPI:
    """Instagram API client for fetching user media."""

    BASE_URL = "https://www.instagram.com"
    GRAPHQL_URL = f"{BASE_URL}/graphql/query/"
    API_URL = f"{BASE_URL}/api/v1"

    # GraphQL query hashes (these may need updating if Instagram changes them)
    QUERY_HASHES = {
        'user_posts': 'e769aa130647d2571c27c7b2004d6b60',
        'user_reels': '25dff4a61ca5d0e2abe57c59bca5cbdc',
        'user_tagged': 'be13233562af2d229b008d2571c00507',
        'user_info': 'c9100bf9110dd6361671f113dd02e7d6',
        'story_feed': 'd4d88dc1500312af6f937f7b804c68c3',
        'user_stories': '45246d3fe16ccc6577e0bd297a5db1ab',
        'highlights': 'd4d88dc1500312af6f937f7b804c68c3',
    }

    # Common headers to mimic browser
    DEFAULT_HEADERS = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': '*/*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate, br',
        'X-IG-App-ID': '936619743392459',
        'X-ASBD-ID': '129477',
        'X-IG-WWW-Claim': '0',
        'X-Requested-With': 'XMLHttpRequest',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin',
    }

    def __init__(self, session_id: Optional[str] = None, cookies_file: Optional[str] = None):
        """
        Initialize the Instagram API client.

        Args:
            session_id: Instagram sessionid cookie value
            cookies_file: Path to a JSON file containing cookies
        """
        self.session = self._create_session()
        self.user_id: Optional[str] = None
        self.csrf_token: Optional[str] = None
        self.authenticated = False

        if cookies_file:
            self._load_cookies_from_file(cookies_file)
        elif session_id:
            self._set_session_cookie(session_id)

        self._initialize_session()

    def _create_session(self) -> requests.Session:
        """Create a requests session with retry logic."""
        session = requests.Session()

        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"]
        )

        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(self.DEFAULT_HEADERS)

        return session

    def _set_session_cookie(self, session_id: str):
        """Set the session cookie for authentication."""
        self.session.cookies.set('sessionid', session_id, domain='.instagram.com')

    def _load_cookies_from_file(self, cookies_file: str):
        """Load cookies from a JSON file."""
        try:
            with open(cookies_file, 'r') as f:
                cookies = json.load(f)

            for cookie in cookies:
                if isinstance(cookie, dict):
                    name = cookie.get('name', cookie.get('Name'))
                    value = cookie.get('value', cookie.get('Value'))
                    domain = cookie.get('domain', cookie.get('Domain', '.instagram.com'))

                    if name and value:
                        self.session.cookies.set(name, value, domain=domain)

            logger.info(f"Loaded {len(cookies)} cookies from {cookies_file}")
        except Exception as e:
            logger.error(f"Failed to load cookies from file: {e}")
            raise

    def _initialize_session(self):
        """Initialize the session and extract CSRF token."""
        try:
            # First request to get initial cookies
            response = self.session.get(self.BASE_URL, timeout=30)
            response.raise_for_status()

            # Extract CSRF token
            csrf_token = self.session.cookies.get('csrftoken')
            if csrf_token:
                self.csrf_token = csrf_token
                self.session.headers['X-CSRFToken'] = csrf_token

            # Check if authenticated
            if 'sessionid' in self.session.cookies:
                self.authenticated = True
                self._get_current_user()
                logger.info(f"Authenticated as user ID: {self.user_id}")
            else:
                logger.info("Running in unauthenticated mode (public profiles only)")

        except Exception as e:
            logger.warning(f"Session initialization warning: {e}")

    def _get_current_user(self):
        """Get the current authenticated user's ID."""
        try:
            response = self.session.get(
                f"{self.API_URL}/accounts/current_user/",
                params={'edit': 'true'},
                timeout=30
            )
            if response.status_code == 200:
                data = response.json()
                self.user_id = str(data.get('user', {}).get('pk', ''))
        except Exception:
            pass

    def get_user_info(self, username: str) -> Optional[Dict[str, Any]]:
        """
        Get user information by username.

        Args:
            username: Instagram username

        Returns:
            User info dictionary or None
        """
        try:
            # Try the web profile info endpoint first
            response = self.session.get(
                f"{self.API_URL}/users/web_profile_info/",
                params={'username': username},
                timeout=30
            )

            if response.status_code == 200:
                data = response.json()
                return data.get('data', {}).get('user')

            # Fallback to scraping the profile page
            response = self.session.get(
                f"{self.BASE_URL}/{username}/",
                timeout=30
            )

            if response.status_code == 200:
                # Try to extract user data from the page
                match = re.search(r'"user":\s*({[^}]+?"id":\s*"(\d+)"[^}]*})', response.text)
                if match:
                    return {'id': match.group(2), 'username': username}

        except Exception as e:
            logger.error(f"Failed to get user info for {username}: {e}")

        return None

    def get_user_id(self, username: str) -> Optional[str]:
        """Get user ID from username."""
        user_info = self.get_user_info(username)
        if user_info:
            return user_info.get('id') or user_info.get('pk')
        return None

    def _graphql_query(self, query_hash: str, variables: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Execute a GraphQL query.

        Args:
            query_hash: The query hash identifier
            variables: Query variables

        Returns:
            Query result or None
        """
        try:
            params = {
                'query_hash': query_hash,
                'variables': json.dumps(variables)
            }

            response = self.session.get(
                self.GRAPHQL_URL,
                params=params,
                timeout=30
            )

            if response.status_code == 200:
                return response.json()
            elif response.status_code == 429:
                logger.warning("Rate limited. Waiting before retry...")
                time.sleep(60)
                return self._graphql_query(query_hash, variables)
            else:
                logger.error(f"GraphQL query failed with status {response.status_code}")

        except Exception as e:
            logger.error(f"GraphQL query error: {e}")

        return None

    def get_user_posts(self, user_id: str, count: int = 50, cursor: Optional[str] = None) -> Generator[Dict[str, Any], None, None]:
        """
        Get posts from a user's profile.

        Args:
            user_id: Instagram user ID
            count: Number of posts per request
            cursor: Pagination cursor

        Yields:
            Post data dictionaries
        """
        has_next = True

        while has_next:
            variables = {
                'id': user_id,
                'first': min(count, 50),
            }
            if cursor:
                variables['after'] = cursor

            result = self._graphql_query(self.QUERY_HASHES['user_posts'], variables)

            if not result:
                break

            try:
                user_data = result.get('data', {}).get('user', {})
                timeline = user_data.get('edge_owner_to_timeline_media', {})
                edges = timeline.get('edges', [])

                for edge in edges:
                    yield edge.get('node', {})

                page_info = timeline.get('page_info', {})
                has_next = page_info.get('has_next_page', False)
                cursor = page_info.get('end_cursor')

                if has_next:
                    time.sleep(2)  # Rate limiting

            except Exception as e:
                logger.error(f"Error parsing posts: {e}")
                break

    def get_user_reels(self, user_id: str, count: int = 50, cursor: Optional[str] = None) -> Generator[Dict[str, Any], None, None]:
        """
        Get reels from a user's profile.

        Args:
            user_id: Instagram user ID
            count: Number of reels per request
            cursor: Pagination cursor

        Yields:
            Reel data dictionaries
        """
        has_next = True

        while has_next:
            try:
                # Use the clips endpoint
                response = self.session.get(
                    f"{self.API_URL}/clips/user/",
                    params={
                        'target_user_id': user_id,
                        'page_size': min(count, 50),
                        'max_id': cursor or '',
                        'include_feed_video': 'true'
                    },
                    timeout=30
                )

                if response.status_code != 200:
                    break

                data = response.json()
                items = data.get('items', [])

                for item in items:
                    media = item.get('media', {})
                    if media:
                        yield media

                paging_info = data.get('paging_info', {})
                has_next = paging_info.get('more_available', False)
                cursor = paging_info.get('max_id')

                if has_next:
                    time.sleep(2)

            except Exception as e:
                logger.error(f"Error fetching reels: {e}")
                break

    def get_user_stories(self, user_id: str) -> List[Dict[str, Any]]:
        """
        Get stories from a user (requires authentication and following).

        Args:
            user_id: Instagram user ID

        Returns:
            List of story items
        """
        if not self.authenticated:
            logger.warning("Stories require authentication")
            return []

        try:
            response = self.session.get(
                f"{self.API_URL}/feed/user/{user_id}/story/",
                timeout=30
            )

            if response.status_code == 200:
                data = response.json()
                reel = data.get('reel', {})
                return reel.get('items', [])

        except Exception as e:
            logger.error(f"Error fetching stories: {e}")

        return []

    def get_highlights(self, user_id: str) -> List[Dict[str, Any]]:
        """
        Get highlight reels from a user's profile.

        Args:
            user_id: Instagram user ID

        Returns:
            List of highlight data
        """
        try:
            response = self.session.get(
                f"{self.API_URL}/highlights/{user_id}/highlights_tray/",
                timeout=30
            )

            if response.status_code == 200:
                data = response.json()
                return data.get('tray', [])

        except Exception as e:
            logger.error(f"Error fetching highlights: {e}")

        return []

    def get_highlight_items(self, highlight_id: str) -> List[Dict[str, Any]]:
        """
        Get items from a specific highlight.

        Args:
            highlight_id: Highlight ID

        Returns:
            List of highlight items
        """
        try:
            response = self.session.get(
                f"{self.API_URL}/feed/reels_media/",
                params={'reel_ids': f'highlight:{highlight_id}'},
                timeout=30
            )

            if response.status_code == 200:
                data = response.json()
                reels = data.get('reels', {})
                highlight_data = reels.get(f'highlight:{highlight_id}', {})
                return highlight_data.get('items', [])

        except Exception as e:
            logger.error(f"Error fetching highlight items: {e}")

        return []


class MediaExtractor:
    """Extract media URLs from Instagram post data."""

    @staticmethod
    def extract_media_urls(post: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Extract all media URLs from a post.

        Args:
            post: Post data dictionary

        Returns:
            List of media dictionaries with url, type, and metadata
        """
        media_list = []

        # Get post metadata
        post_id = post.get('id', post.get('pk', ''))
        shortcode = post.get('shortcode', post.get('code', ''))
        taken_at = post.get('taken_at_timestamp', post.get('taken_at', 0))
        caption = ''

        # Extract caption
        if 'edge_media_to_caption' in post:
            edges = post.get('edge_media_to_caption', {}).get('edges', [])
            if edges:
                caption = edges[0].get('node', {}).get('text', '')
        elif 'caption' in post:
            cap = post.get('caption', {})
            if isinstance(cap, dict):
                caption = cap.get('text', '')
            elif isinstance(cap, str):
                caption = cap

        metadata = {
            'post_id': post_id,
            'shortcode': shortcode,
            'taken_at': taken_at,
            'caption': caption[:200] if caption else ''
        }

        # Check if it's a carousel (multiple media)
        if post.get('__typename') == 'GraphSidecar' or 'edge_sidecar_to_children' in post:
            edges = post.get('edge_sidecar_to_children', {}).get('edges', [])
            for idx, edge in enumerate(edges):
                node = edge.get('node', {})
                media = MediaExtractor._extract_single_media(node, metadata, idx)
                if media:
                    media_list.append(media)

        # Check for carousel_media (API format)
        elif 'carousel_media' in post:
            for idx, item in enumerate(post.get('carousel_media', [])):
                media = MediaExtractor._extract_single_media(item, metadata, idx)
                if media:
                    media_list.append(media)

        # Single media post
        else:
            media = MediaExtractor._extract_single_media(post, metadata, 0)
            if media:
                media_list.append(media)

        return media_list

    @staticmethod
    def _extract_single_media(item: Dict[str, Any], metadata: Dict[str, Any], index: int) -> Optional[Dict[str, Any]]:
        """Extract media URL from a single media item."""
        media_type = item.get('__typename', item.get('media_type', ''))

        # Determine if video or image
        is_video = (
            media_type in ('GraphVideo', 'XDTGraphVideo') or
            item.get('is_video', False) or
            item.get('media_type') == 2
        )

        url = None
        thumbnail_url = None

        if is_video:
            # Try different video URL fields
            url = (
                item.get('video_url') or
                item.get('video_versions', [{}])[0].get('url') if item.get('video_versions') else None
            )
            # Get thumbnail
            thumbnail_url = (
                item.get('display_url') or
                item.get('thumbnail_src') or
                (item.get('image_versions2', {}).get('candidates', [{}])[0].get('url')
                 if item.get('image_versions2') else None)
            )
        else:
            # Image URL
            url = (
                item.get('display_url') or
                item.get('display_src') or
                (item.get('image_versions2', {}).get('candidates', [{}])[0].get('url')
                 if item.get('image_versions2') else None)
            )

        if not url:
            return None

        return {
            'url': url,
            'thumbnail_url': thumbnail_url,
            'type': 'video' if is_video else 'image',
            'index': index,
            **metadata
        }

    @staticmethod
    def extract_story_media(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Extract media from a story item."""
        item_id = item.get('id', item.get('pk', ''))
        taken_at = item.get('taken_at', 0)

        is_video = item.get('media_type') == 2 or item.get('is_video', False)

        url = None
        if is_video:
            video_versions = item.get('video_versions', [])
            if video_versions:
                url = video_versions[0].get('url')
        else:
            image_versions = item.get('image_versions2', {}).get('candidates', [])
            if image_versions:
                url = image_versions[0].get('url')

        if not url:
            return None

        return {
            'url': url,
            'type': 'video' if is_video else 'image',
            'item_id': item_id,
            'taken_at': taken_at
        }


class MediaDownloader:
    """Download and save media files."""

    def __init__(self, output_dir: str, session: requests.Session):
        """
        Initialize the downloader.

        Args:
            output_dir: Directory to save downloaded files
            session: Requests session to use for downloads
        """
        self.output_dir = Path(output_dir)
        self.session = session
        self.downloaded_files: set = set()
        self._load_download_history()

    def _load_download_history(self):
        """Load list of previously downloaded files."""
        history_file = self.output_dir / '.download_history.json'
        if history_file.exists():
            try:
                with open(history_file, 'r') as f:
                    self.downloaded_files = set(json.load(f))
                logger.info(f"Loaded {len(self.downloaded_files)} previously downloaded items")
            except Exception:
                pass

    def _save_download_history(self):
        """Save download history."""
        history_file = self.output_dir / '.download_history.json'
        try:
            with open(history_file, 'w') as f:
                json.dump(list(self.downloaded_files), f)
        except Exception:
            pass

    def _get_filename(self, media: Dict[str, Any], username: str) -> str:
        """Generate filename for media."""
        post_id = media.get('post_id', media.get('item_id', 'unknown'))
        index = media.get('index', 0)
        taken_at = media.get('taken_at', 0)
        media_type = media.get('type', 'image')

        # Format timestamp
        if taken_at:
            try:
                dt = datetime.fromtimestamp(taken_at)
                date_str = dt.strftime('%Y%m%d_%H%M%S')
            except Exception:
                date_str = 'unknown'
        else:
            date_str = 'unknown'

        # Determine extension
        ext = 'mp4' if media_type == 'video' else 'jpg'

        # Create filename
        if index > 0:
            filename = f"{username}_{date_str}_{post_id}_{index}.{ext}"
        else:
            filename = f"{username}_{date_str}_{post_id}.{ext}"

        return filename

    def download_media(self, media: Dict[str, Any], username: str,
                       subfolder: str = 'posts', skip_existing: bool = True) -> bool:
        """
        Download a single media file.

        Args:
            media: Media dictionary with url and metadata
            username: Username for folder organization
            subfolder: Subfolder name (posts, stories, reels, highlights)
            skip_existing: Skip if already downloaded

        Returns:
            True if downloaded successfully
        """
        url = media.get('url')
        if not url:
            return False

        # Check if already downloaded
        media_id = f"{media.get('post_id', media.get('item_id', ''))}_{media.get('index', 0)}"
        if skip_existing and media_id in self.downloaded_files:
            logger.debug(f"Skipping already downloaded: {media_id}")
            return False

        # Create directory structure
        save_dir = self.output_dir / username / subfolder
        save_dir.mkdir(parents=True, exist_ok=True)

        filename = self._get_filename(media, username)
        filepath = save_dir / filename

        # Skip if file exists
        if skip_existing and filepath.exists():
            self.downloaded_files.add(media_id)
            return False

        try:
            # Download the file
            response = self.session.get(url, stream=True, timeout=60)
            response.raise_for_status()

            # Write to file
            with open(filepath, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)

            self.downloaded_files.add(media_id)
            logger.info(f"Downloaded: {filename}")
            return True

        except Exception as e:
            logger.error(f"Failed to download {url}: {e}")
            return False

    def save_history(self):
        """Save the download history."""
        self._save_download_history()


class InstagramBackup:
    """Main class for Instagram media backup."""

    def __init__(self, output_dir: str = './instagram_backup',
                 session_id: Optional[str] = None,
                 cookies_file: Optional[str] = None):
        """
        Initialize the backup tool.

        Args:
            output_dir: Directory to save downloaded media
            session_id: Instagram sessionid cookie
            cookies_file: Path to cookies JSON file
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.api = InstagramAPI(session_id=session_id, cookies_file=cookies_file)
        self.downloader = MediaDownloader(str(self.output_dir), self.api.session)
        self.extractor = MediaExtractor()

        # Statistics
        self.stats = {
            'posts_found': 0,
            'media_found': 0,
            'downloaded': 0,
            'skipped': 0,
            'failed': 0
        }

    def backup_user(self, username: str,
                    include_posts: bool = True,
                    include_reels: bool = True,
                    include_stories: bool = True,
                    include_highlights: bool = True,
                    max_posts: Optional[int] = None,
                    skip_existing: bool = True,
                    delay: float = 2.0):
        """
        Backup all media from a user's profile.

        Args:
            username: Instagram username to backup
            include_posts: Download regular posts
            include_reels: Download reels
            include_stories: Download stories (requires auth + following)
            include_highlights: Download highlights
            max_posts: Maximum number of posts to download
            skip_existing: Skip already downloaded media
            delay: Delay between downloads in seconds
        """
        logger.info(f"Starting backup for @{username}")

        # Get user info
        user_info = self.api.get_user_info(username)
        if not user_info:
            logger.error(f"Could not find user: {username}")
            return

        user_id = user_info.get('id') or user_info.get('pk')
        if not user_id:
            logger.error(f"Could not get user ID for: {username}")
            return

        logger.info(f"Found user: @{username} (ID: {user_id})")

        # Save user info
        self._save_user_info(username, user_info)

        # Download posts
        if include_posts:
            self._backup_posts(username, user_id, max_posts, skip_existing, delay)

        # Download reels
        if include_reels:
            self._backup_reels(username, user_id, max_posts, skip_existing, delay)

        # Download stories
        if include_stories:
            self._backup_stories(username, user_id, skip_existing, delay)

        # Download highlights
        if include_highlights:
            self._backup_highlights(username, user_id, skip_existing, delay)

        # Save download history
        self.downloader.save_history()

        # Print statistics
        self._print_stats(username)

    def _save_user_info(self, username: str, user_info: Dict[str, Any]):
        """Save user info to JSON file."""
        user_dir = self.output_dir / username
        user_dir.mkdir(parents=True, exist_ok=True)

        info_file = user_dir / 'user_info.json'
        with open(info_file, 'w') as f:
            json.dump(user_info, f, indent=2, default=str)

    def _backup_posts(self, username: str, user_id: str,
                      max_posts: Optional[int], skip_existing: bool, delay: float):
        """Backup regular posts."""
        logger.info(f"Fetching posts for @{username}...")

        count = 0
        for post in self.api.get_user_posts(user_id):
            self.stats['posts_found'] += 1

            media_list = self.extractor.extract_media_urls(post)
            for media in media_list:
                self.stats['media_found'] += 1

                if self.downloader.download_media(media, username, 'posts', skip_existing):
                    self.stats['downloaded'] += 1
                else:
                    self.stats['skipped'] += 1

                time.sleep(delay)

            count += 1
            if max_posts and count >= max_posts:
                break

        logger.info(f"Processed {count} posts")

    def _backup_reels(self, username: str, user_id: str,
                      max_reels: Optional[int], skip_existing: bool, delay: float):
        """Backup reels."""
        logger.info(f"Fetching reels for @{username}...")

        count = 0
        for reel in self.api.get_user_reels(user_id):
            media_list = self.extractor.extract_media_urls(reel)
            for media in media_list:
                self.stats['media_found'] += 1

                if self.downloader.download_media(media, username, 'reels', skip_existing):
                    self.stats['downloaded'] += 1
                else:
                    self.stats['skipped'] += 1

                time.sleep(delay)

            count += 1
            if max_reels and count >= max_reels:
                break

        logger.info(f"Processed {count} reels")

    def _backup_stories(self, username: str, user_id: str,
                        skip_existing: bool, delay: float):
        """Backup stories."""
        if not self.api.authenticated:
            logger.warning("Skipping stories (requires authentication)")
            return

        logger.info(f"Fetching stories for @{username}...")

        stories = self.api.get_user_stories(user_id)
        logger.info(f"Found {len(stories)} story items")

        for item in stories:
            media = self.extractor.extract_story_media(item)
            if media:
                self.stats['media_found'] += 1

                if self.downloader.download_media(media, username, 'stories', skip_existing):
                    self.stats['downloaded'] += 1
                else:
                    self.stats['skipped'] += 1

                time.sleep(delay)

    def _backup_highlights(self, username: str, user_id: str,
                           skip_existing: bool, delay: float):
        """Backup highlights."""
        logger.info(f"Fetching highlights for @{username}...")

        highlights = self.api.get_highlights(user_id)
        logger.info(f"Found {len(highlights)} highlight reels")

        for highlight in highlights:
            highlight_id = highlight.get('id', '').replace('highlight:', '')
            highlight_title = highlight.get('title', 'untitled')

            if not highlight_id:
                continue

            items = self.api.get_highlight_items(highlight_id)

            for item in items:
                media = self.extractor.extract_story_media(item)
                if media:
                    self.stats['media_found'] += 1

                    # Use highlight title as subfolder
                    safe_title = re.sub(r'[^\w\-_]', '_', highlight_title)
                    subfolder = f'highlights/{safe_title}'

                    if self.downloader.download_media(media, username, subfolder, skip_existing):
                        self.stats['downloaded'] += 1
                    else:
                        self.stats['skipped'] += 1

                    time.sleep(delay)

    def _print_stats(self, username: str):
        """Print backup statistics."""
        logger.info("=" * 50)
        logger.info(f"Backup complete for @{username}")
        logger.info(f"  Posts found: {self.stats['posts_found']}")
        logger.info(f"  Media items found: {self.stats['media_found']}")
        logger.info(f"  Downloaded: {self.stats['downloaded']}")
        logger.info(f"  Skipped (existing): {self.stats['skipped']}")
        logger.info(f"  Failed: {self.stats['failed']}")
        logger.info(f"  Output directory: {self.output_dir / username}")
        logger.info("=" * 50)


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Instagram Media Backup Tool',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Backup public profile
  python instagram_backup.py natgeo

  # Backup with authentication (for private/followed accounts)
  python instagram_backup.py username --session-id YOUR_SESSION_ID

  # Using cookies file exported from browser
  python instagram_backup.py username --cookies cookies.json

  # Backup only posts and reels (skip stories/highlights)
  python instagram_backup.py username --no-stories --no-highlights

  # Limit to 100 posts
  python instagram_backup.py username --max-posts 100

To get your session ID:
  1. Log into Instagram in your browser
  2. Open Developer Tools (F12)
  3. Go to Application > Cookies > instagram.com
  4. Find 'sessionid' and copy its value
        """
    )

    parser.add_argument('username', help='Instagram username to backup')
    parser.add_argument('-o', '--output', default='./instagram_backup',
                        help='Output directory (default: ./instagram_backup)')
    parser.add_argument('--session-id', help='Instagram session ID cookie')
    parser.add_argument('--cookies', help='Path to cookies JSON file')
    parser.add_argument('--no-posts', action='store_true',
                        help='Skip downloading posts')
    parser.add_argument('--no-reels', action='store_true',
                        help='Skip downloading reels')
    parser.add_argument('--no-stories', action='store_true',
                        help='Skip downloading stories')
    parser.add_argument('--no-highlights', action='store_true',
                        help='Skip downloading highlights')
    parser.add_argument('--max-posts', type=int,
                        help='Maximum number of posts to download')
    parser.add_argument('--delay', type=float, default=2.0,
                        help='Delay between downloads in seconds (default: 2.0)')
    parser.add_argument('--no-skip-existing', action='store_true',
                        help='Re-download existing files')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Enable verbose logging')

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    try:
        backup = InstagramBackup(
            output_dir=args.output,
            session_id=args.session_id,
            cookies_file=args.cookies
        )

        backup.backup_user(
            username=args.username,
            include_posts=not args.no_posts,
            include_reels=not args.no_reels,
            include_stories=not args.no_stories,
            include_highlights=not args.no_highlights,
            max_posts=args.max_posts,
            skip_existing=not args.no_skip_existing,
            delay=args.delay
        )

    except KeyboardInterrupt:
        logger.info("\nBackup interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Backup failed: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
