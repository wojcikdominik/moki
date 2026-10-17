"""
Image Cache - Loads and caches album cover images.

Images are stored on disk in 4 pre-scaled variants:
- {hash}.png           - 410px normal
- {hash}_small.png     - 307px normal
- {hash}_dim.png       - 410px dimmed
- {hash}_small_dim.png - 307px dimmed

This eliminates runtime PIL resizing/alpha compositing for much better FPS.
"""
import time
import logging
from pathlib import Path
from typing import Optional, List, Dict

import pygame

from ..config import (
    ARD_PODCASTS, DATA_DIR, ASSETS_DIR, COLORS, COVER_SIZE, COVER_SIZE_SMALL, IMAGE_CACHE_MAX_SIZE,
    CHECKPOD_IMAGES_DIR, LOCAL_MUSIC_IMAGES_DIR, SEARCH_CACHE_DIR,
    SEARCH_CACHE_PATH_PREFIX, RADIO_IMAGE_PATH_PREFIX,
)

logger = logging.getLogger(__name__)


class ImageCache:
    """Loads and caches pre-scaled album cover images.
    
    All image variants are pre-generated at download time by catalog.py.
    This cache just loads the right variant with pygame (fast!) and maintains
    a surface cache for even faster subsequent access.
    
    All loading runs on the main thread — pygame surfaces are not thread-safe.
    """
    
    def __init__(self, images_dir: Path):
        self.images_dir = images_dir
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.cache: Dict[str, pygame.Surface] = {}
        self._access_times: Dict[str, float] = {}
        self._missing_logged: set[str] = set()
    
    def get_placeholder(self, size: int) -> pygame.Surface:
        """Get a placeholder surface for missing images."""
        cache_key = f'_placeholder_{size}'
        if cache_key not in self.cache:
            placeholder = pygame.Surface((size, size), pygame.SRCALPHA)
            radius = max(12, size // 25)
            pygame.draw.rect(placeholder, COLORS['bg_elevated'], 
                            (0, 0, size, size), border_radius=radius)
            self.cache[cache_key] = placeholder.convert_alpha()
        return self.cache[cache_key]
    
    def preload_catalog(self, items: List, sizes: List[int] = None):
        """Pre-load all catalog images on main thread for smooth scrolling.
        
        Images are already pre-scaled PNGs on disk, so this is fast (~5ms each).
        """
        if sizes is None:
            sizes = [COVER_SIZE, COVER_SIZE_SMALL]
        
        loaded = 0
        for item in items:
            if not item.image:
                continue
            for size in sizes:
                try:
                    self.get(item.image, size)
                    self.get_dimmed(item.image, size)
                    loaded += 2
                except Exception as e:
                    logger.debug(f'Failed to pre-load {item.image}: {e}')
        
        logger.info(f'Pre-loaded {loaded} images')
    
    def _evict_if_needed(self):
        """Evict least recently used cache entries if cache is too large."""
        if len(self.cache) > IMAGE_CACHE_MAX_SIZE:
            # Sort by access time (oldest first), excluding placeholders
            evictable = [
                (key, self._access_times.get(key, 0))
                for key in self.cache.keys()
                if not key.startswith('_')  # Keep placeholders
            ]
            evictable.sort(key=lambda x: x[1])  # Sort by access time
            
            # Remove the 20 least recently used entries
            keys_to_remove = [key for key, _ in evictable[:20]]
            for key in keys_to_remove:
                del self.cache[key]
                self._access_times.pop(key, None)
            
            logger.debug(f'Evicted {len(keys_to_remove)} LRU cached images')
    
    def _get_variant_path(self, image_path: str, size: int, dimmed: bool = False) -> Path:
        """Get the path to the correct pre-scaled image variant."""
        if image_path.startswith('/podcasts/'):
            parts = image_path.strip('/').split('/')
            if len(parts) != 4 or parts[1] not in ARD_PODCASTS or parts[2] != 'images':
                return None
            base = Path(parts[3]).stem
            if size == COVER_SIZE_SMALL:
                suffix = '_small_dim' if dimmed else '_small'
            else:
                suffix = '_dim' if dimmed else ''
            path = DATA_DIR / 'podcasts' / parts[1] / 'images' / f'{base}{suffix}.png'
            return path if path.exists() else None

        if image_path.startswith('/checkpod/images/'):
            filename = image_path.replace('/checkpod/images/', '')
            base = filename.replace('.png', '').replace('.jpg', '')
            if size == COVER_SIZE_SMALL:
                suffix = '_small_dim' if dimmed else '_small'
            else:
                suffix = '_dim' if dimmed else ''
            variant_path = CHECKPOD_IMAGES_DIR / f'{base}{suffix}.png'
            if variant_path.exists():
                return variant_path
            missing_key = f'{base}{suffix}.png'
            if missing_key not in self._missing_logged:
                self._missing_logged.add(missing_key)
                logger.warning(f'CheckPod image not found: {missing_key}')
            return None

        if image_path.startswith('/local_music/images/'):
            filename = image_path.replace('/local_music/images/', '')
            base = filename.replace('.png', '').replace('.jpg', '')
            if size == COVER_SIZE_SMALL:
                suffix = '_small_dim' if dimmed else '_small'
            else:
                suffix = '_dim' if dimmed else ''
            variant_path = LOCAL_MUSIC_IMAGES_DIR / f'{base}{suffix}.png'
            if variant_path.exists():
                return variant_path
            logger.warning(f'Local music image not found: {base}{suffix}.png')
            return None

        if image_path.startswith(RADIO_IMAGE_PATH_PREFIX):
            asset_name = image_path.replace(RADIO_IMAGE_PATH_PREFIX, '')
            source = ASSETS_DIR / f'radio-{asset_name}.png'
            if not source.exists():
                logger.warning(f'Radio asset not found: {source.name}')
                return None
            return source

        if image_path.startswith(SEARCH_CACHE_PATH_PREFIX):
            filename = image_path.replace(SEARCH_CACHE_PATH_PREFIX, '')
            base = filename.replace('.png', '').replace('.jpg', '')
            if size == COVER_SIZE_SMALL:
                suffix = '_small_dim' if dimmed else '_small'
            else:
                suffix = '_dim' if dimmed else ''
            variant_path = SEARCH_CACHE_DIR / f'{base}{suffix}.png'
            if variant_path.exists():
                return variant_path
            logger.warning(f'Search cache image not found: {base}{suffix}.png')
            return None

        if not image_path.startswith('/images/'):
            return None
        
        filename = image_path.replace('/images/', '')
        base = filename.replace('.png', '').replace('.jpg', '')
        
        # Determine suffix based on size and dimmed
        if size == COVER_SIZE_SMALL:
            suffix = '_small_dim' if dimmed else '_small'
        else:
            suffix = '_dim' if dimmed else ''
        
        variant_path = self.images_dir / f'{base}{suffix}.png'
        
        if variant_path.exists():
            return variant_path
        
        logger.warning(f'Image not found: {base}{suffix}.png')
        return None
    
    def _load_scaled_surface(self, path: Path, size: int, cache_key: str) -> pygame.Surface:
        """Load an asset, rotate for portrait display, and scale to cover size."""
        try:
            surface = pygame.image.load(str(path)).convert_alpha()
            surface = pygame.transform.rotate(surface, -90)  # -90 = 90° CW
            if surface.get_width() != size or surface.get_height() != size:
                surface = pygame.transform.smoothscale(surface, (size, size))
            self.cache[cache_key] = surface
            self._access_times[cache_key] = time.time()
            return surface
        except Exception as e:
            logger.debug(f'Failed to load scaled {path}: {e}')
            return self.get_placeholder(size)

    def _load_surface(self, path: Path, cache_key: str) -> pygame.Surface:
        """Load pre-rotated image directly with pygame (fast, no rotation needed)."""
        try:
            surface = pygame.image.load(str(path)).convert_alpha()
            self.cache[cache_key] = surface
            self._access_times[cache_key] = time.time()
            return surface
        except Exception as e:
            logger.debug(f'Failed to load {path}: {e}')
            # Extract size from cache_key for placeholder
            # cache_key format: "{path}_{size}" or "{path}_{size}_dimmed"
            try:
                parts = cache_key.rsplit('_', 2)
                if 'dimmed' in parts[-1]:
                    size = int(parts[-2])
                else:
                    size = int(parts[-1])
            except (ValueError, IndexError):
                size = COVER_SIZE
            return self.get_placeholder(size)
    
    def get(self, image_path: Optional[str], size: int = COVER_SIZE) -> pygame.Surface:
        """Get an image surface, loading the correct pre-scaled variant.
        
        No PIL resize needed - variants are pre-generated at download time.
        """
        if not image_path:
            return self.get_placeholder(size)
        
        cache_key = f'{image_path}_{size}'
        
        if cache_key in self.cache:
            # Update access time for LRU tracking
            self._access_times[cache_key] = time.time()
            return self.cache[cache_key]
        
        # Evict old entries if cache is getting too large
        self._evict_if_needed()
        
        # Get path to correct variant
        variant_path = self._get_variant_path(image_path, size, dimmed=False)
        
        if variant_path:
            if image_path.startswith(RADIO_IMAGE_PATH_PREFIX):
                return self._load_scaled_surface(variant_path, size, cache_key)
            return self._load_surface(variant_path, cache_key)
        
        # URL images or missing files
        return self.get_placeholder(size)
    
    def get_dimmed(self, image_path: Optional[str], size: int = COVER_SIZE) -> pygame.Surface:
        """Get a pre-dimmed image variant (for non-selected items).
        
        No PIL alpha composite needed - dimmed variants are pre-generated.
        """
        if not image_path:
            return self.get_placeholder(size)
        
        cache_key = f'{image_path}_{size}_dimmed'
        
        if cache_key in self.cache:
            self._access_times[cache_key] = time.time()
            return self.cache[cache_key]
        
        # Evict old entries if cache is getting too large
        self._evict_if_needed()
        
        # Get path to dimmed variant
        variant_path = self._get_variant_path(image_path, size, dimmed=True)
        
        if variant_path:
            if image_path.startswith(RADIO_IMAGE_PATH_PREFIX):
                scaled = self.get(image_path, size)
                dimmed_surf = scaled.copy()
                dimmed_surf.fill((96, 96, 96, 255), special_flags=pygame.BLEND_RGBA_MULT)
                self.cache[cache_key] = dimmed_surf
                self._access_times[cache_key] = time.time()
                return dimmed_surf
            return self._load_surface(variant_path, cache_key)
        
        return self.get_placeholder(size)
