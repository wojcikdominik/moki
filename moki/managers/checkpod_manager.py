"""
CheckPod manager — ARD episode catalog, MP3 cache, and progress.
"""
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Callable, List, Optional

import requests
from PIL import Image

from ..api.audio_availability import probe_audio
from ..api.ard_audiothek import ArdEpisode, fetch_episodes_page
from ..api.catalog import apply_dimming, apply_rounded_corners_pil
from ..config import (
    CHECKPOD_CACHE_DIR,
    CHECKPOD_CATALOG_PATH,
    CHECKPOD_DOWNLOAD_RETENTION_DAYS,
    CHECKPOD_IMAGES_DIR,
    CHECKPOD_IMAGE_PATH_PREFIX,
    CHECKPOD_PROGRESS_PATH,
    COVER_SIZE,
    COVER_SIZE_SMALL,
    PROGRESS_EXPIRY_HOURS,
    COLORS,
)
from ..models import CatalogItem

logger = logging.getLogger(__name__)

# Bump when cover processing changes so existing caches are regenerated once.
CHECKPOD_IMAGE_VERSION = 6

# All podcast libraries share one image decoder to limit peak RAM on Pi 3.
_COVER_PROCESSING_LOCK = threading.Lock()
_OFFLINE_DOWNLOADS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="podcast-offline")


def _fit_cover_to_square(img: Image.Image, size: int) -> Image.Image:
    """Scale image to fit inside size×size without cropping (letterbox)."""
    bg = (*COLORS['bg_primary'], 255)
    img_w, img_h = img.size
    if img_w <= 0 or img_h <= 0:
        return Image.new('RGBA', (size, size), bg)
    scale = min(size / img_w, size / img_h)
    new_w = max(1, int(img_w * scale))
    new_h = max(1, int(img_h * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (size, size), bg)
    paste_x = (size - new_w) // 2
    paste_y = (size - new_h) // 2
    canvas.paste(resized, (paste_x, paste_y), resized)
    return canvas


def _fit_width_letterbox(img: Image.Image, size: int) -> Image.Image:
    """Scale to full square width; pad top/bottom (no horizontal crop)."""
    bg = (*COLORS['bg_primary'], 255)
    img_w, img_h = img.size
    if img_w <= 0 or img_h <= 0:
        return Image.new('RGBA', (size, size), bg)
    scale = size / img_w
    new_w = size
    new_h = max(1, int(img_h * scale))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (size, size), bg)
    paste_y = max(0, (size - new_h) // 2)
    canvas.paste(resized, (0, paste_y), resized)
    return canvas


def _prepare_checkpod_cover(img: Image.Image, size: int) -> Image.Image:
    """Letterbox landscape ARD art at full width, then rotate for portrait display."""
    return _fit_width_letterbox(img, size).transpose(Image.Transpose.ROTATE_270)


class CheckPodManager:
    """Owns CheckPod episode list, on-disk cache, and playback progress."""

    def __init__(
        self,
        on_toast: Optional[Callable[[str], None]] = None,
        on_invalidate: Optional[Callable[[], None]] = None,
        get_progress_expiry: Optional[Callable[[], int]] = None,
        *,
        show_id: Optional[str] = None,
        display_name: str = 'Checker Tobi',
        cache_dir: Optional[Path] = None,
        image_path_prefix: str = CHECKPOD_IMAGE_PATH_PREFIX,
        start_background: bool = True,
        page_fetcher: Optional[Callable] = None,
        uri_prefix: str = 'urn:ard:episode:',
    ):
        self._page_fetcher = page_fetcher
        self.uri_prefix = uri_prefix
        self.show_id = show_id
        self.display_name = display_name
        self.cache_dir = cache_dir if cache_dir is not None else CHECKPOD_CACHE_DIR
        self.images_dir = self.cache_dir / 'images' if cache_dir is not None else CHECKPOD_IMAGES_DIR
        self.catalog_path = self.cache_dir / 'catalog.json' if cache_dir is not None else CHECKPOD_CATALOG_PATH
        self.progress_path = self.cache_dir / 'progress.json' if cache_dir is not None else CHECKPOD_PROGRESS_PATH
        self.image_path_prefix = image_path_prefix
        self._on_toast = on_toast or (lambda msg: None)
        self._on_invalidate = on_invalidate or (lambda: None)
        self._get_progress_expiry = get_progress_expiry or (lambda: PROGRESS_EXPIRY_HOURS)
        self._lock = threading.Lock()
        self._progress_lock = threading.Lock()
        self._items: List[CatalogItem] = []
        self._episode_audio_urls: dict[str, str] = {}
        self._episode_image_urls: dict[str, str] = {}
        self._availability_paused = False
        self._availability_enabled = False
        self._verified_audio_urls = {}
        self._availability_lock = threading.Lock()
        self._refreshing = False
        self._loading_more = False
        self._pending_load_more = False
        self._has_more = False
        self._end_cursor: Optional[str] = None
        self._cache_lock = threading.Lock()
        self._url_sync_in_progress = False
        self._cover_jobs: set[str] = set()
        self._catalog_write_lock = threading.Lock()
        self._offline_jobs = set()

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._load_catalog_from_disk()
        self.cleanup_stale_downloads()
        if start_background:
            self._repair_missing_covers()
            self._backfill_image_urls_if_needed()

    def _fetch_page(self, **kwargs):
        if self._page_fetcher is not None:
            return self._page_fetcher(**kwargs)
        if self.show_id is not None:
            kwargs['show_id'] = self.show_id
        return fetch_episodes_page(**kwargs)

    def owns_uri(self, uri: str) -> bool:
        episode_id = self.get_episode_id_for_uri(uri)
        with self._lock:
            return episode_id in self._episode_audio_urls

    @property
    def items(self) -> List[CatalogItem]:
        with self._lock:
            return list(self._items)

    def begin_availability_check(self):
        """Called on app entry: show offline episodes until online links are checked."""
        with self._lock:
            self._availability_paused = False
            self._availability_enabled = True
            self._verified_audio_urls.clear()

    def get_display_items(self) -> List[CatalogItem]:
        with self._lock:
            return [item for item in self._items if not self._availability_enabled
                    or self.is_cached(item.id)
                    or (self._episode_audio_urls.get(item.id) is not None
                        and self._verified_audio_urls.get(item.id) == self._episode_audio_urls.get(item.id))]

    def _verify_audio_links(self):
        if not self._availability_enabled:
            return
        with self._availability_lock:
            with self._lock:
                candidates = [(item.id, self._episode_audio_urls.get(item.id))
                              for item in self._items if not self.is_cached(item.id)
                              and self._verified_audio_urls.get(item.id) != self._episode_audio_urls.get(item.id)]
            verified = 0
            missing = set()
            unknown = 0
            consecutive_unknown = 0
            # Serial work per app; a global limit also bounds concurrent apps.
            for index, (episode_id, url) in enumerate(candidates):
                if not url:
                    unknown += 1
                    continue
                result = probe_audio(url)
                consecutive_unknown = consecutive_unknown + 1 if result is None else 0
                with self._lock:
                    if self._episode_audio_urls.get(episode_id) != url:
                        continue  # A catalog refresh replaced this URL during the probe.
                    if result is True:
                        self._verified_audio_urls[episode_id] = url
                        verified += 1
                    elif result is False:
                        missing.add(episode_id)
                    else:
                        unknown += 1
                if result is True:
                    self._on_invalidate()
                    if verified == 1:
                        logger.info('%s: first verified online episode available', self.display_name)
                if consecutive_unknown >= 3:
                    unknown += len(candidates) - index - 1
                    self._availability_paused = True
                    logger.info('%s: pausing link checks after repeated inconclusive responses', self.display_name)
                    break
            self._remove_unavailable_episodes(missing)
            logger.info('%s: audio links checked | playable=%d missing=%d unverified=%d',
                        self.display_name, verified, len(missing), unknown)
            self._on_invalidate()

    @property
    def has_more_episodes(self) -> bool:
        with self._lock:
            return self._has_more and not self._availability_paused

    @property
    def is_loading_more(self) -> bool:
        with self._lock:
            return self._loading_more

    @property
    def is_refreshing(self) -> bool:
        with self._lock:
            return self._refreshing

    def get_audio_url(self, episode_id: str) -> Optional[str]:
        with self._lock:
            return self._episode_audio_urls.get(episode_id)

    def get_episode_id_for_uri(self, uri: str) -> Optional[str]:
        prefix = self.uri_prefix
        if uri.startswith(prefix):
            return uri[len(prefix):]
        return None

    def cached_mp3_path(self, episode_id: str) -> Path:
        return self.cache_dir / f'{episode_id}.mp3'

    def is_cached(self, episode_id: str) -> bool:
        return self.cached_mp3_path(episode_id).exists()

    def refresh_episode_audio_url(self, episode_id: str) -> Optional[str]:
        """Look up a fresh audio URL from ARD (paginates until found)."""
        cursor = None
        seen_cursors = set()
        while True:
            page = self._fetch_page(after=cursor)
            if not page.success:
                return None
            for ep in page.episodes:
                if ep.id == episode_id:
                    with self._lock:
                        self._episode_audio_urls[episode_id] = ep.audio_url
                        if ep.image_url:
                            self._episode_image_urls[episode_id] = ep.image_url
                    self._persist_catalog()
                    logger.info(f'CheckPod refreshed audio URL for episode {episode_id}')
                    return ep.audio_url
            if not page.has_next_page:
                break
            if not page.end_cursor or page.end_cursor in seen_cursors:
                return None
            seen_cursors.add(page.end_cursor)
            cursor = page.end_cursor
        self._remove_unavailable_episodes({episode_id})
        logger.warning(f'CheckPod audio URL refresh: episode {episode_id} not found in ARD catalog')
        return None

    def _remove_unavailable_episodes(self, missing_ids):
        """Remove confirmed missing entries, retaining every downloaded episode."""
        with self._lock:
            removed = {item.id for item in self._items
                       if item.id in missing_ids and not self.is_cached(item.id)}
            if not removed:
                return False
            self._items = [item for item in self._items if item.id not in removed]
            for episode_id in removed:
                self._episode_audio_urls.pop(episode_id, None)
                self._episode_image_urls.pop(episode_id, None)
        self._persist_catalog()
        self._on_invalidate()
        logger.info('%s: removed %d unavailable episodes (offline downloads retained)',
                    self.display_name, len(removed))
        return True

    def _download_episode_mp3(self, episode_id: str, url: str, path: Path) -> bool:
        """Stream one episode MP3 to disk. Returns True on success."""
        temp_path = path.with_suffix('.mp3.tmp')
        resp = None
        try:
            resp = requests.get(url, timeout=(10, 25), stream=True)
            received = 0
            resp.raise_for_status()
            with open(temp_path, 'wb') as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
                        received += len(chunk)
            if not received:
                raise OSError('Empty podcast download')
            os.replace(temp_path, path)
            logger.info(f'Cached CheckPod episode {episode_id} -> {path}')
            return True
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                logger.warning(f'CheckPod episode {episode_id} audio URL expired (404)')
                return False
            raise
        finally:
            if resp is not None:
                resp.close()
            if temp_path.exists() and not path.exists():
                temp_path.unlink(missing_ok=True)

    def cache_in_background(self, episode_id: str, audio_url: str):
        """Persist a full offline copy, with only one download across all podcasts."""
        with self._lock:
            if self.is_cached(episode_id) or episode_id in self._offline_jobs:
                return
            self._offline_jobs.add(episode_id)

        def download():
            try:
                path = self.ensure_cached(episode_id, audio_url, notify=False)
                logger.info('%s: offline save %s | episode=%s', self.display_name,
                            'complete' if path else 'failed (online playback unaffected)', episode_id)
                self._on_invalidate()
            finally:
                with self._lock:
                    self._offline_jobs.discard(episode_id)
        _OFFLINE_DOWNLOADS.submit(download)

    def ensure_cached(self, episode_id: str, audio_url: Optional[str] = None, *, notify: bool = True) -> Optional[Path]:
        """Download episode MP3 if missing. Returns local path or None on failure."""
        toast = self._on_toast if notify else (lambda message: None)
        path = self.cached_mp3_path(episode_id)
        if path.exists():
            return path

        with self._cache_lock:
            if path.exists():
                return path

            url = audio_url or self.get_audio_url(episode_id)
            if not url:
                logger.warning(f'No audio URL for episode {episode_id}')
                return None

            toast('Lädt Folge…')
            try:
                if self._download_episode_mp3(episode_id, url, path):
                    return path

                fresh_url = self.refresh_episode_audio_url(episode_id)
                if fresh_url and fresh_url != url:
                    if self._download_episode_mp3(episode_id, fresh_url, path):
                        return path

                toast('Folge nicht mehr verfügbar' if not self.get_audio_url(episode_id)
                               else 'Download fehlgeschlagen')
                return None
            except (requests.RequestException, OSError) as e:
                logger.warning(f'Failed to cache episode {episode_id}: {e}', exc_info=True)
                toast('Download fehlgeschlagen')
                return None

    def refresh_episodes(self) -> bool:
        """Fetch latest episodes from ARD and update local catalog."""
        with self._lock:
            if self._refreshing:
                return False
            self._refreshing = True
            empty = not self._items
        pending_load_more = False
        try:
            page = self._fetch_page()
            if not page.success or not page.episodes:
                logger.info('CheckPod refresh returned no episodes (keeping cache)')
                return False
            mode = 'replace' if empty else 'merge_front'
            return self._apply_episode_page(page, mode=mode)
        finally:
            try:
                self._verify_audio_links()
            finally:
                with self._lock:
                    self._refreshing = False
                self._on_invalidate()
            with self._lock:
                pending_load_more = self._pending_load_more
                self._pending_load_more = False
            if pending_load_more:
                logger.info('CheckPod running deferred load-more after refresh')
                self.load_more_episodes()
            self._sync_catalog_urls_from_ard_async()

    def load_more_episodes(self) -> bool:
        """Fetch and append older episodes when the user reaches the list end."""
        with self._lock:
            if self._refreshing:
                self._pending_load_more = True
                logger.info('CheckPod load-more deferred (refresh in progress)')
                return False
            if self._loading_more or not self._has_more:
                return False
            cursor = self._end_cursor
            if not cursor:
                self._has_more = False
                return False
            self._loading_more = True
        try:
            page = self._fetch_page(after=cursor)
            if not page.success:
                return False
            if not page.episodes:
                with self._lock:
                    self._has_more = False
                logger.info('CheckPod load-more returned no episodes')
                return False
            added = self._apply_episode_page(page, mode='append')
            self._verify_audio_links()
            if added:
                logger.info(f'CheckPod load-more appended episodes (total={len(self.items)})')
            return added
        finally:
            with self._lock:
                self._loading_more = False

    def _apply_episode_page(self, page, *, mode: str) -> bool:
        """Apply a fetched episode page (replace, merge_front, or append)."""
        assert mode in ('replace', 'merge_front', 'append')
        force_images = mode == 'replace' and self._should_regenerate_images()

        with self._lock:
            existing_items = list(self._items)
            existing_ids = {item.id for item in existing_items}
            tail_has_more = self._has_more
            tail_end_cursor = self._end_cursor

        if mode == 'append':
            episodes_to_process = [ep for ep in page.episodes if ep.id not in existing_ids]
            if not episodes_to_process:
                with self._lock:
                    self._has_more = page.has_next_page
                    self._end_cursor = page.end_cursor
                return False
            older_tail: List[CatalogItem] = []
        elif mode == 'merge_front':
            page_ids = {ep.id for ep in page.episodes}
            older_tail = [item for item in existing_items if item.id not in page_ids]
            episodes_to_process = page.episodes
        else:
            older_tail = []
            episodes_to_process = page.episodes

        page_items: List[CatalogItem] = []
        page_audio_urls: dict[str, str] = {}
        page_image_urls: dict[str, str] = {}
        page_catalog_entries = []
        episodes_needing_images: List[ArdEpisode] = []

        for ep in episodes_to_process:
            if ep.image_url:
                page_image_urls[ep.id] = ep.image_url
            if force_images:
                self._delete_episode_images(ep.id)
            image_path = self._cached_image_path(ep.id)
            if not image_path and ep.image_url:
                episodes_needing_images.append(ep)

            page_items.append(CatalogItem(
                id=ep.id,
                uri=ep.uri,
                name=ep.title,
                type='episode',
                artist=self.display_name,
                image=image_path,
            ))
            page_audio_urls[ep.id] = ep.audio_url
            page_catalog_entries.append({
                'id': ep.id,
                'uri': ep.uri,
                'title': ep.title,
                'audio_url': ep.audio_url,
                'image_url': ep.image_url,
                'duration_ms': ep.duration_ms,
                'published_at': ep.published_at,
                'image': image_path,
            })

        with self._lock:
            if mode == 'replace':
                merged_items = page_items
                merged_audio = page_audio_urls
                new_has_more = page.has_next_page
                new_end_cursor = page.end_cursor
            elif mode == 'merge_front':
                merged_items = page_items + older_tail
                merged_audio = dict(self._episode_audio_urls)
                merged_audio.update(page_audio_urls)
                if older_tail:
                    new_has_more = tail_has_more
                    new_end_cursor = tail_end_cursor
                else:
                    new_has_more = page.has_next_page
                    new_end_cursor = page.end_cursor
            else:
                merged_items = list(self._items) + page_items
                merged_audio = dict(self._episode_audio_urls)
                merged_audio.update(page_audio_urls)
                new_has_more = page.has_next_page
                new_end_cursor = page.end_cursor

            self._items = merged_items
            self._episode_audio_urls = merged_audio
            self._episode_image_urls.update(page_image_urls)
            self._has_more = new_has_more
            self._end_cursor = new_end_cursor

        tail_catalog_entries = [
            self._catalog_entry_for_item(item, self._episode_audio_urls.get(item.id))
            for item in older_tail
        ]
        if mode == 'append':
            merged_catalog = [
                self._catalog_entry_for_item(item, merged_audio.get(item.id))
                for item in existing_items
            ] + page_catalog_entries
        else:
            merged_catalog = page_catalog_entries + tail_catalog_entries

        self._save_catalog({
            'updated_at': datetime.now().isoformat(),
            'image_version': CHECKPOD_IMAGE_VERSION,
            'page_info': {
                'has_next_page': new_has_more,
                'end_cursor': new_end_cursor,
            },
            'episodes': merged_catalog,
        })
        self._on_invalidate()

        if episodes_needing_images:
            self._fetch_episode_images_async(episodes_needing_images)
        self._repair_missing_covers()

        action = {'replace': 'refreshed', 'merge_front': 'merged', 'append': 'extended'}[mode]
        logger.info(
            f'CheckPod catalog {action} '
            f'({len(merged_items)} episodes, has_next={new_has_more})'
        )
        return True

    def _catalog_entry_for_item(
        self,
        item: CatalogItem,
        audio_url: Optional[str],
    ) -> dict:
        return {
            'id': item.id,
            'uri': item.uri,
            'title': item.name,
            'audio_url': audio_url,
            'image_url': self._episode_image_urls.get(item.id),
            'image': item.image,
        }

    def _persist_catalog(self):
        """Write current in-memory catalog to disk."""
        with self._lock:
            merged_catalog = [
                self._catalog_entry_for_item(item, self._episode_audio_urls.get(item.id))
                for item in self._items
            ]
            payload = {
                'updated_at': datetime.now().isoformat(),
                'image_version': CHECKPOD_IMAGE_VERSION,
                'page_info': {
                    'has_next_page': self._has_more,
                    'end_cursor': self._end_cursor,
                },
                'episodes': merged_catalog,
            }
        self._save_catalog(payload)

    def _item_needs_cover(self, item: CatalogItem) -> bool:
        if not item.image:
            return True
        return not self._image_path_exists(item.image)

    def _ard_episode_for_item(self, item: CatalogItem) -> Optional[ArdEpisode]:
        image_url = self._episode_image_urls.get(item.id)
        if not image_url:
            return None
        audio_url = self._episode_audio_urls.get(item.id) or ''
        return ArdEpisode(
            id=item.id,
            title=item.name,
            audio_url=audio_url,
            image_url=image_url,
            duration_ms=0,
        )

    def _repair_missing_covers(self):
        """Download covers for catalog items that have a URL but no cached file."""
        with self._lock:
            items = list(self._items)
        to_fetch = []
        for item in items:
            if not self._item_needs_cover(item):
                continue
            ep = self._ard_episode_for_item(item)
            if ep:
                to_fetch.append(ep)
        if to_fetch:
            logger.info(f'CheckPod repairing {len(to_fetch)} missing covers')
            self._fetch_episode_images_async(to_fetch)

    def _backfill_image_urls_if_needed(self):
        """Background sync of image/audio URLs from ARD for all catalog entries."""
        with self._lock:
            if not self._items:
                return
        self._sync_catalog_urls_from_ard_async()

    def _sync_catalog_urls_from_ard_async(self):
        """Paginate ARD in background to refresh stored image and audio URLs."""
        with self._lock:
            if not self._items or self._url_sync_in_progress:
                return
            self._url_sync_in_progress = True
            catalog_ids = {item.id for item in self._items}

        def _run():
            try:
                logger.info('CheckPod syncing catalog URLs from ARD')
                cursor = None
                image_updates = 0
                audio_updates = 0
                removed = False
                seen_cursors = set()
                while True:
                    try:
                        page = self._fetch_page(after=cursor)
                    except Exception as e:
                        logger.warning(f'CheckPod catalog URL sync failed: {e}', exc_info=True)
                        return
                    if not page.success:
                        return
                    with self._lock:
                        for ep in page.episodes:
                            if ep.id not in catalog_ids:
                                continue
                            catalog_ids.discard(ep.id)
                            if ep.image_url and self._episode_image_urls.get(ep.id) != ep.image_url:
                                self._episode_image_urls[ep.id] = ep.image_url
                                image_updates += 1
                            if ep.audio_url and self._episode_audio_urls.get(ep.id) != ep.audio_url:
                                self._episode_audio_urls[ep.id] = ep.audio_url
                                audio_updates += 1
                    if not page.has_next_page:
                        removed = self._remove_unavailable_episodes(catalog_ids)
                        break
                    if not catalog_ids:
                        break
                    if not page.end_cursor or page.end_cursor in seen_cursors:
                        logger.warning('Podcast catalog has invalid pagination; retaining cache')
                        return
                    seen_cursors.add(page.end_cursor)
                    cursor = page.end_cursor
                if image_updates or audio_updates or removed:
                    self._persist_catalog()
                    self._repair_missing_covers()
                    self._on_invalidate()
                logger.info(
                    f'CheckPod catalog URL sync done '
                    f'(images={image_updates}, audio={audio_updates})'
                )
            finally:
                with self._lock:
                    self._url_sync_in_progress = False

        threading.Thread(target=_run, daemon=True, name='checkpod-catalog-url-sync').start()

    def _cached_image_path(self, episode_id: str) -> Optional[str]:
        main_path = self.images_dir / f'{episode_id}.png'
        if main_path.exists():
            return f'{self.image_path_prefix}{episode_id}.png'
        return None

    def _fetch_episode_images_async(self, episodes: List[ArdEpisode]):
        # Refresh, repair and URL-sync can request the same covers together.
        # Queue each episode once; all libraries share the decoder lock above.
        with self._lock:
            pending = []
            for episode in episodes:
                if episode.id not in self._cover_jobs:
                    self._cover_jobs.add(episode.id)
                    pending.append(episode)
        if not pending:
            return

        def _run():
            changed = False
            try:
                for ep in pending:
                    if ep.image_url:
                        with self._lock:
                            self._episode_image_urls[ep.id] = ep.image_url
                    image_path = self._ensure_episode_image(ep)
                    if not image_path:
                        continue
                    with self._lock:
                        for item in self._items:
                            if item.id == ep.id:
                                item.image = image_path
                                changed = True
                                break
                    self._on_invalidate()
                if changed:
                    self._persist_catalog()
            finally:
                with self._lock:
                    self._cover_jobs.difference_update(ep.id for ep in pending)

        threading.Thread(target=_run, daemon=True, name='checkpod-covers').start()

    def _image_path_exists(self, image_path: Optional[str]) -> bool:
        if not image_path or not image_path.startswith(self.image_path_prefix):
            return bool(image_path)
        base = image_path.replace(self.image_path_prefix, '').replace('.png', '')
        return (self.images_dir / f'{base}.png').exists()

    def _load_catalog_from_disk(self):
        if not self.catalog_path.exists():
            return
        try:
            data = json.loads(self.catalog_path.read_text())
            episodes = data.get('episodes') or []
            items = []
            audio_urls = {}
            image_urls = {}
            for entry in episodes:
                if not isinstance(entry, dict):
                    continue
                episode_id = str(entry.get('id') or '')
                uri = entry.get('uri') or f'{self.uri_prefix}{episode_id}'
                title = entry.get('title') or 'Folge'
                image = entry.get('image')
                if image and not self._image_path_exists(image):
                    image = None
                if entry.get('image_url'):
                    image_urls[episode_id] = entry['image_url']
                if episode_id:
                    items.append(CatalogItem(
                        id=episode_id,
                        uri=uri,
                        name=title,
                        type='episode',
                        artist=self.display_name,
                        image=image,
                    ))
                    if entry.get('audio_url'):
                        audio_urls[episode_id] = entry['audio_url']
            with self._lock:
                self._items = items
                self._episode_audio_urls = audio_urls
                self._episode_image_urls = image_urls
                page_info = data.get('page_info') or {}
                self._has_more = bool(page_info.get('has_next_page'))
                self._end_cursor = page_info.get('end_cursor')
            logger.info(f'CheckPod catalog loaded from disk ({len(items)} episodes)')
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f'Failed to load CheckPod catalog: {e}', exc_info=True)

    def _save_catalog(self, data: dict):
        with self._catalog_write_lock:
            temp = self.catalog_path.with_suffix('.json.tmp')
            temp.write_text(json.dumps(data, indent=2))
            os.replace(temp, self.catalog_path)

    def _should_regenerate_images(self) -> bool:
        if not self.catalog_path.exists():
            return True
        try:
            data = json.loads(self.catalog_path.read_text())
            return int(data.get('image_version', 1)) < CHECKPOD_IMAGE_VERSION
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            return True

    def _delete_episode_images(self, base_name: str):
        for suffix in ('', '_small', '_dim', '_small_dim'):
            path = self.images_dir / f'{base_name}{suffix}.png'
            if path.exists():
                path.unlink()

    def _ensure_episode_image(self, episode: ArdEpisode, force: bool = False) -> Optional[str]:
        with _COVER_PROCESSING_LOCK:
            return self._ensure_episode_image_serial(episode, force)

    def _ensure_episode_image_serial(self, episode: ArdEpisode, force: bool = False) -> Optional[str]:
        base_name = episode.id
        if force:
            self._delete_episode_images(base_name)
        main_path = self.images_dir / f'{base_name}.png'
        if main_path.exists():
            return f'{self.image_path_prefix}{base_name}.png'
        if not episode.image_url:
            return None
        try:
            resp = requests.get(episode.image_url, timeout=15)
            resp.raise_for_status()
            img = Image.open(BytesIO(resp.content)).convert('RGBA')
            sizes = [
                (COVER_SIZE, ''),
                (COVER_SIZE_SMALL, '_small'),
            ]
            for size, suffix in sizes:
                fitted = _prepare_checkpod_cover(img, size)
                radius = max(12, size // 25)
                processed = apply_rounded_corners_pil(fitted, radius)
                processed.save(self.images_dir / f'{base_name}{suffix}.png', 'PNG')
                dimmed = apply_dimming(processed)
                dimmed.save(self.images_dir / f'{base_name}{suffix}_dim.png', 'PNG')
            return f'{self.image_path_prefix}{base_name}.png'
        except (requests.RequestException, OSError, ValueError) as e:
            logger.warning(f'Failed to download CheckPod cover {episode.id}: {e}')
            return None

    def _load_progress_data(self) -> dict:
        with self._progress_lock:
            try:
                if self.progress_path.exists():
                    return json.loads(self.progress_path.read_text())
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f'Error reading CheckPod progress: {e}')
            return {}

    def _save_progress_data(self, data: dict):
        with self._progress_lock:
            temp = self.progress_path.with_suffix('.json.tmp')
            temp.write_text(json.dumps(data, indent=2))
            os.replace(temp, self.progress_path)

    def get_progress(self, context_uri: str) -> Optional[dict]:
        try:
            entry = self._load_progress_data().get(context_uri)
            if not entry:
                return None
            updated_at = entry.get('updatedAt')
            if updated_at:
                updated = datetime.fromisoformat(updated_at)
                age_hours = (datetime.now() - updated).total_seconds() / 3600
                if age_hours > self._get_progress_expiry():
                    self.clear_progress(context_uri)
                    return None
            return entry
        except (ValueError, TypeError) as e:
            logger.warning(f'Error reading CheckPod progress: {e}')
            return None

    def get_last_played_uri(self, fallback_uri: Optional[str] = None) -> Optional[str]:
        """Return the most recently played episode URI (skips near-complete entries)."""
        try:
            data = self._load_progress_data()
            if not data:
                return fallback_uri

            best_uri = None
            best_time = None
            for uri, entry in data.items():
                if not isinstance(entry, dict):
                    continue
                position = max(0, int(entry.get('position') or 0))
                duration = max(0, int(entry.get('duration') or 0))
                if duration > 0 and position >= duration * 0.95:
                    continue
                updated_at = entry.get('updatedAt')
                if not updated_at:
                    continue
                try:
                    updated = datetime.fromisoformat(updated_at)
                except (ValueError, TypeError):
                    continue
                if best_time is None or updated > best_time:
                    best_time = updated
                    best_uri = uri

            return best_uri or fallback_uri
        except (ValueError, TypeError, OSError) as e:
            logger.warning(f'Error reading last played CheckPod URI: {e}')
            return fallback_uri

    def save_progress(
        self,
        context_uri: str,
        position_ms: int,
        duration_ms: int,
        name: str = '',
        force: bool = False,
    ) -> bool:
        """Save playback position. Returns True when written to disk."""
        if not context_uri or position_ms < 0:
            return False
        try:
            position_ms = max(0, int(position_ms or 0))
            duration_ms = max(0, int(duration_ms or 0))
            data = self._load_progress_data()
            existing = data.get(context_uri)
            if not force and isinstance(existing, dict):
                existing_position = max(0, int(existing.get('position', 0) or 0))
                if position_ms >= existing_position:
                    pass
                elif position_ms <= 3000 and existing_position > 60000:
                    logger.info(
                        'CheckPod progress_write_rejected | reason=stale_zero | '
                        f'uri={context_uri[:40]} | '
                        f'old_pos={existing_position // 1000}s | new_pos={position_ms // 1000}s'
                    )
                    return False
                elif existing_position - position_ms > 2000:
                    logger.info(
                        'CheckPod progress_write_rejected | reason=position_regression | '
                        f'uri={context_uri[:40]} | '
                        f'old_pos={existing_position // 1000}s | new_pos={position_ms // 1000}s'
                    )
                    return False

            entry = {
                'uri': context_uri,
                'position': position_ms,
                'duration': duration_ms,
                'name': name,
                'updatedAt': datetime.now().isoformat(),
            }
            data[context_uri] = entry
            self._save_progress_data(data)
            logger.info(f'CheckPod progress saved: {name} @ {position_ms // 1000}s')
            return True
        except OSError as e:
            logger.warning(f'Error saving CheckPod progress: {e}', exc_info=True)
            return False

    def clear_progress(self, context_uri: str):
        try:
            data = self._load_progress_data()
            if context_uri in data:
                del data[context_uri]
                self._save_progress_data(data)
        except OSError as e:
            logger.warning(f'Error clearing CheckPod progress: {e}')

    def cleanup_stale_downloads(
        self,
        active_context_uri: Optional[str] = None,
        max_age_days: Optional[int] = None,
    ) -> int:
        """Delete cached MP3s not played within max_age_days."""
        if max_age_days is None:
            max_age_days = CHECKPOD_DOWNLOAD_RETENTION_DAYS

        active_episode_id = self.get_episode_id_for_uri(active_context_uri) if active_context_uri else None
        progress_data = self._load_progress_data()
        progress_changed = False
        deleted = 0
        now = datetime.now()

        for mp3_path in sorted(self.cache_dir.glob('*.mp3')):
            episode_id = mp3_path.stem
            if episode_id == active_episode_id:
                continue

            context_uri = f'{self.uri_prefix}{episode_id}'
            entry = progress_data.get(context_uri)
            try:
                if entry and entry.get('updatedAt'):
                    last_used = datetime.fromisoformat(entry['updatedAt'])
                else:
                    last_used = datetime.fromtimestamp(mp3_path.stat().st_mtime)
            except (OSError, ValueError, TypeError):
                continue

            age_days = (now - last_used).total_seconds() / 86400
            if age_days < max_age_days:
                continue

            try:
                mp3_path.unlink(missing_ok=True)
            except OSError as e:
                logger.warning(f'CheckPod cleanup failed to delete {mp3_path}: {e}')
                continue

            self._delete_episode_images(episode_id)
            if context_uri in progress_data:
                del progress_data[context_uri]
                progress_changed = True
            deleted += 1
            logger.info(
                f'CheckPod cleanup: deleted {episode_id}.mp3 '
                f'(last used {last_used.isoformat()}, age={age_days:.1f}d)'
            )

        for tmp_path in self.cache_dir.glob('*.mp3.tmp'):
            try:
                age_days = (now - datetime.fromtimestamp(tmp_path.stat().st_mtime)).total_seconds() / 86400
                if age_days >= max_age_days:
                    tmp_path.unlink(missing_ok=True)
                    logger.info(f'CheckPod cleanup: deleted stale temp {tmp_path.name}')
            except OSError as e:
                logger.warning(f'CheckPod cleanup failed to delete temp {tmp_path}: {e}')

        if progress_changed:
            self._save_progress_data(progress_data)

        if deleted:
            logger.info(f'CheckPod cleanup complete: removed {deleted} episode(s)')
        return deleted
