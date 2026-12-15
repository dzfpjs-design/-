"""Private photo storage for a single task and step of a test application."""
from sqlalchemy import ForeignKey, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Row, Scoped


class IndustryPhoto(Row, Scoped, Base):
    __tablename__ = 'industry_photos'
    __table_args__ = (UniqueConstraint('task_id', 'step_id', 'actor_id', 'sha256'),)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    step_id: Mapped[str] = mapped_column(String(256))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    sha256: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
