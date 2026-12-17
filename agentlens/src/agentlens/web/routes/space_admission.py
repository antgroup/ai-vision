"""AgentLens-side Space admission controls for Archive."""

from fastapi import APIRouter

from agentlens.service.space_admission import (
    read_space_work,
    seal_space,
    unseal_space,
)
from agentlens.web.deps import SessionDep

router = APIRouter(prefix="/api/v1/space-admission", tags=["space-admission"])


@router.get("/{space_uuid}/work")
def work(space_uuid: str, session: SessionDep) -> dict:
    return read_space_work(session, space_uuid)


@router.post("/{space_uuid}/seal")
def seal(space_uuid: str, session: SessionDep) -> dict:
    return seal_space(session, space_uuid)


@router.post("/{space_uuid}/unseal")
def unseal(space_uuid: str, session: SessionDep) -> dict:
    unseal_space(session, space_uuid)
    return {"sealed": False}
