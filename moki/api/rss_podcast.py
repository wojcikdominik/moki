"""Small, bounded RSS reader using the shared podcast player's page interface."""
import hashlib
import logging
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import requests

from .ard_audiothek import ArdEpisode, ArdEpisodePage
from ..config import CHECKPOD_EPISODE_LIMIT

logger = logging.getLogger(__name__)
ITUNES = '{http://www.itunes.com/dtds/podcast-1.0.dtd}'
MAX_FEED_BYTES = 8 * 1024 * 1024


@dataclass
class RssEpisode(ArdEpisode):
    @property
    def uri(self):
        return f'urn:podcast:episode:{self.id}'


def _http_url(value):
    value = (value or '').strip()
    return value if urlparse(value).scheme in ('http', 'https') else None


def _duration_ms(text):
    try:
        seconds = 0.0
        for part in (text or '0').split(':'):
            seconds = seconds * 60 + float(part)
        return max(0, int(seconds * 1000))
    except (ValueError, OverflowError):
        return 0


def parse_feed(content, feed_url):
    if len(content) > MAX_FEED_BYTES or b'<!DOCTYPE' in content.upper() or b'<!ENTITY' in content.upper():
        raise ValueError('RSS feed is too large or contains a document type')
    channel = ET.fromstring(content).find('channel')
    if channel is None:
        raise ValueError('RSS channel missing')
    artwork = channel.find(f'{ITUNES}image')
    cover = _http_url(artwork.get('href') if artwork is not None else channel.findtext('image/url'))
    episodes = []
    seen = set()
    for item in channel.findall('item'):
        title = (item.findtext('title') or '').strip()
        enclosure = next((e for e in item.findall('enclosure')
                          if (e.get('type', '').startswith('audio/') or
                              urlparse(e.get('url', '')).path.lower().endswith('.mp3'))
                          and _http_url(e.get('url'))), None)
        if not title or enclosure is None:
            continue
        audio = _http_url(enclosure.get('url'))
        key = (item.findtext('guid') or audio).strip()
        episode_id = hashlib.sha256(f'{feed_url}\n{key}'.encode()).hexdigest()
        if episode_id in seen:
            continue
        seen.add(episode_id)
        image = item.find(f'{ITUNES}image')
        image_url = _http_url(image.get('href')) if image is not None else None
        published = None
        try:
            date = parsedate_to_datetime(item.findtext('pubDate') or '')
            published = date.replace(tzinfo=date.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
        episodes.append(RssEpisode(episode_id, title, audio, image_url or cover,
                                   _duration_ms(item.findtext(f'{ITUNES}duration')), published))
    episodes.sort(key=lambda ep: ep.published_at or '', reverse=True)
    return episodes


class RssPodcastFeed:
    """Cache a feed briefly so paging and URL repair don't repeatedly download XML."""
    def __init__(self, url):
        self.url = url
        self._episodes = []
        self._loaded_at = None
        self._lock = threading.Lock()

    def __call__(self, after=None, limit=CHECKPOD_EPISODE_LIMIT):
        with self._lock:
            try:
                if self._loaded_at is None or time.monotonic() - self._loaded_at > 60:
                    with requests.get(self.url, timeout=(10, 20), stream=True) as response:
                        response.raise_for_status()
                        content = bytearray()
                        for chunk in response.iter_content(65536):
                            content.extend(chunk)
                            if len(content) > MAX_FEED_BYTES:
                                raise ValueError('RSS feed exceeds size limit')
                    self._episodes = parse_feed(bytes(content), self.url)
                    self._loaded_at = time.monotonic()
                start = 0
                if after:
                    start = next((i + 1 for i, ep in enumerate(self._episodes) if ep.id == after), len(self._episodes))
                page = self._episodes[start:start + limit]
                more = start + len(page) < len(self._episodes)
                return ArdEpisodePage(page, more, page[-1].id if page else None)
            except (requests.RequestException, ET.ParseError, ValueError) as exc:
                logger.warning('RSS fetch failed for %s: %s', self.url, exc)
                return ArdEpisodePage([], False, None, success=False)
