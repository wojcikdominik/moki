"""
Moki Configuration - All constants and settings.
"""
import os
import sys
from pathlib import Path

# Load .env file (secrets stay out of git)
_env_path = Path(__file__).parent.parent / '.env'
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, _, value = line.partition('=')
            os.environ.setdefault(key.strip(), value.strip())

# ============================================
# SCREEN & DISPLAY (Portrait mode - pre-rotated UI)
# ============================================

# Physical screen dimensions (portrait panel)
# User holds device with left side up to see landscape
SCREEN_WIDTH = 720
SCREEN_HEIGHT = 1280

# From user's perspective when holding landscape (left side up):
# - User's "horizontal" (left-right) = Physical Y (0-1280)
# - User's "vertical" (top-bottom) = Physical X (720-0, inverted)

# ============================================
# NETWORK ENDPOINTS
# ============================================

LIBRESPOT_URL = os.environ.get('LIBRESPOT_URL', 'http://localhost:3678')
LIBRESPOT_WS = os.environ.get('LIBRESPOT_WS', 'ws://localhost:3678/events')

MOKI_SEARCH_URL = os.environ.get('MOKI_SEARCH_URL', 'https://api.mokikids.de/search')
MOKI_SEARCH_LIMIT = int(os.environ.get('MOKI_SEARCH_LIMIT', '8'))
MOKI_SEARCH_TYPES = os.environ.get('MOKI_SEARCH_TYPES', 'album,playlist')

MOKI_TRANSCRIBE_URL = os.environ.get('MOKI_TRANSCRIBE_URL', 'https://api.mokikids.de/transcribe')
MOKI_TRANSCRIBE_LANGUAGE = os.environ.get('MOKI_TRANSCRIBE_LANGUAGE', 'de')
MOKI_TRANSCRIBE_TIMEOUT = int(os.environ.get('MOKI_TRANSCRIBE_TIMEOUT', '60'))

# ============================================
# PATHS
# ============================================

# Use data folder (shared catalog & images)
DATA_DIR = Path(__file__).parent.parent / 'data'
CATALOG_PATH = DATA_DIR / 'catalog.json'
PROGRESS_PATH = DATA_DIR / 'progress.json'
SETTINGS_PATH = DATA_DIR / 'settings.json'
IMAGES_DIR = DATA_DIR / 'images'
ICONS_DIR = Path(__file__).parent.parent / 'icons'
APP_LOGO = 'moki.png'
ASSETS_DIR = Path(__file__).parent.parent / 'assets'
LIBRESPOT_STATE_PATH = Path.home() / '.config' / 'go-librespot' / 'state.json'

# Logging directory
LOG_DIR = Path.home() / 'moki' / 'logs'
LOG_FILE = LOG_DIR / 'moki.log'
LOG_MAX_BYTES = 5 * 1024 * 1024  # 5MB per file
LOG_BACKUP_COUNT = 10  # Keep 10 backup files (~50MB total)

# ============================================
# COMMAND LINE FLAGS
# ============================================

MOCK_MODE = '--mock' in sys.argv or '-m' in sys.argv
FULLSCREEN = '--fullscreen' in sys.argv or '-f' in sys.argv

# ============================================
# COLORS (Design specs from web version)
# ============================================

COLORS = {
    'bg_primary': (13, 13, 13),
    'bg_secondary': (26, 26, 26),
    'bg_elevated': (40, 40, 40),
    'accent': (189, 101, 252),  # Purple #BD65FC
    'text_primary': (255, 255, 255),
    'text_secondary': (160, 160, 160),
    'text_muted': (96, 96, 96),
    'error': (232, 80, 80),
}

# ============================================
# LAYOUT & SIZES (Portrait mode)
# ============================================
# 
# User holds device with left side up (landscape view).
# Physical portrait coordinates (720 x 1280) map to user's view:
# - Physical X (0-720) → User's vertical (bottom to top)
# - Physical Y (0-1280) → User's horizontal (left to right)
#
# Layout uses physical X for "vertical" positioning from user's POV:
# - Small X = user's bottom
# - Large X = user's top

# Cover sizes (same as before)
COVER_SIZE = 410
COVER_SIZE_SMALL = int(COVER_SIZE * 0.75)  # ~307
COVER_SPACING = 20

# Layout positions (physical X axis = user's vertical)
# X=0 is user's bottom, X=720 is user's top
# Layout: | 25px | Buttons | 50px | Cover 410px | 50px | TrackInfo | 25px |
TRACK_INFO_X = 675   # Center of track info text
CAROUSEL_X = 185     # Start of cover, centered between buttons and track info
CONTROLS_X = 85      # Center of play button (25px margin + 60px radius)

# For carousel center along physical Y (user's horizontal): Y = 640 (center of 1280)
CAROUSEL_CENTER_Y = 640

# Button sizes
BTN_SIZE = 100
PLAY_BTN_SIZE = 120

# Button spacing along physical Y (user's horizontal)
BTN_SPACING = (COVER_SIZE - BTN_SIZE) // 2  # 155px

# Control column Y positions (portrait mode, matches renderer)
HOME_BTN_Y = CAROUSEL_CENTER_Y - (COVER_SIZE + COVER_SPACING) - COVER_SIZE_SMALL // 2 + BTN_SIZE // 2
RELOAD_BTN_Y = HOME_BTN_Y + BTN_SIZE + 20
MIC_BTN_Y = RELOAD_BTN_Y  # Spotify voice search (between home and prev)
HEADPHONE_BTN_Y = MIC_BTN_Y + BTN_SIZE + 20  # Spotify — below mic
HEADPHONE_BTN_Y_CHECKPOD = RELOAD_BTN_Y + BTN_SIZE + 20  # below reload on local media apps

# Progress bar (now vertical on physical screen)
PROGRESS_BAR_WIDTH = 8

# ============================================
# HOME SCREEN
# ============================================

# Home icon grid (portrait coords: Y = user's horizontal, X = user's vertical).
HOME_APPS_PER_PAGE = 15
HOME_GRID_COLS = 5
HOME_GRID_ROWS = 3
HOME_ICON_SIZE = 146
HOME_ICON_GAP_Y = 36   # between columns along user's horizontal (1280px axis)
HOME_ICON_GAP_X = 36   # between rows along user's vertical (720px axis)
HOME_ICON_HIT_PADDING = 16
# Legacy single-column positions (unused — grid layout in home_launcher.py)
HOME_ICON_SCREEN_X_FRAC = 0.32
HOME_MUSIK_ICON_SCREEN_Y_FRAC = 0.18
HOME_CHECKER_ICON_SCREEN_Y_FRAC = 0.32
HOME_LOCAL_MUSIC_ICON_SCREEN_Y_FRAC = 0.46
HOME_RADIO_ICON_SCREEN_Y_FRAC = 0.60
HOME_SETTINGS_ICON_SCREEN_Y_FRAC = 0.74
HOME_ICON_SCREEN_Y_FRAC = HOME_MUSIK_ICON_SCREEN_Y_FRAC

# ============================================
# RADIO TEDDY (Webradio live stream)
# ============================================

RADIO_TEDDY_CHANNEL_ID = '54abff23-d488-4c8c-bec4-8b961e8f172f'
RADIO_TEDDY_STREAM_URL = (
    f'https://radio-teddy.api.radiosphere.io/channels/{RADIO_TEDDY_CHANNEL_ID}/stream.mp3'
)
RADIO_TEDDY_CONTEXT_URI = 'radio:teddy:live'
RADIO_TEDDY_NAME = 'Radio TEDDY'
RADIO_IMAGE_PATH_PREFIX = '/radio/assets/'
RADIO_TEDDY_IMAGE_PATH = f'{RADIO_IMAGE_PATH_PREFIX}teddy'

# Admin PIN for settings app (4 digits, stored in settings.json)
PIN_LENGTH = 4
DEFAULT_ADMIN_PIN = '0000'

# ============================================
# CHECKPOD (Checker Tobi / ARD Sounds)
# ============================================

CHECKPOD_ARD_SHOW_ID = 'urn:ard:show:2af809299201a921'
CHECKPOD_CACHE_DIR = DATA_DIR / 'checkpod'
CHECKPOD_CATALOG_PATH = CHECKPOD_CACHE_DIR / 'catalog.json'
CHECKPOD_PROGRESS_PATH = CHECKPOD_CACHE_DIR / 'progress.json'
CHECKPOD_IMAGES_DIR = CHECKPOD_CACHE_DIR / 'images'
CHECKPOD_EPISODE_LIMIT = 30
CHECKPOD_LOAD_MORE_THRESHOLD = 2
CHECKPOD_IMAGE_PATH_PREFIX = '/checkpod/images/'
CHECKPOD_DOWNLOAD_RETENTION_DAYS = 7
# Additional ARD podcasts use the same player and separate on-disk libraries.
ARD_PODCASTS = {
    'lachlabor': ('Lachlabor', '12050715'),
    'maus': ('Die Maus zum Hören', '69106028'),
    'anna': ('Anna und die wilden Tiere', '89079206'),
}
RSS_PODCASTS = {
    'wissendrin': ('Wissendrin mit Eric', 'https://cdn.julephosting.de/podcasts/1347-pur-wissendrin-mit-eric/feed.rss'),
    'geolino': ('GEOlino Spezial', 'https://cdn.audiorella.com/podcasts/1688-geolino-spezial-der-wissenspodcast-fur-junge-entdeckerinnen-und-entdecker/feed.rss'),
    'wunder': ('Wunder dich schlau', 'https://aenx0a.podcaster.de/wunderdichschlau.rss'),
}
PODCAST_IDS = frozenset(ARD_PODCASTS) | frozenset(RSS_PODCASTS)
MPV_SOCKET_PATH = '/tmp/moki-mpv.sock'

# ============================================
# LOCAL MUSIC (on-device MP3 library)
# ============================================

LOCAL_MUSIC_DIR = DATA_DIR / 'local_music'
LOCAL_MUSIC_CATALOG_PATH = LOCAL_MUSIC_DIR / 'catalog.json'
LOCAL_MUSIC_PROGRESS_PATH = LOCAL_MUSIC_DIR / 'progress.json'
LOCAL_MUSIC_IMAGES_DIR = LOCAL_MUSIC_DIR / 'images'
LOCAL_MUSIC_IMAGE_PATH_PREFIX = '/local_music/images/'

# ============================================
# VOICE TEST (Sprachtest in settings)
# ============================================

VOICE_TEST_DIR = DATA_DIR / 'voice_test'
VOICE_TEST_LAST_PATH = VOICE_TEST_DIR / 'last.mp3'
VOICE_SEARCH_DIR = DATA_DIR / 'voice_search'
VOICE_SEARCH_LAST_PATH = VOICE_SEARCH_DIR / 'last.mp3'
SEARCH_CACHE_DIR = DATA_DIR / 'search_cache'
SEARCH_CACHE_PATH_PREFIX = '/search_cache/'
VOICE_SEARCH_MAX_SECONDS = 20  # short queries — smaller MP3, faster Whisper
VOICE_SEARCH_RESULT_LIMIT = 8
VOICE_SEARCH_MP3_BITRATE = 64
VOICE_SEARCH_API_CONNECT_TIMEOUT = 5
VOICE_SEARCH_API_READ_TIMEOUT = 20
VOICE_SEARCH_API_PROBE_MAX_WAIT = 10
VOICE_SEARCH_COUNTDOWN_SECONDS = 4  # 3, 2, 1, OK — one second each

MOKI_ASSISTANT_URL = os.environ.get('MOKI_ASSISTANT_URL', 'https://api.mokikids.de/assistant')
MOKI_ASSISTANT_HEALTH_URL = os.environ.get(
    'MOKI_ASSISTANT_HEALTH_URL', 'https://api.mokikids.de/assistant/health',
)
MOKI_ASSISTANT_READ_TIMEOUT = int(os.environ.get('MOKI_ASSISTANT_READ_TIMEOUT', '25'))
MOKI_ASSISTANT_TIMEOUT = (VOICE_SEARCH_API_CONNECT_TIMEOUT, MOKI_ASSISTANT_READ_TIMEOUT)
MOKIBOT_DIR = DATA_DIR / 'mokibot'
MOKIBOT_RECORD_PATH = MOKIBOT_DIR / 'last.mp3'
MOKIBOT_TTS_PATH = MOKIBOT_DIR / 'tts_last.mp3'
MOKIBOT_TTS_CONTEXT_URI = 'moki:mokibot:tts'
MOKIBOT_CONTEXT_APP = 'mokibot'
MOKIBOT_TIMEZONE = os.environ.get('MOKIBOT_TIMEZONE', 'Europe/Berlin')
MOKIBOT_MAX_SECONDS = VOICE_SEARCH_MAX_SECONDS
MOKIBOT_LOGO_SIZE = 220
MOKIBOT_MIC_INSET = 175  # portrait px from bottom edge → inset from right on landscape display

VOICE_TEST_MAX_SECONDS = 120
VOICE_TEST_SAMPLE_RATE = 44100
VOICE_TEST_MP3_BITRATE = 128
VOICE_TEST_LAME_QUALITY = 5  # warmer than q=2 — better for speech
VOICE_TEST_PLAYBACK_SPEAKER_BOOST = 15  # extra speaker % for Sprachtest playback only

# ============================================
# VOLUME
# ============================================

# Default volume levels (speaker = ALSA speaker, bt = PipeWire bluetooth sink)
DEFAULT_VOLUME_LEVELS = [
    {'speaker': 88, 'bt': 20, 'icon': 'volume_none'},
    {'speaker': 94, 'bt': 40, 'icon': 'volume_low'},
    {'speaker': 98, 'bt': 65, 'icon': 'volume_high'},
]

# Valid ranges for volume adjustment (+/- 1% per tap)
VOLUME_RANGE = {'speaker': (50, 100), 'bt': (5, 100)}

# ============================================
# BLUETOOTH
# ============================================

# WM8960 PipeWire sink name (constant on this hardware)
WM8960_SINK = 'alsa_output.platform-soc_sound.stereo-fallback'

# How often to poll BT connection state (seconds)
BT_MONITOR_INTERVAL = 5.0

# How long to scan for new devices (seconds)
BT_SCAN_DURATION = 20.0

# ============================================
# TIMING
# ============================================

SLEEP_TIMEOUT = 120.0  # 2 minutes of inactivity
PLAY_TIMER_DELAY = 1.0  # seconds before auto-play
SYNC_COOLDOWN = 5.0  # Block sync for 5s after play timer fires
PROGRESS_SAVE_INTERVAL = 10  # Save progress every 10 seconds
PROGRESS_EXPIRY_HOURS = 96  # Expire saved progress after 96 hours
CONTEXT_SWITCH_WATCHDOG_TIMEOUT = 25.0  # Hard failsafe for stuck context-switch loading
FAILED_PLAY_EXPIRE_SEC = 20.0  # Clear stuck loader after failed play retry window
FAILED_PLAY_AUTO_RETRY_SEC = 5.0  # One automatic retry while still connected
LOCAL_MEDIA_FINISHED_RATIO = 0.95  # Position past this fraction of duration = episode finished
STATUS_READY_MAX_AGE = 4.0  # Normal play gate: fresh librespot /status required
STATUS_READY_WAKE_MAX_AGE = 15.0  # After wake, allow slightly older status snapshot
STATUS_READY_WAKE_GRACE_SEC = 30.0  # How long after wake the relaxed gate applies

# Librespot hang recovery (auto-restart when API dead but WiFi ok)
LIBRESPOT_RECOVERY_STATUS_FAIL_THRESHOLD = 8  # consecutive /status failures while disconnected
LIBRESPOT_RECOVERY_CONTEXT_STALL_SEC = 20.0  # context-switch stuck before restart attempt
LIBRESPOT_RECOVERY_PLAY_TIMEOUT_WINDOW = 30.0  # sliding window for play/seek timeouts
LIBRESPOT_RECOVERY_PLAY_TIMEOUT_COUNT = 3  # timeouts in window -> restart
LIBRESPOT_RECOVERY_COOLDOWN_SEC = 180.0  # min seconds between restarts
LIBRESPOT_RECOVERY_MAX_PER_HOUR = 3
LIBRESPOT_RECOVERY_HEALTH_WAIT_SEC = 15.0  # wait for API after restart
LIBRESPOT_RECOVERY_WIFI_SUPPRESS_SEC = 45.0  # pause recovery during WiFi reconnect
LIBRESPOT_RECOVERY_WIFI_AP_SUPPRESS_SEC = 120.0  # wifi-connect AP can take longer

# Swipe / play pipeline
SNAP_PAUSE_SETTLE_SEC = 1.0  # defer remote pause until carousel settled
MANUAL_PLAY_SUPPRESS_SEC = 3.0  # block focus auto-play after manual play tap
PLAY_CONTEXT_WAIT_SEC = 5.0  # wait for context commit before seek/resume

# ============================================
# TOUCH & GESTURES
# ============================================

SWIPE_THRESHOLD = 50      # Minimum distance for swipe
SWIPE_VELOCITY = 0.3      # Minimum velocity (pixels/ms)
LONG_PRESS_TIME = 1.0     # Time for long press (seconds)
CAROUSEL_TOUCH_MARGIN = 50  # Extra pixels beyond cover for touch zone
MAX_SWIPE_JUMP = 5          # Max items to skip in one swipe
VELOCITY_THRESHOLDS = (1.0, 2.0, 3.5)  # Velocity breakpoints for swipe bonus
ACTION_DEBOUNCE = 0.3     # Seconds between button actions
BUTTON_PRESS_DURATION = 0.15  # Seconds to show pressed state
MENU_HOLD_TIME = 3.0      # Seconds to hold volume button to open setup menu

# ============================================
# AUTO-PAUSE (prevents music playing forever)
# ============================================

AUTO_PAUSE_TIMEOUT = 30 * 60  # 30 minutes in seconds
AUTO_PAUSE_FADE_DURATION = 5.0  # Fade out over 5 seconds

# ============================================
# ANALYTICS (PostHog)
# ============================================

# Shared write-only ingest key for anonymous usage data.
# PostHog ingest keys are write-only by design and safe to embed in client code.
# Users who run their own PostHog project can override via .env.
# If left as the placeholder, analytics stays disabled. PostHog's /batch
# endpoint returns 200 for unknown keys and silently drops events, so a
# fake key would be indistinguishable from a real one in the app logs.
POSTHOG_SHARED_API_KEY = 'phc_RScIdDyiRQI7BjV9jBOitWHkIEtJx7jKq6hIrHEPUtm'

_shared_key = '' if POSTHOG_SHARED_API_KEY.startswith('phc_REPLACE') else POSTHOG_SHARED_API_KEY
POSTHOG_API_KEY = os.environ.get('POSTHOG_API_KEY', '') or _shared_key
POSTHOG_HOST = os.environ.get('POSTHOG_HOST', 'https://us.i.posthog.com')
ANALYTICS_DISTINCT_ID = os.environ.get('ANALYTICS_DISTINCT_ID', '').strip()
ANALYTICS_INCLUDE_CONTENT = os.environ.get('ANALYTICS_INCLUDE_CONTENT', '0').lower() in ('1', 'true', 'yes')
ANALYTICS_USE_MACHINE_ID = os.environ.get('ANALYTICS_USE_MACHINE_ID', '0').lower() in ('1', 'true', 'yes')

# ============================================
# PERFORMANCE
# ============================================

PERF_LOG_INTERVAL = 5.0   # Log performance every 5 seconds
PERF_SAMPLE_SIZE = 60     # Average over 60 frames
IMAGE_CACHE_MAX_SIZE = 200  # Maximum cached images


