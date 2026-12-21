import json

from cryptography.fernet import InvalidToken
from django.views.decorators.debug import sensitive_variables

from apps.core.models import DataSource
from apps.core.services.agent_installation import active_ingest_agents
from apps.core.services.credential_service import decrypt_secret, encrypt_secret


class JobCredentialsError(Exception):
    pass


@sensitive_variables("credentials")
def encrypt_job_credentials(credentials: dict) -> str:
    try:
        return encrypt_secret(json.dumps(credentials, allow_nan=False))
    except (TypeError, ValueError):
        raise JobCredentialsError("source_credentials_invalid") from None


@sensitive_variables("ciphertext", "credentials")
def decrypt_job_credentials(ciphertext: str) -> dict:
    if not ciphertext:
        raise JobCredentialsError("source_credentials_erased")
    try:
        credentials = json.loads(decrypt_secret(ciphertext))
    except (InvalidToken, ValueError):
        raise JobCredentialsError("source_credentials_unavailable") from None
    if not isinstance(credentials, dict) or not credentials:
        raise JobCredentialsError("source_credentials_invalid")
    return credentials


def erase_job_credentials(job):
    job.credentials_ciphertext = ""
    job.save(update_fields=["credentials_ciphertext", "gmt_modified"])


def scoped_import_agents(space, user):
    agents = active_ingest_agents(space)
    if space.type != 2 and user is not None:
        agents = agents.filter(observation_subject_binding__user_id=user.pk)
    return agents


def source_datasources(agents, source_types):
    return DataSource.objects.filter(
        datasource_type="traces",
        source_system__in=source_types,
        enabled=1,
        gmt_deleted__isnull=True,
        agent_type__status=1,
        agent_type__gmt_deleted__isnull=True,
        agent_type_id__in=agents.order_by().values("agent_type_id"),
    ).order_by("-is_default", "pk")


def resolve_source_datasource(space, source_type, datasource_id=None, *, user=None):
    """Select an enabled source attached to this Space through an active Agent."""
    candidates = source_datasources(scoped_import_agents(space, user), (source_type,))
    if datasource_id is not None:
        candidates = candidates.filter(pk=datasource_id)
    matches = list(candidates[:2])
    if not matches:
        raise JobCredentialsError("source_datasource_unavailable")
    if len(matches) > 1 and matches[0].is_default == matches[1].is_default:
        raise JobCredentialsError("source_datasource_selection_required")
    return matches[0]
