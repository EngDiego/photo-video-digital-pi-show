# Photo Video Digital Pi Show

A photo and video slideshow for Raspberry Pi, powered by **public Google
Photos shared-album links**. The slideshow rotates through album items,
streams video, and displays a configurable HUD with a clock, weather, and
forecast. Media is not saved to the device: photos are held in memory while
displayed, and videos are streamed by an external player.

The project is designed for Raspberry Pi and has been tested on a Raspberry
Pi 3 Model B+ running 32-bit Raspberry Pi OS with Desktop, available from the
[Raspberry Pi Software](https://www.raspberrypi.com/software/) page.

## Why use a shared album link?

On March 31, 2025, Google changed the Google Photos Library API so it only
accesses content created by an application. Read and sharing scopes, including
`photoslibrary.readonly`, were removed. The Picker API requires users to
select photos manually and returns links that expire after 60 minutes, which
does not work well for an unattended digital photo frame.

This project reads the public page for a shared album
(`https://photos.app.goo.gl/...`) and extracts the media URLs embedded in it.
The links are requested from Google's image CDN at a size appropriate for the
display.

## Features

- One or more shared albums can be combined in a single rotation. Album
  contents are refreshed periodically to discover new items.
- Photos are shuffled without repeats until the current cycle is exhausted.
  The next photo is preloaded into memory. If the network fails, the current
  photo remains visible while the slideshow retries.
- Optional interleaving shows a configured number of photos before each
  shuffled video.
- **Same-month archive priority:** when enabled, photos and videos dated in
  the current month from any previous year are shown before the remaining
  items. This priority is applied separately to photos and videos when
  photo/video interleaving is enabled. Items without a recognized date remain
  in the regular randomized rotation.
- Photos use a configurable rendition size and a smooth crossfade. Portrait
  photos fill the screen with a blurred background made from the same photo.
- Videos stream through **mpv** (preferred) or **ffplay**. mpv is used for
  portrait-video zoom and for persistent video playlists. Playback duration,
  video quality, zoom, and audio are configurable.
- When using mpv, the pygame HUD is rendered over the video as a transparent
  bitmap where supported. On display backends that do not support the bitmap
  overlay, or if mpv reports an overlay error while loading, the slideshow
  falls back to mpv's text OSD and refreshes it throughout playback. If mpv's
  IPC connection itself fails, the video player reports the error and retries
  with standard mpv playback.
- The HUD is refreshed while mpv waits for a video's first frame, then updated
  during playback. This keeps the clock and weather visible during slow video
  startup, including portrait videos.
- The HUD includes a clock, date, current conditions, wind, sunrise, forecast,
  and optional credits. Its language can be set to Portuguese (`pt`) or
  English (`en`); the default is Portuguese to preserve existing displays.
  Fonts, sizes, layout, forecast length, and individual elements are
  configurable. A smaller label at the upper-right identifies the item as a
  photo or video and shows its capture date (`DD/MM/YYYY`) and/or location
  only when those values exist in the shared-album metadata; missing values
  are omitted rather than replaced with the current date or another guess.
- Weather data comes from [Open-Meteo](https://open-meteo.com/), requires no
  API key, and is cached for 30 minutes by default.
- The `setup_autostart.sh` script configures the slideshow to start with a
  Raspberry Pi graphical session using labwc or XDG autostart.

## How it works

`src/shared_album.py` resolves a shared-album link and parses
the public page. It filters profile images, deduplicates items, and reads
dimensions and media type from the page's embedded `ds:1` data. A video
record includes its duration and poster URL. The parser also reads an
available timestamp and timezone offset for archive prioritization, along
with an explicitly named place or geographic coordinates when provided.

The `ds:1` structure and video URLs are undocumented implementation details
of the public Google Photos page, not an official API. If Google changes the
page format, parsing or video playback may need to be updated.

`src/slideshow_pi.py` manages the randomized rotation, pygame display, HUD,
weather, and album refresh. `src/video_player.py` streams videos through mpv
or ffplay.

### Video renditions and startup

The project requests the poster's base URL with a video rendition suffix:

- `m18`: approximately 360p; lighter and suitable for slower networks.
- `m22`: approximately 720p; the default streaming quality.
- `dv`: full quality; may take longer to start.

Observed `m18` and `m22` renditions support HTTP range requests, enabling
progressive streaming. The `dv` rendition may buffer more before playback.
These behaviors are not guaranteed by an official API and may change.

The video player keeps a bounded cache in memory and does not write videos to
disk. In videos-only mode, mpv can keep one process and preload the next
playlist item. ffplay plays videos sequentially. Videos longer than
`video_max_seconds` are stopped at the configured limit, measured by the
player after playback begins rather than while the stream is loading. A
separate wall-clock watchdog allows up to 120 seconds for startup before it
can stop an unresponsive player. If neither player is installed, video items
are skipped in mixed mode; videos-only mode reports the missing player and
exits.

## Installation and autostart

1. Use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) to install
   32-bit Raspberry Pi OS with Desktop on the Pi. Configure Wi-Fi and SSH in
   the Imager settings, then boot the Pi.
2. Connect to it over SSH:

   ```bash
   ssh <username>@<raspberry-pi-ip>
   ```

3. Install [uv](https://docs.astral.sh/uv/) and clone the repository:

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   source ~/.local/bin/env
   git clone https://github.com/EngDiego/photo-video-digital-pi-show.git
   cd photo-video-digital-pi-show
   ```

4. Edit `config.yaml` and replace `https://photos.app.goo.gl/YOUR_ALBUM` with
   the shared link for your album. Adjust the city, latitude, longitude, and
   other settings as needed.
5. On 32-bit Raspberry Pi OS, install the system libraries needed to build
   pygame:

   ```bash
   sudo apt install build-essential python3-dev pkg-config libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libfreetype6-dev libportmidi-dev
   ```

6. Install the Python dependencies and configure autostart:

   ```bash
   chmod +x setup_autostart.sh
   ./setup_autostart.sh
   ```

   The script uses Python 3.11–3.13 when available and warns if the
   development libraries required for pygame are missing. Install mpv for
   video playback:

   ```bash
   sudo apt install mpv
   ```

   Autostart logs are written to
   `~/.local/state/photo-video-digital-pi-show/autostart.log`. Remove the autostart
   configuration with `./setup_autostart.sh --remove`. When updating from the
   previous `image-slideshow` app name, the script removes its legacy autostart
   entries to prevent duplicate launches; existing logs are left untouched.

## Running manually

Run the slideshow in a terminal in the Pi's graphical session:

```bash
uv run python3 main.py --fullscreen
```

To start it over SSH and display it on the Pi monitor, use the same account
as the graphical session. For Raspberry Pi OS with Wayland (labwc):

```bash
XDG_RUNTIME_DIR="/run/user/$(id -u)" WAYLAND_DISPLAY=wayland-0 \
  uv run python3 main.py --fullscreen
```

For an X11 session:

```bash
DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" \
  uv run python3 main.py --fullscreen
```

The desktop must already be running. An SSH-started process remains attached
to the terminal; use `tmux` or autostart to keep it running after disconnect.
Press `Esc` or `q` to exit. To stop the process from another terminal, find
its PID with `pgrep -af 'main.py --fullscreen'` and stop that specific PID
with `kill -TERM <PID>`.

## Configuration

The project reads `config.yaml` by default. Multiple shared links can be
listed under `albums`; all their unique items are mixed into the same
rotation.

```yaml
albums:
  - https://photos.app.goo.gl/YOUR_ALBUM

settings:
  image_interval_seconds: 10
  lat: 51.5072
  lon: -0.1276
  city: London
  refresh_minutes: 30
  windowed: false
  mode: all                 # all, photos, or videos
  photos_per_video: 6       # 0 or omitted disables fixed interleaving
  same_month_archive_priority: true
  orientation: both         # both, landscape, or portrait
  photo_quality: medium     # low, medium, or high
  video_max_seconds: 60
  video_quality: m22         # m18, m22, or dv
  video_muted: false
  portrait_video_zoom: 0.35 # 0 shows the full frame; larger values crop more

hud:
  language: en              # pt or en
  footer_opacity: 45        # 0 = transparent; 255 = opaque
  footer_top_ratio: 0.75
  margin_ratio: 0.025
  font_scale: 1.0
  forecast_font_scale: 1.3
  forecast_text_row_gap_ratio: 0.10
  font_family: ubuntu       # ubuntu, noto-sans, noto-sans-display, dejavu-sans
  forecast_days: 5          # 1 to 7
  show_seconds: true
  show_wind: true
  show_sunrise: true
  show_current_temperature: true
  show_credits: true
  credits_name: Photo Video Digital Pi Show
```

`image_interval_seconds` controls how long each photo remains on screen.
`refresh_minutes` controls how often album contents and weather are refreshed.
`mode` chooses mixed media, photos only, or videos only. In mixed mode,
`photos_per_video` controls how many photos are shown before each video; use
`0` or omit it to shuffle all items without fixed interleaving.

`same_month_archive_priority` defaults to `true`. It prioritizes available
items from the current calendar month in previous years, then randomizes the
rest. It does not exclude items without a recognized date.

`orientation` filters by aspect ratio: `landscape` includes items wider than
they are tall; `portrait` includes items taller than they are wide; and
`both` includes every orientation, including square items. Items with
unknown dimensions are retained rather than silently discarded.

`photo_quality` selects the requested photo size: `low` is about 50% of the
display resolution, `medium` about 75%, and `high` 100%.
`video_max_seconds` caps the time spent on each video. `video_quality`
selects its rendition. `video_muted` controls whether videos play audio.
`portrait_video_zoom` applies only to portrait videos and accepts values from
`0` to `2`; higher values enlarge the video and crop more of its edges.

The `hud` options control language, layout, font, and visible elements.
`language` accepts only `pt` or `en`. `footer_opacity` ranges from 0 to 255,
`forecast_days` from 1 to 7, and `forecast_text_row_gap_ratio` from 0.08 to
0.18. Font selection falls back to other installed fonts when the requested
family is unavailable. The copyright year in the credits is generated
automatically.

Use `--config path/to/file.yaml` to load a different configuration file.
Command-line options override corresponding YAML values. `--album-url URL`
can be repeated to replace the configured album list. Use `--windowed` or
`--fullscreen` to select the display mode, and `--videos-only`, `--no-videos`,
or `--all-media` to select media types. Video audio can be overridden with
`--video-muted` or `--video-audio`. Run `uv run python3 main.py --help` for
the full list of options.

The video modes can also be selected with `IMAGE_SLIDESHOW_VIDEOS_ONLY=1`
or `IMAGE_SLIDESHOW_NO_VIDEOS=1`.

## Tests

Run the test suite with:

```bash
PYTHONPATH=src uv run python -m unittest discover -v
```

Tests use synthetic album-page HTML and do not require network access.

## Limitations

- A public shared-album page is not an official Google Photos API. Its
  structure can change without notice, requiring parser updates.
- The timestamp exposed in the page is used for monthly archive priority; it
  is not guaranteed to match the original EXIF capture time and may be absent.
- The public page may not expose every item from very large albums in one
  response. The slideshow's item count may therefore be lower than the album's
  full contents.
- Photos are fetched from the network when needed. Without internet access,
  the current photo remains visible while the application retries.
- Video playback requires mpv or ffplay and a network connection for the
  entire stream. Videos are not stored for offline playback. The CDN URL
  suffixes and video metadata are observed implementation details and may
  change or expire; a failed video is skipped.
- The full-quality `dv` rendition may take longer to start than the
  stream-friendly `m18` and `m22` renditions.
