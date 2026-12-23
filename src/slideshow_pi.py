"""Randomized Google Photos shared-album slideshow for Raspberry Pi.

The original photo-frame HUD shows a large clock and date at the top,
with current weather and a five-day forecast along the bottom.
System emoji fonts are used for the weather symbols where available.

Streams each photo into memory only (nothing is written to disk).
Album videos join the rotation and stream fullscreen through mpv
(or ffplay), also without touching disk. The HUD stays visible over
photos and mpv video playback. Use --videos-only to rotate only videos,
--no-videos for photos only.

Example:
    uv run python3 main.py --album-url https://photos.app.goo.gl/XXXX
    uv run python3 main.py --album-url https://photos.app.goo.gl/XXXX \
        --videos-only
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import io
import math
import os
import random
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pygame
import requests
import yaml
from PIL import Image, ImageChops, ImageFilter

from healthcheck import (
    HealthcheckMonitor, install_exception_hooks, load_dotenv,
)
from shared_album import (VIDEO_QUALITIES, MediaItem, SharedAlbum,
                          display_url, select_items, video_url)
from video_player import MpvSession, find_player, play_video

HUD_LANGUAGES = ("pt", "en")
WEEKDAYS = {
    "pt": ["segunda-feira", "terça-feira", "quarta-feira",
           "quinta-feira", "sexta-feira", "sábado", "domingo"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
           "Saturday", "Sunday"],
}
WEEKDAYS_SHORT = {
    "pt": ["Seg.", "Ter.", "Qua.", "Qui.", "Sex.", "Sáb.", "Dom."],
    "en": ["Mon.", "Tue.", "Wed.", "Thu.", "Fri.", "Sat.", "Sun."],
}
MONTHS = {
    "pt": ["janeiro", "fevereiro", "março", "abril", "maio", "junho",
           "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"],
    "en": ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"],
}

# WMO weather codes used by Open-Meteo -> localized description and icon kind.
WEATHER = {
    "pt": {
        0: ("céu limpo", "sun"), 1: ("predomínio de sol", "sun"),
        2: ("parcialmente nublado", "cloud-sun"), 3: ("nublado", "cloud"),
        45: ("neblina", "cloud"), 48: ("neblina", "cloud"),
        51: ("garoa leve", "rain"), 53: ("garoa", "rain"),
        55: ("garoa forte", "rain"), 61: ("chuva leve", "rain"),
        63: ("chuva", "rain"), 65: ("chuva forte", "rain"),
        71: ("neve leve", "snow"), 73: ("neve", "snow"),
        75: ("neve forte", "snow"), 80: ("pancadas leves", "rain"),
        81: ("pancadas de chuva", "rain"), 82: ("pancadas fortes", "rain"),
        95: ("trovoada", "storm"), 96: ("trovoada com granizo", "storm"),
        99: ("trovoada com granizo", "storm"),
    },
    "en": {
        0: ("clear sky", "sun"), 1: ("mainly clear", "sun"),
        2: ("partly cloudy", "cloud-sun"), 3: ("overcast", "cloud"),
        45: ("fog", "cloud"), 48: ("depositing rime fog", "cloud"),
        51: ("light drizzle", "rain"), 53: ("drizzle", "rain"),
        55: ("heavy drizzle", "rain"), 61: ("slight rain", "rain"),
        63: ("rain", "rain"), 65: ("heavy rain", "rain"),
        71: ("slight snow fall", "snow"), 73: ("snow fall", "snow"),
        75: ("heavy snow fall", "snow"), 80: ("slight rain showers", "rain"),
        81: ("rain showers", "rain"), 82: ("heavy rain showers", "rain"),
        95: ("thunderstorm", "storm"),
        96: ("thunderstorm with hail", "storm"),
        99: ("thunderstorm with heavy hail", "storm"),
    },
}
WIND_DIRECTIONS = {
    "pt": ("N", "NE", "L", "SE", "S", "SO", "O", "NO"),
    "en": ("N", "NE", "E", "SE", "S", "SW", "W", "NW"),
}

FADE_SECONDS = 0.8

FONT_FAMILIES = {
    "ubuntu": "/usr/share/fonts/truetype/ubuntu/Ubuntu[wdth,wght].ttf",
    "noto-sans": "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "noto-sans-display": (
        "/usr/share/fonts/truetype/noto/NotoSansDisplay-Regular.ttf"),
    "dejavu-sans": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
}
FONT_MEDIUM_FAMILIES = {
    "ubuntu": "/usr/share/fonts/truetype/ubuntu/Ubuntu-M.ttf",
    "noto-sans": "/usr/share/fonts/truetype/noto/NotoSans-Medium.ttf",
    "noto-sans-display": (
        "/usr/share/fonts/truetype/noto/NotoSansDisplay-Medium.ttf"),
    "dejavu-sans": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
}
FONT_FALLBACKS = [
    FONT_FAMILIES["noto-sans"],
    FONT_FAMILIES["noto-sans-display"],
    FONT_FAMILIES["dejavu-sans"],
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]
EMOJI_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/noto/NotoEmoji-Regular.ttf",
    "/usr/share/fonts/truetype/joypixels/JoyPixels.ttf",
]

WEATHER_EMOJI = {
    0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️",
    45: "🌫️", 48: "🌫️",
    51: "🌦️", 53: "🌦️", 55: "🌧️",
    61: "🌧️", 63: "🌧️", 65: "🌧️",
    71: "🌨️", 73: "🌨️", 75: "❄️",
    80: "🌦️", 81: "🌧️", 82: "🌧️",
    95: "⛈️", 96: "⛈️", 99: "⛈️",
}


@dataclass(frozen=True)
class ForecastDay:
    date: date
    code: int
    high: float
    low: float
    precipitation_probability: int | None
    sunrise: str | None


def load_emoji_font() -> pygame.font.Font | None:
    for path in EMOJI_FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                # Noto Color Emoji is provided as a fixed-size bitmap font.
                return pygame.font.Font(path, 109)
            except (OSError, pygame.error):
                continue
    return None


def wind_direction(degrees: float | None, language: str = "pt") -> str:
    if degrees is None:
        return "--"
    directions = WIND_DIRECTIONS[language]
    return directions[round(degrees / 45) % len(directions)]


def load_font(size: int, family: str = "ubuntu",
              weight: str = "regular") -> pygame.font.Font:
    selected_fonts = FONT_MEDIUM_FAMILIES if weight == "medium" else FONT_FAMILIES
    selected_font = selected_fonts.get(family)
    candidates = ([selected_font] if selected_font else []) + FONT_FALLBACKS
    for path in candidates:
        if not path:
            continue
        if os.path.exists(path):
            try:
                return pygame.font.Font(path, size)
            except (OSError, pygame.error):
                continue
    return pygame.font.Font(None, size)


class ShuffleBag:
    """Random order without repeats, with optional weighted preferences."""

    def __init__(self, items, rng=None,
                 priority: Callable[[MediaItem], bool] | None = None,
                 weight: Callable[[MediaItem], float] | None = None):
        self._rng = rng or random.Random()
        self._items = list(items)
        self._bag: list = []
        self._last = None
        self._priority = priority
        self._weight = weight

    def _shuffled(self, items):
        def weighted_key(item):
            item_weight = self._weight(item) if self._weight else 1.0
            if self._priority is not None and self._priority(item):
                item_weight += 1.0
            item_weight = max(item_weight, 0.01)
            random_value = max(self._rng.random(), 1e-12)
            return -math.log(random_value) / item_weight

        # A weighted random permutation gives preferred items better odds of
        # appearing early without holding other items back until they finish.
        return sorted(items, key=weighted_key, reverse=True)

    def set_items(self, items):
        new = [i for i in items if i not in self._items]
        self._items = list(items)
        # New media items join the current cycle.
        if self._priority is None:
            self._bag.extend(new)
            self._rng.shuffle(self._bag)
        else:
            self._bag.extend(self._shuffled(new))

    def next(self):
        if not self._items:
            return None
        if not self._bag:
            self._bag = self._shuffled(self._items)
            # Avoid showing the same item twice across the reshuffle.
            if len(self._bag) > 1 and self._bag[-1] == self._last:
                self._bag[-1], self._bag[0] = self._bag[0], self._bag[-1]
        self._last = self._bag.pop()
        return self._last

    @property
    def total(self):
        return len(self._items)


class DailyDisplayHistory:
    """Keep a bounded, in-memory record of recently shown media IDs."""

    def __init__(self, max_entries: int = 25000):
        self.max_entries = max_entries
        self._day = date.today()
        self._shown: OrderedDict[bytes, None] = OrderedDict()

    def _reset_for_new_day(self) -> None:
        today = date.today()
        if today != self._day:
            self._day = today
            self._shown.clear()

    @staticmethod
    def _media_id(item: MediaItem) -> bytes:
        return hashlib.blake2s(item.url.encode("utf-8"), digest_size=12).digest()

    def repeat_weight(self, item: MediaItem) -> float:
        self._reset_for_new_day()
        return 0.05 if self._media_id(item) in self._shown else 1.0

    def mark_shown(self, item: MediaItem) -> None:
        self._reset_for_new_day()
        media_id = self._media_id(item)
        self._shown[media_id] = None
        self._shown.move_to_end(media_id)
        while len(self._shown) > self.max_entries:
            self._shown.popitem(last=False)


class InterleavedShuffleBag:
    """Rotate `photos_per_video` random photos, then one random video."""

    def __init__(self, photos, videos, photos_per_video: int, rng=None,
                 priority: Callable[[MediaItem], bool] | None = None,
                 weight: Callable[[MediaItem], float] | None = None):
        self._photo_bag = ShuffleBag(
            photos, rng=rng, priority=priority, weight=weight)
        self._video_bag = ShuffleBag(
            videos, rng=rng, priority=priority, weight=weight)
        self._photos_per_video = photos_per_video
        self._photos_shown = 0

    def set_items(self, items) -> None:
        self._photo_bag.set_items([i for i in items if not i.is_video])
        self._video_bag.set_items([i for i in items if i.is_video])

    def next(self):
        if self._photo_bag.total == 0:
            return self._video_bag.next()
        if self._video_bag.total == 0:
            return self._photo_bag.next()
        if self._photos_shown >= self._photos_per_video:
            self._photos_shown = 0
            return self._video_bag.next()
        self._photos_shown += 1
        return self._photo_bag.next()

    @property
    def total(self) -> int:
        return self._photo_bag.total + self._video_bag.total


class Weather:
    """Current weather from Open-Meteo (free, no key), cached 30 min."""

    def __init__(self, lat: float, lon: float, cache_seconds: int = 1800,
                 forecast_days: int = 5, language: str = "pt"):
        self.lat, self.lon = lat, lon
        self.cache_seconds = cache_seconds
        self.forecast_days = forecast_days
        self.language = language
        self.temperature: float | None = None
        self.code: int | None = None
        self.wind_speed: float | None = None
        self.wind_direction_degrees: float | None = None
        self.forecast: list[ForecastDay] = []
        self._fetched = 0.0

    def refresh(self) -> None:
        now = time.monotonic()
        if self._fetched and now - self._fetched < self.cache_seconds:
            return
        try:
            resp = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": self.lat, "longitude": self.lon,
                    "current": (
                        "temperature_2m,weather_code,wind_speed_10m,"
                        "wind_direction_10m"
                    ),
                    "daily": (
                        "weather_code,temperature_2m_max,temperature_2m_min,"
                        "precipitation_probability_max,sunrise"
                    ),
                    "timezone": "auto",
                    "forecast_days": self.forecast_days,
                    "wind_speed_unit": "ms",
                },
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            cur = data["current"]
            daily = data["daily"]
            forecast = []
            for index, day in enumerate(daily["time"]):
                precipitation = daily.get(
                    "precipitation_probability_max", [None] * len(daily["time"])
                )[index]
                sunrise = daily.get("sunrise", [None] * len(daily["time"]))[index]
                forecast.append(ForecastDay(
                    date=date.fromisoformat(day),
                    code=int(daily["weather_code"][index]),
                    high=float(daily["temperature_2m_max"][index]),
                    low=float(daily["temperature_2m_min"][index]),
                    precipitation_probability=(
                        int(precipitation) if precipitation is not None else None
                    ),
                    sunrise=(
                        datetime.fromisoformat(sunrise).strftime("%H:%M")
                        if sunrise else None
                    ),
                ))

            self.temperature = float(cur["temperature_2m"])
            self.code = int(cur["weather_code"])
            self.wind_speed = float(cur["wind_speed_10m"])
            self.wind_direction_degrees = float(cur["wind_direction_10m"])
            self.forecast = forecast
            self._fetched = now
        except (KeyError, TypeError, ValueError, requests.RequestException):
            return

    @property
    def icon_kind(self) -> str:
        return WEATHER[self.language].get(self.code, ("", "cloud"))[1]


def _cover(image: Image.Image, sw: int, sh: int) -> Image.Image:
    """Scale to fill the screen, center-crop the overflow."""
    scale = max(sw / image.width, sh / image.height)
    resized = image.resize(
        (max(sw, round(image.width * scale)), max(sh, round(image.height * scale))),
        Image.LANCZOS,
    )
    left = (resized.width - sw) // 2
    top = (resized.height - sh) // 2
    return resized.crop((left, top, left + sw, top + sh))


def compose_frame(image: Image.Image, screen_size) -> Image.Image:
    """Fit photos to the screen while filling portrait-image edges.

    Landscape photos that roughly match the screen cover it fully.
    Portrait (or much narrower) photos sit whole in the center over a
    blurred, darkened copy of themselves filling the screen, instead
    of black bars.
    """
    sw, sh = screen_size
    screen_ratio = sw / sh
    photo_ratio = image.width / image.height
    if photo_ratio >= screen_ratio * 0.72:
        return _cover(image, sw, sh)
    blur_size = (max(1, sw // 4), max(1, sh // 4))
    background = _cover(image, *blur_size).filter(ImageFilter.GaussianBlur(10))
    background = background.resize((sw, sh), Image.BILINEAR)
    background = Image.blend(background, Image.new("RGB", (sw, sh)), 0.25)
    scale = sh / image.height
    foreground = image.resize((round(image.width * scale), sh), Image.LANCZOS)
    background.paste(foreground, ((sw - foreground.width) // 2, 0))
    return background


PHOTO_QUALITY_SCALES = {
    "low": 0.5,
    "medium": 0.75,
    "high": 1.0,
}


def photo_fetch_size(
    screen_size: tuple[int, int], quality: str = "high"
) -> tuple[int, int]:
    """Target box requested from the image CDN for the chosen quality."""
    scale = PHOTO_QUALITY_SCALES[quality]
    sw, sh = screen_size
    return max(1, round(sw * scale)), max(1, round(sh * scale))


def load_photo_surface(url: str, screen_size) -> tuple[pygame.Surface, tuple[int, int]]:
    """Download one photo into memory and compose the fullscreen frame.

    The image bytes live only in a BytesIO buffer; nothing touches disk.
    """
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    image = Image.open(io.BytesIO(resp.content)).convert("RGB")
    original_size = image.size
    frame = compose_frame(image, screen_size)
    surface = pygame.image.fromstring(frame.tobytes(), frame.size, "RGB")
    return surface, original_size


def _media_metadata_lines(item: MediaItem | None,
                          language: str = "pt") -> list[str]:
    """Return one compact label for available capture metadata."""
    if item is None:
        return []
    is_portuguese = language == "pt"
    if is_portuguese:
        media_label = "Vídeo" if item.is_video else "Foto"
        from_label, in_label = "de", "em"
    else:
        media_label = "Video" if item.is_video else "Photo"
        from_label, in_label = "from", "in"

    details = []
    if isinstance(item.capture_date, date):
        capture_date = item.capture_date
        details.append(
            f"{capture_date.day:02d}/{capture_date.month:02d}/"
            f"{capture_date.year:04d}")
    if isinstance(item.capture_location, str):
        location = " ".join(item.capture_location.split())
        if location and len(location) <= 120 and "://" not in location:
            details.append(location)
    if not details:
        return []

    line = media_label
    if isinstance(item.capture_date, date):
        line += f" {from_label} {details[0]}"
    if len(details) == 2:
        location = details[1]
        line += f" {in_label} {location}"
    elif (len(details) == 1
          and not isinstance(item.capture_date, date)):
        line += f" {in_label} {details[0]}"
    return [line]


def _render_video_hud(
    hud: Hud, weather: Weather, item: MediaItem | None = None,
) -> tuple[bytes, int, int]:
    """Render the regular pygame HUD into a transparent mpv bitmap overlay."""
    layer = pygame.Surface((hud.sw, hud.sh), pygame.SRCALPHA, 32)
    layer.fill((0, 0, 0, 0))
    hud.draw(layer, weather, media_item=item)

    image = Image.frombytes(
        "RGBA", layer.get_size(), pygame.image.tostring(layer, "RGBA"))
    red, green, blue, alpha = image.split()
    bgra = Image.merge(
        "RGBA",
        (ImageChops.multiply(blue, alpha),
         ImageChops.multiply(green, alpha),
         ImageChops.multiply(red, alpha),
         alpha),
    )
    return bgra.tobytes(), hud.sw, hud.sh


def _video_hud_text(
    hud: Hud, weather: Weather, item: MediaItem | None = None,
) -> str:
    """Build a compact text HUD for mpv outputs without bitmap overlays."""
    now = datetime.now()
    language = hud.options["language"]
    weekday = WEEKDAYS[language][now.weekday()]
    if language == "pt":
        weekday = weekday.capitalize()
    month = MONTHS[language][now.month - 1]
    date_text = (
        f"{weekday}, {now.day} de {month} de {now.year}"
        if language == "pt"
        else f"{weekday}, {month} {now.day}, {now.year}"
    )
    lines = [
        now.strftime("%H:%M"),
        date_text,
    ]
    current = [hud.city]
    if (weather.temperature is not None
            and hud.options["show_current_temperature"]):
        current.append(f"{weather.temperature:.0f}°")
    if weather.code is not None:
        current.append(WEATHER[language].get(weather.code, ("", ""))[0])
    if hud.options["show_wind"] and weather.wind_speed is not None:
        wind_label = "vento" if language == "pt" else "wind"
        current.append(
            f"{wind_label} {weather.wind_speed:.0f} m/s "
            f"{wind_direction(weather.wind_direction_degrees, language)}")
    if (hud.options["show_sunrise"] and weather.forecast
            and weather.forecast[0].sunrise):
        sunrise_label = "nascer do sol" if language == "pt" else "sunrise"
        current.append(f"{sunrise_label} {weather.forecast[0].sunrise}")
    lines.append(" · ".join(current))

    forecast = []
    for day in weather.forecast[:hud.options["forecast_days"]]:
        today_label = "Hoje" if language == "pt" else "Today"
        label = (today_label if day.date == now.date()
                 else WEEKDAYS_SHORT[language][day.date.weekday()])
        rain = (f"{day.precipitation_probability}%"
                if day.precipitation_probability is not None else "--")
        forecast.append(
            f"{label} {day.high:.0f}°/{day.low:.0f}° · {rain}")
    if forecast:
        lines.append("   ".join(forecast))
    lines.extend(_media_metadata_lines(item, language))
    return "\n".join(lines)


def _pygame_window_id() -> int | None:
    window_id = pygame.display.get_wm_info().get("window")
    return window_id if isinstance(window_id, int) else None


def _portrait_zoom(item: MediaItem, configured_zoom: float) -> float:
    if (item.width is not None and item.height is not None
            and item.height > item.width):
        return configured_zoom
    return 0


def _play_videos_playlist(screen, bag, album, hud, weather, *, quality: str,
                          max_seconds: float, fullscreen: bool,
                          muted: bool, refresh_seconds: int,
                          city: str, window_id: int | None,
                          portrait_video_zoom: float,
                          orientation: str,
                          on_shown: Callable[[MediaItem], None] | None = None,
                          on_failure: Callable[[str], None] | None = None,
                          ) -> None:
    """Play a shuffled video list in one persistent mpv window."""
    screen_size = screen.get_size()
    items = [bag.next() for _ in range(bag.total)]
    items = [item for item in items if item is not None]
    if not items:
        return

    first = items[0]
    try:
        poster, _ = load_photo_surface(
            display_url(first.url, *screen_size), screen_size)
    except (OSError, requests.RequestException, ValueError) as exc:
        print(f"Could not load the video poster: {exc}")
        screen.fill((0, 0, 0))
    else:
        screen.blit(poster, (0, 0))
    hud.draw(screen, weather, media_item=first)
    pygame.display.flip()

    session = None
    bitmap_overlay = True
    text_overlay = True
    try:
        session = MpvSession(
            [video_url(item.url, quality) for item in items],
            max_seconds=max_seconds,
            fullscreen=fullscreen,
            muted=muted,
            hidden=window_id is None,
            window_id=window_id,
            video_zoom=_portrait_zoom(
                items[0], portrait_video_zoom),
        )
        startup_hud_error_logged = False

        def update_startup_hud() -> None:
            nonlocal bitmap_overlay, text_overlay
            nonlocal startup_hud_error_logged
            try:
                if bitmap_overlay:
                    bgra, width, height = _render_video_hud(
                        hud, weather, first)
                    session.update_overlay(bgra, width, height)
                elif text_overlay:
                    session.show_text(_video_hud_text(
                        hud, weather, first))
            except (RuntimeError, TimeoutError, OSError) as exc:
                if not startup_hud_error_logged:
                    print(f"HUD unavailable while the video loads: {exc}")
                    startup_hud_error_logged = True
                if bitmap_overlay:
                    print("Bitmap HUD overlay unavailable; "
                          "falling back to mpv text.")
                    bitmap_overlay = False
                if text_overlay:
                    try:
                        session.show_text(_video_hud_text(
                            hud, weather, first))
                    except (RuntimeError, TimeoutError, OSError) as osd_exc:
                        print(f"mpv text HUD unavailable: {osd_exc}")
                        text_overlay = False

        session.wait_for_frame(on_wait=update_startup_hud)
        session.show(muted=muted)
        if on_shown is not None:
            on_shown(first)
    except (RuntimeError, TimeoutError, OSError) as exc:
        if session is not None:
            session.close()
        print(f"Could not start the video playlist with HUD; "
              f"falling back to individual playback: {exc}")
        for item in items:
            if on_shown is not None:
                on_shown(item)
            play_video(
                video_url(item.url, quality),
                duration_seconds=item.duration_seconds,
                max_seconds=max_seconds,
                fullscreen=fullscreen,
                muted=muted,
                player="mpv",
                overlay_image=lambda: _render_video_hud(
                    hud, weather, item),
                overlay_text=lambda: _video_hud_text(
                    hud, weather, item),
                window_id=window_id,
                video_zoom=_portrait_zoom(
                    item, portrait_video_zoom),
                on_failure=on_failure,
            )
        return

    print(f"Video playlist started ({len(items)} videos)")
    known_urls = {item.url for item in items}
    last_refresh = time.monotonic()
    last_osd = 0.0
    last_zoom_check = 0.0
    last_playlist_position = 0
    last_progress_check = 0.0
    last_playback_position: float | None = None
    last_playback_progress = time.monotonic()
    try:
        while session.process.poll() is None:
            for event in pygame.event.get():
                if event.type == pygame.QUIT or (
                        event.type == pygame.KEYDOWN
                        and event.key in (pygame.K_ESCAPE, pygame.K_q)):
                    return
            now = time.monotonic()
            current_item = items[last_playlist_position]
            playlist_position: object = last_playlist_position
            zoom_update_failed = False
            if now - last_zoom_check >= 0.25:
                try:
                    playlist_position = session.get_property("playlist-pos")
                except (RuntimeError, TimeoutError, OSError):
                    playlist_position = None
                if (isinstance(playlist_position, int)
                        and playlist_position != last_playlist_position
                        and 0 <= playlist_position < len(items)):
                    current_item = items[playlist_position]
                    if on_shown is not None:
                        on_shown(current_item)
                    try:
                        session.set_property(
                            "video-zoom",
                            _portrait_zoom(
                                items[playlist_position],
                                portrait_video_zoom))
                        last_playlist_position = playlist_position
                    except (RuntimeError, TimeoutError, OSError) as exc:
                        print(f"Could not adjust portrait video: {exc}")
                        zoom_update_failed = True
                last_zoom_check = now + (1 if zoom_update_failed else 0)
            if now - last_progress_check >= 5:
                try:
                    playback_position = session.get_property("time-pos")
                except (RuntimeError, TimeoutError, OSError):
                    playback_position = None
                if isinstance(playback_position, (int, float)):
                    if (last_playback_position is None
                            or playback_position != last_playback_position):
                        last_playback_position = float(playback_position)
                        last_playback_progress = now
                    elif now - last_playback_progress >= 120:
                        message = (
                            "mpv playlist playback position did not advance "
                            "for 120 seconds.")
                        if on_failure is not None:
                            on_failure(message)
                        raise RuntimeError(message)
                last_progress_check = now
            if now - last_osd >= 1:
                try:
                    if bitmap_overlay:
                        bgra, width, height = _render_video_hud(
                            hud, weather, current_item)
                        session.update_overlay(bgra, width, height)
                    elif text_overlay:
                        session.show_text(_video_hud_text(
                            hud, weather, current_item))
                except (RuntimeError, TimeoutError, OSError) as exc:
                    if bitmap_overlay:
                        print("Bitmap HUD overlay unavailable; "
                              f"falling back to mpv text: {exc}")
                        bitmap_overlay = False
                        try:
                            session.show_text(_video_hud_text(
                                hud, weather, current_item))
                        except (RuntimeError, TimeoutError, OSError) as osd_exc:
                            print(f"mpv text HUD unavailable: {osd_exc}")
                            text_overlay = False
                    else:
                        print(f"mpv text HUD unavailable: {exc}")
                        text_overlay = False
                last_osd = now
            if now - last_refresh >= refresh_seconds:
                try:
                    refreshed = select_items(
                        album.refresh(), "videos", orientation)
                    for item in refreshed:
                        if item.url not in known_urls:
                            session.enqueue(video_url(item.url, quality))
                            known_urls.add(item.url)
                            items.append(item)
                    last_refresh = time.monotonic()
                except requests.RequestException as exc:
                    print(f"Could not refresh the album: {exc}")
            pygame.time.wait(50)
    finally:
        session.close()


def blit_shadowed(screen, surface, pos, alpha: int = 255):
    """Blit white text with a soft dark shadow, no background box."""
    x, y = pos
    shadow = surface.copy()
    # Recolor to black keeping the glyph alpha, then soften via alpha.
    shadow.fill((0, 0, 0, 255), special_flags=pygame.BLEND_RGBA_MULT)
    shadow.set_alpha(int(alpha * 0.45))
    for dx, dy in ((2, 2), (1, 2), (2, 1)):
        screen.blit(shadow, (x + dx, y + dy))
    if alpha < 255:
        surface = surface.copy()
        surface.set_alpha(alpha)
    screen.blit(surface, (x, y))


def draw_weather_icon(screen, kind: str, cx: int, cy: int, r: int):
    """Small white line icon: sun, cloud, rain, snow or storm."""
    white = (255, 255, 255)
    width = max(2, r // 7)

    def shadowed(draw):
        # Cheap shadow: draw in translucent black offset, then white.
        draw((0, 0, 0), 2, 2)
        draw(white, 0, 0)

    def sun(color, dx, dy):
        pygame.draw.circle(screen, color, (cx + dx, cy + dy), int(r * 0.42), width)
        for i in range(8):
            a = i * math.pi / 4
            x1 = cx + dx + math.cos(a) * r * 0.62
            y1 = cy + dy + math.sin(a) * r * 0.62
            x2 = cx + dx + math.cos(a) * r * 0.92
            y2 = cy + dy + math.sin(a) * r * 0.92
            pygame.draw.line(screen, color, (x1, y1), (x2, y2), width)

    def cloud(color, dx, dy, scale=1.0, ox=0, oy=0):
        cr = r * scale
        base_y = cy + dy + oy + cr * 0.38
        pygame.draw.circle(screen, color,
                           (int(cx + dx + ox - cr * 0.42), int(base_y - cr * 0.18)),
                           int(cr * 0.42))
        pygame.draw.circle(screen, color,
                           (int(cx + dx + ox + cr * 0.05), int(base_y - cr * 0.45)),
                           int(cr * 0.55))
        pygame.draw.circle(screen, color,
                           (int(cx + dx + ox + cr * 0.48), int(base_y - cr * 0.15)),
                           int(cr * 0.40))
        pygame.draw.rect(screen, color,
                         (int(cx + dx + ox - cr * 0.82), int(base_y - cr * 0.35),
                          int(cr * 1.68), int(cr * 0.42)))

    if kind == "sun":
        shadowed(sun)
    elif kind == "cloud-sun":
        # Sun peeking from behind a solid cloud.
        def sun_behind(color, dx, dy):
            sx, sy = cx + dx - int(r * 0.45), cy + dy - int(r * 0.42)
            pygame.draw.circle(screen, color, (sx, sy), int(r * 0.30), width)
            for i in range(8):
                a = i * math.pi / 4
                pygame.draw.line(
                    screen, color,
                    (sx + math.cos(a) * r * 0.44, sy + math.sin(a) * r * 0.44),
                    (sx + math.cos(a) * r * 0.66, sy + math.sin(a) * r * 0.66),
                    width)
        shadowed(sun_behind)
        shadowed(lambda c, dx, dy: cloud(c, dx, dy, 0.95, int(r * 0.22), int(r * 0.28)))
    else:
        shadowed(lambda c, dx, dy: cloud(c, dx, dy, 1.0, 0, -int(r * 0.12)))
        if kind in ("rain", "storm"):
            def drops(color, dx, dy):
                for i, ox in enumerate((-0.5, 0.0, 0.5)):
                    x = cx + dx + ox * r
                    y = cy + dy + r * 0.55
                    pygame.draw.line(screen, color, (x, y),
                                     (x - r * 0.12, y + r * 0.34), width)
            shadowed(drops)
        elif kind == "snow":
            def flakes(color, dx, dy):
                for ox in (-0.5, 0.0, 0.5):
                    pygame.draw.circle(screen, color,
                                       (int(cx + dx + ox * r), int(cy + dy + r * 0.72)),
                                       max(2, width))
            shadowed(flakes)


class Hud:
    """Original photo-frame HUD with clock, current weather and forecast."""

    def __init__(self, screen_size, city: str = "London",
                 options: dict | None = None):
        options = options or {}
        sw, sh = screen_size
        self.sw, self.sh = sw, sh
        self.city = city
        self.options = {
            "language": "pt",
            "footer_opacity": 45,
            "footer_top_ratio": 0.75,
            "margin_ratio": 0.025,
            "font_scale": 1.0,
            "forecast_font_scale": 1.3,
            "forecast_text_row_gap_ratio": 0.10,
            "font_family": "ubuntu",
            "show_seconds": True,
            "show_wind": True,
            "show_sunrise": True,
            "show_current_temperature": True,
            "show_credits": True,
            "credits_name": "Photo Video Digital Pi Show",
            "forecast_days": 5,
            **options,
        }
        scale = self.options["font_scale"]
        forecast_scale = scale * self.options["forecast_font_scale"]
        font_family = self.options["font_family"]
        self.ui_scale = min(sw, sh)
        self.margin = max(8, int(self.ui_scale * self.options["margin_ratio"]))
        self.font_clock = load_font(
            max(32, int(self.ui_scale * 0.09 * scale)), font_family)
        self.font_seconds = load_font(
            max(12, int(self.ui_scale * 0.027 * scale)), font_family)
        self.font_date = load_font(
            max(16, int(self.ui_scale * 0.04 * scale)), font_family)
        self.font_meta = load_font(
            max(12, int(self.ui_scale * 0.023 * scale)), font_family)
        self.font_media_meta = load_font(
            max(9, int(self.ui_scale * 0.018 * scale)), font_family)
        self.font_current = load_font(
            max(12, int(self.ui_scale * 0.027 * scale)), font_family)
        self.font_temperature = load_font(
            max(28, int(self.ui_scale * 0.085 * scale)), font_family)
        self.font_forecast_day = load_font(
            max(14, int(self.ui_scale * 0.026 * forecast_scale)),
            font_family, weight="medium")
        self.font_forecast_meta = load_font(
            max(12, int(self.ui_scale * 0.022 * forecast_scale)),
            font_family, weight="medium")
        self.emoji_font = load_emoji_font()

    def draw(self, screen, weather: Weather,
             media_item: MediaItem | None = None):
        sw, sh, margin = self.sw, self.sh, self.margin
        ui_scale = self.ui_scale
        now = datetime.now()
        language = self.options["language"]
        weather.refresh()

        footer_top = int(sh * self.options["footer_top_ratio"])
        footer = pygame.Surface((sw, sh - footer_top), pygame.SRCALPHA)
        footer.fill((0, 0, 0, self.options["footer_opacity"]))
        screen.blit(footer, (0, footer_top))

        clock = self.font_clock.render(now.strftime("%H:%M"), True, "white")
        blit_shadowed(screen, clock, (margin, margin))
        if self.options["show_seconds"]:
            seconds = self.font_seconds.render(
                now.strftime("%S"), True, "white")
            blit_shadowed(
                screen, seconds,
                (margin + clock.get_width() + 4, margin + int(ui_scale * 0.01)),
                alpha=210)

        weekday_name = WEEKDAYS[language][now.weekday()]
        if language == "pt":
            weekday_name = weekday_name.capitalize()
        weekday = self.font_date.render(
            f"{weekday_name},", True, "white")
        date_label = (
            f"{now.day} de {MONTHS[language][now.month - 1]}"
            if language == "pt"
            else f"{MONTHS[language][now.month - 1]} {now.day}"
        )
        date_text = self.font_meta.render(
            date_label, True, "white")
        blit_shadowed(screen, weekday, (margin, margin + clock.get_height()))
        blit_shadowed(
            screen, date_text,
            (margin, margin + clock.get_height() + weekday.get_height() + 2),
            alpha=210)
        self._draw_media_metadata(screen, media_item)
        current_width = int(sw * 0.23)
        forecast_left = current_width
        footer_padding = max(8, int(ui_scale * 0.012))
        current_x = margin
        current_y = footer_top + footer_padding
        current_line_height = self.font_current.get_height()
        if self.options["show_wind"]:
            wind_text = (
                f"{weather.wind_speed:.0f} m/s "
                f"{wind_direction(weather.wind_direction_degrees, language)}"
                if weather.wind_speed is not None else "--"
            )
            self._draw_emoji_symbol(
                screen, "💨", current_x, current_y, current_line_height)
            self._draw_text(
                screen, wind_text, self.font_current,
                (current_x + current_line_height + 4, current_y))
        sunrise = weather.forecast[0].sunrise if weather.forecast else None
        if sunrise and self.options["show_sunrise"]:
            sunrise_y = current_y + current_line_height + 4
            self._draw_emoji_symbol(
                screen, "🌅", current_x, sunrise_y, current_line_height)
            self._draw_text(
                screen, sunrise, self.font_current,
                (current_x + current_line_height + 4, sunrise_y))

        temp_y = footer_top + int((sh - footer_top) * 0.40)
        if (weather.temperature is not None
                and self.options["show_current_temperature"]):
            temp = self.font_temperature.render(
                f"{weather.temperature:.0f}°", True, "white")
            blit_shadowed(screen, temp, (current_x, temp_y))
            self._draw_weather_emoji(
                screen, weather.code, current_x + temp.get_width() + 6,
                temp_y, max(32, int(ui_scale * 0.08)))

        forecasts = weather.forecast[:self.options["forecast_days"]]
        columns = max(len(forecasts), 1)
        forecast_width = sw - forecast_left - margin
        column_width = forecast_width / columns
        for index, forecast in enumerate(forecasts):
            center = round(forecast_left + (index + 0.5) * column_width)
            today_label = "Hoje" if language == "pt" else "Today"
            label = (today_label if forecast.date == now.date()
                     else WEEKDAYS_SHORT[language][forecast.date.weekday()])
            self._draw_centered_plain(
                screen, label, self.font_forecast_day, center,
                footer_top + footer_padding, "white")
            icon_size = max(30, int(ui_scale * 0.075))
            self._draw_weather_emoji(
                screen, forecast.code, center - icon_size // 2,
                footer_top + int((sh - footer_top) * 0.20), icon_size)
            rain_text = (
                f"{forecast.precipitation_probability}%"
                if forecast.precipitation_probability is not None else "--"
            )
            rain_surface = self.font_forecast_meta.render(
                rain_text, True, "white")
            drop_size = self.font_forecast_meta.get_height()
            rain_width = drop_size + 3 + rain_surface.get_width()
            rain_x = center - rain_width // 2
            rain_y = footer_top + int((sh - footer_top) * 0.55)
            self._draw_emoji_symbol(
                screen, "💧", rain_x, rain_y, drop_size)
            screen.blit(rain_surface, (rain_x + drop_size + 3, rain_y))
            high = self.font_forecast_meta.render(
                f"{forecast.high:.0f}°", True, "white")
            low = self.font_forecast_meta.render(
                f"{forecast.low:.0f}°", True, (185, 198, 211))
            temperature_gap = max(6, int(ui_scale * 0.009))
            temperatures_width = (
                high.get_width() + temperature_gap + low.get_width())
            temperatures_x = center - temperatures_width // 2
            temperatures_y = rain_y + int(
                (sh - footer_top)
                * self.options["forecast_text_row_gap_ratio"])
            screen.blit(high, (temperatures_x, temperatures_y))
            screen.blit(
                low,
                (temperatures_x + high.get_width() + temperature_gap,
                 temperatures_y))

        if self.options["show_credits"]:
            credits_font = load_font(
                max(9, int(ui_scale * 0.014 * self.options["font_scale"])),
                self.options["font_family"])
            credits = credits_font.render(
                f"© {now.year} {self.options['credits_name']}",
                True, "white")
            blit_shadowed(
                screen, credits,
                (sw - margin - credits.get_width(),
                 sh - max(2, int(sh * 0.006)) - credits.get_height()),
                alpha=150)

    def _draw_media_metadata(self, screen, item: MediaItem | None) -> None:
        lines = _media_metadata_lines(item, self.options["language"])
        max_width = int(self.sw * 0.42)
        for index, line in enumerate(lines):
            while line and self.font_media_meta.size(line)[0] > max_width:
                line = line[:-2] + "…" if len(line) > 2 else line[:-1]
            if line:
                metadata = self.font_media_meta.render(line, True, "white")
                blit_shadowed(
                    screen, metadata,
                    (self.sw - self.margin - metadata.get_width(),
                     self.margin + index * (metadata.get_height() + 3)),
                    alpha=210)

    @staticmethod
    def _draw_text(screen, text, font, position):
        blit_shadowed(screen, font.render(text, True, "white"), position,
                      alpha=230)

    def _draw_centered(self, screen, text, font, center_x, y):
        surface = font.render(text, True, "white")
        blit_shadowed(screen, surface,
                      (center_x - surface.get_width() // 2, y), alpha=230)

    @staticmethod
    def _draw_centered_plain(screen, text, font, center_x, y, color):
        surface = font.render(text, True, color)
        screen.blit(surface, (center_x - surface.get_width() // 2, y))

    def _draw_weather_emoji(self, screen, code, x, y, size):
        emoji = WEATHER_EMOJI.get(code)
        if emoji and self._draw_emoji_symbol(screen, emoji, x, y, size):
            return
        draw_weather_icon(
            screen, WEATHER[self.options["language"]].get(
                code, ("", "cloud"))[1],
            x + size // 2, y + size // 2, size // 2)

    def _draw_emoji_symbol(self, screen, emoji, x, y, size) -> bool:
        if self.emoji_font is None:
            return False
        glyph = self.emoji_font.render(emoji, True, "white")
        ratio = size / max(glyph.get_height(), 1)
        target_size = (max(1, round(glyph.get_width() * ratio)), size)
        glyph = pygame.transform.smoothscale(glyph, target_size)
        screen.blit(glyph, (x, y))
        return True


class AlbumCollection:
    """Present several shared albums as one combined slideshow."""

    def __init__(self, urls: list[str], refresh_seconds: int):
        self.albums = [
            SharedAlbum(url, refresh_seconds=refresh_seconds)
            for url in urls
        ]
        self.items: list[MediaItem] = []
        self.title = ""

    def refresh(self, force: bool = False) -> list[MediaItem]:
        items_by_url: dict[str, MediaItem] = {}
        for album in self.albums:
            for item in album.refresh(force=force):
                items_by_url.setdefault(item.url, item)
        self.items = list(items_by_url.values())
        self.title = (self.albums[0].title if len(self.albums) == 1
                      else f"{len(self.albums)} albums")
        return self.items


DEFAULT_HUD_OPTIONS = {
    "language": "pt",
    "footer_opacity": 45,
    "footer_top_ratio": 0.75,
    "margin_ratio": 0.025,
    "font_scale": 1.0,
    "forecast_font_scale": 1.3,
    "forecast_text_row_gap_ratio": 0.10,
    "font_family": "ubuntu",
    "show_seconds": True,
    "show_wind": True,
    "show_sunrise": True,
    "show_current_temperature": True,
    "show_credits": True,
    "credits_name": "Photo Video Digital Pi Show",
    "forecast_days": 5,
}


def load_config(config_path: str) -> tuple[list[str], dict, dict]:
    """Load and validate album URLs and runtime settings from YAML."""
    try:
        with open(config_path, encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Could not read {config_path}: {exc}") from exc

    if not isinstance(config, dict):
        raise ValueError(f"{config_path} must contain a YAML object.")
    healthchecks = config.get("healthchecks", {})
    if not isinstance(healthchecks, dict):
        raise ValueError(
            f"{config_path}: 'healthchecks' must be an object.")
    allowed_healthcheck_options = {
        "enabled", "interval_seconds", "ping_url_env",
    }
    unknown_healthcheck_options = (
        healthchecks.keys() - allowed_healthcheck_options)
    if unknown_healthcheck_options:
        unknown = ", ".join(sorted(unknown_healthcheck_options))
        raise ValueError(
            f"{config_path}: unknown healthchecks option(s): {unknown}")
    healthchecks = {
        "enabled": healthchecks.get("enabled", False),
        "interval_seconds": healthchecks.get("interval_seconds", 300),
        "ping_url_env": healthchecks.get(
            "ping_url_env", "HEALTHCHECKS_PING_URL"),
    }
    if not isinstance(healthchecks["enabled"], bool):
        raise ValueError(
            f"{config_path}: 'healthchecks.enabled' must be a boolean.")
    if (isinstance(healthchecks["interval_seconds"], bool)
            or not isinstance(healthchecks["interval_seconds"], int)
            or healthchecks["interval_seconds"] <= 0):
        raise ValueError(
            f"{config_path}: 'healthchecks.interval_seconds' must be a "
            "positive integer.")
    ping_url_env = healthchecks["ping_url_env"]
    if not isinstance(ping_url_env, str):
        raise ValueError(
            f"{config_path}: 'healthchecks.ping_url_env' must be an "
            "environment variable name or an HTTPS ping URL.")
    ping_url_env = ping_url_env.strip()
    if (not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ping_url_env)
            and not re.fullmatch(r"https://[^/\s]+(?:/\S*)?", ping_url_env)):
        raise ValueError(
            f"{config_path}: 'healthchecks.ping_url_env' must be an "
            "environment variable name or an HTTPS ping URL.")

    albums = config.get("albums")
    if (not isinstance(albums, list) or not albums
            or any(not isinstance(url, str) or not url.strip()
                   for url in albums)):
        raise ValueError(
            f"{config_path}: 'albums' must be a non-empty list of URLs.")

    settings = config.get("settings", {})
    if not isinstance(settings, dict):
        raise ValueError(f"{config_path}: 'settings' must be an object.")
    allowed_settings = {
        "image_interval_seconds", "lat", "lon", "city", "refresh_minutes",
        "windowed", "mode", "video_max_seconds", "video_quality",
        "photo_quality", "video_muted", "portrait_video_zoom", "orientation",
        "photos_per_video", "same_month_archive_priority",
    }
    unknown_settings = settings.keys() - allowed_settings
    if unknown_settings:
        unknown = ", ".join(sorted(unknown_settings))
        raise ValueError(f"{config_path}: unknown setting(s): {unknown}")

    if settings.get("mode", "all") not in ("all", "videos", "photos"):
        raise ValueError(
            f"{config_path}: 'settings.mode' must be all, videos or photos.")
    if settings.get("orientation", "both") not in (
            "both", "landscape", "portrait"):
        raise ValueError(
            f"{config_path}: 'settings.orientation' must be both, "
            "landscape or portrait.")
    if settings.get("video_quality", "m22") not in VIDEO_QUALITIES:
        raise ValueError(
            f"{config_path}: invalid 'settings.video_quality'.")
    if settings.get("photo_quality", "high") not in PHOTO_QUALITY_SCALES:
        qualities = ", ".join(PHOTO_QUALITY_SCALES)
        raise ValueError(
            f"{config_path}: 'settings.photo_quality' must be one of: "
            f"{qualities}.")
    for key in (
            "windowed", "video_muted", "same_month_archive_priority"):
        if key in settings and not isinstance(settings[key], bool):
            raise ValueError(
                f"{config_path}: 'settings.{key}' must be a boolean.")
    for key in (
            "image_interval_seconds", "lat", "lon", "video_max_seconds",
            "portrait_video_zoom"):
        if key in settings and (
                isinstance(settings[key], bool)
                or not isinstance(settings[key], (int, float))):
                raise ValueError(
                    f"{config_path}: 'settings.{key}' must be a number.")
    if "refresh_minutes" in settings and (
            isinstance(settings["refresh_minutes"], bool)
            or not isinstance(settings["refresh_minutes"], int)):
        raise ValueError(
            f"{config_path}: 'settings.refresh_minutes' must be an integer.")
    photos_per_video = settings.get("photos_per_video")
    if photos_per_video is not None and (
            isinstance(photos_per_video, bool)
            or not isinstance(photos_per_video, int)
            or photos_per_video < 0):
        raise ValueError(
            f"{config_path}: 'settings.photos_per_video' must be an integer "
            "greater than or equal to 0, or be empty/omitted.")
    if "city" in settings and not isinstance(settings["city"], str):
        raise ValueError(f"{config_path}: 'settings.city' must be text.")
    portrait_video_zoom = settings.get("portrait_video_zoom", 0)
    if (isinstance(portrait_video_zoom, bool)
            or not isinstance(portrait_video_zoom, (int, float))
            or not 0 <= portrait_video_zoom <= 2):
        raise ValueError(
            f"{config_path}: 'settings.portrait_video_zoom' must be "
            "between 0 and 2.")

    hud_options = config.get("hud", {})
    if not isinstance(hud_options, dict):
        raise ValueError(f"{config_path}: 'hud' must be an object.")
    unknown_hud_options = hud_options.keys() - DEFAULT_HUD_OPTIONS.keys()
    if unknown_hud_options:
        unknown = ", ".join(sorted(unknown_hud_options))
        raise ValueError(f"{config_path}: unknown HUD option: {unknown}")
    hud_options = {**DEFAULT_HUD_OPTIONS, **hud_options}
    if hud_options["language"] not in HUD_LANGUAGES:
        supported_languages = ", ".join(HUD_LANGUAGES)
        raise ValueError(
            f"{config_path}: 'hud.language' must be one of: "
            f"{supported_languages}.")
    for key in ("show_seconds", "show_wind", "show_sunrise",
                "show_current_temperature", "show_credits"):
        if not isinstance(hud_options[key], bool):
            raise ValueError(f"{config_path}: 'hud.{key}' must be a boolean.")
    if (not isinstance(hud_options["credits_name"], str)
            or not hud_options["credits_name"].strip()):
        raise ValueError(
            f"{config_path}: 'hud.credits_name' must be non-empty text.")
    if hud_options["font_family"] not in FONT_FAMILIES:
        supported_fonts = ", ".join(FONT_FAMILIES)
        raise ValueError(
            f"{config_path}: 'hud.font_family' must be one of: "
            f"{supported_fonts}.")
    for key in ("footer_opacity", "forecast_days"):
        if (isinstance(hud_options[key], bool)
                or not isinstance(hud_options[key], int)):
            raise ValueError(f"{config_path}: 'hud.{key}' must be an integer.")
    if not 0 <= hud_options["footer_opacity"] <= 255:
        raise ValueError(
            f"{config_path}: 'hud.footer_opacity' must be between 0 and 255.")
    if not 1 <= hud_options["forecast_days"] <= 7:
        raise ValueError(
            f"{config_path}: 'hud.forecast_days' must be between 1 and 7.")
    for key in (
            "footer_top_ratio", "margin_ratio", "font_scale",
            "forecast_font_scale", "forecast_text_row_gap_ratio"):
        value = hud_options[key]
        if (isinstance(value, bool)
                or not isinstance(value, (int, float))):
            raise ValueError(f"{config_path}: 'hud.{key}' must be a number.")
    if not 0.5 <= hud_options["footer_top_ratio"] <= 0.9:
        raise ValueError(
            f"{config_path}: 'hud.footer_top_ratio' must be between 0.5 and 0.9.")
    if not 0.005 <= hud_options["margin_ratio"] <= 0.1:
        raise ValueError(
            f"{config_path}: 'hud.margin_ratio' must be between 0.005 and 0.1.")
    if not 0.5 <= hud_options["font_scale"] <= 2:
        raise ValueError(
            f"{config_path}: 'hud.font_scale' must be between 0.5 and 2.")
    if not 0.8 <= hud_options["forecast_font_scale"] <= 2.5:
        raise ValueError(
            f"{config_path}: 'hud.forecast_font_scale' must be "
            "between 0.8 and 2.5.")
    if not 0.08 <= hud_options["forecast_text_row_gap_ratio"] <= 0.18:
        raise ValueError(
            f"{config_path}: 'hud.forecast_text_row_gap_ratio' must be "
            "between 0.08 and 0.18.")

    settings["_healthchecks"] = healthchecks
    return [url.strip() for url in albums], settings, hud_options



def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def main() -> int:
    load_dotenv(Path.cwd() / ".env")
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parents[1] / "config.yaml"))
    config_args, _ = config_parser.parse_known_args()
    try:
        configured_albums, settings, hud_options = load_config(
            config_args.config)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    try:
        app_version = version("photo-video-digital-pi-show")
    except PackageNotFoundError:
        app_version = "unknown"
    health_options = settings["_healthchecks"]
    healthcheck = HealthcheckMonitor(
        enabled=health_options["enabled"],
        interval_seconds=health_options["interval_seconds"],
        ping_url_env=health_options["ping_url_env"],
        version=app_version,
    )
    healthcheck.start()
    install_exception_hooks(healthcheck)
    atexit.register(healthcheck.stop)

    env_mode = ("videos" if _env_flag("IMAGE_SLIDESHOW_VIDEOS_ONLY")
                else "photos" if _env_flag("IMAGE_SLIDESHOW_NO_VIDEOS")
                else "all")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=config_args.config,
                        help="YAML configuration file (default: config.yaml)")
    parser.add_argument("--album-url", action="append", default=None,
                        help="Shared album link; repeat to replace config list")
    parser.add_argument("--interval", type=float,
                        default=settings.get("image_interval_seconds", 10),
                        help="Seconds per image (default from "
                             "image_interval_seconds)")
    parser.add_argument("--lat", type=float,
                        default=settings.get("lat", 51.5072),
                        help="Latitude for weather (default London)")
    parser.add_argument("--lon", type=float,
                        default=settings.get("lon", -0.1276),
                        help="Longitude for weather (default London)")
    parser.add_argument("--city", default=settings.get("city", "London"),
                        help="City name shown in the metadata line")
    parser.add_argument("--refresh-minutes", type=int,
                        default=settings.get("refresh_minutes", 30),
                        help="How often to re-read the album for new items")
    window_group = parser.add_mutually_exclusive_group()
    window_group.add_argument("--windowed", action="store_true", dest="windowed",
                              help="Run in a window instead of fullscreen")
    window_group.add_argument("--fullscreen", action="store_false",
                              dest="windowed", help="Run fullscreen")
    parser.set_defaults(windowed=settings.get("windowed", False))
    video_mode = parser.add_mutually_exclusive_group()
    video_mode.add_argument(
        "--videos-only", action="store_const", const="videos", dest="mode",
        help="Rotate only the album videos, one after another "
             "(env: IMAGE_SLIDESHOW_VIDEOS_ONLY=1)")
    video_mode.add_argument(
        "--no-videos", action="store_const", const="photos", dest="mode",
        help="Photos only; skip album videos "
             "(env: IMAGE_SLIDESHOW_NO_VIDEOS=1)")
    video_mode.add_argument(
        "--all-media", action="store_const", const="all", dest="mode",
        help="Mix photos and videos")
    parser.set_defaults(mode=settings.get("mode", env_mode))
    parser.add_argument("--video-max-seconds", type=float,
                        default=settings.get("video_max_seconds", 60),
                        help="Cap per video; longer videos are cut "
                             "(default 60)")
    parser.add_argument("--video-quality", choices=VIDEO_QUALITIES,
                        default=settings.get("video_quality", "m22"),
                        help="Video rendition: m18 ~360p, m22 ~720p "
                             "(default, both stream by HTTP range), "
                             "dv full quality (heavier start)")
    audio_group = parser.add_mutually_exclusive_group()
    audio_group.add_argument("--video-muted", action="store_const",
                             const=True, dest="video_muted",
                             help="Play videos without sound")
    audio_group.add_argument("--video-audio", action="store_const",
                             const=False, dest="video_muted",
                             help="Play videos with sound")
    parser.set_defaults(video_muted=settings.get("video_muted", False))
    args = parser.parse_args()

    mode = args.mode
    orientation = settings.get("orientation", "both")
    album_urls = args.album_url or configured_albums
    if any(not url.strip() for url in album_urls):
        parser.error("--album-url cannot be empty.")
    album = AlbumCollection(album_urls, args.refresh_minutes * 60)

    album.refresh(force=True)
    photos = select_items(album.items, "photos", orientation)
    videos = select_items(album.items, "videos", orientation)
    print(f"{album.title}: {len(photos)} photos, {len(videos)} videos")
    unknown_orientation = sum(
        item.width is None or item.height is None for item in album.items)
    if orientation != "both" and unknown_orientation:
        print(
            f"Warning: {unknown_orientation} item(s) have unknown dimensions "
            "and will remain in the rotation rather than being discarded.")

    player = find_player() if mode != "photos" else None
    if mode == "videos" and not videos:
        print(
            f"Videos-only mode: no videos match orientation '{orientation}'. "
            "Check settings.orientation.")
        return 2
    if mode == "videos" and player is None:
        print("Videos-only mode: no player found. Install one with "
              "'sudo apt install mpv' (or ffmpeg, which provides ffplay).")
        return 2
    if mode == "all" and videos and player is None:
        print("Warning: the album contains videos, but mpv/ffplay was not "
              "found; continuing with photos only. Install with "
              "'sudo apt install mpv'.")
        mode = "photos"

    selected_items = select_items(album.items, mode, orientation)
    if not selected_items:
        print(
            f"No items match media type '{mode}' and orientation "
            f"'{orientation}'.")
        return 2

    pygame.init()
    pygame.mouse.set_visible(False)
    if args.windowed:
        screen = pygame.display.set_mode((1280, 720))
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
    pygame.display.set_caption("Photo Video Digital Pi Show")
    hud = Hud(screen.get_size(), city=args.city, options=hud_options)
    weather = Weather(
        args.lat, args.lon, forecast_days=hud_options["forecast_days"],
        language=hud_options["language"])
    photos_per_video = settings.get("photos_per_video") or 0
    display_history = DailyDisplayHistory()

    def is_same_month_archive(item: MediaItem) -> bool:
        capture_date = item.capture_date
        today = date.today()
        return (
            capture_date is not None
            and capture_date.month == today.month
            and capture_date.year < today.year
        )

    def rotation_weight(item: MediaItem) -> float:
        capture_date = item.capture_date
        if capture_date is None:
            capture_weight = 1.0
        else:
            today = date.today()
            if capture_date.year >= today.year:
                capture_weight = 1.5
            else:
                years_ago = today.year - capture_date.year
                capture_weight = min(
                    2.0 + 0.25 * (years_ago - 1), 3.5)
        return capture_weight * display_history.repeat_weight(item)

    today = date.today()
    priority = (
        is_same_month_archive
        if settings.get("same_month_archive_priority", True)
        else None
    )
    if priority is not None:
        priority_count = sum(priority(item) for item in selected_items)
        print(
            f"Prioritizing {MONTHS['en'][today.month - 1]} from previous "
            f"years: {priority_count} item(s)."
        )
    bag = (
        InterleavedShuffleBag(
            photos, videos, photos_per_video,
            priority=priority, weight=rotation_weight)
        if mode == "all" and photos_per_video > 0
        else ShuffleBag(
            selected_items, priority=priority, weight=rotation_weight)
    )

    shown = 0
    current_surface = None
    current_media_item = None
    previous_surface = None
    fade_started = None
    # (item, surface) for the upcoming item; surface is None for a
    # video, which is streamed by the player instead of preloaded.
    next_preloaded = None

    if mode == "videos" and player == "mpv":
        try:
            _play_videos_playlist(
                screen, bag, album, hud, weather,
                quality=args.video_quality,
                max_seconds=args.video_max_seconds,
                fullscreen=not args.windowed,
                muted=args.video_muted,
                refresh_seconds=args.refresh_minutes * 60,
                city=args.city,
                window_id=_pygame_window_id(),
                portrait_video_zoom=settings.get("portrait_video_zoom", 0),
                orientation=orientation,
                on_shown=display_history.mark_shown,
                on_failure=healthcheck.report_failure,
            )
        except (RuntimeError, TimeoutError, OSError) as exc:
            healthcheck.report_failure(f"Video playlist failed: {exc}")
            print(f"Could not switch videos with mpv: {exc}")
            pygame.quit()
            return 1
        pygame.quit()
        return 0

    photo_quality = settings.get("photo_quality", "high")

    def fetch_next():
        item = bag.next()
        if item is None:
            return None
        if item.is_video:
            return item, None
        w, h = screen.get_size()
        fetch_size = photo_fetch_size((w, h), photo_quality)
        surface, _ = load_photo_surface(
            display_url(item.url, *fetch_size), (w, h))
        return item, surface

    # Start ready to switch, so the first item (photo or video)
    # appears immediately instead of after one interval.
    last_switch = time.monotonic() - args.interval
    consecutive_media_failures = 0

    running = True

    def stop_video_requested() -> bool:
        nonlocal running
        for event in pygame.event.get():
            if (event.type == pygame.QUIT
                    or (event.type == pygame.KEYDOWN
                        and event.key in (pygame.K_ESCAPE, pygame.K_q))):
                running = False
                return True
        return False

    while running:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.KEYDOWN and event.key in (
                    pygame.K_ESCAPE, pygame.K_q):
                running = False

        now = time.monotonic()
        if next_preloaded is None and fade_started is None:
            try:
                next_preloaded = fetch_next()
                consecutive_media_failures = 0
            except (OSError, requests.RequestException, ValueError) as exc:
                print(f"Could not preload the next item: {exc}")
                next_preloaded = None
                consecutive_media_failures += 1
                if consecutive_media_failures == 3:
                    healthcheck.report_failure(
                        "Media loading failed repeatedly: "
                        f"{exc.__class__.__name__}")
                time.sleep(1)  # Back off; current photo stays on screen.

        if now - last_switch >= args.interval and next_preloaded is not None:
            item, surface = next_preloaded
            next_preloaded = None
            shown += 1
            display_history.mark_shown(item)
            if item.is_video:
                # The pygame HUD is sent as a transparent bitmap overlay.
                duration = item.duration_seconds
                print(f"Video {shown}: "
                      f"{duration:.0f}s" if duration else f"Video {shown}")
                play_video(
                    video_url(item.url, args.video_quality),
                    duration_seconds=duration,
                    max_seconds=args.video_max_seconds,
                    fullscreen=not args.windowed,
                    muted=args.video_muted,
                    player=player,
                    overlay_image=(
                        lambda: _render_video_hud(hud, weather, item)
                    ) if player == "mpv" else None,
                    overlay_text=(
                        lambda: _video_hud_text(hud, weather, item)
                    ) if player == "mpv" else None,
                    window_id=(
                        _pygame_window_id() if player == "mpv" else None
                    ),
                    stop_requested=stop_video_requested,
                    video_zoom=_portrait_zoom(
                        item, settings.get("portrait_video_zoom", 0)),
                    on_failure=healthcheck.report_failure,
                )
                # Redraw the photo underneath once the player exits.
                previous_surface = None
                fade_started = None
                # Videos-only: next video right away, no photo pause.
                last_switch = time.monotonic() - (
                    args.interval if mode == "videos" else 0)
                if not running:
                    break
            else:
                previous_surface = current_surface
                current_surface = surface
                current_media_item = item
                last_switch = now
                fade_started = now if previous_surface is not None else None
            # Pick up items added to the album since the last refresh.
            try:
                bag.set_items(
                    select_items(album.refresh(), mode, orientation))
            except (requests.RequestException, ValueError) as exc:
                print(f"Could not refresh the album: {exc}")

        if current_surface is not None:
            if previous_surface is not None and fade_started is not None:
                progress = (now - fade_started) / FADE_SECONDS
                if progress >= 1:
                    previous_surface = None
                    fade_started = None
                    screen.blit(current_surface, (0, 0))
                else:
                    # Crossfade: previous underneath, current fading in.
                    screen.blit(previous_surface, (0, 0))
                    fading = current_surface.copy()
                    fading.set_alpha(int(255 * progress))
                    screen.blit(fading, (0, 0))
            else:
                screen.blit(current_surface, (0, 0))
            hud.draw(screen, weather, media_item=current_media_item)
        elif mode == "videos":
            screen.fill((0, 0, 0))
        pygame.display.flip()
        pygame.time.wait(33 if fade_started is not None else 100)

    pygame.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
