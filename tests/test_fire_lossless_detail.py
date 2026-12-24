"""Bounded same-exposure checks, using only generated RGB previews and local sockets."""
from datetime import datetime, timezone
from io import BytesIO
from random import Random
import socket
from struct import pack
from threading import Thread
import time
from unittest.mock import Mock

from PIL import Image
import pytest

from generic_agents import fire_frame_detail as detail
from generic_agents.fire_media_clock import Capture


def preview(noisy=False):
    size = (800, 480) if noisy else (160, 120)
    return Image.frombytes("RGB", size, Random(17).randbytes(size[0]*size[1]*3))


def encode(image, fmt="JPEG", **kwargs):
    buf = BytesIO()
    image.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def test_one_socket_interleaves_formats_without_rebinding_the_exposure():
    image = preview()
    image.info["icc_profile"] = b"camera metadata"
    standard = encode(image, quality=72)
    identity = detail.key(123, 4, standard)
    start = time.monotonic()
    holder = detail.Originals(start+10)
    holder.put(start, identity, image)
    expired = detail.key(120, 3, standard)
    holder.put(start-detail.AGE-1, expired, image)
    client, server = socket.socketpair()
    with client:
        client.settimeout(2)
        peer = Thread(target=holder.serve, args=(server,), daemon=True)
        peer.start()
        expected = encode(image, quality=90)
        assert detail.fetch(client, identity) == expected
        for invalid in (expired, detail.key(123, 5, standard), detail.key(124, 4, standard),
                        detail.key(123, 4, standard+b"x")):
            assert detail.fetch(client, invalid, lossless=True) == b""
        raw = detail.fetch(client, identity, lossless=True)
        with Image.open(BytesIO(raw)) as decoded:
            assert (decoded.format, decoded.mode, decoded.size) == ("PNG", "RGB", image.size)
            assert decoded.tobytes() == image.tobytes()
            assert "icc_profile" not in decoded.info
        assert detail.fetch(client, identity) == expected
    peer.join(2)
    assert not peer.is_alive()


def test_lease_reset_during_png_encoding_discards_bytes(monkeypatch):
    image = preview()
    identity = detail.key(123, 4, encode(image, quality=72))
    holder = detail.Originals(time.monotonic()+10)
    holder.put(time.monotonic(), identity, image)
    original = Image.Image.save

    def interrupt(*args, **kwargs):
        original(*args, **kwargs)
        holder.reset()

    monkeypatch.setattr(Image.Image, "save", interrupt)
    assert holder.get(identity, lossless=True) == b""


@pytest.mark.parametrize("bad_echo", [True, False])
def test_lossless_reply_requires_matching_identity_and_bounded_size(bad_echo):
    client, server = socket.socketpair()
    with client, server:
        client.settimeout(1)
        identity = detail.key(123, 4, b"standard")
        wrong = detail.key(123, 5, b"standard")
        echo = detail._RGB_REQUEST + (wrong if bad_echo else identity)
        server.sendall(echo + pack(">I", 0 if bad_echo else detail.MAX_BYTES+1))
        with pytest.raises(ValueError, match="mismatch" if bad_echo else "size exceeded"):
            detail.fetch(client, identity, lossless=True)


@pytest.mark.parametrize("case", ["png", "fallback", "revoked", "clock_changed"])
def test_inspector_counts_actual_format_and_checks_authority_before_saving(case):
    image = preview(noisy=case == "fallback")
    standard = encode(image, quality=72)
    fallback = case == "fallback"
    assert (len(encode(image, "PNG", compress_level=6)) > detail.MAX_BYTES) == fallback
    expected = encode(image, quality=90) if fallback else encode(image, "PNG", compress_level=6)
    assert len(expected) <= detail.MAX_BYTES
    batch = Capture()
    batch.append((datetime.now(timezone.utc), standard))
    batch.media = [(123, 4)]
    box = [.12, .3, .2, .4]
    row = dict(smoke_probability=.43, box=box, alarm=False, visibility="detail", category="weak",
               media_clock=dict(pts_us=123, ordinal=5 if case == "clock_changed" else 4))
    validate = Mock(side_effect=[None, None, PermissionError()] if case == "revoked" else None)
    evaluate = Mock(return_value=dict(primary=.52, box=box))
    save = Mock(return_value=True)
    counts = {}
    deadline = time.monotonic()+10
    holder = detail.Originals(deadline)
    holder.put(time.monotonic(), detail.key(123, 4, standard), image)
    lane = detail.Inspector(deadline, counts, lossless=True)
    peer = Thread(target=holder.serve, args=(lane.child.dup(),), daemon=True)
    peer.start()
    try:
        lane.offer(batch, [row], validate, evaluate, save=save).result(timeout=3)
        evaluate.assert_called_once_with(batch[0][0], expected)
        assert counts["requested"] == 1 and counts["extra_bytes"] == len(expected)
        assert (counts["lossless"], counts["lossless_fallback"]) == (int(not fallback), int(fallback))
        assert counts["unavailable"] == int(case == "revoked")
        assert counts["examined"] == counts["supported"] == int(case != "revoked")
        if case in ("revoked", "clock_changed"):
            save.assert_not_called()
            assert not counts.get("reviewed_pairs")
        else:
            save.assert_called_once_with(batch[0][0], batch.media[0], standard,
                                         dict(primary=.43, box=box), expected, evaluate.return_value)
            assert counts["reviewed_pairs"] == 1
    finally:
        lane.close()
        peer.join(2)
    assert not peer.is_alive()
