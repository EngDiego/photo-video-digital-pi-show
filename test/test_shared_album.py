"""Unit tests for the shared-album parser. No network access."""

import os
import random
import json
import unittest
import tempfile
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from shared_album import (
    MediaItem, SharedAlbum, _extract_ds1_page, _item_from_ds1,
    _parse_album_rpc_page, base_id, display_url, extract_media_items,
    extract_photo_urls, extract_title, select_items, video_url,
)
from slideshow_pi import (
    AlbumCollection, DailyDisplayHistory, ForecastDay, Hud,
    InterleavedShuffleBag, WEATHER_EMOJI, Weather, ShuffleBag,
    _media_metadata_lines, _portrait_zoom,
    _video_hud_text, compose_frame, load_config, photo_fetch_size,
    wind_direction,
)
from video_player import (
    MpvSession, build_command, build_playlist_command, play_seconds,
    play_video, process_watchdog_seconds,
)

SYNTHETIC_HTML = """
<html><head><title>Cats - Google Photos</title>
<meta property="og:title" content="Cats">
</head><body>
<script>
var data = [
 "https://lh3.googleusercontent.com/pw/AP1GczAAA111=w1920-h1080-no",
 "https:\\/\\/lh3.googleusercontent.com\\/pw\\/AP1GczBBB222=w800-h600",
 "https://lh3.googleusercontent.com/pw/AP1GczAAA111=w400-h300",
 "https://lh3.googleusercontent.com/a/ACg8ocAvatarDoDono=s64-c",
 "https://lh3.googleusercontent.com/a-/ALV-UjOutroAvatar=s32",
 "https://lh3.googleusercontent.com/ogw/AF2bZyiPerfil=s64",
 "https://lh3.googleusercontent.com/pw/AP1GczCCC333\\u003dw1024-h768"
];
</script>
<img src="https://lh3.googleusercontent.com/pw/AP1GczDDD444">
</body></html>
"""


class TestExtractPhotoUrls(unittest.TestCase):
    def test_extracts_photos_and_deduplicates_by_base_id(self):
        urls = extract_photo_urls(SYNTHETIC_HTML)
        self.assertEqual(len(urls), 4)
        self.assertIn("https://lh3.googleusercontent.com/pw/AP1GczAAA111", urls)
        self.assertIn("https://lh3.googleusercontent.com/pw/AP1GczBBB222", urls)
        self.assertIn("https://lh3.googleusercontent.com/pw/AP1GczCCC333", urls)
        self.assertIn("https://lh3.googleusercontent.com/pw/AP1GczDDD444", urls)

    def test_filters_avatars_and_profile_images(self):
        urls = extract_photo_urls(SYNTHETIC_HTML)
        for url in urls:
            self.assertNotIn("/a/", url)
            self.assertNotIn("/a-/", url)
            self.assertNotIn("ogw", url)

    def test_empty_page_returns_empty_list(self):
        self.assertEqual(extract_photo_urls("<html></html>"), [])


class TestUrls(unittest.TestCase):
    def test_base_id_strips_size_suffix(self):
        self.assertEqual(
            base_id("https://lh3.googleusercontent.com/pw/ABC=w1920-h1080-no"),
            "https://lh3.googleusercontent.com/pw/ABC",
        )

    def test_display_url_sets_requested_size(self):
        self.assertEqual(
            display_url("https://lh3.googleusercontent.com/pw/ABC=w400", 1920, 1080),
            "https://lh3.googleusercontent.com/pw/ABC=w1920-h1080",
        )


class TestTitle(unittest.TestCase):
    def test_prefers_og_title(self):
        self.assertEqual(extract_title(SYNTHETIC_HTML), "Cats")

    def test_falls_back_to_title_tag_without_suffix(self):
        html = "<title>Family 2026 - Google Photos</title>"
        self.assertEqual(extract_title(html), "Family 2026")

    def test_default_when_missing(self):
        self.assertEqual(extract_title("<html></html>"), "Google Photos")



# Structured 'ds:1' chunk as on the current album page: item[1] is
# [lh3_url, width, height, ...] and video items carry the metadata
# key '76647426' = [duration_ms, null, width, height, ...] in item[9].
DS1_HTML = """
<html><head><title>Family - Google Photos</title></head><body>
<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:[null,[
["AF1QipFoto1",["https://lh3.googleusercontent.com/pw/AP1GczFOTO1",3060,4080,null,null,null,null,null,[null,null,1],[8221548]],1700000000000,"hash1",-10800000,1700000001000,["AF1QipDono"],[[2],[8]],2,{"15":289830,"101428965":[0,"abc"]}],
["AF1QipVideo1",["https://lh3.googleusercontent.com/pw/AP1GczVIDEO1",1920,1080,null,null,null,null,null,[null,null,1]],1700000100000,"hash2",-10800000,1700000101000,["AF1QipDono"],[[2],[8]],2,{"15":272764,"76647426":[30595,null,1920,1080,null,4,134,null,[[1,null,1920,1080]],0,null,null,null,["https://lh3.googleusercontent.com/pw/AP1GczVIDEO1"]]}],
["AF1QipVideo2",["https://lh3.googleusercontent.com/pw/AP1GczVIDEO2",1080,1920,null,null,null,null,null,[null,null,1]],1700000200000,"hash3",-10800000,1700000201000,["AF1QipDono"],[[2],[8]],2,{"76647426":[7989,null,1080,1920]}],
["AF1QipAvatar",["https://lh3.googleusercontent.com/a/ACg8ocAvatar=s64",64,64],1700000300000,"hash4",0,1700000301000,[],[],2,{}]
],null,null,null,null], sideChannel: {}});</script>
</body></html>
"""


class TestExtractMediaItems(unittest.TestCase):
    def test_classifies_videos_with_duration(self):
        items = extract_media_items(DS1_HTML)
        self.assertEqual(len(items), 3)  # avatar filtered out
        videos = [i for i in items if i.is_video]
        photos = [i for i in items if not i.is_video]
        self.assertEqual(len(videos), 2)
        self.assertEqual(len(photos), 1)
        self.assertAlmostEqual(videos[0].duration_seconds, 30.595)
        self.assertEqual((videos[0].width, videos[0].height), (1920, 1080))
        self.assertEqual(photos[0].capture_date, date(2023, 11, 14))
        self.assertEqual(videos[0].capture_date, date(2023, 11, 14))
        self.assertIsNone(photos[0].capture_location)
        self.assertIsNone(photos[0].duration_seconds)

    def test_extracts_named_capture_location_from_metadata(self):
        raw = [
            "AF1QipFoto",
            ["https://lh3.googleusercontent.com/pw/AP1GczFOTO", 800, 600],
            1700000000000,
            "hash",
            0,
            1700000001000,
            [],
            [],
            2,
            {"geoDataExif": {
                "latitude": -25.4284,
                "longitude": -49.2733,
            }},
        ]

        item = _item_from_ds1(raw)

        self.assertEqual(item.capture_location, "-25.4284, -49.2733")

    def test_extracts_named_place_when_album_metadata_has_one(self):
        raw = [
            "AF1QipFoto",
            ["https://lh3.googleusercontent.com/pw/AP1GczFOTO", 800, 600],
            1700000000000,
            "hash",
            0,
            1700000001000,
            [],
            [],
            2,
            {"location": "Curitiba"},
        ]

        item = _item_from_ds1(raw)

        self.assertEqual(item.capture_location, "Curitiba")

    def test_fallback_without_ds1_treats_everything_as_photo(self):
        items = extract_media_items(SYNTHETIC_HTML)
        self.assertEqual(len(items), 4)
        self.assertTrue(all(not i.is_video for i in items))

    def test_extracts_ds1_continuation_token(self):
        page_html = DS1_HTML.replace(
            "],null,null,null,null], sideChannel:",
            '],"next-page-token",null,null,null], sideChannel:',
        )

        page = _extract_ds1_page(page_html)

        self.assertIsNotNone(page)
        self.assertEqual(len(page[0]), 4)
        self.assertEqual(page[1], "next-page-token")

    def test_parses_batchexecute_album_page(self):
        raw_item = [
            "older-photo",
            ["https://lh3.googleusercontent.com/pw/OLDER", 800, 600],
            1546300800000,
            "hash",
            0,
            1546300800000,
            [],
            [],
            2,
            {},
        ]
        payload = json.dumps([None, [raw_item], "next-token"])
        response_text = ")]}'\n\n" + json.dumps(
            [["wrb.fr", "snAcKc", payload, None, None, None, "generic"]])

        page = _parse_album_rpc_page(response_text)

        self.assertEqual(page, ([raw_item], "next-token"))

    def test_shared_album_fetches_continuation_pages(self):
        page_html = DS1_HTML.replace(
            "],null,null,null,null], sideChannel:",
            '],"first-page-token",null,null,null], sideChannel:',
        )
        older_item = [
            "older-photo",
            ["https://lh3.googleusercontent.com/pw/OLDER", 800, 600],
            1546300800000,
            "hash",
            0,
            1546300800000,
            [],
            [],
            2,
            {},
        ]
        payload = json.dumps([None, [older_item], None])
        rpc_response = ")]}'\n\n" + json.dumps(
            [["wrb.fr", "snAcKc", payload, None, None, None, "generic"]])
        first_response = Mock(
            text=page_html,
            url="https://photos.google.com/share/album-id?key=share-key",
        )
        next_response = Mock(text=rpc_response)
        session = Mock()
        session.get.return_value = first_response
        session.post.return_value = next_response
        album = SharedAlbum(
            "https://photos.app.goo.gl/example", session=session)

        items = album.refresh(force=True)

        self.assertEqual(len(items), 4)
        self.assertIn(
            date(2019, 1, 1),
            {item.capture_date for item in items},
        )
        session.post.assert_called_once()
        self.assertEqual(
            session.post.call_args.kwargs["params"],
            {"rpcids": "snAcKc", "rt": "c"},
        )

    def test_select_items_modes(self):
        items = extract_media_items(DS1_HTML)
        self.assertEqual(len(select_items(items, "all")), 3)
        self.assertEqual(len(select_items(items, "photos")), 1)
        self.assertEqual(len(select_items(items, "videos")), 2)
        self.assertEqual(
            [item.url for item in select_items(items, "all", "landscape")],
            ["https://lh3.googleusercontent.com/pw/AP1GczVIDEO1"],
        )
        self.assertEqual(
            [item.url for item in select_items(items, "all", "portrait")],
            [
                "https://lh3.googleusercontent.com/pw/AP1GczFOTO1",
                "https://lh3.googleusercontent.com/pw/AP1GczVIDEO2",
            ],
        )

    def test_orientation_filter_keeps_items_without_dimensions(self):
        unknown = MediaItem("unknown-orientation")
        self.assertEqual(
            select_items([unknown], "all", "landscape"), [unknown])
        self.assertEqual(
            select_items([unknown], "all", "portrait"), [unknown])
        square = MediaItem("square", width=100, height=100)
        self.assertEqual(select_items([square], "all", "landscape"), [])
        self.assertEqual(select_items([square], "all", "portrait"), [])
        self.assertEqual(select_items([square], "all", "both"), [square])


class TestVideoUrl(unittest.TestCase):
    def test_streaming_qualities(self):
        base = "https://lh3.googleusercontent.com/pw/ABC=w1920-h1080"
        self.assertTrue(video_url(base).endswith("=m22"))
        self.assertTrue(video_url(base, "m18").endswith("=m18"))
        self.assertTrue(video_url(base, "dv").endswith("=dv"))
        with self.assertRaises(ValueError):
            video_url(base, "4k")


class TestConfig(unittest.TestCase):
    def test_loads_album_urls_and_settings(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "  - https://photos.app.goo.gl/two\n"
            "settings:\n"
            "  mode: videos\n"
            "  image_interval_seconds: 15\n"
            "  video_max_seconds: 45\n"
            "  portrait_video_zoom: 0.4\n"
            "  video_quality: m18\n"
            "  video_muted: true\n"
            "  same_month_archive_priority: true\n"
            "  windowed: true\n"
            "  orientation: portrait\n"
            "healthchecks:\n"
            "  enabled: true\n"
            "  interval_seconds: 180\n"
            "  ping_url_env: CUSTOM_PING_URL\n"
            "hud:\n"
            "  language: en\n"
            "  footer_opacity: 40\n"
            "  forecast_days: 3\n"
            "  forecast_font_scale: 1.5\n"
            "  forecast_text_row_gap_ratio: 0.1\n"
            "  show_seconds: false\n"
            "  font_family: noto-sans\n"
            "  credits_name: Photo Video Digital Pi Show\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            urls, settings, hud = load_config(config_file.name)

        self.assertEqual(len(urls), 2)
        self.assertEqual(settings["mode"], "videos")
        self.assertEqual(settings["image_interval_seconds"], 15)
        self.assertEqual(settings["video_max_seconds"], 45)
        self.assertEqual(settings["portrait_video_zoom"], 0.4)
        self.assertEqual(settings["video_quality"], "m18")
        self.assertTrue(settings["video_muted"])
        self.assertTrue(settings["same_month_archive_priority"])
        self.assertTrue(settings["windowed"])
        self.assertEqual(settings["orientation"], "portrait")
        self.assertEqual(
            settings["_healthchecks"],
            {
                "enabled": True,
                "interval_seconds": 180,
                "ping_url_env": "CUSTOM_PING_URL",
            },
        )
        self.assertEqual(hud["language"], "en")
        self.assertEqual(hud["footer_opacity"], 40)
        self.assertEqual(hud["forecast_days"], 3)
        self.assertEqual(hud["forecast_font_scale"], 1.5)
        self.assertEqual(hud["forecast_text_row_gap_ratio"], 0.1)
        self.assertFalse(hud["show_seconds"])
        self.assertEqual(hud["font_family"], "noto-sans")
        self.assertEqual(hud["credits_name"], "Photo Video Digital Pi Show")

    def test_healthcheck_config_defaults_are_generic_and_disabled(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            _, settings, _ = load_config(config_file.name)

        self.assertEqual(
            settings["_healthchecks"],
            {
                "enabled": False,
                "interval_seconds": 300,
                "ping_url_env": "HEALTHCHECKS_PING_URL",
            },
        )

    def test_healthcheck_config_accepts_private_https_ping_url(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "healthchecks:\n"
            "  ping_url_env: https://hc-ping.com/private-check\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            _, settings, _ = load_config(config_file.name)

        self.assertEqual(
            settings["_healthchecks"]["ping_url_env"],
            "https://hc-ping.com/private-check",
        )

    def test_rejects_invalid_healthcheck_configuration(self):
        for config_content, option in (
            (
                "albums:\n  - https://photos.app.goo.gl/one\n"
                "healthchecks:\n  enabled: \"yes\"\n",
                "healthchecks.enabled",
            ),
            (
                "albums:\n  - https://photos.app.goo.gl/one\n"
                "healthchecks:\n  interval_seconds: 0\n",
                "healthchecks.interval_seconds",
            ),
            (
                "albums:\n  - https://photos.app.goo.gl/one\n"
                "healthchecks:\n  ping_url_env: invalid-name\n",
                "healthchecks.ping_url_env",
            ),
        ):
            with self.subTest(option=option):
                with tempfile.NamedTemporaryFile(
                        mode="w", encoding="utf-8", suffix=".yaml"
                ) as config_file:
                    config_file.write(config_content)
                    config_file.flush()

                    with self.assertRaisesRegex(ValueError, option):
                        load_config(config_file.name)

    def test_rejects_empty_album_list(self):
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write("albums: []\n")
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "albums"):
                load_config(config_file.name)

    def test_rejects_non_boolean_archive_priority(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  same_month_archive_priority: \"yes\"\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(
                    ValueError, "same_month_archive_priority"):
                load_config(config_file.name)

    def test_rejects_invalid_orientation(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  orientation: square\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "settings.orientation"):
                load_config(config_file.name)

    def test_rejects_invalid_hud_footer_opacity(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "hud:\n"
            "  footer_opacity: 300\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "footer_opacity"):
                load_config(config_file.name)

    def test_rejects_unsupported_hud_language(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "hud:\n"
            "  language: es\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "hud.language"):
                load_config(config_file.name)

    def test_rejects_invalid_forecast_font_scale(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "hud:\n"
            "  forecast_font_scale: 3\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "forecast_font_scale"):
                load_config(config_file.name)

    def test_rejects_invalid_forecast_text_row_gap_ratio(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "hud:\n"
            "  forecast_text_row_gap_ratio: 0.2\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(
                    ValueError, "forecast_text_row_gap_ratio"):
                load_config(config_file.name)

    def test_rejects_empty_credit_name(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "hud:\n"
            "  credits_name: '  '\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "credits_name"):
                load_config(config_file.name)

    def test_rejects_invalid_portrait_video_zoom(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  portrait_video_zoom: 2.1\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "portrait_video_zoom"):
                load_config(config_file.name)

    def test_rejects_invalid_photos_per_video(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  photos_per_video: -1\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "photos_per_video"):
                load_config(config_file.name)

    def test_allows_empty_photos_per_video(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  photos_per_video:\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            _, settings, _ = load_config(config_file.name)
            self.assertIsNone(settings["photos_per_video"])

    def test_rejects_invalid_photo_quality(self):
        config_content = (
            "albums:\n"
            "  - https://photos.app.goo.gl/one\n"
            "settings:\n"
            "  photo_quality: ultra\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml") as config_file:
            config_file.write(config_content)
            config_file.flush()

            with self.assertRaisesRegex(ValueError, "photo_quality"):
                load_config(config_file.name)

    def test_photo_fetch_size_scales_with_quality(self):
        self.assertEqual(photo_fetch_size((1366, 768), "low"), (683, 384))
        self.assertEqual(photo_fetch_size((1366, 768), "medium"), (1024, 576))
        self.assertEqual(photo_fetch_size((1366, 768), "high"), (1366, 768))

    def test_compose_frame_portrait_matches_screen_size(self):
        from PIL import Image
        portrait = Image.new("RGB", (400, 800), (100, 150, 200))
        frame = compose_frame(portrait, (1366, 768))
        self.assertEqual(frame.size, (1366, 768))

    def test_interleaved_shuffle_bag_rotates_six_photos_per_video(self):
        photos = [MediaItem(f"p{i}", False) for i in range(10)]
        videos = [MediaItem(f"v{i}", True) for i in range(3)]
        bag = InterleavedShuffleBag(photos, videos, photos_per_video=6)

        sequence = [bag.next() for _ in range(14)]
        self.assertEqual(
            [item.is_video for item in sequence],
            [False, False, False, False, False, False, True,
             False, False, False, False, False, False, True],
        )
        first_videos = [item.url for item in sequence if item.is_video]
        self.assertEqual(len(set(first_videos)), 2)
        first_ten_photos = [
            item.url for item in sequence if not item.is_video
        ][:10]
        self.assertEqual(len(set(first_ten_photos)), 10)

    def test_shuffle_bag_weights_capture_dates_without_blocking_undated(self):
        same_month_archive = MediaItem(
            "same-month-archive", capture_date=date(2023, 11, 14))
        other_archive = MediaItem(
            "other-archive", capture_date=date(2025, 10, 14))
        current = MediaItem(
            "current", capture_date=date(2026, 11, 14))
        undated = MediaItem("undated")
        items = [same_month_archive, other_archive, current, undated]
        rank_totals = {item.url: 0 for item in items}

        for seed in range(200):
            bag = ShuffleBag(
                items,
                rng=random.Random(seed),
                priority=lambda item: (
                    item.capture_date is not None
                    and item.capture_date.month == 11
                    and item.capture_date.year < 2026
                ),
                weight=lambda item: (
                    1.0 if item.capture_date is None
                    else 1.5 if item.capture_date.year >= 2026
                    else min(
                        2.0 + 0.25 * (2026 - item.capture_date.year - 1),
                        3.5,
                    )
                ),
            )
            sequence = [bag.next() for _ in items]
            self.assertEqual(set(sequence), set(items))
            for rank, item in enumerate(sequence):
                rank_totals[item.url] += rank

        average_ranks = {
            url: total / 200 for url, total in rank_totals.items()
        }
        self.assertLess(
            average_ranks["same-month-archive"],
            average_ranks["other-archive"])
        self.assertLess(
            average_ranks["other-archive"], average_ranks["current"])
        self.assertLess(
            average_ranks["current"], average_ranks["undated"])

    def test_interleaved_bag_prioritizes_archived_photos_and_videos(self):
        archived_photo = MediaItem(
            "old-photo", capture_date=date(2023, 11, 14))
        recent_photo = MediaItem(
            "recent-photo", capture_date=date(2026, 11, 14))
        archived_video = MediaItem(
            "old-video", True, capture_date=date(2024, 11, 14))
        recent_video = MediaItem(
            "recent-video", True, capture_date=date(2026, 10, 14))
        priority = lambda item: (
            item.capture_date is not None
            and item.capture_date.month == 11
            and item.capture_date.year < 2026
        )
        bag = InterleavedShuffleBag(
            [archived_photo, recent_photo],
            [archived_video, recent_video],
            photos_per_video=1,
            rng=random.Random(4),
            priority=priority,
        )

        sequence = [bag.next() for _ in range(4)]
        self.assertEqual(set(sequence), {
            archived_photo, recent_photo, archived_video, recent_video})
        self.assertEqual(
            [item.is_video for item in sequence],
            [False, True, False, True])

    def test_interleaved_shuffle_bag_handles_single_media_type(self):
        photos = [MediaItem("p1", False), MediaItem("p2", False)]
        only_photos = InterleavedShuffleBag(photos, [], photos_per_video=6)
        self.assertTrue(all(not only_photos.next().is_video for _ in range(4)))

        videos = [MediaItem("v1", True), MediaItem("v2", True)]
        only_videos = InterleavedShuffleBag([], videos, photos_per_video=6)
        self.assertTrue(all(only_videos.next().is_video for _ in range(4)))

    def test_portrait_zoom_only_applies_to_vertical_media(self):
        portrait = MediaItem("portrait", True, width=1080, height=1920)
        landscape = MediaItem("landscape", True, width=1920, height=1080)
        missing_dimensions = MediaItem("unknown", True)

        self.assertEqual(_portrait_zoom(portrait, 0.35), 0.35)
        self.assertEqual(_portrait_zoom(landscape, 0.35), 0)
        self.assertEqual(_portrait_zoom(missing_dimensions, 0.35), 0)

    def test_album_collection_combines_and_deduplicates_items(self):
        first_item = MediaItem("https://example.invalid/photo-one")
        duplicate_item = MediaItem("https://example.invalid/photo-one")
        second_item = MediaItem("https://example.invalid/photo-two")
        collection = AlbumCollection.__new__(AlbumCollection)
        collection.albums = [
            SimpleNamespace(
                title="First album",
                refresh=lambda force=False: [first_item]),
            SimpleNamespace(
                title="Second album",
                refresh=lambda force=False: [duplicate_item, second_item]),
        ]

        items = collection.refresh(force=True)

        self.assertEqual(items, [first_item, second_item])
        self.assertEqual(collection.title, "2 albums")


class TestWeather(unittest.TestCase):
    def test_refresh_loads_current_conditions_and_five_day_forecast(self):
        response = Mock()
        response.json.return_value = {
            "current": {
                "temperature_2m": 30.5,
                "weather_code": 2,
                "wind_speed_10m": 6.2,
                "wind_direction_10m": 315,
            },
            "daily": {
                "time": ["2026-12-22", "2026-12-23"],
                "weather_code": [61, 0],
                "temperature_2m_max": [31, 35],
                "temperature_2m_min": [20, 22],
                "precipitation_probability_max": [100, 0],
                "sunrise": ["2026-12-22T05:23", "2026-12-23T05:24"],
            },
        }
        weather = Weather(-25.4, -49.2)
        with patch(
                "slideshow_pi.requests.get",
                return_value=response) as get:
            weather.refresh()

        self.assertEqual(weather.temperature, 30.5)
        self.assertEqual(weather.wind_speed, 6.2)
        self.assertEqual(len(weather.forecast), 2)
        self.assertEqual(weather.forecast[0].sunrise, "05:23")
        self.assertEqual(weather.forecast[0].precipitation_probability, 100)
        self.assertEqual(get.call_args.kwargs["params"]["forecast_days"], 5)

    def test_system_emoji_mapping_and_compass_direction(self):
        self.assertEqual(WEATHER_EMOJI[0], "☀️")
        self.assertEqual(WEATHER_EMOJI[61], "🌧️")
        self.assertEqual(wind_direction(315), "NO")
        self.assertEqual(wind_direction(None), "--")


class TestHudMediaMetadata(unittest.TestCase):
    def test_metadata_lines_hide_when_no_capture_metadata_exists(self):
        self.assertEqual(_media_metadata_lines(MediaItem("photo")), [])
        self.assertEqual(
            _media_metadata_lines(MediaItem("video", is_video=True)), [])

    def test_metadata_lines_hide_missing_location(self):
        item = MediaItem(
            "photo", capture_date=date(2023, 11, 14))

        self.assertEqual(
            _media_metadata_lines(item), ["Foto de 14/11/2023"])

    def test_metadata_lines_include_available_location(self):
        item = MediaItem(
            "photo",
            capture_date=date(2023, 11, 14),
            capture_location="Mafra-SC",
        )

        self.assertEqual(_media_metadata_lines(item),
                         ["Foto de 14/11/2023 em Mafra-SC"])

    def test_metadata_lines_show_only_available_video_location(self):
        item = MediaItem(
            "video", is_video=True, capture_location="Mafra-SC")

        self.assertEqual(
            _media_metadata_lines(item), ["Vídeo em Mafra-SC"])

    def test_metadata_lines_format_available_video_date(self):
        item = MediaItem(
            "video", is_video=True, capture_date=date(2024, 12, 14))

        self.assertEqual(
            _media_metadata_lines(item), ["Vídeo de 14/12/2024"])

    def test_metadata_lines_translate_to_english(self):
        photo = MediaItem(
            "photo", capture_date=date(2024, 12, 14),
            capture_location="Mafra-SC")
        video = MediaItem(
            "video", is_video=True, capture_location="Mafra-SC")

        self.assertEqual(
            _media_metadata_lines(photo, "en"),
            ["Photo from 14/12/2024 in Mafra-SC"])
        self.assertEqual(
            _media_metadata_lines(video, "en"), ["Video in Mafra-SC"])

    def test_draws_metadata_aligned_to_the_upper_right(self):
        hud = Hud.__new__(Hud)
        hud.sw = 1280
        hud.margin = 20
        hud.options = {"language": "pt"}
        hud.font_media_meta = Mock()
        hud.font_media_meta.size.side_effect = lambda text: (
            len(text) * 8, 14)
        metadata_surface = Mock()
        metadata_surface.get_width.return_value = 200
        metadata_surface.get_height.return_value = 14
        hud.font_media_meta.render.return_value = metadata_surface
        item = MediaItem(
            "photo",
            capture_date=date(2023, 11, 14),
            capture_location="Mafra-SC",
        )

        with patch("slideshow_pi.blit_shadowed") as draw_text:
            hud._draw_media_metadata(object(), item)

        self.assertEqual(
            [call.args[1] for call in draw_text.call_args_list],
            [metadata_surface],
        )
        self.assertEqual(
            [call.args[2] for call in draw_text.call_args_list],
            [(1060, 20)],
        )


class TestDailyDisplayHistory(unittest.TestCase):
    def test_recently_shown_items_are_deprioritized_but_never_excluded(self):
        recent = MediaItem("recently-shown")
        unseen = MediaItem("not-yet-shown")
        history = DailyDisplayHistory()
        history.mark_shown(recent)

        self.assertLess(history.repeat_weight(recent), 1.0)
        self.assertEqual(history.repeat_weight(unseen), 1.0)

        bag = ShuffleBag(
            [recent, unseen],
            rng=random.Random(3),
            weight=history.repeat_weight,
        )
        self.assertEqual(set((bag.next(), bag.next())), {recent, unseen})

    def test_same_day_items_stay_deprioritized_after_many_new_items(self):
        recent = MediaItem("shown-earlier-today")
        history = DailyDisplayHistory()
        history.mark_shown(recent)

        for index in range(150):
            history.mark_shown(MediaItem(f"new-item-{index}"))

        self.assertEqual(history.repeat_weight(recent), 0.05)

    def test_history_retains_more_than_twenty_thousand_daily_items(self):
        first = MediaItem("first-of-twenty-thousand")
        history = DailyDisplayHistory()
        history.mark_shown(first)

        for index in range(20_000):
            history.mark_shown(MediaItem(f"daily-item-{index}"))

        self.assertEqual(len(history._shown), 20_001)
        self.assertEqual(history.repeat_weight(first), 0.05)

    def test_history_is_bounded_and_resets_at_local_day_change(self):
        items = [MediaItem(f"item-{index}") for index in range(3)]
        history = DailyDisplayHistory(max_entries=2)
        for item in items:
            history.mark_shown(item)

        self.assertEqual(len(history._shown), 2)
        self.assertEqual(history.repeat_weight(items[0]), 1.0)

        history._day = date(2000, 1, 1)

        self.assertEqual(history.repeat_weight(items[2]), 1.0)
        self.assertEqual(len(history._shown), 0)


class TestVideoPlayer(unittest.TestCase):
    def test_mpv_command_streams_without_disk_cache(self):
        cmd = build_command("mpv", "https://example.invalid/v=m22",
                            max_seconds=60, fullscreen=True)
        self.assertEqual(cmd[0], "mpv")
        self.assertIn("--fullscreen", cmd)
        self.assertIn("--osd-level=1", cmd)
        self.assertIn("--cache=yes", cmd)
        self.assertNotIn("--cache-on-disk=yes", cmd)
        self.assertTrue(any(c.startswith("--demuxer-max-bytes=")
                            for c in cmd))
        self.assertIn("--length=60", cmd)
        self.assertEqual(cmd[-1], "https://example.invalid/v=m22")

    def test_mpv_zoom_is_configurable_for_portrait_video(self):
        cmd = build_command(
            "mpv", "https://example.invalid/v=m22",
            max_seconds=60, fullscreen=True, video_zoom=0.35)
        self.assertIn("--video-zoom=0.35", cmd)

    def test_mpv_can_render_into_existing_window(self):
        cmd = build_command(
            "mpv", "https://example.invalid/v=m22",
            max_seconds=60, fullscreen=True, window_id=12345)
        self.assertIn("--wid=12345", cmd)
        self.assertNotIn("--fullscreen", cmd)

    def test_ffplay_fallback_command(self):
        cmd = build_command("ffplay", "https://example.invalid/v=m22",
                            max_seconds=30, fullscreen=False, muted=True)
        self.assertEqual(cmd[0], "ffplay")
        self.assertIn("-autoexit", cmd)
        self.assertIn("-an", cmd)
        self.assertNotIn("-fs", cmd)

    def test_mpv_playlist_keeps_one_window_and_loops(self):
        cmd = build_playlist_command(
            ["https://example.invalid/one=m18",
             "https://example.invalid/two=m18"],
            "/tmp/mpv.sock",
            max_seconds=30, fullscreen=False, muted=False, hidden=True)
        self.assertIn("--window-minimized=yes", cmd)
        self.assertIn("--keep-open=no", cmd)
        self.assertIn("--loop-playlist=inf", cmd)
        self.assertIn("--prefetch-playlist", cmd)
        self.assertIn("--osd-level=1", cmd)
        self.assertIn("--input-ipc-server=/tmp/mpv.sock", cmd)
        self.assertIn("--mute=yes", cmd)
        self.assertEqual(cmd[-2:],
                         ["https://example.invalid/one=m18",
                          "https://example.invalid/two=m18"])

    def test_mpv_single_video_disables_playlist_loop(self):
        cmd = build_playlist_command(
            ["https://example.invalid/one=m18"], "/tmp/mpv.sock",
            max_seconds=30, fullscreen=False, muted=False, hidden=False,
            loop_playlist=False)
        self.assertIn("--keep-open=no", cmd)
        self.assertNotIn("--loop-playlist=inf", cmd)
        self.assertNotIn("--window-minimized=yes", cmd)

    def test_mpv_wait_for_frame_updates_hud_while_loading(self):
        session = MpvSession.__new__(MpvSession)
        session._events = []
        session._receive = Mock(
            side_effect=lambda deadline: session._events.append(
                {"event": "playback-restart"}))
        session._command = Mock()
        update_hud = Mock()

        session.wait_for_frame(on_wait=update_hud)

        update_hud.assert_called_once_with()
        session._command.assert_called_once_with(
            "set_property", "pause", True)

    def test_mpv_playlist_accepts_initial_portrait_zoom(self):
        cmd = build_playlist_command(
            ["https://example.invalid/portrait=m18"], "/tmp/mpv.sock",
            max_seconds=30, fullscreen=False, muted=False, hidden=False,
            loop_playlist=False, video_zoom=0.35)
        self.assertIn("--video-zoom=0.35", cmd)

    def test_mpv_playlist_embeds_without_minimizing_parent_window(self):
        cmd = build_playlist_command(
            ["https://example.invalid/one=m18"], "/tmp/mpv.sock",
            max_seconds=30, fullscreen=True, muted=False, hidden=True,
            window_id=12345)
        self.assertIn("--wid=12345", cmd)
        self.assertNotIn("--window-minimized=yes", cmd)
        self.assertNotIn("--fullscreen", cmd)

    def test_mpv_embed_forces_x11egl_on_wayland_with_xwayland(self):
        with patch.dict(
            os.environ,
            {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            clear=False,
        ):
            single = build_command(
                "mpv", "https://example.invalid/v=m22",
                fullscreen=True, window_id=12345)
            playlist = build_playlist_command(
                ["https://example.invalid/one=m18"], "/tmp/mpv.sock",
                max_seconds=30, fullscreen=True, muted=False, hidden=False,
                window_id=12345)
        self.assertIn("--wid=12345", single)
        self.assertIn("--gpu-context=x11egl", single)
        self.assertIn("--wid=12345", playlist)
        self.assertIn("--gpu-context=x11egl", playlist)

    def test_mpv_bitmap_overlay_writes_raw_bgra_frame(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            session = MpvSession.__new__(MpvSession)
            session._temp_dir = type(
                "TempDir", (), {"name": temp_dir})()
            commands = []
            session._command = lambda *args: commands.append(args)

            session.update_overlay(bytes((10, 20, 30, 40)), 1, 1)

            self.assertEqual(len(commands), 1)
            name, options = commands[0]
            self.assertEqual(name, "overlay-add")
            self.assertEqual(options["fmt"], "bgra")
            self.assertEqual(options["w"], 1)
            self.assertEqual(options["h"], 1)
            self.assertEqual(options["stride"], 4)
            with open(options["file"], "rb") as overlay_file:
                self.assertEqual(overlay_file.read(), bytes((10, 20, 30, 40)))

    def test_mpv_show_text_sends_osd_command(self):
        session = MpvSession.__new__(MpvSession)
        session._command = Mock()

        session.show_text("Test HUD", 1200)

        session._command.assert_called_once_with(
            "show-text", "Test HUD", 1200, 1)

    def test_video_retries_with_text_hud_after_startup_failure(self):
        session = Mock()
        session.process.poll.side_effect = [None, None, 0]
        session.wait_for_frame.side_effect = RuntimeError(
            "bitmap overlay failed")

        with (
            patch("video_player.MpvSession", return_value=session),
            patch("video_player.build_command") as build_command,
            patch("video_player.time.sleep"),
        ):
            result = play_video(
                "https://example.invalid/v=m22",
                player="mpv",
                overlay_image=Mock(return_value=(b"", 0, 0)),
                overlay_text=Mock(return_value="Test HUD"),
            )

        self.assertTrue(result)
        session.show.assert_called_once_with(muted=False)
        session.show_text.assert_called_once_with("Test HUD")
        session.close.assert_called_once_with()
        build_command.assert_not_called()

    def test_video_retries_mpv_session_before_basic_playback(self):
        failed_session = Mock()
        failed_session.wait_for_frame.side_effect = RuntimeError(
            "mpv closed the IPC socket")
        retry_session = Mock()

        with (
            patch(
                "video_player.MpvSession",
                side_effect=[failed_session, retry_session],
            ) as mpv_session,
            patch(
                "video_player._play_with_text_hud",
                side_effect=[False, True],
            ) as play_with_text,
            patch("video_player.build_command") as build_command,
        ):
            result = play_video(
                "https://example.invalid/v=m22",
                player="mpv",
                overlay_text=Mock(return_value="Test HUD"),
            )

        self.assertTrue(result)
        self.assertEqual(mpv_session.call_count, 2)
        self.assertEqual(play_with_text.call_count, 2)
        retry_session.wait_for_frame.assert_called_once()
        failed_session.close.assert_called_once_with()
        retry_session.close.assert_called_once_with()
        build_command.assert_not_called()

    def test_video_hud_text_fallback_is_localized(self):
        weather = Weather(0, 0)
        weather.temperature = 21
        weather.code = 0
        weather.wind_speed = 3
        weather.wind_direction_degrees = 90
        weather.forecast = [
            ForecastDay(date.today(), 0, 22, 12, 0, "06:30")
        ]
        hud = SimpleNamespace(
            city="Porto",
            options={
                "language": "pt",
                "show_current_temperature": True,
                "show_wind": True,
                "show_sunrise": True,
                "forecast_days": 5,
            },
        )

        portuguese_text = _video_hud_text(hud, weather)

        self.assertIn(
            "Porto · 21° · céu limpo · vento 3 m/s L", portuguese_text)
        self.assertIn("nascer do sol 06:30", portuguese_text)
        self.assertIn("Hoje 22°/12°", portuguese_text)

        media_item = MediaItem(
            "photo",
            capture_date=date(2023, 11, 14),
            capture_location="Curitiba",
        )
        metadata_text = _video_hud_text(hud, weather, media_item)
        self.assertIn("Foto de 14/11/2023 em Curitiba", metadata_text)

        hud.options["language"] = "en"
        english_text = _video_hud_text(hud, weather)

        self.assertIn(
            "Porto · 21° · clear sky · wind 3 m/s E", english_text)
        self.assertIn("sunrise 06:30", english_text)
        self.assertIn("Today 22°/12°", english_text)

    def test_play_seconds_caps_at_max(self):
        self.assertEqual(play_seconds(30.5, 60), 30.5)
        self.assertEqual(play_seconds(191.0, 60), 60)
        self.assertEqual(play_seconds(None, 60), 60)

    def test_process_watchdog_allows_video_startup_before_playback_limit(self):
        self.assertEqual(process_watchdog_seconds(None, 60), 200)
        self.assertEqual(process_watchdog_seconds(30.5, 60), 170.5)


if __name__ == "__main__":
    unittest.main()
