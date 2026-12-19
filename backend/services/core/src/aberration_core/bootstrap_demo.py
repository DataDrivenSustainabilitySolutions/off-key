"""Initialize an isolated demo once, after its administrator accepts the invitation.

Uses the normal catalogue/recording services. Later runs keep all admin edits,
including disabled readings. The viewer account has a dedicated restricted role.
The Dojo gets a small synthetic telemetry dataset with one labelled fault and a
run of each starter design on it, for show; what is there already is kept.
"""

import asyncio
import json
import math
import os
import random
from datetime import UTC, datetime, timedelta

from off_key_core.auth.demo import DEMO_VIEWER_PERMISSIONS, DEMO_VIEWER_ROLE
from off_key_core.auth.permissions import ADMIN_ROLE
from off_key_core.config.env import load_env
from off_key_core.db.base import get_async_engine, get_async_session_local
from off_key_core.db.models import DojoDataset, DojoRun, DojoSeries, MemberRole, User
from off_key_core.demo.catalogue import FeedSelection, catalogue
from off_key_core.demo.settings import DemoSettings
from off_key_core.models.pipeline_catalog import pipeline_catalog
from off_key_core.schemas.dojo import RunCreate
from off_key_core.schemas.members import validate_new_password
from off_key_core.schemas.system import SystemChange
from off_key_core.schemas.system_collection import SystemCollectionChange
from off_key_core.schemas.user import normalize_email
from off_key_domain.errors import ConflictError
from off_key_domain.services.accounts.members import MemberService, _hash_password
from off_key_domain.services.catalogue.system import SystemService
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_domain.services.dojo.runs import DojoRuns
from sqlalchemy import select

DEMO_DATASET = "Pump power sample"
DEMO_RUNS = ("static_baseline", "adaptive_stream")
# Ten hours at 10 s intervals: clears the 1,560-observation starter warm-up
# before the labelled fault at observations 2,400..2,580.
DEMO_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
DEMO_POINTS = 3_600
DEMO_STEP = timedelta(seconds=10)
DEMO_FAULT_START = 2_400
DEMO_FAULT_END = 2_580


async def ensure_viewer(session, email: str, password: str) -> None:
    email = normalize_email(email)
    validate_new_password(password)
    if len(password.encode()) < 32:
        raise ValueError("Use a dedicated random demo password of at least 32 bytes")
    members = MemberService(session)
    await members._lock_membership()
    if not await members._manager_count():
        raise ConflictError(
            "Accept the administrator invitation before initializing the demo"
        )
    role = await session.get(MemberRole, DEMO_VIEWER_ROLE)
    if role is not None and set(role.permissions) != DEMO_VIEWER_PERMISSIONS:
        raise ConflictError(
            "The demo viewer role was changed; review it before continuing"
        )
    if role is None:
        role = MemberRole(
            id=DEMO_VIEWER_ROLE,
            name="Public demo viewer",
            permissions=sorted(DEMO_VIEWER_PERMISSIONS),
        )
        session.add(role)
    user = await session.scalar(select(User).where(User.email == email))
    if user is not None and user.role != DEMO_VIEWER_ROLE:
        raise ConflictError("The viewer email belongs to another account")
    if user is None:
        user = User(
            email=email,
            hashed_password=_hash_password(password),
            is_active=True,
            is_verified=True,
            session_version=0,
        )
        user.member_role = role
        session.add(user)
    else:
        # Explicit operator initialization can rotate this server-only credential.
        # It never silently re-enables an account an administrator disabled.
        if not user.is_active or not user.is_verified:
            raise ConflictError(
                "The demo viewer was disabled; review it in member management"
            )
        import bcrypt

        if not bcrypt.checkpw(password.encode(), user.hashed_password.encode()):
            user.hashed_password = _hash_password(password)
            user.session_version += 1
    await session.commit()


async def seed_catalogue(session, selection: FeedSelection) -> dict:
    system = SystemService(session)
    if (await system.read()).storage_origin != "empty":
        return {"status": "kept"}
    document = catalogue(selection)
    saved = await system.save(
        SystemChange(expected_revision=0, document=document), actor="demo setup"
    )
    await system.apply_collection(
        SystemCollectionChange(
            expected_revision=saved.revision,
            expected_collection_revision=saved.runtime.collection_revision,
            stream_ids=[stream.id for stream in document.streams],
            policy=document.default_policy,
        ),
        actor="demo setup",
    )
    return {"status": "loaded", "readings": len(document.streams)}


def demo_telemetry() -> tuple[list[tuple[datetime, float]], tuple[datetime, datetime]]:
    """Deterministic pump-power series with one labelled bearing-drag surge."""
    rng = random.Random(42)
    points: list[tuple[datetime, float]] = []
    for index in range(DEMO_POINTS):
        stamp = DEMO_EPOCH + index * DEMO_STEP
        cycle = 0.8 * math.sin(2 * math.pi * index / 360)
        value = 42.0 + cycle + rng.gauss(0.0, 0.25)
        if DEMO_FAULT_START <= index <= DEMO_FAULT_END:
            progress = (index - DEMO_FAULT_START) / max(
                DEMO_FAULT_END - DEMO_FAULT_START, 1
            )
            value += 3.5 + 2.0 * progress
        points.append((stamp, round(value, 4)))
    label = (
        DEMO_EPOCH + DEMO_FAULT_START * DEMO_STEP,
        DEMO_EPOCH + DEMO_FAULT_END * DEMO_STEP,
    )
    return points, label


async def seed_dojo(session) -> str:
    """A sample telemetry dataset and a run of each starter on it, unless they exist."""
    dataset_id = await session.scalar(
        select(DojoDataset.id).where(DojoDataset.name == DEMO_DATASET).limit(1)
    )
    admin = await session.scalar(
        select(User.id).where(User.role == ADMIN_ROLE).order_by(User.id).limit(1)
    )
    if dataset_id is None:
        points, label = demo_telemetry()
        dataset = await DojoDatasets(session).import_values(
            DEMO_DATASET,
            "Ten hours of simulated pump power at 10 s intervals, with one "
            "labelled bearing-drag surge after warm-up.",
            "csv",
            {"filename": "demo-pump-power.csv", "seeded_by": "demo"},
            {"value": points},
            created_by=admin,
            labels=[label],
            label_note="Simulated bearing-drag surge",
        )
        dataset_id = dataset.id
        series_id = dataset.series[0].id
    else:
        series_id = await session.scalar(
            select(DojoSeries.id)
            .where(DojoSeries.dataset_id == dataset_id)
            .order_by(DojoSeries.position)
            .limit(1)
        )
        if series_id is None:
            return "kept"
    ran = set(
        (
            await session.scalars(
                select(DojoRun.name).where(DojoRun.dataset_id == dataset_id)
            )
        ).all()
    )
    templates = {item.id: item for item in pipeline_catalog().templates}
    runs = DojoRuns(session)
    made = 0
    for template_id in DEMO_RUNS:
        template = templates[template_id]
        if template.name in ran:
            continue
        await runs.create(
            RunCreate(
                dataset_id=dataset_id,
                name=template.name,
                definition=template.definition,
                bindings={"value": series_id},
            ),
            created_by=admin,
        )
        made += 1
    return f"{made} {'run' if made == 1 else 'runs'} started" if made else "kept"


async def main() -> None:
    load_env()
    settings = DemoSettings()
    if (
        not settings.DEMO_MODE
        or not settings.DEMO_VIEWER_EMAIL
        or not settings.DEMO_VIEWER_PASSWORD
    ):
        raise RuntimeError(
            "Demo initialization requires DEMO_MODE=true on an isolated deployment"
        )
    selection = FeedSelection.model_validate_json(
        os.environ.get("DEMO_FEEDS_JSON") or "{}"
    )
    try:
        async with get_async_session_local()() as session:
            await ensure_viewer(
                session,
                str(settings.DEMO_VIEWER_EMAIL),
                settings.DEMO_VIEWER_PASSWORD.get_secret_value(),
            )
            result = await seed_catalogue(session, selection)
            await session.commit()
        async with get_async_session_local()() as session:
            try:
                result["dojo"] = await seed_dojo(session)
            except Exception as exc:
                await session.rollback()
                result["dojo"] = f"not seeded: {type(exc).__name__}: {exc}"[:300]
        print(json.dumps(result))
    finally:
        await get_async_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
