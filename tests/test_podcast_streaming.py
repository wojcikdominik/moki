"""Online playback starts before offline persistence; incomplete data stays temporary."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from moki.app import Moki
from moki.api.ard_audiothek import ArdEpisode, ArdEpisodePage
from moki.controllers.local_playback import LocalPlaybackController
from moki.managers.checkpod_manager import CheckPodManager
from moki.models import AppScreen


def app_and_manager(tmp_path):
    manager=CheckPodManager(cache_dir=tmp_path,start_background=False)
    manager._apply_episode_page(ArdEpisodePage([ArdEpisode('one','Episode','https://example.org/one.mp3',None,60000)],False,None),mode='replace')
    app=Moki.__new__(Moki)
    app.app_screen=AppScreen.CHECKPOD
    app.checkpod_manager=manager
    app._podcast_screen_generation=1
    app._checkpod_play_in_progress=False
    app._checkpod_play_target_uri=None
    app._is_local_media_item_playing=lambda item:False
    app.renderer=SimpleNamespace(invalidate=MagicMock())
    app.volume=SimpleNamespace(unmute=MagicMock())
    app._clear_checkpod_launch_lock=MagicMock()
    app.local_playback=SimpleNamespace(play=MagicMock(return_value=True))
    return app,manager,manager.items[0]


def test_online_starts_before_background_download_with_saved_position(tmp_path):
    app,m,item=app_and_manager(tmp_path)
    m.save_progress(item.uri,12000,60000)
    order=[]
    app.local_playback.play.side_effect=lambda *a,**kw: order.append(('play',a,kw)) or True
    with patch('moki.app.run_async',side_effect=lambda f:f()),patch.object(m,'ensure_cached') as download,patch.object(m,'cache_in_background',side_effect=lambda *a:order.append(('cache',a))):
        app._play_checkpod_item(item)
        download.assert_not_called()
    assert [v[0] for v in order]==['play','cache']
    assert order[0][1][0]=='https://example.org/one.mp3'
    assert order[0][2]['start_position_ms']==12000
    assert not app._checkpod_play_in_progress


def test_cached_episode_needs_no_network(tmp_path):
    app,m,item=app_and_manager(tmp_path)
    path=m.cached_mp3_path(item.id);path.write_bytes(b'ID3audio')
    with patch('moki.app.run_async',side_effect=lambda f:f()),patch.object(m,'ensure_cached') as download,patch.object(m,'cache_in_background') as background:
        app._play_checkpod_item(item)
        download.assert_not_called();background.assert_not_called()
    assert app.local_playback.play.call_args.args[0]==path


def test_stream_failure_falls_back_to_complete_download(tmp_path):
    app,m,item=app_and_manager(tmp_path)
    path=m.cached_mp3_path(item.id)
    app.local_playback.play.side_effect=[False,True]
    with patch('moki.app.run_async',side_effect=lambda f:f()),patch.object(m,'ensure_cached',return_value=path) as download:
        app._play_checkpod_item(item)
        download.assert_called_once()
    assert app.local_playback.play.call_args.args[0]==path


def test_switch_during_stream_setup_does_not_commit_stale_playback(tmp_path):
    app,m,item=app_and_manager(tmp_path)
    def play(*args,**kwargs):
        app._podcast_screen_generation+=1
        assert not kwargs['should_continue']()
        return False
    app.local_playback.play.side_effect=play
    with patch('moki.app.run_async',side_effect=lambda f:f()),patch.object(m,'ensure_cached') as download,patch.object(m,'cache_in_background') as background:
        app._play_checkpod_item(item)
        download.assert_not_called();background.assert_not_called()
    app.volume.unmute.assert_not_called()


def test_background_job_deduplicates_and_is_silent(tmp_path):
    app,m,item=app_and_manager(tmp_path)
    with patch('moki.managers.checkpod_manager._OFFLINE_DOWNLOADS') as executor,patch.object(m,'ensure_cached',return_value=tmp_path/'one.mp3') as download:
        m.cache_in_background(item.id,'url');m.cache_in_background(item.id,'url')
        executor.submit.assert_called_once()
        executor.submit.call_args.args[0]()
        download.assert_called_once_with(item.id,'url',notify=False)
        assert not m._offline_jobs


@pytest.mark.parametrize('fail',[False,True])
def test_download_is_offline_only_after_completion(tmp_path,fail):
    m=CheckPodManager(cache_dir=tmp_path,start_background=False)
    path=m.cached_mp3_path('one')
    def chunks(**kwargs):
        yield b'ID3first'
        assert not path.exists()
        assert path.with_suffix('.mp3.tmp').exists()
        if fail:raise requests.ConnectionError('interrupted')
        yield b'last'
    response=MagicMock();response.iter_content.side_effect=chunks
    with patch('moki.managers.checkpod_manager.requests.get',return_value=response):
        result=m.ensure_cached('one','https://example.org/one',notify=False)
    assert bool(result)==(not fail)
    assert not path.with_suffix('.mp3.tmp').exists()
    if not fail:assert path.read_bytes()==b'ID3firstlast'
    response.close.assert_called_once()


def test_cancelled_player_never_unpauses_or_sets_playing():
    player=LocalPlaybackController()
    commands=[]
    player._ensure_mpv=lambda:True
    player._ensure_speaker_ready=lambda:None
    player._send_command=lambda command:commands.append(command) or True
    def wait(**kwargs):
        player._load_epoch+=1
        assert not kwargs['should_continue']()
        return False
    player._wait_for_media_ready=wait
    assert not player.play('https://example.org/audio.mp3','urn:podcast:episode:one','One')
    assert ['set_property','pause',False] not in commands
    assert not player.is_active


def test_remote_recording_preserves_duration_and_seek_without_live_mode():
    player=LocalPlaybackController();commands=[]
    player._ensure_mpv=lambda:True;player._ensure_speaker_ready=lambda:None
    player._send_command=lambda command:commands.append(command) or True
    player._wait_for_media_ready=lambda **kwargs:True
    player._query_property=lambda name:{'duration':60,'time-pos':12}.get(name)
    player._start_poll_thread=lambda:None
    with patch('moki.controllers.local_playback.time.sleep'):
        assert player.play('https://example.org/audio.mp3','urn:podcast:episode:one','One',12000)
    assert ['seek',12.0,'absolute'] in commands
    assert not player.is_live_stream
    assert player.get_state()[3]==60000
