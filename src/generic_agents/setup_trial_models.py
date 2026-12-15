"""Human walkthroughs are deliberately separate from task, release and job tables."""
from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Payload, Row, Scoped


class CandidateTrial(Row, Scoped, Payload, Base):
    __tablename__ = 'setup_candidate_trials'
    __table_args__ = (
        UniqueConstraint('workspace_id', 'actor_id', 'candidate_key', 'basis_hash',
                         name='uq_candidate_trial_owner_basis'),
        CheckConstraint('version >= 1', name='ck_candidate_trial_version'),
    )
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    candidate_key: Mapped[str] = mapped_column(String(40))
    basis_hash: Mapped[str] = mapped_column(String(64))
