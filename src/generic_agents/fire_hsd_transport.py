"""Anonymous HTTPS transport for public Himawari-9 full-disk infrared segments."""
from base64 import b64encode
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime, timedelta
from http.client import HTTPSConnection, HTTPException, IncompleteRead
import re
import ssl
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from zlib import crc32

_HOST = "noaa-himawari9.s3.amazonaws.com"
_LIMIT = 8 * 1024 * 1024
_BUDGET = 53.0
# Bound abandoned DNS/TLS calls as well as successful transfers.
_WORKERS = BoundedSemaphore(4)
_LOCK = Lock()
_CACHE = OrderedDict()


class NotAvailable(Exception):
    """The requested public object has not appeared (or is not public)."""


class InvalidObject(ValueError):
    """Unexpected response or failed object integrity check."""


def _path(slot, segment, band):
    if (type(slot) is not datetime or slot.utcoffset() != timedelta(0)
            or slot.minute % 10 or slot.second or slot.microsecond
            or type(segment) is not int or not 1 <= segment <= 10
            or type(band) is not int or band not in (7, 13)):
        raise ValueError("Expected a UTC ten-minute slot, segment 1..10 and band 7 or 13")
    return (f"/AHI-L1b-FLDK/{slot:%Y/%m/%d/%H%M}/"
            f"HS_H09_{slot:%Y%m%d_%H%M}_B{band:02}_FLDK_R20_S{segment:02}10.DAT.bz2")


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError("Himawari download deadline exceeded")
    return seconds


def _body(response, deadline):
    code = response.status
    if code in (403, 404):
        raise NotAvailable("Himawari segment unavailable")
    if code in (408, 429) or 500 <= code < 600:
        raise OSError(f"Himawari service HTTP {code}")
    length = response.getheader("Content-Length", "")
    if (code != 200 or not re.fullmatch(r"[1-9][0-9]{0,6}", length) or int(length) > _LIMIT
            or response.getheader("Content-Range") is not None
            or response.getheader("Transfer-Encoding") is not None
            or response.getheader("Content-Encoding", "identity").lower() != "identity"):
        raise InvalidObject("Expected a bounded, complete S3 object")
    checksum = response.getheader("x-amz-checksum-crc32")
    if not checksum or response.getheader("x-amz-checksum-type", "FULL_OBJECT") != "FULL_OBJECT":
        raise InvalidObject("Missing S3 full-object CRC32")
    size = int(length)
    buf = bytearray()
    while len(buf) < size:
        _remaining(deadline)
        chunk = response.read1(min(size-len(buf), 128 * 1024))
        if not chunk:
            raise InvalidObject("Truncated S3 object")
        buf.extend(chunk)
    if len(buf) != size or b64encode(crc32(buf).to_bytes(4, "big")).decode("ascii") != checksum:
        raise InvalidObject("S3 length or CRC32 mismatch")
    return bytes(buf)


def _download(path, deadline):
    # HTTPSConnection has no environment proxies, netrc, redirects or cookie jar.
    # Build TLS explicitly to avoid activating SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    conn = HTTPSConnection(_HOST, timeout=_remaining(deadline), context=context)
    try:
        conn.connect()
        conn.sock.settimeout(_remaining(deadline))
        conn.request("GET", path, headers={"Accept-Encoding": "identity", "Connection": "close",
                                          "x-amz-checksum-mode": "ENABLED"})
        _remaining(deadline)
        with conn.getresponse() as response:
            return _body(response, deadline)
    except IncompleteRead as exc:
        raise InvalidObject("Truncated S3 object") from exc
    except HTTPException as exc:
        raise OSError("Himawari HTTP failure") from exc
    finally:
        conn.close()


def fetch(slot: datetime, segment: int, band: int) -> bytes:
    """Fetch one object under a total deadline. Parsing and time policy belong to the caller."""
    deadline = monotonic() + _BUDGET
    path = _path(slot, segment, band)
    with _LOCK:
        for key in list(_CACHE):
            if _CACHE[key][0] <= monotonic():
                del _CACHE[key]
        if path in _CACHE:
            return _CACHE[path][1]

    # Socket timeouts alone do not bound DNS resolution or slowly trickling bytes.
    result = Future()

    def run():
        try:
            result.set_result(_download(path, deadline))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _WORKERS.release()

    if not _WORKERS.acquire(timeout=_remaining(deadline)):
        raise TimeoutError("Himawari transfer workers busy")
    try:
        Thread(target=run, daemon=True).start()
    except BaseException:
        _WORKERS.release()
        raise
    data = result.result(timeout=_remaining(deadline))
    _remaining(deadline)
    with _LOCK:
        _CACHE[path] = (monotonic()+90, data)
        while len(_CACHE) > 4:
            _CACHE.popitem(last=False)
    return data
