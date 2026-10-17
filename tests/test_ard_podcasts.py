"""Podcast isolation, navigation races, and persistent pagination."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from moki.api.ard_audiothek import ArdEpisode, ArdEpisodePage
from moki.app import Moki
from moki.config import ARD_PODCASTS, COVER_SIZE, HOME_ICON_SIZE
from moki.managers.checkpod_manager import CheckPodManager
from moki.models import AppScreen, CatalogItem
from moki.ui.image_cache import ImageCache
from PIL import Image


def manager(tmp_path, name='lachlabor'):
    title, show_id = ARD_PODCASTS[name]
    return CheckPodManager(show_id=show_id, display_name=title,
                           cache_dir=tmp_path / name,
                           image_path_prefix=f'/podcasts/{name}/images/',
                           start_background=False)


def page(id, more=True):
    return ArdEpisodePage([ArdEpisode(id, f'Folge {id}', f'https://example.test/{id}.mp3', None, 10000)], more, id)


def test_podcast_storage_and_progress_are_separate(tmp_path):
    lab, maus = manager(tmp_path), manager(tmp_path, 'maus')
    uri = 'urn:ard:episode:1'
    lab.save_progress(uri, 5000, 10000)
    assert lab.get_progress(uri)['position'] == 5000
    assert maus.get_progress(uri) is None
    assert lab.cached_mp3_path('1') != maus.cached_mp3_path('1')
    with patch('moki.managers.checkpod_manager.fetch_episodes_page', return_value=page('1')) as fetch:
        lab._fetch_page(after='cursor')
        fetch.assert_called_once_with(show_id='12050715', after='cursor')
    with patch('moki.managers.checkpod_manager.fetch_episodes_page', return_value=page('2')) as fetch:
        maus._fetch_page()
        fetch.assert_called_once_with(show_id='69106028')


def test_append_survives_restart_and_keeps_artist(tmp_path):
    lab = manager(tmp_path)
    lab._apply_episode_page(page('1'), mode='replace')
    lab._apply_episode_page(page('2', False), mode='append')
    restored = manager(tmp_path)
    assert [i.id for i in restored.items] == ['1', '2']
    assert all(i.artist == 'Lachlabor' for i in restored.items)
    assert not restored.has_more_episodes
    assert restored.owns_uri('urn:ard:episode:1')


def test_no_background_work_when_manager_is_created(tmp_path):
    with patch('moki.managers.checkpod_manager.threading.Thread') as thread:
        manager(tmp_path)
        thread.assert_not_called()


def test_progress_routes_to_original_podcast_after_switch(tmp_path):
    lab, maus = manager(tmp_path), manager(tmp_path, 'maus')
    lab._apply_episode_page(page('1'), mode='replace')
    maus._apply_episode_page(page('2'), mode='replace')
    app = Moki.__new__(Moki)
    app.checkpod_manager = maus
    app._podcast_managers = {'lachlabor': lab, 'maus': maus}
    app._on_local_playback_stopped('urn:ard:episode:1', 4000, 10000, 'Folge 1')
    assert lab.get_progress('urn:ard:episode:1')['position'] == 4000
    assert maus.get_progress('urn:ard:episode:1') is None


def test_download_cannot_start_after_switching_podcast(tmp_path):
    lab, maus = manager(tmp_path), manager(tmp_path, 'maus')
    app = Moki.__new__(Moki)
    app.app_screen = AppScreen.CHECKPOD
    app.checkpod_manager = lab
    app._podcast_screen_generation = 1
    app._checkpod_play_in_progress = False
    app._is_local_media_item_playing = lambda item: False
    app.renderer = SimpleNamespace(invalidate=MagicMock())
    app.local_playback = SimpleNamespace(play=MagicMock())
    item = CatalogItem(id='1', uri='urn:ard:episode:1', name='Episode')
    def switch(*args):
        app.checkpod_manager = maus
        app._podcast_screen_generation += 1
        return tmp_path / '1.mp3'
    with patch.object(lab, 'ensure_cached', side_effect=switch), patch('moki.app.run_async', side_effect=lambda f: f()):
        app._play_checkpod_item(item)
    app.local_playback.play.assert_not_called()


def test_background_refresh_keeps_original_manager(tmp_path):
    lab, maus = manager(tmp_path), manager(tmp_path, 'maus')
    app = Moki.__new__(Moki)
    app.checkpod_manager = maus
    app.app_screen = AppScreen.CHECKPOD
    app.local_playback = SimpleNamespace(get_state=lambda: (False, False, 0, 0, None, ''))
    app._update_carousel_max_index = MagicMock()
    with patch.object(lab, 'refresh_episodes') as refresh, patch.object(lab, 'cleanup_stale_downloads') as cleanup:
        app._refresh_checkpod_episodes(lab)
        refresh.assert_called_once()
        cleanup.assert_called_once()
    app._update_carousel_max_index.assert_not_called()


def test_new_podcast_is_created_lazily_and_reused(tmp_path):
    checker = manager(tmp_path)
    app = Moki.__new__(Moki)
    app._podcast_managers = {'checker': checker}
    app.checkpod_manager = checker
    app._pause_active_playback = MagicMock()
    app._set_manual_pause_lock = MagicMock()
    app._reset_local_music_screen_state = MagicMock()
    app._reset_radio_screen_state = MagicMock()
    app._restore_local_media_carousel_focus = MagicMock()
    app._update_carousel_max_index = MagicMock()
    app._show_toast = MagicMock()
    app.renderer = SimpleNamespace(invalidate=MagicMock())
    app.settings = SimpleNamespace(progress_expiry_hours=96)
    app.local_playback = SimpleNamespace(warm_up=MagicMock())
    with patch('moki.app.DATA_DIR', tmp_path), patch('moki.app.run_async'):
        app._open_checkpod_screen('lachlabor')
        lab = app.checkpod_manager
        assert set(app._podcast_managers) == {'checker', 'lachlabor'}
        assert lab.show_id == '12050715'
        assert app._checkpod_launch_lock
        app._open_checkpod_screen('maus')
        assert app.checkpod_manager.show_id == '69106028'
        app._open_checkpod_screen('lachlabor')
        assert app.checkpod_manager is lab
        app._open_checkpod_screen()
        assert app.checkpod_manager is checker
    app._pause_active_playback.assert_called()


def test_podcast_cover_resolution_and_icon_dimensions(tmp_path):
    image = tmp_path / 'podcasts/lachlabor/images/1.png'
    image.parent.mkdir(parents=True)
    image.touch()
    cache = ImageCache(tmp_path / 'spotify')
    with patch('moki.ui.image_cache.DATA_DIR', tmp_path):
        assert cache._get_variant_path('/podcasts/lachlabor/images/1.png', COVER_SIZE) == image
        assert cache._get_variant_path('/podcasts/unknown/images/1.png', COVER_SIZE) is None
    assets = Path(__file__).resolve().parents[1] / 'assets'
    for name in ARD_PODCASTS:
        with Image.open(assets / f'{name}.png') as icon:
            assert icon.size == (HOME_ICON_SIZE, HOME_ICON_SIZE)


def test_url_sync_stops_after_known_episodes(tmp_path):
    lab = manager(tmp_path)
    lab._apply_episode_page(page('1', more=True), mode='replace')
    with patch('moki.managers.checkpod_manager.threading.Thread') as thread, patch.object(lab, '_fetch_page', return_value=page('1', more=True)) as fetch:
        lab._sync_catalog_urls_from_ard_async()
        thread.call_args.kwargs['target']()
        fetch.assert_called_once()
        assert not lab._url_sync_in_progress


def test_cover_repair_deduplicates_pending_jobs(tmp_path):
    lab = manager(tmp_path)
    episodes = page('1').episodes
    with patch('moki.managers.checkpod_manager.threading.Thread') as thread, patch.object(lab, '_ensure_episode_image', return_value=None) as render:
        lab._fetch_episode_images_async(episodes)
        lab._fetch_episode_images_async(episodes)
        thread.assert_called_once()
        thread.call_args.kwargs['target']()
        render.assert_called_once()
        assert not lab._cover_jobs


def test_anna_uses_own_feed_and_preserves_progress(tmp_path):
    anna = manager(tmp_path, 'anna')
    with patch('moki.managers.checkpod_manager.fetch_episodes_page', return_value=page('anna-1')) as fetch:
        episodes = anna._fetch_page()
        fetch.assert_called_once_with(show_id='89079206')
    anna._apply_episode_page(episodes, mode='replace')
    anna.save_progress('urn:ard:episode:anna-1', 4000, 10000)
    restored = manager(tmp_path, 'anna')
    assert restored.items[0].artist == 'Anna und die wilden Tiere'
    assert restored.get_progress('urn:ard:episode:anna-1')['position'] == 4000
    assert manager(tmp_path).get_progress('urn:ard:episode:anna-1') is None


def test_anna_launcher_opens_shared_podcast_screen():
    app = Moki.__new__(Moki)
    app._open_checkpod_screen = MagicMock()
    app._open_home_app('anna')
    app._open_checkpod_screen.assert_called_once_with('anna')
