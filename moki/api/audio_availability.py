"""Bounded audio-link probes. Unknown/network errors must never delete episodes."""
import logging
import threading

import requests

logger = logging.getLogger(__name__)
# Shared across podcast apps, including rapid app switches on the Pi 3.
_PROBE_SLOTS = threading.BoundedSemaphore(2)


def probe_audio(url):
    """True: audio bytes received; False: 404/410; None: cannot verify now.

    GET rather than HEAD: some publishers reject HEAD or return different results.
    Even if Range is ignored, stream only a small prefix and close the response.
    """
    try:
        with _PROBE_SLOTS, requests.get(
            url, headers={'Range': 'bytes=0-1023'}, stream=True,
            timeout=(3, 4), allow_redirects=True,
        ) as response:
            if response.status_code in (404, 410):
                return False
            if response.status_code not in (200, 206):
                return None
            prefix = next(response.iter_content(chunk_size=1024), b'')
            if not prefix:
                return None
            # Reject HTML error/login pages even when the server claims audio.
            stripped = prefix.lstrip().lower()
            if stripped.startswith((b'<', b'{')):
                return None
            content_type = response.headers.get('Content-Type', '').split(';')[0].lower()
            signature = (prefix.startswith((b'ID3', b'OggS', b'fLaC', b'RIFF'))
                         or (len(prefix) > 1 and prefix[0] == 255 and prefix[1] & 224 == 224)
                         or prefix[4:8] == b'ftyp')
            return True if content_type.startswith('audio/') or signature else None
    except (requests.RequestException, OSError) as exc:
        logger.info('Audio availability check inconclusive: %s', type(exc).__name__)
        return None
