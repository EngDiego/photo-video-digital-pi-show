"""Parse photo and video items from a public Google Photos shared album.

Why this exists
---------------
Since 31 March 2025 the Google Photos Library API only returns media
created by the requesting app itself; the readonly/sharing scopes were
removed, so shared albums are no longer reachable through the official
API. The Picker API requires manual selection and its URLs expire in
60 minutes, which does not fit an unattended photo frame.

Current Raspberry Pi photo-frame projects therefore use the public
shared-album link (``https://photos.app.goo.gl/...``). That page embeds
``lh3.googleusercontent.com`` image URLs, which this module extracts.
This is not an official API: the page format can change without notice.
Only use it with albums the owner intentionally shared by link.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import requests

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux armv7l) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# lh3 URLs embedded in the page, possibly with escaped slashes (\/) and
# unicode escapes (\u003d for "=") inside JSON blobs.
_URL_RE = re.compile(
    r"https:(?:\\?/){2}lh3\.googleusercontent\.com(?:\\?/)[^\s\"'\\<>]+"
)
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE_RE = re.compile(
    r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)

# Path prefixes that are not album photos: user avatars (/a/, /a-/),
# and other profile imagery (ogw).
_NON_PHOTO_MARKERS = ("/a/", "/a-/", "ogw")


def _clean(raw: str) -> str:
    url = raw.replace("\\/", "/").replace("\\u003d", "=").replace("\\u0026", "&")
    return html_lib.unescape(url)


def base_id(url: str) -> str:
    """Stable identity of a photo: URL without the =w... size suffix."""
    return url.split("=", 1)[0]


def display_url(url: str, width: int = 1920, height: int = 1080) -> str:
    """Ask Google's image CDN for a display-sized rendition.

    ``=w1920-h1080`` fits inside the box preserving aspect ratio.
    For a video item this returns its poster/thumbnail image.
    """
    return f"{base_id(url)}=w{width}-h{height}"


# Video renditions served from the same lh3 base URL as the poster:
#   =m18  ~360p MP4, HTTP range supported (progressive streaming)
#   =m22  ~720p MP4, HTTP range supported (progressive streaming)
#   =dv   full-quality download rendition (attachment; no range on the
#         album CDN, so players may buffer much more before starting)
# Verified by HEAD/range probes against a shared album on 2026-12-22:
# =m18/=m22 answered 206 to a 1-byte range request, =dv answered 200
# video/mp4 with Content-Disposition attachment, and =dv on a photo
# item answered 404. None of this is an official, documented API.
VIDEO_QUALITIES = ("m18", "m22", "dv")


def video_url(url: str, quality: str = "m22") -> str:
    """Streaming URL for a video item's lh3 base URL."""
    if quality not in VIDEO_QUALITIES:
        raise ValueError(f"quality must be one of {VIDEO_QUALITIES}")
    return f"{base_id(url)}={quality}"


@dataclass(frozen=True)
class MediaItem:
    """One album item with optional capture date and location metadata."""

    url: str  # lh3 base URL (no =suffix); poster image for videos
    is_video: bool = False
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    capture_date: date | None = None
    capture_location: str | None = None


# In the album page's embedded data (the 'ds:1' AF_initDataCallback
# chunk), each item is a positional array:
#   item[1] = [lh3_url, width, height, ...]
#   item[2] = capture timestamp in milliseconds; item[3] = timezone offset
#   item[9] = metadata dict; video items carry key '76647426' whose
#             value is [duration_ms, null, width, height, ...]
# Photos do not have that key. This is reverse-engineered from the
# public page, not an official API, and can change without notice.
_VIDEO_META_KEY = "76647426"


def _capture_date(raw: list) -> date | None:
    """Read the item's date and timezone offset from the album data."""
    if len(raw) < 3:
        return None
    timestamp = raw[2]
    offset = raw[3] if len(raw) > 3 else 0
    if (isinstance(timestamp, bool)
            or not isinstance(timestamp, (int, float))
            or timestamp <= 0):
        return None
    if (isinstance(offset, bool)
            or not isinstance(offset, (int, float))):
        offset = 0
    try:
        return datetime.fromtimestamp(
            (timestamp + offset) / 1000, timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def _capture_location(raw: list) -> str | None:
    """Read an explicitly named place or coordinate pair from item metadata."""
    place_fields = {
        "address", "city", "country", "geodata", "geodataexif",
        "geolocation", "locality", "location", "place", "placename",
        "region",
    }
    place_name_fields = {
        "address", "city", "displayname", "formattedaddress", "locality",
        "name", "placename", "country", "region",
    }
    latitude_fields = {"gpslatitude", "lat", "latitude"}
    longitude_fields = {"gpslongitude", "lon", "lng", "longitude"}

    def normalized_key(key: object) -> str:
        return re.sub(r"[^a-z]", "", str(key).lower())

    def clean_place(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        place = " ".join(value.split())
        if (not place or len(place) > 120 or "://" in place
                or "lh3.googleusercontent.com" in place):
            return None
        return place

    def visit(value: object, in_place: bool = False) -> str | None:
        if isinstance(value, dict):
            fields = {
                normalized_key(key): child for key, child in value.items()
            }
            if in_place:
                for key in place_name_fields:
                    place = clean_place(fields.get(key))
                    if place:
                        return place

            latitude = next(
                (fields[key] for key in latitude_fields if key in fields),
                None,
            )
            longitude = next(
                (fields[key] for key in longitude_fields if key in fields),
                None,
            )
            if (isinstance(latitude, (int, float))
                    and not isinstance(latitude, bool)
                    and isinstance(longitude, (int, float))
                    and not isinstance(longitude, bool)
                    and -90 <= latitude <= 90
                    and -180 <= longitude <= 180):
                return f"{latitude:.4f}, {longitude:.4f}"

            for key, child in value.items():
                normalized = normalized_key(key)
                if normalized in place_fields:
                    place = clean_place(child)
                    if place:
                        return place
                    place = visit(child, in_place=True)
                    if place:
                        return place
            for child in value.values():
                if isinstance(child, (dict, list)):
                    place = visit(child)
                    if place:
                        return place
        elif isinstance(value, list):
            if (in_place and len(value) == 2
                    and all(isinstance(part, (int, float))
                            and not isinstance(part, bool)
                            for part in value)):
                latitude, longitude = value
                if (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                    return f"{latitude:.4f}, {longitude:.4f}"
            for child in value:
                place = visit(child, in_place)
                if place:
                    return place
        return None

    return visit(raw)


def _extract_ds1_items(page_html: str) -> list | None:
    """Parse the item array out of the 'ds:1' data chunk, if present."""
    marker = page_html.find("key: 'ds:1'")
    if marker < 0:
        marker = page_html.find('key: "ds:1"')
    if marker < 0:
        return None
    start = page_html.find("data:", marker)
    if start < 0:
        return None
    start += len("data:")
    while start < len(page_html) and page_html[start] in " \t":
        start += 1
    if start >= len(page_html) or page_html[start] != "[":
        return None
    depth = 0
    in_str = False
    escaped = False
    for pos in range(start, len(page_html)):
        char = page_html[pos]
        if in_str:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_str = False
        elif char == '"':
            in_str = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(page_html[start:pos + 1])
                except ValueError:
                    return None
                # data[1] is the item list on current pages.
                if (isinstance(data, list) and len(data) > 1
                        and isinstance(data[1], list)):
                    return data[1]
                return None
    return None


def _item_from_ds1(raw) -> MediaItem | None:
    if not isinstance(raw, list) or len(raw) < 2:
        return None
    media = raw[1]
    if not isinstance(media, list) or not media:
        return None
    url = media[0]
    if not isinstance(url, str) or "lh3.googleusercontent.com" not in url:
        return None
    if any(marker in url for marker in _NON_PHOTO_MARKERS):
        return None
    width = media[1] if len(media) > 1 and isinstance(media[1], int) else None
    height = media[2] if len(media) > 2 and isinstance(media[2], int) else None
    is_video = False
    duration = None
    meta = raw[9] if len(raw) > 9 else None
    if isinstance(meta, dict) and _VIDEO_META_KEY in meta:
        is_video = True
        video_meta = meta[_VIDEO_META_KEY]
        if (isinstance(video_meta, list) and video_meta
                and isinstance(video_meta[0], (int, float))
                and video_meta[0] > 0):
            duration = video_meta[0] / 1000.0
    return MediaItem(
        url=base_id(_clean(url)),
        is_video=is_video,
        duration_seconds=duration,
        width=width,
        height=height,
        capture_date=_capture_date(raw),
        capture_location=_capture_location(raw),
    )


def extract_media_items(page_html: str) -> list[MediaItem]:
    """Return album items (photos and videos) from the album page.

    Prefers the structured 'ds:1' chunk, which distinguishes videos
    (with duration) from photos. If that chunk is missing or changes
    shape, falls back to the plain URL scan, which can only see
    posters, so every item is then treated as a photo.
    """
    raw_items = _extract_ds1_items(page_html)
    if raw_items:
        seen: dict[str, MediaItem] = {}
        for raw in raw_items:
            item = _item_from_ds1(raw)
            if item is not None:
                seen.setdefault(item.url, item)
        items = list(seen.values())
        pw_items = [i for i in items if "/pw/" in i.url]
        if pw_items:
            return pw_items
        if items:
            return items
    return [MediaItem(url=url) for url in extract_photo_urls(page_html)]


def select_items(items: list[MediaItem], mode: str = "all",
                 orientation: str = "both") -> list[MediaItem]:
    """Filter media kind and aspect orientation for slideshow rotation."""
    if mode == "videos":
        selected = [item for item in items if item.is_video]
    elif mode == "photos":
        selected = [item for item in items if not item.is_video]
    elif mode == "all":
        selected = list(items)
    else:
        raise ValueError("mode must be 'all', 'photos' or 'videos'")

    if orientation == "both":
        return selected
    if orientation not in ("landscape", "portrait"):
        raise ValueError(
            "orientation must be 'both', 'landscape' or 'portrait'")

    return [
        item for item in selected
        if (item.width is None or item.height is None
            or (item.width > item.height if orientation == "landscape"
                else item.height > item.width))
    ]


def extract_photo_urls(page_html: str) -> list[str]:
    """Return deduplicated base photo URLs found in the album page."""
    # JSON blobs escape slashes and "="; normalize before matching.
    page_html = page_html.replace("\\/", "/").replace("\\u003d", "=")
    seen: dict[str, str] = {}
    for match in _URL_RE.findall(page_html):
        url = _clean(match)
        if any(marker in url for marker in _NON_PHOTO_MARKERS):
            continue
        seen.setdefault(base_id(url), base_id(url))
    urls = list(seen.values())
    # Album photos live under /pw/ on current pages. When present, keep
    # only those: this drops legacy profile photos (…/AAAAAAAAAAI/…
    # /photo.jpg) that slip past the avatar markers. If Google changes
    # paths and no /pw/ URL exists, fall back to everything filtered.
    pw_urls = [u for u in urls if "/pw/" in u]
    return pw_urls or urls


def extract_title(page_html: str) -> str:
    og = _OG_TITLE_RE.search(page_html)
    if og:
        return html_lib.unescape(og.group(1)).strip()
    title = _TITLE_RE.search(page_html)
    if title:
        text = html_lib.unescape(title.group(1)).strip()
        return re.sub(r"\s*-\s*Google Photos\s*$", "", text)
    return "Google Photos"


@dataclass
class SharedAlbum:
    """A shared album whose item list refreshes periodically."""

    album_url: str
    refresh_seconds: int = 1800
    session: requests.Session = field(default_factory=requests.Session)
    title: str = "Google Photos"
    items: list[MediaItem] = field(default_factory=list)
    _last_refresh: float = 0.0

    @property
    def photo_urls(self) -> list[str]:
        """Poster/photo URLs only (backwards-compatible view)."""
        return [i.url for i in self.items if not i.is_video]

    @property
    def video_items(self) -> list[MediaItem]:
        return [i for i in self.items if i.is_video]

    def refresh(self, force: bool = False) -> list[MediaItem]:
        """Fetch the album page and update the item list.

        On network failure the previous list is kept, so a running
        slideshow never goes blank because of a transient error.
        """
        now = time.monotonic()
        if not force and self.items and now - self._last_refresh < self.refresh_seconds:
            return self.items
        try:
            resp = self.session.get(
                self.album_url,
                headers={"User-Agent": USER_AGENT},
                timeout=30,
                allow_redirects=True,
            )
            resp.raise_for_status()
        except requests.RequestException:
            if self.items:
                return self.items
            raise
        items = extract_media_items(resp.text)
        if items:
            self.items = items
            self.title = extract_title(resp.text)
            self._last_refresh = now
        elif not self.items:
            raise RuntimeError(
                "No media items found on the album page. The link may not "
                "be a public shared album, or Google changed the page format."
            )
        return self.items
