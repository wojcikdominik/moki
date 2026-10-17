"""
Renderer - All drawing/rendering logic for the Moki UI.
"""
import logging
import time
import math
from typing import Optional, List, Dict, Tuple

import pygame
import pygame.gfxdraw

from .helpers import draw_aa_circle
from .image_cache import ImageCache
from .context import RenderContext
from .home_launcher import (
    HomeAppEntry, home_page_count, app_center, icon_hit_rect, visible_app_indices,
)
from ..models import CatalogItem, MenuState, NowPlaying, AppScreen, VoiceSearchPhase, MokiBotPhase
from ..utils.wifi_info import format_network_button_label
from ..config import (
    SCREEN_WIDTH, SCREEN_HEIGHT, COLORS,
    COVER_SIZE, COVER_SIZE_SMALL, COVER_SPACING,
    TRACK_INFO_X, CAROUSEL_X, CONTROLS_X, CAROUSEL_CENTER_Y,
    BTN_SIZE, PLAY_BTN_SIZE, BTN_SPACING, PROGRESS_BAR_WIDTH,
    DEFAULT_VOLUME_LEVELS, HOME_ICON_SIZE, HOME_ICON_HIT_PADDING,
    PIN_LENGTH, HOME_BTN_Y, MIC_BTN_Y, RELOAD_BTN_Y, HEADPHONE_BTN_Y, HEADPHONE_BTN_Y_CHECKPOD,
    ASSETS_DIR, MOKIBOT_LOGO_SIZE, MOKIBOT_MIC_INSET,
)

logger = logging.getLogger(__name__)


class Renderer:
    """Handles all drawing/rendering for Moki UI."""
    
    def __init__(
        self,
        screen: pygame.Surface,
        image_cache: ImageCache,
        icons: Dict[str, pygame.Surface],
        home_background: Optional[pygame.Surface] = None,
        home_apps: Optional[List[HomeAppEntry]] = None,
    ):
        self.screen = screen
        self.image_cache = image_cache
        self.icons = icons
        self._home_background = home_background
        self._home_apps = home_apps or []
        
        # Fonts
        self.font_large = pygame.font.Font(None, 42)
        self.font_medium = pygame.font.Font(None, 32)
        self.font_small = pygame.font.Font(None, 24)
        
        # Caches
        self._bg_cache: Optional[pygame.Surface] = None
        self._progress_cache: Dict[str, pygame.Surface] = {}
        self._text_cache: Dict[str, pygame.Surface] = {}
        self._last_track_key: Optional[Tuple[str, str]] = None
        self._spinner_cache: Dict[int, List[pygame.Surface]] = {}  # size -> list of frames
        self._spinner_overlay_cache: Dict[int, pygame.Surface] = {}  # size -> overlay
        self._spinner_frame_idx: int = 0  # Simple frame counter for consistent rotation
        
        # Partial update state
        self._needs_full_redraw = True
        self._static_layer: Optional[pygame.Surface] = None
        # Portrait mode: carousel spans Y axis (user's horizontal), X for vertical positioning
        self._carousel_rect = pygame.Rect(CAROUSEL_X - 50, 0, COVER_SIZE + 100, SCREEN_HEIGHT)
        self._last_playing_state: Optional[bool] = None
        self._last_selected_index: Optional[int] = None
        self.voice_search_close_rect: Optional[pygame.Rect] = None
        self.voice_search_mic_rect: Optional[pygame.Rect] = None
        self.mokibot_home_rect: Optional[pygame.Rect] = None
        self.mokibot_mic_rect: Optional[pygame.Rect] = None
        self._mokibot_logo = self._load_mokibot_logo()
        self._last_toast: Optional[str] = None
        
        # Button hit rectangles (updated during draw)
        self.add_button_rect: Optional[Tuple[int, int, int, int]] = None
        self.delete_button_rect: Optional[Tuple[int, int, int, int]] = None
        self.settings_button_rect: Optional[Tuple[int, int, int, int]] = None
        
        # Menu button rects (updated when menu is drawn)
        self.menu_button_rects: Dict[str, pygame.Rect] = {}
        self.menu_content_overflow: int = 0
        self.home_icon_rects: Dict[str, pygame.Rect] = {}
        # Header fade: spans from content_top (transparent) to screen edge (opaque)
        header_fade_size = SCREEN_WIDTH - 615  # 105px, starts just above first button top
        raw = self._build_fade_surface(header_fade_size)
        self._menu_header_fade = pygame.transform.flip(raw, True, False)

    @property
    def home_musik_rect(self) -> Optional[pygame.Rect]:
        return self.home_icon_rects.get('musik')

    @property
    def home_checker_rect(self) -> Optional[pygame.Rect]:
        return self.home_icon_rects.get('checker')

    @property
    def home_local_music_rect(self) -> Optional[pygame.Rect]:
        return self.home_icon_rects.get('local_music')

    @property
    def home_radio_rect(self) -> Optional[pygame.Rect]:
        return self.home_icon_rects.get('radio')

    @property
    def home_settings_rect(self) -> Optional[pygame.Rect]:
        return self.home_icon_rects.get('settings')
    
    @staticmethod
    def _build_fade_surface(size: int) -> pygame.Surface:
        """Create a black gradient: x=0 fully opaque, x=size fully transparent."""
        surf = pygame.Surface((size, SCREEN_HEIGHT), pygame.SRCALPHA)
        for i in range(size):
            alpha = 255 - int(255 * i / size)
            pygame.draw.line(surf, (0, 0, 0, alpha), (i, 0), (i, SCREEN_HEIGHT - 1))
        return surf

    def invalidate(self):
        """Force a full redraw on next frame."""
        self._needs_full_redraw = True
    
    @staticmethod
    def _get_track_key(item: Optional[CatalogItem], now_playing: NowPlaying,
                       is_loading: bool, pending_focus_uri: Optional[str],
                       requested_focus_uri: Optional[str], play_in_progress: bool) -> Optional[Tuple[str, str]]:
        """Return (name, artist) tuple for the title area, or None."""
        if not item:
            return None
        # Keep title tied to the focused context, and preserve it while paused
        # so resume shows the same track user paused on.
        if ((now_playing.playing or now_playing.paused) and
                now_playing.context_uri == item.uri and
                now_playing.track_name):
            return (now_playing.track_name, now_playing.track_artist or '')
        # Fallback: show last saved track metadata for this context while
        # live now_playing has not caught up yet.
        current_track = item.current_track if isinstance(item.current_track, dict) else None
        if current_track and current_track.get('name'):
            return (current_track.get('name'), current_track.get('artist') or '')
        return None
    
    def draw(self, ctx: RenderContext) -> Optional[List[pygame.Rect]]:
        """
        Main draw method.
        
        Args:
            ctx: RenderContext with all state needed to render
        
        Returns list of dirty rects for partial update, or None for full flip.
        """
        # Sleep mode - show black screen only
        if ctx.is_sleeping:
            self.screen.fill((0, 0, 0))
            self._needs_full_redraw = True
            return None
        
        # Menu overlay — draw full scene then overlay on top
        if ctx.menu_state != MenuState.CLOSED:
            self.add_button_rect = None
            self.delete_button_rect = None
            self.settings_button_rect = None
            self.home_icon_rects = {}
            self._draw_menu_frame(ctx)
            return None

        # Home screen — full scene, no carousel
        if ctx.app_screen == AppScreen.HOME:
            self.add_button_rect = None
            self.delete_button_rect = None
            self.settings_button_rect = None
            self._draw_home_screen(ctx)
            return None

        # MokiBot voice assistant screen
        if ctx.app_screen == AppScreen.MOKIBOT:
            self.add_button_rect = None
            self.delete_button_rect = None
            self.settings_button_rect = None
            self.home_icon_rects = {}
            self._draw_mokibot_screen(ctx)
            return None

        # Voice search overlay on Spotify
        if (
            ctx.app_screen == AppScreen.SPOTIFY
            and ctx.voice_search_phase != VoiceSearchPhase.CLOSED
        ):
            self.add_button_rect = None
            self.delete_button_rect = None
            self.settings_button_rect = None
            self._draw_voice_search_overlay(ctx)
            return None

        # Clear button hit rects
        self.add_button_rect = None
        self.delete_button_rect = None
        self.settings_button_rect = None
        self.home_icon_rects = {}
        
        current_item = ctx.items[ctx.selected_index] if ctx.selected_index < len(ctx.items) else None
        current_track_key = self._get_track_key(
            current_item,
            ctx.now_playing,
            ctx.is_loading,
            ctx.pending_focus_uri,
            ctx.requested_focus_uri,
            ctx.play_in_progress,
        )
        
        # Check if we need a full redraw
        state_changed = (
            self._last_playing_state != ctx.now_playing.playing or
            self._last_selected_index != ctx.selected_index or
            self._last_track_key is None or
            self._last_track_key != current_track_key
        )
        
        # Toast changes need redraw too
        toast_changed = self._last_toast != ctx.toast_message
        
        if state_changed:
            self._needs_full_redraw = True
            self._last_playing_state = ctx.now_playing.playing
            self._last_selected_index = ctx.selected_index
        
        # Empty state — still show controls (especially Home) so the user can leave.
        if not ctx.items:
            self._draw_background()
            self._draw_empty_state(ctx)
            self._draw_controls(
                ctx.is_playing,
                ctx.volume_index,
                ctx.pressed_button,
                bt_connected=ctx.bt_connected,
                bt_audio_active=ctx.bt_audio_active,
                show_reload=ctx.app_screen in (AppScreen.CHECKPOD, AppScreen.LOCAL_MUSIC),
                show_mic=(
                    ctx.app_screen == AppScreen.SPOTIFY
                    and ctx.voice_search_phase == VoiceSearchPhase.CLOSED
                ),
            )
            self._needs_full_redraw = True
            return None
        
        # Calculate effective scroll position
        if ctx.dragging:
            drag_index_offset = -ctx.drag_offset / (COVER_SIZE + COVER_SPACING)
            effective_scroll = ctx.selected_index + drag_index_offset
        else:
            effective_scroll = ctx.scroll_x
        
        # Determine if animating
        is_animating = ctx.dragging or abs(ctx.scroll_x - ctx.selected_index) > 0.01
        
        if self._needs_full_redraw:
            # Full redraw
            self._draw_background()
            self._draw_track_info(current_item, ctx)
            if ctx.app_screen == AppScreen.RADIO and ctx.now_playing.playing:
                self._draw_radio_live_badge()
            self._draw_controls(
                ctx.is_playing,
                ctx.volume_index,
                ctx.pressed_button,
                bt_connected=ctx.bt_connected,
                bt_audio_active=ctx.bt_audio_active,
                show_reload=ctx.app_screen in (AppScreen.CHECKPOD, AppScreen.LOCAL_MUSIC),
                show_mic=(
                    ctx.app_screen == AppScreen.SPOTIFY
                    and ctx.voice_search_phase == VoiceSearchPhase.CLOSED
                ),
            )
            
            if self._static_layer is None:
                self._static_layer = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT))
            self._static_layer.blit(self.screen, (0, 0))
            
            self._draw_carousel(
                ctx.items,
                effective_scroll,
                ctx.now_playing,
                ctx.delete_mode_id,
                ctx.is_loading,
                ctx.app_screen,
            )
            if ctx.toast_message:
                self._draw_toast(ctx.toast_message)
            self._last_toast = ctx.toast_message
            
            self._needs_full_redraw = False
            return None
        
        elif is_animating or toast_changed:
            # Partial update - only carousel area
            self.screen.blit(self._static_layer, 
                           self._carousel_rect.topleft, 
                           self._carousel_rect)
            self._draw_carousel(
                ctx.items,
                effective_scroll,
                ctx.now_playing,
                ctx.delete_mode_id,
                ctx.is_loading,
                ctx.app_screen,
            )
            if ctx.toast_message:
                self._draw_toast(ctx.toast_message)
            self._last_toast = ctx.toast_message
            return [self._carousel_rect]
        
        else:
            if ctx.now_playing.playing or ctx.is_loading:
                self.screen.blit(self._static_layer,
                               self._carousel_rect.topleft,
                               self._carousel_rect)
                self._draw_carousel(
                    ctx.items,
                    effective_scroll,
                    ctx.now_playing,
                    ctx.delete_mode_id,
                    ctx.is_loading,
                    ctx.app_screen,
                )
                return [self._carousel_rect]
            return []
    
    def _draw_background(self):
        """Draw pre-rendered background with gradient (portrait mode)."""
        if not self._bg_cache:
            self._bg_cache = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT))
            self._bg_cache.fill(COLORS['bg_primary'])
            # Portrait mode: gradient from right edge (user's top) along X axis
            # X=720 is user's top, so gradient fades from X=720 towards X=570
            for offset in range(150):
                x = SCREEN_WIDTH - 1 - offset  # Start at right edge (user's top)
                alpha = int(30 * (1 - offset / 150))
                color = (
                    min(255, COLORS['bg_primary'][0] + int(alpha * 0.75)),
                    min(255, COLORS['bg_primary'][1] + int(alpha * 0.4)),
                    min(255, COLORS['bg_primary'][2] + alpha),
                )
                pygame.draw.line(self._bg_cache, color, (x, 0), (x, SCREEN_HEIGHT))
            self._bg_cache = self._bg_cache.convert()
        
        self.screen.blit(self._bg_cache, (0, 0))
    
    def _render_text_rotated(self, text: str, font: pygame.font.Font, color: tuple) -> pygame.Surface:
        """Render text rotated 90° CW for portrait display mode."""
        text_surface = font.render(text, True, color)
        return pygame.transform.rotate(text_surface, -90)  # -90 = 90° CW
    
    def _draw_empty_state(self, ctx: RenderContext):
        """Draw idle screen when catalog is empty (portrait mode)."""
        center_x = SCREEN_WIDTH // 2
        center_y = SCREEN_HEIGHT // 2

        # Logo (scaled to ~160px wide, rotated to match landscape orientation)
        logo = self.icons.get('logo')
        if logo:
            logo_width = 320
            scale = logo_width / logo.get_width()
            logo_scaled = pygame.transform.smoothscale(
                logo,
                (logo_width, int(logo.get_height() * scale)),
            )
            logo_rotated = pygame.transform.rotate(logo_scaled, -90)
            logo_rect = logo_rotated.get_rect(center=(center_x + 80, center_y))
            self.screen.blit(logo_rotated, logo_rect)

        if not ctx.has_network:
            # No internet: show message + tappable Settings button
            line1 = self._render_text_rotated('No internet connection', self.font_medium, COLORS['text_secondary'])
            line1_rect = line1.get_rect(center=(center_x - 30, center_y))
            self.screen.blit(line1, line1_rect)

            # Settings button with rounded-rect background
            btn_text = self._render_text_rotated('Settings', self.font_medium, COLORS['text_primary'])
            btn_text_rect = btn_text.get_rect(center=(center_x - 90, center_y))
            pad_x, pad_y = 14, 10
            btn_bg = pygame.Rect(
                btn_text_rect.x - pad_x,
                btn_text_rect.y - pad_y,
                btn_text_rect.width + pad_x * 2,
                btn_text_rect.height + pad_y * 2,
            )
            pygame.draw.rect(self.screen, COLORS['accent'], btn_bg, border_radius=12)
            self.screen.blit(btn_text, btn_text_rect)
            self.settings_button_rect = (btn_bg.x, btn_bg.y, btn_bg.width, btn_bg.height)
        else:
            self.settings_button_rect = None
            if ctx.app_screen == AppScreen.CHECKPOD:
                if ctx.checkpod_refreshing:
                    line1 = self._render_text_rotated('Lädt Folgen…', self.font_medium, COLORS['text_secondary'])
                else:
                    line1 = self._render_text_rotated(
                        'Keine Folgen geladen — später erneut versuchen',
                        self.font_medium,
                        COLORS['text_secondary'],
                    )
            elif ctx.app_screen == AppScreen.LOCAL_MUSIC:
                line1 = self._render_text_rotated(
                    'Noch keine Dateien — MP3/M4B nach data/local_music/ kopieren, dann App erneut öffnen',
                    self.font_medium,
                    COLORS['text_secondary'],
                )
            else:
                line1 = self._render_text_rotated('Play to Moki via Spotify', self.font_medium, COLORS['text_secondary'])
            line1_rect = line1.get_rect(center=(center_x - 30, center_y))
            self.screen.blit(line1, line1_rect)

            if ctx.app_screen == AppScreen.SPOTIFY:
                line2 = self._render_text_rotated('Tap + to save', self.font_medium, COLORS['text_secondary'])
                line2_rect = line2.get_rect(center=(center_x - 60, center_y))
                self.screen.blit(line2, line2_rect)
    
    def _draw_track_info(self, item: Optional[CatalogItem], ctx: RenderContext):
        """Draw track name and artist (portrait mode - at user's top)."""
        if not item:
            return
        
        track_key = self._get_track_key(
            item,
            ctx.now_playing,
            ctx.is_loading,
            ctx.pending_focus_uri,
            ctx.requested_focus_uri,
            ctx.play_in_progress,
        )
        if not track_key:
            return
        name, artist = track_key
        if track_key != self._last_track_key:
            self._last_track_key = track_key
            
            # Portrait mode: max_width is along Y axis (user's horizontal)
            max_width = SCREEN_HEIGHT - 100
            display_name = name
            
            # First render unrotated to check width
            name_surface = self.font_large.render(display_name, True, COLORS['text_primary'])
            if name_surface.get_width() > max_width:
                # Re-render every truncation step; otherwise width never changes
                # and we collapse almost every long title to 3 chars + ellipsis.
                while len(display_name) > 3:
                    trial_text = display_name + '...'
                    trial_surface = self.font_large.render(trial_text, True, COLORS['text_primary'])
                    if trial_surface.get_width() <= max_width - 30:
                        name_surface = trial_surface
                        break
                    display_name = display_name[:-1]
                else:
                    name_surface = self.font_large.render(display_name + '...', True, COLORS['text_primary'])
            
            # Now rotate for portrait display
            name_surface = pygame.transform.rotate(name_surface, -90)
            self._text_cache['name_surface'] = name_surface
            # Position: X=TRACK_INFO_X (user's top), Y centered
            self._text_cache['name_rect'] = name_surface.get_rect(center=(TRACK_INFO_X, CAROUSEL_CENTER_Y))
            
            if artist:
                artist_surface = self._render_text_rotated(artist, self.font_medium, COLORS['text_secondary'])
                self._text_cache['artist_surface'] = artist_surface
                # Artist below title in user's view = lower X value
                self._text_cache['artist_rect'] = artist_surface.get_rect(center=(TRACK_INFO_X - 35, CAROUSEL_CENTER_Y))
            else:
                self._text_cache['artist_surface'] = None
        
        self.screen.blit(self._text_cache['name_surface'], self._text_cache['name_rect'])
        if self._text_cache.get('artist_surface'):
            self.screen.blit(self._text_cache['artist_surface'], self._text_cache['artist_rect'])
    
    def _draw_carousel(self, items: List[CatalogItem], scroll_x: float,
                       now_playing: NowPlaying, delete_mode_id: Optional[str],
                       loading: bool = False, app_screen: AppScreen = AppScreen.SPOTIFY):
        """Draw album cover carousel (portrait mode - covers along Y axis)."""
        # Portrait mode: covers laid out along Y axis (user's horizontal)
        center_y = CAROUSEL_CENTER_Y  # 640
        x = CAROUSEL_X  # Vertical position for covers
        
        max_index = max(0, len(items) - 1)
        scroll_x = max(0, min(scroll_x, max_index))
        
        start_i = max(0, int(scroll_x) - 2)
        end_i = min(len(items), int(scroll_x) + 3)
        
        center_cover_rect = None
        center_item = None
        
        # Draw covers
        for i in range(start_i, end_i):
            item = items[i]
            offset = i - scroll_x
            # Y position based on scroll (along user's horizontal)
            y = center_y + offset * (COVER_SIZE + COVER_SPACING)
            
            is_center = abs(offset) < 0.5
            size = COVER_SIZE if is_center else COVER_SIZE_SMALL
            
            draw_y = int(y - size // 2)
            # X position: center vertically, with smaller covers slightly offset
            draw_x = x + (COVER_SIZE - size) // 2
            
            if draw_y + size < 0 or draw_y > SCREEN_HEIGHT:
                continue
            
            # All items (albums and playlists) use single image field
            # Composites for playlists are pre-rendered and stored as single image
            if is_center:
                if loading:
                    cover = self.image_cache.get_dimmed(item.image, size)
                else:
                    cover = self.image_cache.get(item.image, size)
                center_cover_rect = (draw_x, draw_y, size, size)
                center_item = item
            else:
                cover = self.image_cache.get_dimmed(item.image, size)
            
            self.screen.blit(cover, (draw_x, draw_y))
        
        if center_cover_rect and center_item:
            self._draw_cover_progress(center_cover_rect, center_item, now_playing)
            
            if loading:
                self._draw_loading_spinner(center_cover_rect)
            
            if center_item.is_temp and app_screen == AppScreen.SPOTIFY:
                self._draw_add_button(center_cover_rect)
            elif delete_mode_id == center_item.id and app_screen == AppScreen.SPOTIFY:
                self._draw_delete_button(center_cover_rect)
    
    def _draw_cover_progress(self, cover_rect: tuple, item: CatalogItem, now_playing: NowPlaying):
        """Draw progress bar at the edge of the cover (portrait mode - left edge = user's bottom)."""
        if item.uri.startswith('radio:'):
            return
        cover_x, cover_y, cover_w, cover_h = cover_rect
        
        if now_playing.context_uri != item.uri:
            return
        
        progress = now_playing.progress
        if progress <= 0:
            return
        
        # Portrait mode: progress bar on left edge of cover (user sees as bottom)
        bar_width = PROGRESS_BAR_WIDTH
        fill_height = int(cover_h * min(progress, 1.0))
        
        if fill_height <= 0:
            return
        
        # Cache progress bar mask
        mask_key = f'_progress_mask_{cover_w}'
        if mask_key not in self._progress_cache:
            radius = max(12, cover_w // 25)
            mask = pygame.Surface((cover_w, cover_h), pygame.SRCALPHA)
            pygame.draw.rect(mask, (255, 255, 255, 255), (0, 0, cover_w, cover_h), border_radius=radius)
            self._progress_cache[mask_key] = mask
        
        # Reuse cached progress surface
        surf_key = f'_progress_surf_{cover_w}'
        if surf_key not in self._progress_cache:
            self._progress_cache[surf_key] = pygame.Surface((cover_w, cover_h), pygame.SRCALPHA)
        
        progress_surf = self._progress_cache[surf_key]
        progress_surf.fill((0, 0, 0, 0))
        
        # Progress bar on left edge (user's bottom), growing from top to bottom
        # User sees this as progress from left to right
        pygame.draw.rect(progress_surf, COLORS['accent'],
                        (0, 0, bar_width, fill_height))
        
        progress_surf.blit(self._progress_cache[mask_key], (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
        self.screen.blit(progress_surf, (cover_x, cover_y))
    
    def _lighten_color(self, color: tuple, amount: float = 0.3) -> tuple:
        """Make a color lighter by blending with white."""
        r, g, b = color[:3]
        return (
            min(255, int(r + (255 - r) * amount)),
            min(255, int(g + (255 - g) * amount)),
            min(255, int(b + (255 - b) * amount)),
        )
    
    def _draw_controls(self, is_playing: bool, volume_index: int, pressed_button: Optional[str] = None,
                       bt_connected: bool = False, bt_audio_active: bool = False,
                       show_reload: bool = False, show_mic: bool = False):
        """Draw playback control buttons (portrait mode - buttons along Y axis)."""
        x = CONTROLS_X
        center_y = CAROUSEL_CENTER_Y
        btn_spacing = BTN_SPACING

        gray_color = COLORS['bg_elevated']
        play_color = COLORS['accent']

        # Home button — always available from Spotify and CheckPod screens.
        home_center = (x, HOME_BTN_Y)
        home_color = self._lighten_color(gray_color) if pressed_button == 'home' else gray_color
        draw_aa_circle(self.screen, home_color, home_center, BTN_SIZE // 2)
        self._draw_icon('home', home_center)

        if show_mic:
            mic_center = (x, MIC_BTN_Y)
            mic_color = self._lighten_color(COLORS['accent']) if pressed_button == 'mic' else COLORS['accent']
            draw_aa_circle(self.screen, mic_color, mic_center, BTN_SIZE // 2)
            self._draw_icon('mic', mic_center)

        if show_reload:
            reload_center = (x, RELOAD_BTN_Y)
            reload_color = self._lighten_color(gray_color) if pressed_button == 'reload' else gray_color
            draw_aa_circle(self.screen, reload_color, reload_center, BTN_SIZE // 2)
            self._draw_icon('reload', reload_center)

        # Headphone button — only when BT is connected.
        if bt_connected:
            hp_y = HEADPHONE_BTN_Y_CHECKPOD if show_reload else HEADPHONE_BTN_Y
            hp_center = (x, hp_y)
            hp_color = COLORS['accent'] if bt_audio_active else gray_color
            if pressed_button == 'headphone':
                hp_color = self._lighten_color(hp_color)
            draw_aa_circle(self.screen, hp_color, hp_center, BTN_SIZE // 2)
            self._draw_icon('headphone', hp_center)

        # Prev button
        prev_center = (x, center_y - btn_spacing)
        prev_color = self._lighten_color(gray_color) if pressed_button == 'prev' else gray_color
        draw_aa_circle(self.screen, prev_color, prev_center, BTN_SIZE // 2)
        self._draw_icon('prev', prev_center)

        # Play/Pause button
        play_center = (x, center_y)
        play_btn_color = self._lighten_color(play_color) if pressed_button == 'play' else play_color
        draw_aa_circle(self.screen, play_btn_color, play_center, PLAY_BTN_SIZE // 2)
        self._draw_icon('pause' if is_playing else 'play', play_center)

        # Next button
        next_center = (x, center_y + btn_spacing)
        next_color = self._lighten_color(gray_color) if pressed_button == 'next' else gray_color
        draw_aa_circle(self.screen, next_color, next_center, BTN_SIZE // 2)
        self._draw_icon('next', next_center)

        # Volume button
        right_cover_edge = center_y + (COVER_SIZE + COVER_SPACING) + COVER_SIZE_SMALL // 2
        vol_center = (x, right_cover_edge - BTN_SIZE // 2)
        vol_color = self._lighten_color(gray_color) if pressed_button == 'volume' else gray_color
        draw_aa_circle(self.screen, vol_color, vol_center, BTN_SIZE // 2)
        icon_key = DEFAULT_VOLUME_LEVELS[volume_index]['icon']
        self._draw_icon(icon_key, vol_center)
    
    def _draw_icon(self, name: str, center: tuple):
        """Draw an icon centered at position."""
        icon = self.icons.get(name)
        if icon:
            rect = icon.get_rect(center=center)
            self.screen.blit(icon, rect)

    def _draw_voice_search_overlay(self, ctx: RenderContext):
        """Full-screen voice search overlay on Spotify."""
        self.screen.fill((0, 0, 0))
        self.voice_search_close_rect = None
        self.voice_search_mic_rect = None
        self._needs_full_redraw = True

        nav_center = self._MENU_NAV_CENTER
        nav_r = self._MENU_NAV_SIZE // 2
        nav_color = COLORS['bg_elevated']
        if ctx.pressed_button == 'voice_search_close':
            nav_color = self._lighten_color(nav_color)
        draw_aa_circle(self.screen, nav_color, nav_center, nav_r)
        close_icon = self.icons.get('close')
        if close_icon:
            icon_sz = 32
            scaled = pygame.transform.smoothscale(close_icon, (icon_sz, icon_sz))
            self.screen.blit(scaled, scaled.get_rect(center=nav_center))
        self.voice_search_close_rect = pygame.Rect(
            nav_center[0] - nav_r, nav_center[1] - nav_r,
            self._MENU_NAV_SIZE, self._MENU_NAV_SIZE,
        )

        phase = ctx.voice_search_phase
        cx = SCREEN_WIDTH // 2
        cy = SCREEN_HEIGHT // 2
        if phase == VoiceSearchPhase.PREPARING:
            spinner_size = 140
            status_surf = self._render_text_rotated(
                'Mikrofon wird bereit…', self.font_large, COLORS['text_primary'],
            )
            gap = 48
            block_h = spinner_size + gap + status_surf.get_height()
            block_top = cy - block_h // 2
            spinner_rect = (
                cx - spinner_size // 2,
                block_top,
                spinner_size,
                spinner_size,
            )
            self._draw_loading_spinner(spinner_rect)
            self.screen.blit(
                status_surf,
                status_surf.get_rect(
                    center=(cx, block_top + spinner_size + gap + status_surf.get_height() // 2),
                ),
            )
        elif phase == VoiceSearchPhase.COUNTDOWN:
            self._draw_voice_search_countdown(ctx.voice_search_countdown_label)
        elif phase == VoiceSearchPhase.RECORDING:
            pulse = 0.5 + 0.5 * math.sin(time.time() * 4.0)
            mic_radius = int(BTN_SIZE * (0.9 + 0.15 * pulse))
            status_surf = self._render_text_rotated(
                f'Sprich jetzt…  {ctx.voice_search_elapsed}s',
                self.font_large,
                COLORS['text_primary'],
            )
            gap = 56
            block_h = mic_radius * 2 + gap + status_surf.get_height()
            block_top = cy - block_h // 2
            mic_center = (cx, block_top + mic_radius)
            mic_color = (
                int(COLORS['accent'][0] * (0.7 + 0.3 * pulse)),
                int(COLORS['accent'][1] * (0.7 + 0.3 * pulse)),
                int(COLORS['accent'][2] * (0.7 + 0.3 * pulse)),
            )
            draw_aa_circle(self.screen, mic_color, mic_center, mic_radius)
            self._draw_icon('mic', mic_center)
            hit = mic_radius + 40
            self.voice_search_mic_rect = pygame.Rect(
                mic_center[0] - hit, mic_center[1] - hit, hit * 2, hit * 2,
            )
            self.screen.blit(
                status_surf,
                status_surf.get_rect(
                    center=(
                        cx,
                        block_top + mic_radius * 2 + gap + status_surf.get_height() // 2,
                    ),
                ),
            )
        elif phase == VoiceSearchPhase.TRANSCRIBING:
            self._draw_voice_search_status('Verstehe…', '')
        elif phase == VoiceSearchPhase.SEARCHING:
            query = ctx.voice_search_query.strip()
            if query:
                self._draw_voice_search_status('Suche…', query)
            else:
                self._draw_voice_search_status('Suche…', '')
        elif phase == VoiceSearchPhase.RESULTS:
            query = ctx.voice_search_query.strip() or 'Ergebnisse'
            items = [
                CatalogItem(
                    id=f'voice_search:{i}',
                    uri=r.uri,
                    name=r.name,
                    type=r.type,
                    artist=r.artist,
                    image=r.preview_image,
                )
                for i, r in enumerate(ctx.voice_search_results)
            ]
            if ctx.dragging:
                drag_index_offset = -ctx.drag_offset / (COVER_SIZE + COVER_SPACING)
                effective_scroll = ctx.voice_search_selected_index + drag_index_offset
            else:
                effective_scroll = ctx.voice_search_scroll_x
            self._draw_carousel(
                items,
                effective_scroll,
                NowPlaying(),
                delete_mode_id=None,
                loading=False,
                app_screen=AppScreen.SPOTIFY,
            )
            title_surf = self._render_voice_search_query_text(query)
            # Portrait: covers use Y for scroll; user's "below" = lower X (see track info).
            query_x = CAROUSEL_X - 72
            self.screen.blit(
                title_surf,
                title_surf.get_rect(center=(query_x, CAROUSEL_CENTER_Y)),
            )

        if ctx.toast_message:
            self._draw_toast(ctx.toast_message)

    def _load_mokibot_logo(self) -> Optional[pygame.Surface]:
        path = ASSETS_DIR / 'mokibot.png'
        if not path.exists():
            logger.warning(f'MokiBot logo missing: {path}')
            return None
        try:
            img = pygame.image.load(path).convert_alpha()
            img_rot = pygame.transform.rotate(img, -90)
            size = MOKIBOT_LOGO_SIZE
            return pygame.transform.smoothscale(img_rot, (size, size))
        except Exception as e:
            logger.warning(f'Failed to load MokiBot logo: {e}')
            return None

    def _draw_mokibot_screen(self, ctx: 'RenderContext'):
        """MokiBot voice assistant — logo, status, mic."""
        self.screen.fill((0, 0, 0))
        self.mokibot_home_rect = None
        self.mokibot_mic_rect = None
        self._needs_full_redraw = True

        nav_center = self._MENU_NAV_CENTER
        nav_r = self._MENU_NAV_SIZE // 2
        nav_color = COLORS['bg_elevated']
        if ctx.pressed_button == 'mokibot_home':
            nav_color = self._lighten_color(nav_color)
        draw_aa_circle(self.screen, nav_color, nav_center, nav_r)
        home_icon = self.icons.get('home')
        if home_icon:
            icon_sz = 32
            scaled = pygame.transform.smoothscale(home_icon, (icon_sz, icon_sz))
            self.screen.blit(scaled, scaled.get_rect(center=nav_center))
        self.mokibot_home_rect = pygame.Rect(
            nav_center[0] - nav_r, nav_center[1] - nav_r,
            self._MENU_NAV_SIZE, self._MENU_NAV_SIZE,
        )

        cx = SCREEN_WIDTH // 2
        phase = ctx.mokibot_phase
        logo_size = MOKIBOT_LOGO_SIZE
        logo_y = 150
        text_gap = 32
        mic_y = SCREEN_HEIGHT - MOKIBOT_MIC_INSET
        mic_radius = BTN_SIZE
        # Portrait layout: logo (top) → text band (middle) → mic (bottom).
        # On the physical landscape display that reads as logo left, text centre, mic right.
        logo_bottom = logo_y + logo_size // 2
        text_zone_top = logo_bottom + 72
        text_zone_bottom = mic_y - mic_radius - 80

        if self._mokibot_logo:
            if phase == MokiBotPhase.THINKING:
                pulse = 0.88 + 0.12 * (0.5 + 0.5 * math.sin(time.time() * 3.5))
                logo_size = max(1, int(MOKIBOT_LOGO_SIZE * pulse))
                scaled = pygame.transform.smoothscale(self._mokibot_logo, (logo_size, logo_size))
            else:
                scaled = self._mokibot_logo
            logo_rect = scaled.get_rect(center=(cx, logo_y))
            self.screen.blit(scaled, logo_rect)
            logo_bottom = logo_y + logo_size // 2
            text_zone_top = logo_bottom + 72

        status = ctx.mokibot_status_text.strip()
        reply = ctx.mokibot_reply_text.strip()
        show_reply = bool(
            reply and phase in (MokiBotPhase.SPEAKING, MokiBotPhase.PLAYING, MokiBotPhase.IDLE)
        )

        status_surf = None
        if status:
            status_surf = self._render_wrapped_text_rotated(
                status, self.font_large, COLORS['text_primary'],
                max_width=300, max_lines=3,
            )
        reply_surf = None
        if show_reply:
            reply_surf = self._render_wrapped_text_rotated(
                reply, self.font_medium, COLORS['text_secondary'],
                max_width=300, max_lines=3,
            )

        blocks: List[pygame.Surface] = []
        if status_surf is not None:
            blocks.append(status_surf)
        if reply_surf is not None:
            blocks.append(reply_surf)

        if blocks:
            total_text_h = sum(s.get_height() for s in blocks)
            total_text_h += text_gap * (len(blocks) - 1)
            zone_h = max(1, text_zone_bottom - text_zone_top)
            if total_text_h > zone_h:
                # Prefer keeping text below the logo over filling the zone.
                total_text_h = zone_h
            cursor = text_zone_top + max(0, (zone_h - total_text_h) // 2)
            if status_surf is not None:
                status_y = cursor + status_surf.get_height() // 2
                self.screen.blit(status_surf, status_surf.get_rect(center=(cx, status_y)))
                cursor = status_y + status_surf.get_height() // 2 + text_gap
            if reply_surf is not None:
                reply_y = cursor + reply_surf.get_height() // 2
                self.screen.blit(reply_surf, reply_surf.get_rect(center=(cx, reply_y)))

        mic_center = (cx, mic_y)
        if phase == MokiBotPhase.RECORDING:
            pulse = 0.5 + 0.5 * math.sin(time.time() * 4.0)
            mic_radius = int(BTN_SIZE * (0.9 + 0.15 * pulse))
            mic_color = (
                int(COLORS['accent'][0] * (0.7 + 0.3 * pulse)),
                int(COLORS['accent'][1] * (0.7 + 0.3 * pulse)),
                int(COLORS['accent'][2] * (0.7 + 0.3 * pulse)),
            )
        elif ctx.pressed_button == 'mokibot_mic':
            mic_radius = BTN_SIZE
            mic_color = self._lighten_color(COLORS['bg_elevated'])
        else:
            mic_radius = BTN_SIZE
            mic_color = COLORS['bg_elevated']

        if phase == MokiBotPhase.COUNTDOWN:
            self._draw_voice_search_countdown(ctx.mokibot_countdown_label)
        elif phase == MokiBotPhase.PREPARING:
            spinner_size = 100
            spinner_rect = (
                cx - spinner_size // 2,
                mic_center[1] - spinner_size // 2,
                spinner_size,
                spinner_size,
            )
            self._draw_loading_spinner(spinner_rect)
        elif phase != MokiBotPhase.THINKING:
            draw_aa_circle(self.screen, mic_color, mic_center, mic_radius)
            self._draw_icon('mic', mic_center)
            hit = mic_radius + 40
            self.mokibot_mic_rect = pygame.Rect(
                mic_center[0] - hit, mic_center[1] - hit, hit * 2, hit * 2,
            )

        if ctx.toast_message:
            self._draw_toast(ctx.toast_message)

    def _render_wrapped_text_rotated(
        self,
        text: str,
        font: pygame.font.Font,
        color,
        *,
        max_width: int,
        max_lines: int,
    ) -> pygame.Surface:
        """Word-wrap then rotate for portrait display."""
        words = text.split()
        lines: List[str] = []
        current = ''
        for word in words:
            trial = f'{current} {word}'.strip()
            if font.size(trial)[0] <= max_width or not current:
                current = trial
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1].rstrip('.') + '…'
        surfaces = [font.render(line, True, color) for line in lines]
        total_h = sum(s.get_height() for s in surfaces) + max(0, len(surfaces) - 1) * 6
        max_w = max((s.get_width() for s in surfaces), default=0)
        block = pygame.Surface((max_w, total_h), pygame.SRCALPHA)
        y = 0
        for surf in surfaces:
            block.blit(surf, (0, y))
            y += surf.get_height() + 6
        return pygame.transform.rotate(block, -90)

    def _render_voice_search_query_text(self, text: str) -> pygame.Surface:
        """Render search query rotated; truncate along user's horizontal (pre-rotate width)."""
        display = text.strip() or 'Ergebnisse'
        max_width = COVER_SIZE + 80
        surface = self.font_large.render(display, True, COLORS['text_primary'])
        if surface.get_width() > max_width:
            while len(display) > 3:
                trial = self.font_large.render(display + '…', True, COLORS['text_primary'])
                if trial.get_width() <= max_width:
                    surface = trial
                    break
                display = display[:-1]
            else:
                surface = self.font_large.render(display + '…', True, COLORS['text_primary'])
        return pygame.transform.rotate(surface, -90)

    def _draw_voice_search_countdown(self, label: str):
        """Large centered countdown: 3 red, 2 orange, 1 yellow, OK green."""
        if not label:
            return
        colors = {
            '3': COLORS['error'],
            '2': (255, 140, 50),
            '1': (255, 220, 60),
            'OK': (96, 210, 120),
        }
        color = colors.get(label, COLORS['text_primary'])
        center = (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2)
        num_surf = self._render_text_rotated(label, self.font_large, color)
        scale = 2.8 if label != 'OK' else 2.2
        num_surf = pygame.transform.smoothscale(
            num_surf,
            (
                max(1, int(num_surf.get_width() * scale)),
                max(1, int(num_surf.get_height() * scale)),
            ),
        )
        self.screen.blit(num_surf, num_surf.get_rect(center=center))

    def _draw_voice_search_text_stack(
        self,
        entries: List[Tuple[str, pygame.font.Font, Tuple[int, int, int]]],
    ):
        """Draw rotated text lines centered on screen with spacing from rendered size."""
        if not entries:
            return
        gap = 44
        surfaces = [
            self._render_text_rotated(text, font, color)
            for text, font, color in entries
        ]
        total_height = sum(s.get_height() for s in surfaces) + gap * (len(surfaces) - 1)
        cx = SCREEN_WIDTH // 2
        cy = SCREEN_HEIGHT // 2
        top_y = cy - total_height // 2
        y_cursor = top_y
        for surf in surfaces:
            center_y = y_cursor + surf.get_height() // 2
            self.screen.blit(surf, surf.get_rect(center=(cx, center_y)))
            y_cursor += surf.get_height() + gap

    def _draw_voice_search_status(self, status: str, query: str):
        """Center status lines for voice search phases."""
        entries: List[Tuple[str, pygame.font.Font, Tuple[int, int, int]]] = [
            (status, self.font_large, COLORS['text_primary']),
        ]
        if query:
            display = query.strip()
            if len(display) > 50:
                display = display[:47] + '…'
            entries.append((f'„{display}"', self.font_medium, COLORS['text_secondary']))
        self._draw_voice_search_text_stack(entries)
    
    def _draw_overlay_button(self, cover_rect: tuple, icon_name: str, tint: tuple) -> tuple:
        """Draw a tinted icon button on the cover. Returns (x, y, w, h) hit rect."""
        cover_x, cover_y, cover_w, cover_h = cover_rect
        btn_size, icon_size, margin = 100, 72, 16
        touch_padding = 60
        circle_radius = int(icon_size * (42 / 56) / 2)
        btn_x = cover_x + margin
        btn_y = cover_y + cover_h - btn_size - margin
        center = (btn_x + btn_size // 2, btn_y + btn_size // 2)
        
        draw_aa_circle(self.screen, (255, 255, 255), center, circle_radius)
        
        icon = self.icons.get(icon_name)
        if icon:
            scaled = pygame.transform.smoothscale(icon, (icon_size, icon_size))
            tinted = scaled.copy()
            tinted.fill(tint, special_flags=pygame.BLEND_RGB_MULT)
            self.screen.blit(tinted, tinted.get_rect(center=center))
        
        hit_x = btn_x - touch_padding
        hit_y = btn_y - touch_padding
        hit_size = btn_size + touch_padding * 2
        return (hit_x, hit_y, hit_size, hit_size)
    
    def _draw_add_button(self, cover_rect: tuple):
        """Draw + button on cover for temp items."""
        self.add_button_rect = self._draw_overlay_button(cover_rect, 'plus', COLORS['accent'])
    
    def _draw_delete_button(self, cover_rect: tuple):
        """Draw - button on cover for delete mode."""
        self.delete_button_rect = self._draw_overlay_button(cover_rect, 'minus', COLORS['error'])
    
    def _generate_spinner_frames(self, size: int, num_frames: int = 30) -> List[pygame.Surface]:
        """Generate pre-rendered spinner frames for smooth animation with ease-in-out."""
        frames = []
        spinner_size = size * 0.15 * 1.25  # 15% of cover size, 25% larger
        dot_radius = max(2, int(spinner_size * 0.15 * 1.25 * 0.9))  # 25% larger, then 10% smaller
        dot_distance = spinner_size * 0.45 * 1.25  # 25% larger
        
        def ease_in_out(t: float) -> float:
            """Stronger cubic ease-in-out function for more pronounced acceleration/deceleration."""
            if t < 0.5:
                return 4.0 * t * t * t
            else:
                return 1.0 - pow(-2.0 * t + 2.0, 3) / 2.0
        
        for frame_idx in range(num_frames):
            # Create frame surface
            frame = pygame.Surface((size, size), pygame.SRCALPHA)
            center_x = size // 2
            center_y = size // 2
            
            # Split rotation into two 180-degree halves, each with ease-in-out
            half_frames = num_frames / 2.0
            if frame_idx < half_frames:
                # First half: 0 to 180 degrees with ease-in-out
                t = frame_idx / half_frames if half_frames > 0 else 0.0
                eased_t = ease_in_out(t)
                rotation_rad = math.radians(eased_t * 180)
            else:
                # Second half: 180 to 360 degrees with ease-in-out
                t = (frame_idx - half_frames) / half_frames if half_frames > 0 else 0.0
                eased_t = ease_in_out(t)
                rotation_rad = math.radians(180 + eased_t * 180)
            
            # Draw 4 solid white dots
            for i in range(4):
                corner_angle = rotation_rad + (i * math.pi / 2)
                dot_x = int(center_x + math.cos(corner_angle) * dot_distance)
                dot_y = int(center_y + math.sin(corner_angle) * dot_distance)
                pygame.draw.circle(frame, (255, 255, 255), (dot_x, dot_y), dot_radius)
            
            frames.append(frame.convert_alpha())
        
        return frames
    
    def _get_spinner_overlay(self, size: int) -> pygame.Surface:
        """Get or create cached dimming overlay for spinner."""
        if size not in self._spinner_overlay_cache:
            overlay = pygame.Surface((size, size), pygame.SRCALPHA)
            overlay.fill((0, 0, 0, 115))  # 45% dark overlay
            self._spinner_overlay_cache[size] = overlay.convert_alpha()
        return self._spinner_overlay_cache[size]
    
    def _draw_loading_spinner(self, cover_rect: tuple):
        """Draw loading spinner on cover art using pre-rendered frames.
        
        No overlay needed — the center cover is already drawn dimmed when loading.
        """
        cover_x, cover_y, cover_w, cover_h = cover_rect
        size = max(cover_w, cover_h)
        
        # Get or create cached spinner frames
        if size not in self._spinner_cache:
            self._spinner_cache[size] = self._generate_spinner_frames(size, num_frames=30)
        
        frames = self._spinner_cache[size]
        
        # Simple frame counter - increments every draw call
        # At 30 FPS, this gives 1 rotation per second
        # At 60 FPS, 2 rotations per second (still smooth)
        frame = frames[self._spinner_frame_idx % len(frames)]
        self._spinner_frame_idx += 1
        
        # Blit the pre-rendered frame
        self.screen.blit(frame, (cover_x, cover_y))
    
    def _draw_toast(self, message: str):
        """Draw a toast pill with rotated text, centered on the carousel area."""
        text_surface = self.font_medium.render(message, True, COLORS['text_primary'])
        text_w, text_h = text_surface.get_size()
        
        # Pill dimensions (padding around text, then rotated)
        pad_x, pad_y = 24, 14
        pill_w = text_w + pad_x * 2
        pill_h = text_h + pad_y * 2
        
        pill = pygame.Surface((pill_w, pill_h), pygame.SRCALPHA)
        pygame.draw.rect(pill, (30, 30, 30, 220), (0, 0, pill_w, pill_h), border_radius=pill_h // 2)
        pill.blit(text_surface, (pad_x, pad_y))
        
        # Rotate for portrait display
        rotated = pygame.transform.rotate(pill, -90)
        
        # Center on carousel area
        rect = rotated.get_rect(center=(CAROUSEL_X + COVER_SIZE // 2, CAROUSEL_CENTER_Y))
        self.screen.blit(rotated, rect)
    
    # ============================================
    # HOME SCREEN
    # ============================================

    def _draw_home_screen(self, ctx: 'RenderContext'):
        """Draw paginated home launcher (4×2 grid, swipe between pages)."""
        self._needs_full_redraw = True
        self.home_icon_rects = {}

        if self._home_background is not None:
            bg_rect = self._home_background.get_rect(center=(SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2))
            self.screen.blit(self._home_background, bg_rect)
        else:
            self.screen.fill(COLORS['bg_primary'])

        apps = self._home_apps
        if not apps:
            if ctx.toast_message:
                self._draw_toast(ctx.toast_message)
            return

        if ctx.home_dragging:
            drag_offset = ctx.home_drag_offset
            page_scroll = ctx.home_page_scroll - drag_offset / SCREEN_HEIGHT
        else:
            drag_offset = 0.0
            page_scroll = ctx.home_page_scroll

        pressed_key = ctx.pressed_button
        for index in visible_app_indices(len(apps), page_scroll):
            app = apps[index]
            if app.icon is None:
                continue
            center = app_center(index, page_scroll, drag_offset)
            if center[1] < -HOME_ICON_SIZE or center[1] > SCREEN_HEIGHT + HOME_ICON_SIZE:
                continue
            press_id = f'home_{app.app_id}'
            self._draw_home_icon_at(app.icon, center, pressed_key == press_id)
            self.home_icon_rects[app.app_id] = icon_hit_rect(center)

        pages = home_page_count(len(apps))
        if pages > 1:
            self._draw_home_page_dots(ctx.home_page_index, pages)

        if ctx.toast_message:
            self._draw_toast(ctx.toast_message)
            self._last_toast = ctx.toast_message

    def _draw_home_icon_at(
        self,
        icon: pygame.Surface,
        center: Tuple[int, int],
        pressed: bool,
    ):
        draw_icon = icon
        if pressed:
            pressed_size = max(1, int(icon.get_width() * 0.92))
            draw_icon = pygame.transform.smoothscale(icon, (pressed_size, pressed_size))
        self.screen.blit(draw_icon, draw_icon.get_rect(center=center))

    def _draw_home_page_dots(self, active_page: int, page_count: int):
        """Page indicator dots (user's bottom = low X on screen)."""
        dot_r = 6
        gap = 18
        total_w = page_count * (dot_r * 2) + (page_count - 1) * gap
        start_y = SCREEN_HEIGHT // 2 - total_w // 2 + dot_r
        x = 48
        for page in range(page_count):
            center = (x, start_y + page * (dot_r * 2 + gap))
            color = COLORS['text_primary'] if page == active_page else COLORS['text_muted']
            pygame.draw.circle(self.screen, color, center, dot_r)

    def _draw_home_icon(
        self,
        icon: Optional[pygame.Surface],
        center: Optional[Tuple[int, int]],
        pressed_key: str,
        pressed_button: Optional[str],
        rect_attr: str,
    ):
        """Legacy helper — kept for compatibility with older call sites."""
        if icon is None or center is None:
            return
        self._draw_home_icon_at(icon, center, pressed_button == pressed_key)
        setattr(self, rect_attr, icon_hit_rect(center))

    def _draw_radio_live_badge(self):
        """Small green Live label below the cover (user's bottom = lower X)."""
        label = self._render_text_rotated('Live', self.font_medium, (96, 210, 120))
        query_x = CAROUSEL_X - 72
        self.screen.blit(label, label.get_rect(center=(query_x, CAROUSEL_CENTER_Y)))
    
    # ============================================
    # SETUP MENU
    # ============================================

    # Shared layout constants for all menu screens.
    # Physical portrait 720x1280; user holds left-side up.
    # High physical X = user's top. Buttons stack downward (decreasing X).
    _MENU_BTN_H = 80
    _MENU_BTN_GAP = 10
    _MENU_BTN_W = 400
    _MENU_BTN_Y = 440           # physical Y start (centered on 640)
    _MENU_TITLE_X = 670         # title (fixed top)
    _MENU_CONTENT_TOP = 530     # first button x (below gradient fade)
    _MENU_CONTENT_BOT = 20      # content extends to near screen edge
    _MENU_NAV_SIZE = 60          # close/back icon button diameter
    _MENU_NAV_CENTER = (670, 50)   # close/back icon button center (user's top-left)
    _PIN_KEYPAD_KEYS = [
        ['1', '2', '3'],
        ['4', '5', '6'],
        ['7', '8', '9'],
        ['back', '0', 'ok'],
    ]
    _PIN_KEYPAD_BTN = 72
    _PIN_KEYPAD_GAP = 12

    _MUSIC_SEARCH_KEYPAD_BTN = 52
    _MUSIC_SEARCH_KEYPAD_GAP = 6
    # Wide rows along physical Y (= user's landscape horizontal, 1280px)
    _MUSIC_SEARCH_KEYBOARD_ROWS = [
        ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j', 'k'],
        ['l', 'm', 'n', 'o', 'p', 'q', 'r', 's', 't', 'u', 'v'],
        ['w', 'x', 'y', 'z', 'ä', 'ö', 'ü', 'ß'],
        ['space', 'back', 'go'],
    ]

    _VOL_LABELS = [
        ('speaker', ['Speaker low', 'Speaker mid', 'Speaker high']),
        ('bt', ['BT low', 'BT mid', 'BT high']),
    ]

    def _draw_menu_frame(self, ctx: 'RenderContext'):
        """Draw fully black background then the active menu screen."""
        self.screen.fill((0, 0, 0))
        self.menu_button_rects = {}

        # Determine title and content items per screen
        if ctx.menu_state == MenuState.PIN_ENTRY:
            self._draw_pin_screen(ctx, title='Enter code', subtitle='')
        elif ctx.menu_state == MenuState.CHANGE_PIN:
            subtitles = ['Current PIN', 'New PIN', 'Confirm PIN']
            step = min(ctx.change_pin_step, len(subtitles) - 1)
            self._draw_pin_screen(ctx, title='Change PIN', subtitle=subtitles[step])
        elif ctx.menu_state == MenuState.MAIN:
            title = 'Settings'
            nav_icon = 'close'
            items = self._build_main_content(ctx)
        elif ctx.menu_state == MenuState.WIFI_LIST:
            title = 'WiFi'
            nav_icon = 'back'
            items = self._build_wifi_content(ctx)
        elif ctx.menu_state == MenuState.WIFI_AP:
            title = 'WiFi'
            nav_icon = 'back'
            items = [
                ('text', '1. Connect to WiFi'),
                ('text', '    network "Moki-Setup"'),
                ('spacer',),
                ('text', '2. Choose your WiFi network'),
                ('spacer',),
                ('text', '3. Enter the password'),
            ]
        elif ctx.menu_state == MenuState.BT_LIST:
            title = 'Bluetooth'
            nav_icon = 'back'
            items = self._build_bt_content(ctx)
        elif ctx.menu_state == MenuState.VOLUME_LEVELS:
            title = 'Volume'
            nav_icon = 'back'
            items = self._build_volume_content(ctx)
        elif ctx.menu_state == MenuState.VOICE_TEST:
            title = 'Sprachtest'
            nav_icon = 'back'
            items = self._build_voice_test_content(ctx)
        elif ctx.menu_state == MenuState.MUSIC_SEARCH:
            self._draw_music_search_screen(ctx)
        elif ctx.menu_state == MenuState.MUSIC_SEARCH_RESULTS:
            title = 'Ergebnisse'
            nav_icon = 'back'
            items = self._build_music_search_results_content(ctx)
        else:
            return

        if ctx.menu_state in (MenuState.PIN_ENTRY, MenuState.CHANGE_PIN, MenuState.MUSIC_SEARCH):
            return

        H = self._MENU_BTN_H

        # 1. Draw scrollable content first (chrome overlays on top)
        self._draw_menu_content(items, ctx.menu_scroll_offset)

        # 2. Header fade: full gradient from content area (transparent) to screen edge (opaque)
        #    Content scrolls visibly under the title, fading out — iOS-style.
        self.screen.blit(self._menu_header_fade, (615, 0))

        # 3. Draw chrome on top: title + nav button
        title_surf = self._render_text_rotated(title, self.font_large, COLORS['text_primary'])
        self.screen.blit(title_surf, title_surf.get_rect(center=(self._MENU_TITLE_X, CAROUSEL_CENTER_Y)))

        nav_center = self._MENU_NAV_CENTER
        nav_r = self._MENU_NAV_SIZE // 2
        nav_color = COLORS['bg_elevated']
        if ctx.pressed_button == 'menu_close':
            nav_color = self._lighten_color(nav_color)
        draw_aa_circle(self.screen, nav_color, nav_center, nav_r)
        nav_icon_img = self.icons.get(nav_icon)
        if nav_icon_img:
            icon_sz = 32
            scaled = pygame.transform.smoothscale(nav_icon_img, (icon_sz, icon_sz))
            self.screen.blit(scaled, scaled.get_rect(center=nav_center))
        self.menu_button_rects['close'] = pygame.Rect(
            nav_center[0] - nav_r, nav_center[1] - nav_r,
            self._MENU_NAV_SIZE, self._MENU_NAV_SIZE)

        self._needs_full_redraw = True

    def _build_main_content(self, ctx: 'RenderContext') -> list:
        items = [
            ('button', 'home', 'Home', COLORS['bg_elevated']),
            ('separator',),
            ('button', 'wifi', 'WiFi', COLORS['bg_elevated']),
            ('button', 'bluetooth', 'Bluetooth', COLORS['bg_elevated']),
            ('button', 'volume', 'Volume levels', COLORS['bg_elevated']),
            ('button', 'voice_test', 'Sprachtest', COLORS['bg_elevated']),
            ('button', 'music_search', 'Musik suchen', COLORS['bg_elevated']),
            ('separator',),
            ('button', 'auto_pause', f'Auto-pause: {ctx.auto_pause_minutes} min', COLORS['bg_elevated']),
            ('button', 'progress_expiry', f'Remember: {ctx.progress_expiry_hours} hrs', COLORS['bg_elevated']),
            ('separator',),
        ]
        # Dynamic update button
        if ctx.update_running:
            items.append(('button', 'check_update', 'Updating...', COLORS['bg_elevated']))
        elif ctx.update_checking:
            items.append(('button', 'check_update', 'Checking...', COLORS['bg_elevated']))
        elif ctx.update_available:
            items.append(('button', 'check_update', 'Update now', COLORS['accent']))
        else:
            items.append(('button', 'check_update', 'Check for updates', COLORS['bg_elevated']))
        items += [
            ('separator',),
            ('button', 'change_pin', 'Change PIN', COLORS['bg_elevated']),
            ('button', 'reboot', 'Confirm Reboot?' if ctx.reboot_confirm_pending else 'Reboot', COLORS['bg_elevated']),
            ('button', 'shutdown', 'Confirm Shutdown?' if ctx.shutdown_confirm_pending else 'Shutdown', COLORS['error']),
            ('button', 'reset', 'Confirm Factory Reset?' if ctx.reset_confirm_pending else 'Factory Reset', COLORS['error']),
        ]
        if ctx.app_version_label:
            items.append(('footer', f'Version: {ctx.app_version_label}'))
        return items

    def _split_transcript_lines(self, text: str, max_len: int = 40) -> list:
        """Split transcript into scrollable menu lines."""
        words = text.split()
        if not words:
            return [text]
        lines = []
        current = words[0]
        for word in words[1:]:
            candidate = f'{current} {word}'
            if len(candidate) <= max_len:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
        return lines

    def _build_voice_test_content(self, ctx: 'RenderContext') -> list:
        voice_transcript = getattr(ctx, 'voice_transcript', None)
        voice_transcribing = getattr(ctx, 'voice_transcribing', False)
        voice_transcribe_error = getattr(ctx, 'voice_transcribe_error', None)

        if ctx.voice_recording:
            status = f'Aufnahme… {ctx.voice_recording_elapsed}s'
        elif ctx.voice_preparing:
            status = 'Vorbereiten…'
        elif ctx.voice_encoding:
            status = 'Speichern…'
        elif voice_transcribing:
            status = 'Transkribiere…'
        elif ctx.voice_playing:
            status = 'Wiedergabe…'
        elif voice_transcribe_error:
            status = voice_transcribe_error
        elif voice_transcript:
            status = 'Erkannt:'
        elif ctx.voice_has_recording:
            status = 'Bereit — Abspielen oder Text'
        else:
            status = 'Noch keine Aufnahme'

        items = [
            ('text', status),
            ('spacer',),
        ]

        if voice_transcript and not voice_transcribing:
            for line in self._split_transcript_lines(voice_transcript):
                items.append(('text', line))
            items.append(('spacer',))

        if ctx.voice_recording:
            items.append(('button', 'voice_record', 'Stop', COLORS['error']))
        elif not ctx.voice_encoding and not ctx.voice_preparing and not voice_transcribing:
            items.append(('button', 'voice_record', 'Aufnehmen', COLORS['accent']))
        if (
            ctx.voice_has_recording
            and not ctx.voice_recording
            and not ctx.voice_encoding
            and not ctx.voice_preparing
            and not voice_transcribing
        ):
            items.append(('button', 'voice_play', 'Abspielen', COLORS['bg_elevated']))
            label = 'Nochmal' if voice_transcribe_error else 'In Text umwandeln'
            items.append(('button', 'voice_transcribe', label, COLORS['bg_elevated']))
        return items

    def _draw_music_search_screen(self, ctx: 'RenderContext'):
        """Draw music search: query on top, wide keyboard below (landscape-friendly)."""
        nav_center = self._MENU_NAV_CENTER
        nav_r = self._MENU_NAV_SIZE // 2
        nav_color = COLORS['bg_elevated']
        if ctx.pressed_button == 'menu_close':
            nav_color = self._lighten_color(nav_color)
        draw_aa_circle(self.screen, nav_color, nav_center, nav_r)
        nav_icon_img = self.icons.get('back')
        if nav_icon_img:
            icon_sz = 32
            scaled = pygame.transform.smoothscale(nav_icon_img, (icon_sz, icon_sz))
            self.screen.blit(scaled, scaled.get_rect(center=nav_center))
        self.menu_button_rects['close'] = pygame.Rect(
            nav_center[0] - nav_r, nav_center[1] - nav_r,
            self._MENU_NAV_SIZE, self._MENU_NAV_SIZE,
        )

        title_surf = self._render_text_rotated('Musik suchen', self.font_large, COLORS['text_primary'])
        self.screen.blit(title_surf, title_surf.get_rect(center=(self._MENU_TITLE_X, CAROUSEL_CENTER_Y)))

        query = ctx.search_query.strip()
        if query:
            display = query if len(query) <= 40 else query[:38] + '…'
            query_color = COLORS['text_primary']
            query_font = self.font_large
        else:
            display = 'Tippe deine Suche…'
            query_color = COLORS['text_muted']
            query_font = self.font_medium

        # Query above keyboard (high physical X = user's top area)
        query_x = 590
        query_surf = self._render_text_rotated(display, query_font, query_color)
        query_center = (query_x, CAROUSEL_CENTER_Y)
        self.screen.blit(query_surf, query_surf.get_rect(center=query_center))
        line_half = min(320, max(80, query_surf.get_height() // 2 + 16))
        pygame.draw.line(
            self.screen, COLORS['text_muted'],
            (query_x - 18, query_center[1] - line_half),
            (query_x - 18, query_center[1] + line_half), 2,
        )

        btn = self._MUSIC_SEARCH_KEYPAD_BTN
        gap = self._MUSIC_SEARCH_KEYPAD_GAP
        rows = self._MUSIC_SEARCH_KEYBOARD_ROWS
        max_cols = max(len(row) for row in rows)
        grid_w = btn * max_cols + gap * (max_cols - 1)
        grid_h = btn * len(rows) + gap * (len(rows) - 1)
        # Keyboard in lower half (low physical X) — uses full landscape width
        grid_center_x = 195
        grid_center_y = CAROUSEL_CENTER_Y
        grid_origin_x = grid_center_x + grid_h // 2
        grid_origin_y = grid_center_y - grid_w // 2

        labels = {'space': '␣', 'back': '⌫', 'go': 'OK'}
        for row_idx, row in enumerate(rows):
            col_offset = (max_cols - len(row)) // 2
            for col_idx, key in enumerate(row):
                rect = pygame.Rect(
                    grid_origin_x - row_idx * (btn + gap) - btn,
                    grid_origin_y + (col_idx + col_offset) * (btn + gap),
                    btn,
                    btn,
                )
                if key in ('space', 'back', 'go'):
                    btn_id = f'search_{key}'
                    label = labels[key]
                    bg = COLORS['accent'] if key == 'go' else COLORS['bg_elevated']
                else:
                    btn_id = f'search_key_{key}'
                    label = key.upper()
                    bg = COLORS['bg_elevated']
                if ctx.pressed_button == btn_id:
                    bg = self._lighten_color(bg)
                self._draw_menu_button(rect, label, bg)
                self.menu_button_rects[btn_id] = rect

        self._needs_full_redraw = True

    def _build_music_search_results_content(self, ctx: 'RenderContext') -> list:
        query = ctx.search_query.strip()
        if query:
            header = query if len(query) <= 32 else query[:30] + '…'
            items = [('header', f'"{header}"')]
        else:
            items = []

        if ctx.search_loading:
            items.append(('text', 'Suche läuft…'))
            return items

        if ctx.search_error:
            items.append(('text', ctx.search_error))
            items.append(('button', 'search_retry', 'Nochmal versuchen', COLORS['accent']))
            return items

        if not ctx.search_results:
            items.append(('text', 'Keine Treffer'))
            items.append(('button', 'search_retry', 'Nochmal suchen', COLORS['bg_elevated']))
            return items

        for i, result in enumerate(ctx.search_results):
            type_label = 'Album' if result.type == 'album' else 'Playlist'
            name = result.name if len(result.name) <= 28 else result.name[:26] + '…'
            label = f'{name} · {type_label}'
            items.append(('button', f'search_result_{i}', label, COLORS['bg_elevated']))
        return items

    def _draw_pin_screen(self, ctx: 'RenderContext', title: str, subtitle: str):
        """Draw PIN entry keypad (PIN_ENTRY or CHANGE_PIN)."""
        nav_center = self._MENU_NAV_CENTER
        nav_r = self._MENU_NAV_SIZE // 2
        nav_color = COLORS['bg_elevated']
        if ctx.pressed_button == 'menu_close':
            nav_color = self._lighten_color(nav_color)
        draw_aa_circle(self.screen, nav_color, nav_center, nav_r)
        nav_icon_img = self.icons.get('close')
        if nav_icon_img:
            icon_sz = 32
            scaled = pygame.transform.smoothscale(nav_icon_img, (icon_sz, icon_sz))
            self.screen.blit(scaled, scaled.get_rect(center=nav_center))
        self.menu_button_rects['close'] = pygame.Rect(
            nav_center[0] - nav_r, nav_center[1] - nav_r,
            self._MENU_NAV_SIZE, self._MENU_NAV_SIZE,
        )

        title_surf = self._render_text_rotated(title, self.font_large, COLORS['text_primary'])
        self.screen.blit(title_surf, title_surf.get_rect(center=(self._MENU_TITLE_X, CAROUSEL_CENTER_Y)))

        if subtitle:
            sub_surf = self._render_text_rotated(subtitle, self.font_small, COLORS['text_muted'])
            self.screen.blit(sub_surf, sub_surf.get_rect(center=(560, CAROUSEL_CENTER_Y)))

        # PIN dots
        filled = len(ctx.pin_buffer)
        dot_gap = 28
        dots_total_w = (PIN_LENGTH - 1) * dot_gap
        dot_start_y = CAROUSEL_CENTER_Y - dots_total_w // 2
        dot_x = 470
        for i in range(PIN_LENGTH):
            dot_y = dot_start_y + i * dot_gap
            color = COLORS['text_primary'] if i < filled else COLORS['text_muted']
            draw_aa_circle(self.screen, color, (dot_x, dot_y), 8)

        # Keypad grid
        btn = self._PIN_KEYPAD_BTN
        gap = self._PIN_KEYPAD_GAP
        grid_w = btn * 3 + gap * 2
        grid_h = btn * 4 + gap * 3
        grid_center_x = 300
        grid_center_y = CAROUSEL_CENTER_Y
        grid_origin_x = grid_center_x + grid_h // 2
        grid_origin_y = grid_center_y - grid_w // 2

        labels = {'back': '⌫', 'ok': 'OK'}
        for row_idx, row in enumerate(self._PIN_KEYPAD_KEYS):
            for col_idx, key in enumerate(row):
                rect = pygame.Rect(
                    grid_origin_x - row_idx * (btn + gap) - btn,
                    grid_origin_y + col_idx * (btn + gap),
                    btn,
                    btn,
                )
                label = labels.get(key, key)
                bg = COLORS['bg_elevated']
                pin_key = f'pin_{key}'
                if ctx.pressed_button == pin_key:
                    bg = self._lighten_color(bg)
                self._draw_menu_button(rect, label, bg)
                self.menu_button_rects[pin_key] = rect

        self._needs_full_redraw = True

    def _build_wifi_content(self, ctx: 'RenderContext') -> list:
        items = []
        if ctx.menu_wifi_now_band:
            items.append(('header', 'Now'))
            items.append(('text', ctx.menu_wifi_now_band))
            if ctx.menu_wifi_link_detail:
                items.append(('text', ctx.menu_wifi_link_detail))
            items.append(('button', 'wifi_band', ctx.menu_wifi_band_label or 'Prefer: 2.4 GHz', COLORS['bg_elevated']))
            items.append(('separator',))
        for i, ssid in enumerate(ctx.menu_known_networks):
            is_current = ssid == ctx.menu_current_network
            color = COLORS['accent'] if is_current else COLORS['bg_elevated']
            display = format_network_button_label(ssid, is_current, ctx.menu_wifi_now_band)
            items.append(('button', f'reconnect_{i}', display, color))
        items.append(('separator',))
        items.append(('button', 'new_network', '+ New network', COLORS['bg_elevated']))
        return items

    def _build_bt_content(self, ctx: 'RenderContext') -> list:
        items = []
        if ctx.bt_paired_devices:
            items.append(('header', 'Paired'))
            for i, dev in enumerate(ctx.bt_paired_devices):
                color = COLORS['accent'] if dev.connected else COLORS['bg_elevated']
                label = dev.name if len(dev.name) <= 22 else dev.name[:20] + '..'
                items.append(('button', f'bt_paired_{i}', label, color))
            items.append(('separator',))
        if ctx.bt_discovered_devices:
            items.append(('header', 'Found'))
            for i, dev in enumerate(ctx.bt_discovered_devices):
                if ctx.bt_pairing_mac == dev.mac:
                    label = 'Connecting...'
                    color = COLORS['accent']
                else:
                    label = dev.name if len(dev.name) <= 22 else dev.name[:20] + '..'
                    color = COLORS['bg_elevated']
                items.append(('button', f'bt_discovered_{i}', label, color))
        elif ctx.bt_scanning:
            items.append(('header', 'Searching...'))
            items.append(('placeholder',))
        return items

    def _build_volume_content(self, ctx: 'RenderContext') -> list:
        items = []
        levels = ctx.volume_levels
        for idx, (output_type, names) in enumerate(self._VOL_LABELS):
            if idx > 0:
                items.append(('separator',))
            for i, name in enumerate(names):
                val = levels[i][output_type] if i < len(levels) else 0
                items.append(('vol_row', i, output_type, name, val))
        return items

    def _draw_menu_content(self, items: list, scroll_offset: int = 0):
        """Draw content items in the scrollable zone between title and back button."""
        H, GAP, W, Y = self._MENU_BTN_H, self._MENU_BTN_GAP, self._MENU_BTN_W, self._MENU_BTN_Y
        content_top = self._MENU_CONTENT_TOP
        content_bot = self._MENU_CONTENT_BOT

        # First pass: calculate total content height
        total_height = 0
        for item in items:
            kind = item[0]
            if kind == 'button':
                total_height += H + GAP
            elif kind == 'separator':
                total_height += GAP
            elif kind == 'header':
                total_height += 30
            elif kind == 'text':
                total_height += 35
            elif kind == 'spacer':
                total_height += 15
            elif kind == 'vol_row':
                total_height += H + GAP
            elif kind == 'placeholder':
                total_height += H + GAP
            elif kind == 'footer':
                total_height += 30
        if total_height > 0:
            total_height -= GAP  # remove trailing gap

        available = content_top - content_bot
        self.menu_content_overflow = max(0, total_height - available)

        # Set clip rect to content zone (buttons extend H pixels right from their x)
        clip = pygame.Rect(content_bot, 0, SCREEN_WIDTH - content_bot, SCREEN_HEIGHT)
        self.screen.set_clip(clip)

        # Draw items with scroll offset applied
        x = content_top + scroll_offset

        btn_w_vol = 70  # +/- button width for volume rows
        label_w_vol = W - btn_w_vol * 2 - 10

        for item in items:
            kind = item[0]

            if kind == 'button':
                _, btn_id, label, color = item
                btn = pygame.Rect(x, Y, H, W)
                self._draw_menu_button(btn, label, color)
                self.menu_button_rects[btn_id] = btn
                x -= H + GAP

            elif kind == 'separator':
                x -= GAP

            elif kind == 'header':
                hdr = self._render_text_rotated(item[1], self.font_small, COLORS['text_muted'])
                self.screen.blit(hdr, hdr.get_rect(center=(x, CAROUSEL_CENTER_Y)))
                x -= 30

            elif kind == 'text':
                surf = self._render_text_rotated(item[1], self.font_medium, COLORS['text_secondary'])
                self.screen.blit(surf, surf.get_rect(center=(x, CAROUSEL_CENTER_Y)))
                x -= 35

            elif kind == 'spacer':
                x -= 15

            elif kind == 'vol_row':
                _, i, output_type, name, val = item
                minus_rect = pygame.Rect(x, Y, H, btn_w_vol)
                self._draw_menu_button(minus_rect, '−', COLORS['bg_elevated'])
                self.menu_button_rects[f'vol_minus_{i}_{output_type}'] = minus_rect

                label_rect = pygame.Rect(x, Y + btn_w_vol + 5, H, label_w_vol)
                pygame.draw.rect(self.screen, COLORS['bg_secondary'], label_rect, border_radius=18)
                label_text = f'{name}: {val}%'
                label_surf = self._render_text_rotated(label_text, self.font_medium, COLORS['text_primary'])
                self.screen.blit(label_surf, label_surf.get_rect(center=label_rect.center))

                plus_rect = pygame.Rect(x, Y + btn_w_vol + 5 + label_w_vol + 5, H, btn_w_vol)
                self._draw_menu_button(plus_rect, '+', COLORS['bg_elevated'])
                self.menu_button_rects[f'vol_plus_{i}_{output_type}'] = plus_rect

                x -= H + GAP

            elif kind == 'placeholder':
                x -= H + GAP

            elif kind == 'footer':
                surf = self._render_text_rotated(item[1], self.font_small, COLORS['text_muted'])
                self.screen.blit(surf, surf.get_rect(center=(x, CAROUSEL_CENTER_Y)))
                x -= 30

        # Remove clip
        self.screen.set_clip(None)

        # Filter out button rects that are outside the visible content zone
        to_remove = []
        for btn_id, rect in self.menu_button_rects.items():
            if btn_id == 'close':
                continue  # close button is outside content zone by design
            if rect.x + rect.width <= content_bot or rect.x >= content_top + H:
                to_remove.append(btn_id)
        for btn_id in to_remove:
            del self.menu_button_rects[btn_id]

    def _draw_menu_button(self, rect: pygame.Rect, label: str, bg_color: tuple,
                          text_color: Optional[tuple] = None):
        """Draw a rounded rectangle button with rotated label."""
        text_color = text_color or COLORS['text_primary']
        pygame.draw.rect(self.screen, bg_color, rect, border_radius=18)
        text_surf = self._render_text_rotated(label, self.font_medium, text_color)
        self.screen.blit(text_surf, text_surf.get_rect(center=rect.center))

