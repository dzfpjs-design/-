"""Application tasks, drafts, command receipts and incident handoffs."""
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, Row, Scoped


class IndustryTask(Row, Scoped, Base):
    __tablename__ = 'industry_tasks'
    __table_args__ = (
        Index('ix_industry_inbox', 'workspace_id', 'app_id', 'release_id', 'status', 'urgent', 'created_at'),
        CheckConstraint('version >= 1', name='ck_industry_task_version'),
        CheckConstraint("""
            (status = 'pending' AND current_step_id IS NOT NULL AND accepted_by IS NULL
                AND accepted_at IS NULL AND completed_at IS NULL)
            OR (status = 'in_progress' AND current_step_id IS NOT NULL AND accepted_by IS NOT NULL
                AND accepted_at IS NOT NULL AND completed_at IS NULL)
            OR (status = 'completed' AND current_step_id IS NULL AND accepted_by IS NULL
                AND accepted_at IS NULL AND completed_at IS NOT NULL)
        """, name='ck_industry_task_state'),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    created_by: Mapped[str] = mapped_column(ForeignKey('users.id'))
    business_key: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default='')
    urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default='pending')
    version: Mapped[int] = mapped_column(Integer, default=1)
    current_step_id: Mapped[str | None] = mapped_column(String(256))
    accepted_by: Mapped[str | None] = mapped_column(ForeignKey('users.id'))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str] = mapped_column(Text, default='')
    condition_met: Mapped[bool | None] = mapped_column(Boolean)
    attachment_ids: Mapped[list] = mapped_column(JSONB, default=list)
    history: Mapped[list] = mapped_column(JSONB, default=list)


class IndustryTaskRequest(Row, Scoped, Base):
    __tablename__ = 'industry_task_requests'
    __table_args__ = (
        UniqueConstraint('workspace_id', 'app_id', 'request_id', name='uq_industry_task_command'),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    request_id: Mapped[str] = mapped_column(String(36))
    request_hash: Mapped[str] = mapped_column(String(64))


class IndustryIncident(Row, Scoped, Base):
    """People's reports and handoff notices, separate from signed workflow history."""
    __tablename__ = 'industry_incidents'
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    reports: Mapped[list] = mapped_column(JSONB, default=list)
    escalations: Mapped[dict] = mapped_column(JSONB, default=dict)


class IndustryObjectRecord(Row, Scoped, Base):
    """An explicit dossier link with an append-only series of signed findings."""
    __tablename__ = 'industry_object_records'
    __table_args__ = (Index('ix_industry_dossier', 'workspace_id', 'app_id', 'root_id'),)
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    root_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    origin_id: Mapped[str | None] = mapped_column(ForeignKey('industry_tasks.id'))
    revisions: Mapped[list] = mapped_column(JSONB, default=list)


class FireDispatchGroup(Row, Scoped, Base):
    """One explicit two-task assignment. The original alarm/task bindings never move."""
    __tablename__ = 'industry_fire_dispatch_groups'
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'), index=True)
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    primary_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    secondary_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'), unique=True)
    comparison_id: Mapped[str] = mapped_column(ForeignKey('audit_events.id'))
    cross_camera: Mapped[bool] = mapped_column(Boolean)
    seconds: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint('primary_id <> secondary_id', name='ck_fire_dispatch_different_tasks'),)
