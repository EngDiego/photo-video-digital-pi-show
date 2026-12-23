"""Stream one album video fullscreen via mpv (preferred) or ffplay.

The player is pointed straight at the lh3 streaming URL (=m22/=m18,
which answer HTTP range requests), so playback is progressive and
nothing is written to disk: mpv's cache stays in RAM (no
--cache-on-disk) and is capped with --demuxer-max-bytes.

mpv/ffplay are system binaries, not Python dependencies:
    sudo apt install mpv        # preferred on Raspberry Pi OS
    # ffplay comes with the ffmpeg package
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable

# RAM cache cap for mpv's demuxer; enough to ride out Wi-Fi hiccups
# at 720p without growing unbounded on a small Pi.
DEMUXER_MAX_BYTES = "32MiB"
DEMUXER_MAX_BACK_BYTES = "8MiB"

# Playback duration is enforced by the player after media playback begins.
# Allow a full startup window before the wall-clock watchdog can intervene.
PLAYER_STARTUP_TIMEOUT_SECONDS = 120
STARTUP_GRACE_SECONDS = 20


def find_player() -> str | None:
    """Return 'mpv' or 'ffplay' if available on PATH, else None."""
    for name in ("mpv", "ffplay"):
        if shutil.which(name):
            return name
    return None


def play_seconds(duration_seconds: float | None,
                 max_seconds: float) -> float:
    """How long a video may stay on screen: its duration, capped."""
    if duration_seconds and duration_seconds > 0:
        return min(duration_seconds, max_seconds)
    return max_seconds


def process_watchdog_seconds(duration_seconds: float | None,
                             max_seconds: float) -> float:
    """Return a wall-clock safety timeout that does not consume playback time."""
    return (play_seconds(duration_seconds, max_seconds)
            + PLAYER_STARTUP_TIMEOUT_SECONDS
            + STARTUP_GRACE_SECONDS)


def _embed_args(window_id: int) -> list[str]:
    args = [f"--wid={window_id}"]
    # On Wayland/XWayland sessions, mpv may pick a native Wayland GPU context
    # and ignore an X11 --wid, opening a floating window sized to the video.
    if os.environ.get("DISPLAY") and (
        os.environ.get("WAYLAND_DISPLAY")
        or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    ):
        args.append("--gpu-context=x11egl")
    return args


def build_command(player: str, url: str, *, max_seconds: float = 60,
                  fullscreen: bool = True, muted: bool = False,
                  window_id: int | None = None,
                  video_zoom: float = 0) -> list[str]:
    """Player argv for streaming `url` without touching disk."""
    if player == "mpv":
        cmd = [
            "mpv", "--no-config", "--no-osc", "--really-quiet",
            "--cache=yes",  # RAM cache only; never --cache-on-disk
            "--osd-level=1",
            f"--demuxer-max-bytes={DEMUXER_MAX_BYTES}",
            f"--demuxer-max-back-bytes={DEMUXER_MAX_BACK_BYTES}",
            f"--length={max_seconds:g}",
        ]
        if window_id is not None:
            cmd.extend(_embed_args(window_id))
        elif fullscreen:
            cmd.append("--fullscreen")
        else:
            cmd.append("--geometry=1280x720")
        if muted:
            cmd.append("--mute=yes")
        if video_zoom:
            cmd.append(f"--video-zoom={video_zoom:g}")
        cmd.append(url)
        return cmd
    if player == "ffplay":
        cmd = ["ffplay", "-autoexit", "-loglevel", "error",
               "-window_title", "Photo Video Digital Pi Show",
               "-t", f"{max_seconds:g}"]
        if fullscreen:
            cmd.append("-fs")
        else:
            cmd += ["-x", "1280", "-y", "720"]
        if muted:
            cmd.append("-an")
        cmd.append(url)
        return cmd
    raise ValueError(f"unknown player: {player}")


def build_playlist_command(urls: list[str], socket_path: str, *,
                           max_seconds: float, fullscreen: bool,
                           muted: bool, hidden: bool,
                           loop_playlist: bool = True,
                           window_id: int | None = None,
                           video_zoom: float = 0) -> list[str]:
    """Build one persistent mpv process for a looping video playlist."""
    cmd = [
        "mpv", "--no-config", "--no-osc", "--really-quiet",
        "--cache=yes",
        f"--demuxer-max-bytes={DEMUXER_MAX_BYTES}",
        f"--demuxer-max-back-bytes={DEMUXER_MAX_BACK_BYTES}",
        f"--length={max_seconds:g}",
        "--keep-open=no",
        "--osd-level=1",
        f"--input-ipc-server={socket_path}",
    ]
    if loop_playlist:
        cmd.extend(["--loop-playlist=inf", "--prefetch-playlist"])
    if window_id is not None:
        cmd.extend(_embed_args(window_id))
    elif fullscreen:
        cmd.append("--fullscreen")
    else:
        cmd.append("--geometry=1280x720")
    if hidden and window_id is None:
        cmd.append("--window-minimized=yes")
    if muted or (hidden and window_id is None):
        cmd.append("--mute=yes")
    if video_zoom:
        cmd.append(f"--video-zoom={video_zoom:g}")
    cmd.extend(urls)
    return cmd


class MpvSession:
    """One persistent mpv playlist controlled over its local JSON IPC socket."""

    def __init__(self, urls: list[str], *, max_seconds: float,
                 fullscreen: bool, muted: bool, hidden: bool,
                 loop_playlist: bool = True,
                 window_id: int | None = None,
                 video_zoom: float = 0) -> None:
        self.window_id = window_id
        temp_root = "/dev/shm" if os.path.isdir("/dev/shm") else None
        self._temp_dir = tempfile.TemporaryDirectory(
            prefix="is-mpv-", dir=temp_root)
        socket_path = f"{self._temp_dir.name}/ipc"
        cmd = build_playlist_command(
            urls, socket_path, max_seconds=max_seconds,
            fullscreen=fullscreen, muted=muted, hidden=hidden,
            loop_playlist=loop_playlist, window_id=window_id,
            video_zoom=video_zoom)

        try:
            self.process = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._socket.settimeout(0.1)
            deadline = time.monotonic() + 10
            while True:
                try:
                    self._socket.connect(socket_path)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if self.process.poll() is not None:
                        raise RuntimeError(
                            f"mpv exited during startup "
                            f"(exit code {self.process.returncode})")
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "mpv did not open the IPC socket within 10 seconds")
                    time.sleep(0.05)
        except Exception:
            if hasattr(self, "process") and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=3)
            self._temp_dir.cleanup()
            raise

        self._next_request_id = 0
        self._buffer = ""
        self._events: list[dict] = []
        self._responses: dict[int, dict] = {}

    def _receive(self, deadline: float) -> None:
        while time.monotonic() < deadline:
            try:
                data = self._socket.recv(65536)
            except socket.timeout:
                if self.process.poll() is not None:
                    raise RuntimeError(
                        f"mpv exited (exit code {self.process.returncode})")
                continue
            if not data:
                raise RuntimeError("mpv closed the IPC socket")
            self._buffer += data.decode("utf-8", errors="replace")
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "event" in message:
                    self._events.append(message)
                elif "request_id" in message:
                    self._responses[message["request_id"]] = message
            return
        raise TimeoutError("Timed out waiting for an mpv response")

    def _command(self, *args) -> object | None:
        self._next_request_id += 1
        request_id = self._next_request_id
        command = list(args)
        if len(args) == 2 and isinstance(args[1], dict):
            command = {"name": args[0], **args[1]}
        payload = json.dumps({
            "command": command,
            "request_id": request_id,
        }).encode("utf-8") + b"\n"
        self._socket.sendall(payload)
        deadline = time.monotonic() + 3
        while request_id not in self._responses:
            self._receive(deadline)
        response = self._responses.pop(request_id)
        if response.get("error") != "success":
            raise RuntimeError(
                f"mpv command failed: {response.get('error')}")
        return response.get("data")

    def wait_for_frame(self, timeout: float = 120, *,
                       on_wait: Callable[[], None] | None = None) -> None:
        deadline = time.monotonic() + timeout
        next_update = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if on_wait is not None and now >= next_update:
                on_wait()
                next_update = now + 1
            if any(event.get("event") == "playback-restart"
                   for event in self._events):
                self._events = [
                    event for event in self._events
                    if event.get("event") != "playback-restart"]
                self._command("set_property", "pause", True)
                return
            try:
                self._receive(min(deadline, time.monotonic() + 0.2))
            except TimeoutError:
                continue
        raise TimeoutError("mpv did not start playback within 120 seconds")

    def show(self, *, muted: bool) -> None:
        if self.window_id is None:
            self._command("set_property", "window-minimized", False)
        self._command("set_property", "mute", muted)
        self._command("set_property", "pause", False)

    def enqueue(self, url: str) -> None:
        self._command("loadfile", url, "append")

    def get_property(self, name: str) -> object | None:
        return self._command("get_property", name)

    def set_property(self, name: str, value: object) -> None:
        self._command("set_property", name, value)

    def show_text(self, text: str, duration_ms: int = 1500) -> None:
        self._command("show-text", text, duration_ms, 1)

    def update_overlay(self, bgra: bytes, width: int, height: int) -> None:
        expected_size = width * height * 4
        if len(bgra) != expected_size:
            raise ValueError(
                f"overlay has {len(bgra)} bytes; expected {expected_size}")
        overlay_path = os.path.join(self._temp_dir.name, "hud.bgra")
        with open(overlay_path, "wb") as overlay_file:
            overlay_file.write(bgra)
        self._command("overlay-add", {
            "id": 0,
            "x": 0,
            "y": 0,
            "file": overlay_path,
            "offset": 0,
            "fmt": "bgra",
            "w": width,
            "h": height,
            "stride": width * 4,
        })

    def remove_overlay(self) -> None:
        self._command("overlay-remove", {"id": 0})

    def close(self) -> None:
        try:
            if self.process.poll() is None:
                self._command("quit")
                self.process.wait(timeout=3)
        except (OSError, RuntimeError, TimeoutError,
                subprocess.TimeoutExpired):
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        finally:
            self._socket.close()
            self._temp_dir.cleanup()


def _play_with_text_hud(session: MpvSession, *,
                        overlay_text: Callable[[], str] | None,
                        muted: bool,
                        stop_requested: Callable[[], bool] | None,
                        deadline: float,
                        on_failure: Callable[[str], None] | None = None
                        ) -> bool:
    """Keep a video's HUD visible using mpv's OSD if bitmap setup fails."""
    if overlay_text is None or session.process.poll() is not None:
        return False

    try:
        session.show(muted=muted)
        last_update = 0.0
        while session.process.poll() is None:
            if stop_requested is not None and stop_requested():
                break
            now = time.monotonic()
            if now >= deadline:
                if on_failure is not None:
                    on_failure("Video playback exceeded its watchdog timeout.")
                session.process.terminate()
                try:
                    session.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    session.process.kill()
                    session.process.wait()
                print("Video timed out and was stopped; continuing.")
                break
            if now - last_update >= 1:
                session.show_text(overlay_text())
                last_update = now
            time.sleep(0.1)
        return True
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"mpv text HUD unavailable; trying basic playback: {exc}")
        return False


def play_video(url: str, *, duration_seconds: float | None = None,
               max_seconds: float = 60, fullscreen: bool = True,
               muted: bool = False, player: str | None = None,
               overlay_image: Callable[[], tuple[bytes, int, int]] | None = None,
               overlay_text: Callable[[], str] | None = None,
               window_id: int | None = None,
               stop_requested: Callable[[], bool] | None = None,
               video_zoom: float = 0,
               on_failure: Callable[[str], None] | None = None) -> bool:
    """Play one video by streaming; block until it ends or times out.

    Returns True if a player ran (even if it exited with an error,
    e.g. an expired URL), False if no player is installed.
    """
    player = player or find_player()
    if player is None:
        return False
    if (player == "mpv"
            and (overlay_image is not None or overlay_text is not None)):
        session = None
        deadline = time.monotonic() + process_watchdog_seconds(
            duration_seconds, max_seconds)
        try:
            session = MpvSession(
                [url], max_seconds=max_seconds, fullscreen=fullscreen,
                muted=muted, hidden=False, loop_playlist=False,
                window_id=window_id, video_zoom=video_zoom)
            startup_hud_error_logged = False

            def update_startup_hud() -> None:
                nonlocal overlay_image, overlay_text
                nonlocal startup_hud_error_logged
                try:
                    if overlay_image is not None:
                        bgra, width, height = overlay_image()
                        session.update_overlay(bgra, width, height)
                    elif overlay_text is not None:
                        session.show_text(overlay_text())
                except (OSError, RuntimeError, TimeoutError) as exc:
                    if not startup_hud_error_logged:
                        print(
                            f"HUD unavailable while the video loads: {exc}")
                        startup_hud_error_logged = True
                    if overlay_image is not None:
                        overlay_image = None
                    if overlay_text is not None:
                        try:
                            session.show_text(overlay_text())
                        except (OSError, RuntimeError, TimeoutError) as osd_exc:
                            print(f"mpv text HUD unavailable: {osd_exc}")
                            overlay_text = None

            session.wait_for_frame(on_wait=update_startup_hud)
            session.show(muted=muted)
            last_overlay_update = 0.0
            while session.process.poll() is None:
                if stop_requested is not None and stop_requested():
                    break
                now = time.monotonic()
                if now - last_overlay_update >= 1:
                    try:
                        if overlay_image is not None:
                            bgra, width, height = overlay_image()
                            session.update_overlay(bgra, width, height)
                        elif overlay_text is not None:
                            session.show_text(overlay_text())
                    except (OSError, RuntimeError, TimeoutError) as exc:
                        if overlay_image is not None:
                            print(
                                "Bitmap HUD overlay unavailable; "
                                f"falling back to mpv text: {exc}")
                            overlay_image = None
                            if overlay_text is not None:
                                try:
                                    session.show_text(overlay_text())
                                except (OSError, RuntimeError, TimeoutError) as osd_exc:
                                    print(
                                        "mpv text HUD unavailable: "
                                        f"{osd_exc}")
                                    overlay_text = None
                        else:
                            print(f"mpv text HUD unavailable: {exc}")
                            overlay_text = None
                    last_overlay_update = now
                time.sleep(0.1)
        except (OSError, RuntimeError, TimeoutError) as exc:
            print(f"Could not start mpv with bitmap HUD; trying text OSD: "
                  f"{exc}")
            if (session is not None
                    and _play_with_text_hud(
                        session, overlay_text=overlay_text, muted=muted,
                        stop_requested=stop_requested, deadline=deadline,
                        on_failure=on_failure)):
                return True
            if session is not None:
                session.close()
                session = None
            retry_session = None
            try:
                retry_session = MpvSession(
                    [url], max_seconds=max_seconds,
                    fullscreen=fullscreen, muted=muted, hidden=False,
                    loop_playlist=False, window_id=window_id,
                    video_zoom=video_zoom)
                if overlay_text is not None:
                    retry_session.wait_for_frame(
                        on_wait=lambda: retry_session.show_text(
                            overlay_text()))
                    if _play_with_text_hud(
                            retry_session, overlay_text=overlay_text,
                            muted=muted, stop_requested=stop_requested,
                            deadline=deadline, on_failure=on_failure):
                        return True
            except (OSError, RuntimeError, TimeoutError) as retry_exc:
                print(f"mpv text HUD retry failed: {retry_exc}")
            finally:
                if retry_session is not None:
                    retry_session.close()
            cmd = build_command(
                "mpv", url, max_seconds=max_seconds,
                fullscreen=fullscreen, muted=muted,
                window_id=window_id, video_zoom=video_zoom)
            timeout = process_watchdog_seconds(
                duration_seconds, max_seconds)
            try:
                subprocess.run(cmd, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                if on_failure is not None:
                    on_failure(
                        "Video playback exceeded its watchdog timeout.")
                print("Video timed out and was stopped; continuing.")
            except OSError as fallback_exc:
                print(f"Could not run mpv: {fallback_exc}")
        finally:
            if session is not None:
                session.close()
        return True

    cmd = build_command(player, url, max_seconds=max_seconds,
                        fullscreen=fullscreen, muted=muted,
                        window_id=window_id if player == "mpv" else None,
                        video_zoom=video_zoom if player == "mpv" else 0)
    timeout = process_watchdog_seconds(duration_seconds, max_seconds)
    process = None
    try:
        process = subprocess.Popen(cmd)
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if stop_requested is not None and stop_requested():
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                break
            if time.monotonic() >= deadline:
                if on_failure is not None:
                    on_failure("Video playback exceeded its watchdog timeout.")
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                print("Video timed out and was stopped; continuing.")
                break
            time.sleep(0.1)
    except OSError as exc:
        print(f"Could not run {player}: {exc}")
    return True
