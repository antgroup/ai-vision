"""Commit fencing for AgentLens writers admitted before a source read."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentlens.domain.errors import Conflict
from agentlens.infra.ob.models import TraceDeletionActivityModel

_writers: ContextVar[tuple[tuple[str, str], ...]] = ContextVar("native_trace_writers", default=())


@contextmanager
def bind_trace_writer(space: str, writer: str) -> Iterator[None]:
    token = _writers.set((*_writers.get(), (space, writer)))
    try:
        yield
    finally:
        _writers.reset(token)


def database_now(session: Session) -> datetime:
    now = session.scalar(select(func.current_timestamp()))
    if not isinstance(now, datetime):
        raise RuntimeError("could not establish native Trace writer clock")
    return now


def require_current_trace_writers(session: Session) -> None:
    """Lock the existing authorities until this publication commits or rolls back."""
    writers = _writers.get()
    if not writers:
        return
    for space, writer in sorted(writers):
        row = session.get(
            TraceDeletionActivityModel,
            (space, writer),
            with_for_update=True,
            populate_existing=True,
        )
        if (
            row is None
            or row.phase != "writer"
            or row.lease_until is None
            or row.lease_until <= database_now(session)
        ):
            raise Conflict("source_writer_revoked")
