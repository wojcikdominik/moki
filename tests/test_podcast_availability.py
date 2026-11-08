from unittest.mock import MagicMock, patch
import pytest
from moki.api.ard_audiothek import ArdEpisode, ArdEpisodePage, parse_episode_page, fetch_episodes_page
from moki.managers.checkpod_manager import CheckPodManager
from moki.controllers.local_playback import LocalPlaybackController


def page(ids, more=False, cursor=None, success=True):
    return ArdEpisodePage([ArdEpisode(i, i, 'https://example.org/'+i, None, 1000) for i in ids], more, cursor, success)


def manager(tmp_path):
    m=CheckPodManager(cache_dir=tmp_path, start_background=False)
    m._apply_episode_page(page(['current','offline','gone']), mode='replace')
    return m


def sync(m, pages):
    with patch.object(m, '_fetch_page', side_effect=pages), patch('moki.managers.checkpod_manager.threading.Thread') as thread:
        m._sync_catalog_urls_from_ard_async()
        thread.call_args.kwargs['target']()


def test_complete_scan_removes_missing_but_keeps_offline_and_persists(tmp_path):
    m=manager(tmp_path)
    m.cached_mp3_path('offline').write_bytes(b'audio')
    sync(m,[page(['current'], True, 'next'),page([])])
    assert [i.id for i in m.items]==['current','offline']
    restored=CheckPodManager(cache_dir=tmp_path,start_background=False)
    assert [i.id for i in restored.items]==['current','offline']


@pytest.mark.parametrize('pages', [
    [page([], success=False)],
    [page(['current'], True, 'next'), page([], success=False)],
    [page(['current'], True, 'next'), page(['current'], True, 'next')],
])
def test_failed_or_incomplete_scan_never_removes_entries(tmp_path,pages):
    m=manager(tmp_path);sync(m,pages)
    assert len(m.items)==3


def test_missing_download_is_removed_after_confirmed_absence(tmp_path):
    m=manager(tmp_path)
    with patch.object(m,'_download_episode_mp3',return_value=False) as download, patch.object(m,'_fetch_page',return_value=page(['current'])):
        assert m.ensure_cached('gone') is None
        assert m.ensure_cached('gone') is None
        download.assert_called_once()
    assert not m.owns_uri('urn:ard:episode:gone')


def test_catalog_error_is_not_a_successful_empty_catalog():
    assert not parse_episode_page({'data':{'result':None}}).success
    assert not parse_episode_page({'errors':[{'message':'upstream failed'}]}).success
    with patch('moki.api.ard_audiothek.requests.post',side_effect=ValueError('bad JSON')):
        assert not fetch_episodes_page().success


def test_ipc_skips_events_and_waits_for_matching_split_reply():
    player=LocalPlaybackController()
    sock=MagicMock();sock.__enter__.return_value=sock
    sock.recv.side_effect=[b'{"event":"idle"}\n{"request_id":9,"error":"success"}\n',
                           b'{"request_id":1,"error":"suc',b'cess","data":125}\n']
    with patch('moki.controllers.local_playback.socket.socket',return_value=sock):
        assert player._query_property('duration')==125
    assert sock.recv.call_count==3
    assert b'"request_id": 1' in sock.sendall.call_args.args[0]
    sock.__exit__.assert_called_once()


@pytest.mark.parametrize('response',[None,{'error':'loading failed'}, {'error':'success'}])
def test_commands_only_succeed_after_player_acknowledges(response):
    player=LocalPlaybackController()
    with patch.object(player,'_ipc_request',return_value=response):
        assert player._send_command(['loadfile','episode.mp3','replace']) == (response=={'error':'success'})
