"""RSS parsing, persistent playback identity and the new launcher layout."""
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
import requests
from PIL import Image

from moki.api.rss_podcast import RssPodcastFeed, parse_feed
from moki.app import Moki
from moki.config import RSS_PODCASTS, HOME_APPS_PER_PAGE, HOME_ICON_SIZE, SCREEN_WIDTH, SCREEN_HEIGHT
from moki.managers.checkpod_manager import CheckPodManager
from moki.ui.home_launcher import slot_center, icon_hit_rect

XML = b'''<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
<itunes:image href="https://example.org/cover.png"/>
<item><title>Old</title><guid>../../unsafe</guid><pubDate>Mon, 01 Jan 2024 12:00:00 GMT</pubDate><itunes:duration>1:02:03</itunes:duration><enclosure url="https://example.org/old.mp3?token=one" type="audio/mpeg"/></item>
<item><title>New</title><guid>new</guid><pubDate>Tue, 02 Jan 2024 12:00:00 GMT</pubDate><itunes:duration>42</itunes:duration><itunes:image href="https://example.org/new.png"/><enclosure url="https://example.org/new.mp3" type="audio/mpeg"/></item>
<item><title>No audio</title></item>
<item><title>Invalid</title><enclosure type="audio/mpeg" url="file:///private"/></item>
</channel></rss>'''


def test_parser_sorts_filters_and_keeps_stable_safe_ids():
    episodes = parse_feed(XML, 'https://example.org/feed')
    assert [ep.title for ep in episodes] == ['New', 'Old']
    assert [ep.duration_ms for ep in episodes] == [42000, 3723000]
    assert episodes[1].image_url == 'https://example.org/cover.png'
    assert episodes[0].image_url == 'https://example.org/new.png'
    assert all(len(ep.id) == 64 and '/' not in ep.id for ep in episodes)
    assert episodes[1].id == parse_feed(XML.replace(b'token=one', b'token=two'), 'https://example.org/feed')[1].id
    assert episodes[0].id != parse_feed(XML, 'https://different.org/feed')[0].id
    assert episodes[0].uri.startswith('urn:podcast:episode:')


def test_feed_pages_use_one_download_and_failure_keeps_catalog(tmp_path):
    response = MagicMock()
    response.__enter__.return_value = response
    response.iter_content.return_value = [XML]
    feed = RssPodcastFeed('https://example.org/feed')
    with patch('moki.api.rss_podcast.requests.get', return_value=response) as get:
        first = feed(limit=1)
        second = feed(after=first.end_cursor, limit=1)
        assert first.has_next_page and not second.has_next_page
        assert first.episodes[0].title == 'New'
        assert second.episodes[0].title == 'Old'
        get.assert_called_once()
    manager = CheckPodManager(cache_dir=tmp_path, page_fetcher=feed,
                              uri_prefix='urn:podcast:episode:', start_background=False)
    with patch.object(manager, '_fetch_episode_images_async'), patch.object(manager, '_sync_catalog_urls_from_ard_async'):
        assert manager.refresh_episodes()
        feed._loaded_at = None
        with patch('moki.api.rss_podcast.requests.get', side_effect=requests.ConnectionError):
            assert not manager.refresh_episodes()
        assert len(manager.items) == 2


def test_rss_progress_routing_restart_and_cleanup(tmp_path):
    def make(name):
        return CheckPodManager(cache_dir=tmp_path / name, display_name=name,
                               uri_prefix='urn:podcast:episode:', start_background=False)
    manager, other = make('geo'), make('wunder')
    from moki.api.ard_audiothek import ArdEpisodePage
    episodes = parse_feed(XML, 'https://example.org/feed')
    with patch.object(manager, '_fetch_episode_images_async'):
        manager._apply_episode_page(ArdEpisodePage(episodes, False, None), mode='replace')
    ep = episodes[0]
    app = Moki.__new__(Moki)
    app.checkpod_manager = other
    app._podcast_managers = {'geo': manager, 'wunder': other}
    app._on_local_playback_stopped(ep.uri, 12000, 42000, ep.title)
    assert make('geo').get_progress(ep.uri)['position'] == 12000
    assert other.get_progress(ep.uri) is None
    assert app._is_moki_local_playback_uri(ep.uri)
    manager.cached_mp3_path(ep.id).write_bytes(b'audio')
    data = manager._load_progress_data()
    data[ep.uri]['updatedAt'] = (datetime.now() - timedelta(days=8)).isoformat()
    manager._save_progress_data(data)
    assert manager.cleanup_stale_downloads(active_context_uri=ep.uri) == 0
    assert manager.cleanup_stale_downloads() == 1
    assert manager.get_progress(ep.uri) is None


@pytest.mark.parametrize('name', RSS_PODCASTS)
def test_new_app_icons_and_handlers(name):
    app = Moki.__new__(Moki)
    app._open_checkpod_screen = MagicMock()
    app._open_home_app(name)
    app._open_checkpod_screen.assert_called_once_with(name)
    with Image.open(Path('assets') / f'{name}.png') as image:
        assert image.size == (HOME_ICON_SIZE, HOME_ICON_SIZE)


def test_fifteen_touch_targets_fit_without_overlap():
    # Use numeric bounds so this also runs with the project's pygame test stub.
    centers = [slot_center(i) for i in range(HOME_APPS_PER_PAGE)]
    assert len(centers) == 15
    half = (HOME_ICON_SIZE + 32) // 2
    for x, y in centers:
        assert half <= x <= SCREEN_WIDTH - half
        assert half <= y <= SCREEN_HEIGHT - half
    for i, (x,y) in enumerate(centers):
        for xx, yy in centers[i+1:]:
            assert abs(x-xx) >= 2*half or abs(y-yy) >= 2*half


def test_rejects_document_types():
    with pytest.raises(ValueError):
        parse_feed(b'<!DOCTYPE rss><rss/>', 'https://example.org/feed')


@pytest.mark.parametrize('name', RSS_PODCASTS)
def test_rss_app_creates_and_reuses_lazy_manager(tmp_path, name):
    from types import SimpleNamespace
    app = Moki.__new__(Moki)
    app._podcast_managers = {}
    for method in ('_pause_active_playback', '_set_manual_pause_lock',
                   '_reset_local_music_screen_state', '_reset_radio_screen_state',
                   '_restore_local_media_carousel_focus', '_update_carousel_max_index', '_show_toast'):
        setattr(app, method, MagicMock())
    app.renderer = SimpleNamespace(invalidate=MagicMock())
    app.local_playback = SimpleNamespace(warm_up=MagicMock())
    app.settings = SimpleNamespace(progress_expiry_hours=96)
    with patch('moki.app.DATA_DIR', tmp_path), patch('moki.app.run_async'), patch('moki.api.rss_podcast.requests.get') as get:
        app._open_home_app(name)
        manager = app.checkpod_manager
        assert manager.uri_prefix == 'urn:podcast:episode:'
        assert manager._page_fetcher.url == RSS_PODCASTS[name][1]
        app._open_home_app(name)
        assert app.checkpod_manager is manager
        get.assert_not_called()
