from fastapi import APIRouter, Depends
from off_key_core.auth.permissions import Permission

from ..access import current_caller, writes_require
from ..demo import router as demo_router
from . import (
    agents,
    alarms,
    auth,
    catalogue,
    components,
    conversations,
    devices,
    dojo,
    evidence,
    favorites,
    ingest,
    ingest_tokens,
    members,
    monitors,
    pipelines,
    roles,
    source_credentials,
)

router = APIRouter()
router.include_router(demo_router, prefix="/demo", tags=["demo"])

router.include_router(auth.router, prefix="/auth", tags=["auth"])
# Scoped ingest tokens authenticate push writes only; member JWTs and agent keys
# are refused here.
router.include_router(ingest.router, prefix="/ingest", tags=["ingest"])
# A key passes here only on a route that opens itself to keys.
protected = APIRouter(dependencies=[Depends(current_caller)])

protected.include_router(devices.router, prefix="/devices", tags=["devices"])
protected.include_router(devices.readings_router, prefix="/readings", tags=["devices"])
manage_monitors = writes_require(Permission.manage_monitors)
protected.include_router(
    monitors.router,
    prefix="/monitors",
    tags=["monitors"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    pipelines.router,
    prefix="/pipelines",
    tags=["pipelines"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    pipelines.components_router, prefix="/pipeline-components", tags=["pipelines"]
)
protected.include_router(
    pipelines.blocks_router,
    prefix="/pipeline-blocks",
    tags=["pipelines"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    pipelines.proposals_router,
    prefix="/pipeline-proposals",
    tags=["pipelines"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    conversations.router, prefix="/conversations", tags=["conversations"]
)
protected.include_router(components.router, prefix="/components", tags=["components"])
protected.include_router(
    components.policy_router, prefix="/component-policy", tags=["components"]
)
protected.include_router(
    pipelines.forecast_models_router,
    prefix="/forecast-models",
    tags=["pipelines"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    pipelines.activations_router,
    prefix="/pipeline-activations",
    tags=["pipelines"],
    dependencies=[Depends(manage_monitors)],
)
protected.include_router(
    monitors.detectors_router, prefix="/detectors", tags=["detectors"]
)
protected.include_router(evidence.router, prefix="/evidence", tags=["evidence"])
protected.include_router(favorites.router, prefix="/favorites", tags=["favorites"])
protected.include_router(
    alarms.router,
    prefix="/alarms",
    tags=["alarms"],
    dependencies=[Depends(writes_require(Permission.manage_alarms))],
)
protected.include_router(alarms.query_router, prefix="/alarms", tags=["alarms"])
protected.include_router(catalogue.router, prefix="/catalogue", tags=["catalogue"])
protected.include_router(
    catalogue.brokers_router, prefix="/brokers", tags=["catalogue"]
)
protected.include_router(
    source_credentials.router, prefix="/source-credentials", tags=["catalogue"]
)
protected.include_router(ingest_tokens.router, prefix="/sources", tags=["catalogue"])
protected.include_router(
    catalogue.recording_router, prefix="/recording", tags=["recording"]
)
protected.include_router(
    catalogue.storage_router, prefix="/storage", tags=["recording"]
)
protected.include_router(catalogue.live_router, prefix="/live", tags=["live"])

protected.include_router(members.me_router, prefix="/me", tags=["members"])
protected.include_router(members.router, prefix="/members", tags=["members"])
protected.include_router(
    members.invitations_router, prefix="/invitations", tags=["members"]
)
protected.include_router(roles.router, tags=["roles"])
protected.include_router(agents.router, prefix="/agents", tags=["agents"])
protected.include_router(dojo.router, prefix="/dojo", tags=["dojo"])
router.include_router(protected)
