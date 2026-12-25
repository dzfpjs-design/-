"""Interrupted or damaged storage must not silently cost the earliest smoke image."""
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import evidence
from generic_agents.db import engine
from generic_agents.models import Evidence
from tests.test_fire_batch_locations import _read, _original
from tests.test_fire_review import _media
from tests.test_fire_wide_position import RIGHT, watch  # noqa: F401
from tests.test_industry_video import station  # noqa: F401


def path_for(wid, data):
    path = Path(evidence.settings().storage_dir) / wid / (sha256(data).hexdigest() + '.bin')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("kind", ["truncated", "wrong", "intact"])
def test_same_frame_restores_only_its_own_camera_blob(client, station, watch, kind):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    good = _media(2)
    path = path_for(wid, good)
    other = path_for(wid, _media(3))
    other.write_bytes(_media(3))
    raw = dict(truncated=good[:-123], wrong=b'!' * len(good), intact=good)[kind]
    path.write_bytes(raw)
    ino = path.stat().st_ino
    alarms = _read(wid, observe, 0, (2, RIGHT, .92))
    engine().dispose()
    (key, task), = alarms.items()
    assert _original(client, url, task, key) == good == path.read_bytes()
    assert (ino == path.stat().st_ino) == (kind == 'intact')
    assert other.read_bytes() == _media(3)
    assert [f.read_bytes() for f in path.parent.glob('.damaged-*')] == ([] if kind == 'intact' else [raw])
    assert not list(path.parent.glob('.incoming-*'))
    with Session(engine()) as db:
        item, = db.scalars(select(Evidence).filter_by(workspace_id=wid, sha256=sha256(good).hexdigest()))
        assert item.size_bytes == len(good)


@pytest.mark.parametrize('unsafe', ['link', 'alias', 'other_frame', 'invalid_jpeg', 'changed'])
def test_cannot_repair_a_redirect_or_another_exposure(tmp_path, monkeypatch, unsafe):
    import os
    content = _media(2) if unsafe != 'invalid_jpeg' else b'not a picture'
    key = sha256(content if unsafe != 'other_frame' else _media(3)).hexdigest() + '.bin'
    path = tmp_path / key
    unrelated = tmp_path / 'unrelated'
    unrelated.write_bytes(b'never modify this')
    if unsafe == 'link':
        path.symlink_to(unrelated)
    elif unsafe == 'alias':
        os.link(unrelated, path)
    else:
        path.write_bytes(b'broken')
    before = path.read_bytes()
    if unsafe == 'changed':
        sync = os.fsync
        def race(fd):
            sync(fd)
            path.write_bytes(b'new content')
        monkeypatch.setattr(os, 'fsync', race)
    directory = os.open(tmp_path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        with pytest.raises((HTTPException, OSError)):
            evidence._check_camera_copy(directory, key, content)
    finally:
        os.close(directory)
    assert path.read_bytes() == (b'new content' if unsafe == 'changed' else before)
    assert unrelated.read_bytes() == b'never modify this'
    assert not list(tmp_path.glob('.incoming-*')) and not list(tmp_path.glob('.damaged-*'))
