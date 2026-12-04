from unittest.mock import MagicMock, patch
import pytest
import requests
from moki.api.audio_availability import probe_audio
from moki.api.ard_audiothek import ArdEpisode, ArdEpisodePage
from moki.managers.checkpod_manager import CheckPodManager


@pytest.mark.parametrize('status,mime,data,expected', [
    (206,'audio/mpeg',b'ID3audio',True),
    (200,'application/octet-stream',b'\xff\xfbmore',True),
    (200,'audio/mpeg',b'<html>error</html>',None),
    (200,'audio/mpeg',b'',None),
    (403,'text/html',b'blocked',None),
    (503,'text/html',b'failure',None),
    (404,'text/html',b'missing',False),
    (410,'text/html',b'gone',False),
])
def test_probe_reads_only_prefix_and_closes_response(status,mime,data,expected):
    response=MagicMock(status_code=status,headers={'Content-Type':mime})
    response.__enter__.return_value=response
    response.iter_content.return_value=iter([data])
    with patch('moki.api.audio_availability.requests.get',return_value=response) as get:
        assert probe_audio('https://example.org/audio.mp3') is expected
        assert get.call_args.kwargs['stream']
        assert get.call_args.kwargs['headers']['Range']=='bytes=0-1023'
    response.__exit__.assert_called_once()


def test_timeout_is_unknown_not_missing():
    with patch('moki.api.audio_availability.requests.get',side_effect=requests.Timeout):
        assert probe_audio('https://example.org/audio.mp3') is None


def make_manager(tmp_path):
    m=CheckPodManager(cache_dir=tmp_path,start_background=False)
    p=ArdEpisodePage([ArdEpisode(i,i,'https://example.org/'+i,None,1000)
                      for i in ['offline','working','gone','unknown']],False,None)
    m._apply_episode_page(p,mode='replace')
    m.cached_mp3_path('offline').write_bytes(b'ID3offline')
    return m,p


def test_open_hides_unverified_and_preserves_offline(tmp_path):
    m,p=make_manager(tmp_path);m.begin_availability_check()
    assert [i.id for i in m.get_display_items()]==['offline']
    with patch('moki.managers.checkpod_manager.probe_audio',side_effect=[True,False,None]) as probe:
        m._verify_audio_links()
        assert probe.call_count==3
    assert [i.id for i in m.get_display_items()]==['offline','working']
    assert 'gone' not in {i.id for i in m.items}
    assert 'unknown' in {i.id for i in m.items}
    m.begin_availability_check()
    assert [i.id for i in m.get_display_items()]==['offline']


def test_refresh_waits_for_link_verification_and_retries_unknown_next_open(tmp_path):
    m,p=make_manager(tmp_path);m.begin_availability_check()
    expected_visible = ['offline']
    def probe(url):
        assert m.is_refreshing
        assert [i.id for i in m.get_display_items()] == expected_visible
        expected_visible.append(url.rsplit('/', 1)[-1])
        return True
    with patch.object(m,'_fetch_page',return_value=p),patch.object(m,'_sync_catalog_urls_from_ard_async'),patch('moki.managers.checkpod_manager.probe_audio',side_effect=probe):
        assert m.refresh_episodes()
    assert len(m.get_display_items())==4
    assert not m.is_refreshing
    with patch('moki.managers.checkpod_manager.probe_audio') as probe:
        m._verify_audio_links()
        probe.assert_not_called()


def test_changed_url_does_not_inherit_old_verification(tmp_path):
    m,p=make_manager(tmp_path);m.begin_availability_check()
    with patch('moki.managers.checkpod_manager.probe_audio',return_value=True):m._verify_audio_links()
    m._episode_audio_urls['working']='https://example.org/replacement'
    assert 'working' not in {i.id for i in m.get_display_items()}


def test_repeated_network_failures_stop_without_deleting(tmp_path):
    m,p=make_manager(tmp_path);m.begin_availability_check()
    with patch('moki.managers.checkpod_manager.probe_audio',return_value=None) as probe:
        m._verify_audio_links()
        assert probe.call_count==3
    assert len(m.items)==4
    assert [i.id for i in m.get_display_items()]==['offline']


def test_paginated_entries_are_checked_before_display(tmp_path):
    m,p=make_manager(tmp_path);m.begin_availability_check()
    m._has_more=True;m._end_cursor='cursor'
    next_page=ArdEpisodePage([ArdEpisode('new','New','https://example.org/new',None,1000)],False,None)
    with patch.object(m,'_fetch_page',return_value=next_page),patch('moki.managers.checkpod_manager.probe_audio',return_value=True):
        assert m.load_more_episodes()
    assert 'new' in {i.id for i in m.get_display_items()}
