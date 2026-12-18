"""One PostgreSQL session lock per optional dedicated camera process."""
from contextlib import contextmanager
import secrets

from sqlalchemy import text

from .db import engine


_GROUP = 734106092


@contextmanager
def lifetime():
    # Detach so returning a connection to the pool can never keep a dead
    # reader alive. A fresh reader always gets a fresh random identifier.
    identity = secrets.randbelow(2**31-1)+1
    with engine().connect() as connection:
        connection.detach()
        if not connection.scalar(text('SELECT pg_try_advisory_lock(:group, :reader)'),
                                 {'group':_GROUP,'reader':identity}):
            raise RuntimeError('reader ID busy')
        connection.commit()
        yield identity


def live_readers(db):
    return set(db.scalars(text("""SELECT objid::bigint FROM pg_locks
        WHERE locktype='advisory' AND granted AND classid=:group AND objsubid=2
          AND database=(SELECT oid FROM pg_database WHERE datname=current_database())"""),
        {'group':_GROUP}))
