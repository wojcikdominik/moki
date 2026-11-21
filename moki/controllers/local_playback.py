"""
Local MP3 playback via mpv IPC (parallel to go-librespot).
"""
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ..config import MPV_SOCKET_PATH, WM8960_SINK
from ..utils import silence_wm8960_playback, restore_wm8960_output

MPV_AUDIO_DEVICE = f'pipewire/{WM8960_SINK}'

logger = logging.getLogger(__name__)


class LocalPlaybackController:
    """Play cached MP3 files through mpv with JSON IPC."""

    def __init__(
        self,
        mock_mode: bool = False,
        on_state_changed: Optional[Callable[[], None]] = None,
        on_stopped: Optional[Callable[[str, int, int, str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        get_speaker_level: Optional[Callable[[], int]] = None,
    ):
        self.mock_mode = mock_mode
        self._on_state_changed = on_state_changed or (lambda: None)
        self._on_stopped = on_stopped or (lambda uri, pos, dur, name: None)
        self._on_error = on_error or (lambda msg: None)
        self._get_speaker_level = get_speaker_level or (lambda: 100)
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._poll_thread: Optional[threading.Thread] = None
        self._poll_stop = threading.Event()
        self._playing = False
        self._paused = False
        self._context_uri: Optional[str] = None
        self._track_name: str = ''
        self._position_ms: int = 0
        self._duration_ms: int = 0
        self._is_live_stream: bool = False
        self._mock_timer_start: float = 0.0
        self._mpv_path: Optional[str] = None if mock_mode else shutil.which('mpv')
        self._mpv_unavailable: bool = False
        self._mpv_lock = threading.Lock()
        self._warm_in_progress: bool = False
        self._load_lock = threading.Lock()
        self._load_epoch = 0

    def warm_up(self):
        """Start mpv in background so play is instant when user taps."""
        if self.mock_mode or self._mpv_unavailable or not self._mpv_path:
            return
        with self._mpv_lock:
            if self._ipc_ready() or self._warm_in_progress:
                return
            self._warm_in_progress = True

        def _do():
            try:
                ok = self._ensure_mpv()
                logger.info(f'mpv warm-up {"ok" if ok else "failed"}')
            finally:
                self._warm_in_progress = False

        threading.Thread(target=_do, daemon=True, name='mpv-warmup').start()

    @property
    def player_available(self) -> bool:
        return self.mock_mode or (self._mpv_path is not None and not self._mpv_unavailable)

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._playing or self._paused

    @property
    def context_uri(self) -> Optional[str]:
        with self._lock:
            return self._context_uri

    def get_state(self) -> tuple[bool, bool, int, int, Optional[str], str]:
        """Return playing, paused, position_ms, duration_ms, context_uri, track_name."""
        with self._lock:
            return (
                self._playing,
                self._paused,
                self._position_ms,
                self._duration_ms,
                self._context_uri,
                self._track_name,
            )

    @property
    def is_live_stream(self) -> bool:
        with self._lock:
            return self._is_live_stream

    def get_live_position_ms(self) -> Optional[int]:
        """Return current position from mpv when available, else cached value."""
        if self.mock_mode:
            with self._lock:
                if self._playing or self._paused:
                    return self._position_ms
            return None
        time_pos = self._query_property('time-pos')
        if time_pos is not None:
            return max(0, int(float(time_pos) * 1000))
        with self._lock:
            if self._playing or self._paused:
                return self._position_ms
        return None

    def _wait_for_media_ready(self, timeout: float = 15.0, should_continue=lambda: True) -> bool:
        """Wait until mpv has loaded the file and is ready to play."""
        deadline = time.monotonic() + timeout
        idle = duration = None
        while time.monotonic() < deadline:
            if not should_continue():
                return False
            idle = self._query_property('idle-active')
            duration = self._query_property('duration')
            if idle is False and duration is not None and float(duration) > 0:
                return True
            time.sleep(0.1)
        logger.warning('mpv readiness timeout: idle=%r duration=%r', idle, duration)
        return False

    def _wait_for_stream_ready(self, timeout: float = 20.0) -> bool:
        """Wait until mpv has started a live HTTP stream."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            idle = self._query_property('idle-active')
            if idle is False:
                return True
            time.sleep(0.1)
        return False

    def play_stream(self, url: str, context_uri: str, track_name: str) -> bool:
        """Play a live HTTP stream (no seek/progress persistence)."""
        if self.mock_mode:
            with self._lock:
                self._is_live_stream = True
            return self._mock_play(context_uri, track_name, 0, 0)

        if not self._ensure_mpv():
            return False

        self._ensure_speaker_ready()
        self.stop(save_progress=False)

        ok = self._send_command(['loadfile', url, 'replace'])
        if not ok:
            self._on_error('Stream nicht erreichbar')
            return False

        if not self._wait_for_stream_ready():
            logger.warning(f'mpv stream not ready: {url}')
            self._on_error('Stream nicht erreichbar')
            return False

        self._send_command(['set_property', 'pause', False])
        time.sleep(0.1)

        with self._lock:
            self._playing = True
            self._paused = False
            self._context_uri = context_uri
            self._track_name = track_name
            self._position_ms = 0
            self._duration_ms = 0
            self._is_live_stream = True
        self._start_poll_thread()
        self._on_state_changed()
        logger.info(f'Live stream started: {track_name}')
        return True

    def play(
        self,
        path: Path | str,
        context_uri: str,
        track_name: str,
        start_position_ms: int = 0,
        duration_ms: int = 0,
        should_continue=lambda: True,
    ) -> bool:
        with self._load_lock:
            return self._play_recording(path, context_uri, track_name, start_position_ms,
                                        duration_ms, should_continue)

    def _play_recording(self, path, context_uri, track_name, start_position_ms,
                        duration_ms, should_continue):
        if not should_continue():
            return False
        if self.mock_mode:
            return self._mock_play(context_uri, track_name, start_position_ms, duration_ms)

        remote = isinstance(path, str) and path.startswith(('https://', 'http://'))
        if not remote and not Path(path).exists():
            logger.warning(f'Local play missing file: {path}')
            self._on_error('Datei nicht gefunden')
            return False

        if not self._ensure_mpv():
            return False

        self._ensure_speaker_ready()
        if not should_continue():
            return False
        self.stop(save_progress=False)
        epoch = self._load_epoch
        requested = lambda: epoch == self._load_epoch and should_continue()
        with self._lock:
            self._is_live_stream = False
        seek_sec = max(0.0, start_position_ms / 1000.0)

        # Do not let the first seconds play before restoring the saved position.
        if not self._send_command(['set_property', 'pause', True]):
            return False
        if not requested():
            return False
        ok = self._send_command(['loadfile', str(path), 'replace'])
        if not ok:
            self._on_error('Wiedergabe fehlgeschlagen')
            return False

        if not self._wait_for_media_ready(should_continue=requested):
            if not requested():
                return False
            logger.warning(f'mpv media not ready after load: {track_name}')
            self._on_error('Wiedergabe fehlgeschlagen')
            return False

        if not requested():
            return False
        if seek_sec > 0:
            for attempt in range(3):
                if not requested():
                    return False
                self._send_command(['seek', seek_sec, 'absolute'])
                time.sleep(0.2)
                time_pos = self._query_property('time-pos')
                actual_sec = float(time_pos) if time_pos is not None else 0.0
                if abs(actual_sec - seek_sec) <= 2.0:
                    break
                logger.warning(
                    f'mpv seek mismatch (attempt {attempt + 1}): '
                    f'wanted {seek_sec:.0f}s got {actual_sec:.0f}s'
                )
            else:
                if remote:
                    logger.warning('Online seek failed; falling back to offline download')
                    return False

        if not requested():
            return False
        self._send_command(['set_property', 'pause', False])
        time.sleep(0.1)
        if not requested():
            return False

        actual_ms = start_position_ms
        live = self.get_live_position_ms()
        if live is not None:
            actual_ms = live
        if duration_ms <= 0:
            duration = self._query_property('duration')
            if duration is not None and float(duration) > 0:
                duration_ms = int(float(duration) * 1000)

        with self._lock:
            self._playing = True
            self._paused = False
            self._context_uri = context_uri
            self._track_name = track_name
            self._position_ms = actual_ms
            self._duration_ms = duration_ms
        self._start_poll_thread()
        self._on_state_changed()
        logger.info('%s play started: %s @ %.0fs', 'Online podcast' if remote else 'Local',
                    track_name, actual_ms / 1000)
        return True

    def pause(self):
        if self.mock_mode:
            with self._lock:
                if self._playing:
                    self._playing = False
                    self._paused = True
            self._on_state_changed()
            return
        self._send_command(['set_property', 'pause', True])
        with self._lock:
            self._playing = False
            self._paused = True
        self._on_state_changed()

    def resume(self):
        if self.mock_mode:
            with self._lock:
                if self._paused:
                    self._playing = True
                    self._paused = False
                    self._mock_timer_start = time.time() - (self._position_ms / 1000.0)
            self._on_state_changed()
            return
        self._send_command(['set_property', 'pause', False])
        with self._lock:
            self._playing = True
            self._paused = False
        self._on_state_changed()

    def toggle_play(self) -> bool:
        playing, paused, _, _, _, _ = self.get_state()
        if playing:
            self.pause()
            return False
        if paused:
            self.resume()
            return True
        return False

    def seek_relative(self, delta_seconds: int) -> bool:
        """Seek by delta_seconds relative to current position."""
        if self.is_live_stream:
            return False
        if self.mock_mode:
            with self._lock:
                if not (self._playing or self._paused):
                    return False
                new_ms = self._position_ms + delta_seconds * 1000
                if self._duration_ms > 0:
                    new_ms = max(0, min(new_ms, self._duration_ms))
                else:
                    new_ms = max(0, new_ms)
                self._position_ms = new_ms
            self._on_state_changed()
            return True
        if not self.is_active:
            return False
        ok = self._send_command(['seek', delta_seconds, 'relative'])
        if ok:
            self._on_state_changed()
        return ok

    def stop(self, save_progress: bool = True):
        self._load_epoch += 1
        playing, paused, position_ms, duration_ms, context_uri, track_name = self.get_state()
        is_live = self.is_live_stream
        if save_progress and not is_live and context_uri and (playing or paused):
            live_position = self.get_live_position_ms()
            if live_position is not None:
                position_ms = live_position
            if not self.mock_mode:
                duration = self._query_property('duration')
                if duration is not None and float(duration) > 0:
                    duration_ms = int(float(duration) * 1000)
            if position_ms > 0:
                self._on_stopped(context_uri, position_ms, duration_ms, track_name)

        # Cut live audio immediately — poll-thread join used to play up to 1s longer.
        if (
            not self.mock_mode
            and is_live
            and (playing or paused)
            and self._process
            and self._process.poll() is None
        ):
            self._silence_live_output()

        self._poll_stop.set()
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        self._poll_thread = None
        self._poll_stop.clear()

        if not self.mock_mode and self._process and self._process.poll() is None:
            if is_live and (playing or paused):
                self._finish_mpv_live_stop()
            else:
                self._send_command(['stop'])
        with self._lock:
            self._playing = False
            self._paused = False
            self._context_uri = None
            self._track_name = ''
            self._position_ms = 0
            self._duration_ms = 0
            self._is_live_stream = False
        self._on_state_changed()

    def _silence_live_output(self):
        """Instant silence while mpv is still decoding (software + hardware)."""
        # Do the software cut first; PipeWire/ALSA changes can take a moment.
        self._send_commands([
            ['set_property', 'volume', 0],
            ['set_property', 'mute', True],
            ['set_property', 'pause', True],
        ])
        silence_wm8960_playback()

    def _finish_mpv_live_stop(self):
        """Stop mpv after output is already silent; restore volume on next play only."""
        self._send_command(['stop'])
        deadline = time.time() + 0.3
        while time.time() < deadline:
            if self._query_property('idle-active') is True:
                break
            time.sleep(0.02)

    def _ensure_speaker_ready(self):
        if not self.mock_mode:
            restore_wm8960_output(self._get_speaker_level())
            self._send_commands([
                ['set_property', 'volume', 100],
                ['set_property', 'mute', False],
            ])

    def shutdown(self):
        self.stop(save_progress=True)
        self._kill_mpv()

    def wait_until_idle(self, timeout: float = 2.5) -> bool:
        """Wait until mpv is not playing (for handoff to arecord)."""
        if self.mock_mode:
            with self._lock:
                if not (self._playing or self._paused):
                    return True
            time.sleep(0.1)
            return True
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_active:
                idle = self._query_property('idle-active')
                if idle is not False:
                    return True
            time.sleep(0.05)
        return not self.is_active

    def silence_for_capture(self, timeout: float = 2.5) -> bool:
        """Stop local playback and wait until the audio path is free."""
        self.stop(save_progress=False)
        return self.wait_until_idle(timeout=timeout)

    def _mock_play(
        self,
        context_uri: str,
        track_name: str,
        start_position_ms: int,
        duration_ms: int,
    ) -> bool:
        with self._lock:
            self._playing = True
            self._paused = False
            self._context_uri = context_uri
            self._track_name = track_name
            self._position_ms = start_position_ms
            self._duration_ms = duration_ms or 60000
            self._mock_timer_start = time.time() - (start_position_ms / 1000.0)
        self._start_poll_thread()
        self._on_state_changed()
        return True

    def _ipc_ready(self) -> bool:
        if not os.path.exists(MPV_SOCKET_PATH):
            return False
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect(MPV_SOCKET_PATH)
            sock.close()
            return True
        except OSError:
            return False

    def _kill_mpv(self):
        if self._process and self._process.poll() is None:
            try:
                self._process.terminate()
                self._process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self._process.kill()
                except OSError:
                    pass
        self._process = None
        if os.path.exists(MPV_SOCKET_PATH):
            try:
                os.unlink(MPV_SOCKET_PATH)
            except OSError:
                pass

    def _ensure_mpv(self) -> bool:
        if self.mock_mode:
            return True
        if self._mpv_unavailable or not self._mpv_path:
            if not self._mpv_unavailable:
                self._mpv_unavailable = True
                logger.error('mpv not installed — CheckPod playback unavailable')
                self._on_error('Player fehlt — bitte Update ausführen')
            return False

        with self._mpv_lock:
            if self._process and self._process.poll() is None:
                if self._ipc_ready():
                    return True
                logger.warning('mpv running but IPC not ready — restarting')
                self._kill_mpv()

            if os.path.exists(MPV_SOCKET_PATH):
                try:
                    os.unlink(MPV_SOCKET_PATH)
                except OSError:
                    pass

            cmd = [
                self._mpv_path,
                '--no-video',
                '--idle=yes',
                '--keep-open=yes',
                '--pause',
                f'--input-ipc-server={MPV_SOCKET_PATH}',
                '--audio-display=no',
                '--demuxer-max-bytes=8MiB',
                '--demuxer-max-back-bytes=1MiB',
                '--cache-secs=15',
                '--network-timeout=15',
                '--ao=pipewire',
                f'--audio-device={MPV_AUDIO_DEVICE}',
                '--audio-client-name=moki-local',
            ]
            try:
                self._process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                deadline = time.time() + 15.0
                while time.time() < deadline:
                    if self._process.poll() is not None:
                        err = (self._process.stderr.read() or b'').decode('utf-8', errors='replace').strip()
                        logger.error(f'mpv exited early: {err[:500]}')
                        self._process = None
                        self._on_error('Player startet nicht')
                        return False
                    if self._ipc_ready():
                        logger.info(f'mpv IPC ready (audio={MPV_AUDIO_DEVICE})')
                        return True
                    time.sleep(0.1)
                err = ''
                if self._process.stderr:
                    err = self._process.stderr.read().decode('utf-8', errors='replace').strip()
                logger.warning(f'mpv IPC socket not ready after 15s | stderr={err[:500]}')
                self._kill_mpv()
                self._on_error('Player startet nicht')
                return False
            except OSError as e:
                logger.error(f'Failed to start mpv: {e}')
                self._mpv_unavailable = True
                self._on_error('Player fehlt — bitte Update ausführen')
                self._process = None
                return False

    def _ipc_request(self, command: list):
        """Wait for the matching reply, ignoring asynchronous mpv events.

        A command written to a fresh socket is not yet executed. Waiting for its
        acknowledgement ensures stop finishes before the next loadfile is sent.
        """
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                deadline = time.monotonic() + 2.0
                sock.settimeout(2.0)
                sock.connect(MPV_SOCKET_PATH)
                sock.sendall((json.dumps({'command': command, 'request_id': 1}) + '\n').encode())
                pending = b''
                while time.monotonic() < deadline:
                    sock.settimeout(max(0.001, deadline - time.monotonic()))
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    pending += chunk
                    while b'\n' in pending:
                        line, pending = pending.split(b'\n', 1)
                        response = json.loads(line)
                        if response.get('request_id') == 1:
                            return response
                    if len(pending) > 65536:
                        break
        except (OSError, ValueError) as exc:
            logger.debug('mpv IPC request failed %s: %s', command[0], exc)
        return None

    def _send_command(self, command: list) -> bool:
        if self.mock_mode:
            return True
        response = self._ipc_request(command)
        ok = response is not None and response.get('error') == 'success'
        if not ok:
            logger.warning('mpv command %s failed: %s', command[0],
                           response.get('error') if response else 'no acknowledgement')
        return ok

    def _send_commands(self, commands: list[list]) -> bool:
        if self.mock_mode:
            return True
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.5)
            sock.connect(MPV_SOCKET_PATH)
            payload = ''.join(json.dumps({'command': command}) + '\n' for command in commands)
            sock.sendall(payload.encode('utf-8'))
            sock.close()
            return True
        except OSError as e:
            logger.warning(f'mpv IPC commands failed {commands}: {e}')
            return False

    def _query_property(self, name: str):
        if self.mock_mode:
            return None
        response = self._ipc_request(['get_property', name])
        if response and response.get('error') == 'success':
            return response.get('data')
        return None

    def _start_poll_thread(self):
        self._poll_stop.set()
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=0.5)
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _poll_loop(self):
        while not self._poll_stop.is_set():
            if self.mock_mode:
                with self._lock:
                    if self._playing and self._duration_ms > 0:
                        elapsed = time.time() - self._mock_timer_start
                        self._position_ms = min(int(elapsed * 1000), self._duration_ms)
                        if self._position_ms >= self._duration_ms:
                            self._playing = False
                            self._paused = False
                self._on_state_changed()
                time.sleep(0.5)
                continue

            idle_active = self._query_property('idle-active')
            if idle_active is True:
                playing, paused, position_ms, duration_ms, context_uri, track_name = self.get_state()
                if (
                    context_uri
                    and (playing or paused)
                    and position_ms > 0
                    and not self._is_live_stream
                ):
                    self._on_stopped(context_uri, position_ms, duration_ms, track_name)
                with self._lock:
                    had_context = self._context_uri is not None
                    self._playing = False
                    self._paused = False
                    self._context_uri = None
                    self._track_name = ''
                    self._position_ms = 0
                    self._duration_ms = 0
                    self._is_live_stream = False
                if had_context:
                    logger.info('Local playback ended (mpv idle)')
                self._on_state_changed()
                time.sleep(0.5)
                continue

            with self._lock:
                is_live = self._is_live_stream
            if not is_live:
                eof = self._query_property('eof-reached')
                if eof is True:
                    playing, paused, position_ms, duration_ms, context_uri, track_name = self.get_state()
                    if (
                        context_uri
                        and (playing or paused)
                        and position_ms > 0
                    ):
                        self._on_stopped(context_uri, position_ms, duration_ms, track_name)
                    with self._lock:
                        had_context = self._context_uri is not None
                        self._playing = False
                        self._paused = False
                        self._context_uri = None
                        self._track_name = ''
                        self._position_ms = 0
                        self._duration_ms = 0
                        self._is_live_stream = False
                    if had_context:
                        logger.info('Local playback ended (eof)')
                    self._on_state_changed()
                    time.sleep(0.5)
                    continue

            paused = self._query_property('pause')
            time_pos = self._query_property('time-pos')
            duration = self._query_property('duration')
            with self._lock:
                if paused is not None:
                    self._paused = bool(paused)
                    self._playing = not self._paused and self._context_uri is not None
                if time_pos is not None:
                    self._position_ms = max(0, int(float(time_pos) * 1000))
                if duration is not None and float(duration) > 0:
                    self._duration_ms = int(float(duration) * 1000)
            self._on_state_changed()
            time.sleep(0.5)
