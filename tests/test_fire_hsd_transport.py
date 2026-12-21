"""Exercise actual HTTP framing without reaching any remote host."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from http.client import HTTPResponse
from io import BytesIO
import os
import ssl
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch
from zlib import crc32

from generic_agents import fire_hsd_transport as hsd

SLOT = datetime(2026, 12, 18, 2, 30, tzinfo=timezone.utc)
DATA = b"BZh9" + b"x"*145000


def reply(status=200, payload=DATA, **fields):
    headers = {"Content-Length": str(len(DATA)),
               "x-amz-checksum-crc32": b64encode(crc32(DATA).to_bytes(4, "big")).decode(), **fields}
    message = f"HTTP/1.1 {status} status\r\n"
    for key, value in headers.items():
        if value is not None:
            message += f"{key}: {value}\r\n"
    sock = Mock()
    sock.makefile.return_value = BytesIO((message+"\r\n").encode()+payload)
    response = HTTPResponse(sock)
    response.begin()
    return response


class HsdTransport(TestCase):
    def setUp(self):
        self.enterContext(patch.object(hsd, "_CACHE", hsd.OrderedDict()))
        self.transport = self.enterContext(patch.object(hsd, "HTTPSConnection"))
        self.conn = self.transport.return_value

    def test_fixed_host_tls_and_anonymous_request(self):
        self.conn.getresponse.return_value = reply()
        with patch.dict(os.environ, HTTPS_PROXY="https://invalid.test", AWS_SECRET_ACCESS_KEY="unused",
                        SSLKEYLOGFILE=os.devnull):
            self.assertEqual(hsd.fetch(SLOT, 3, 7), DATA)
        args, kwargs = self.transport.call_args
        self.assertEqual(args, ("noaa-himawari9.s3.amazonaws.com",))
        self.assertLessEqual(kwargs["timeout"], 53)
        self.assertTrue(kwargs["context"].check_hostname)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertIsNone(kwargs["context"].keylog_filename)
        self.conn.request.assert_called_once_with(
            "GET", "/AHI-L1b-FLDK/2026/12/18/0230/HS_H09_20261218_0230_B07_FLDK_R20_S0310.DAT.bz2",
            headers={"Accept-Encoding": "identity", "Connection": "close",
                     "x-amz-checksum-mode": "ENABLED"})
        self.conn.close.assert_called_once()
        self.assertTrue(hsd._path(SLOT, 10, 13).endswith("_B13_FLDK_R20_S1010.DAT.bz2"))

    def test_fail_before_network_on_noncanonical_parameters(self):
        for t in (None, SLOT.replace(tzinfo=None), SLOT.astimezone(timezone(timedelta(hours=8))),
                  SLOT.replace(minute=1), SLOT.replace(second=1), SLOT.replace(microsecond=1)):
            with self.assertRaises(ValueError):
                hsd.fetch(t, 3, 7)
        for segment, band in ((True, 7), (0, 7), (11, 7), ("3", 7), (2, 7.0), (3, 8)):
            with self.assertRaises(ValueError):
                hsd.fetch(SLOT, segment, band)
        self.transport.assert_not_called()

    def test_absence_service_failure_and_redirect_do_not_poison_retry(self):
        for status, error in ((403, hsd.NotAvailable), (404, hsd.NotAvailable), (429, OSError),
                              (503, OSError), (302, hsd.InvalidObject), (206, hsd.InvalidObject)):
            self.conn.getresponse.return_value = reply(status, Location="https://invalid.test/")
            with self.assertRaises(error):
                hsd.fetch(SLOT, 3, 7)
        self.conn.getresponse.return_value = reply()
        self.assertEqual(hsd.fetch(SLOT, 3, 7), DATA)
        self.assertEqual(self.transport.call_count, 7)

    def test_reject_truncation_oversize_and_absent_or_wrong_checksum(self):
        for fields in ({"Content-Length": None}, {"Content-Length": "0"}, {"Content-Length": "8388609"},
                       {"payload": DATA[:-1]}, {"x-amz-checksum-crc32": None},
                       {"x-amz-checksum-type": "COMPOSITE"}, {"x-amz-checksum-crc32": "wrong"},
                       {"Transfer-Encoding": "chunked"}, {"Content-Encoding": "gzip"}):
            self.conn.getresponse.return_value = reply(**fields)
            with self.assertRaises(hsd.InvalidObject):
                hsd.fetch(SLOT, 3, 7)
        self.assertFalse(hsd._CACHE)

    def test_timeout_including_blocked_dns_never_caches_late_data(self):
        release, done = Event(), Event()

        def stalled(path, deadline):
            release.wait(2)
            done.set()
            return DATA

        with patch.object(hsd, "_BUDGET", .08), patch.object(hsd, "_download", stalled):
            start = monotonic()
            try:
                with self.assertRaises(TimeoutError):
                    hsd.fetch(SLOT, 3, 7)
                self.assertLess(monotonic()-start, 1)
            finally:
                release.set()
            self.assertTrue(done.wait(1))
        self.assertFalse(hsd._CACHE)

    def test_cache_key_limit_expiry_and_network_retry(self):
        with patch.object(hsd, "_download", side_effect=[OSError(), *([DATA]*7)]) as download:
            with self.assertRaises(OSError):
                hsd.fetch(SLOT, 1, 7)
            for segment in (1, 1, 2, 3, 4, 5, 1):
                self.assertEqual(hsd.fetch(SLOT, segment, 7), DATA)
            self.assertEqual(download.call_count, 7)
            self.assertEqual(len(hsd._CACHE), 4)
            with patch.object(hsd, "monotonic", return_value=monotonic()+100):
                self.assertEqual(hsd.fetch(SLOT, 1, 7), DATA)
            self.assertEqual(download.call_count, 8)

    def test_archive_requires_original_digest_and_never_populates_live_cache(self):
        from hashlib import sha256
        self.enterContext(patch.object(hsd, "_ARCHIVE_CACHE", hsd.OrderedDict()))
        expected = sha256(DATA).hexdigest()
        def get(pin):
            return hsd.restore(SLOT,3,7,expected=pin,deadline=monotonic()+3)
        with self.assertRaises(hsd.InvalidObject):
            get("")
        with self.assertRaises(TimeoutError):
            hsd.restore(SLOT,3,7,expected=expected,deadline=monotonic()-1)
        self.transport.assert_not_called()
        for fields in ({"x-amz-checksum-crc32":"wrong"}, {"x-amz-checksum-type":"COMPOSITE"}):
            self.conn.getresponse.return_value = reply(**fields)
            with self.assertRaises(hsd.InvalidObject):
                get(expected)
        self.conn.getresponse.return_value = reply(**{"x-amz-checksum-crc32":None})
        self.assertEqual(get(expected), DATA)
        self.assertFalse(hsd._CACHE)
        self.conn.getresponse.return_value = reply()
        with self.assertRaises(hsd.InvalidObject):
            get('0'*64)
        self.conn.getresponse.return_value = reply(**{"x-amz-checksum-crc32":None})
        with self.assertRaises(hsd.InvalidObject):
            hsd.fetch(SLOT,3,7)
        self.assertFalse(hsd._CACHE)
