"""First-run setup must preserve operator state and refuse unsafe viewer roles."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import bcrypt
import pytest
from aberration_core import bootstrap_demo as setup
from off_key_core.auth.demo import DEMO_VIEWER_ROLE
from off_key_core.demo.catalogue import FeedSelection
from off_key_domain.errors import ConflictError

PASSWORD = "demo-only-test-password-01234567890123456789"


@pytest.fixture
def membership(monkeypatch):
    session = Mock(
        get=AsyncMock(return_value=SimpleNamespace(permissions=["use_dojo"])),
        scalar=AsyncMock(return_value=None),
        commit=AsyncMock(),
    )
    members = Mock(
        _lock_membership=AsyncMock(), _manager_count=AsyncMock(return_value=1)
    )
    monkeypatch.setattr(setup, "MemberService", lambda _: members)
    return session, members


@pytest.mark.parametrize(
    "role,active,verified",
    [
        ("admin", True, True),
        (DEMO_VIEWER_ROLE, False, True),
        (DEMO_VIEWER_ROLE, True, False),
    ],
)
async def test_existing_accounts_are_not_repurposed_or_reenabled(
    membership, role, active, verified
):
    session, _ = membership
    user = SimpleNamespace(role=role, is_active=active, is_verified=verified)
    session.scalar.return_value = user
    with pytest.raises(ConflictError):
        await setup.ensure_viewer(session, "viewer@example.com", PASSWORD)
    assert vars(user) == dict(role=role, is_active=active, is_verified=verified)
    session.commit.assert_not_awaited()
    session.add.assert_not_called()


async def test_admin_setup_and_exact_viewer_permissions_are_required(membership):
    session, members = membership
    members._manager_count.return_value = 0
    with pytest.raises(ConflictError, match="administrator invitation"):
        await setup.ensure_viewer(session, "viewer@example.com", PASSWORD)
    members._manager_count.return_value = 1
    session.get.return_value.permissions.append("manage_sources")
    with pytest.raises(ConflictError, match="role was changed"):
        await setup.ensure_viewer(session, "viewer@example.com", PASSWORD)
    session.commit.assert_not_awaited()


async def test_rotation_revokes_old_tokens_without_changing_the_member(membership):
    session, _ = membership
    user = SimpleNamespace(
        role=DEMO_VIEWER_ROLE,
        is_active=True,
        is_verified=True,
        hashed_password=bcrypt.hashpw(
            b"old-password", bcrypt.gensalt(rounds=4)
        ).decode(),
        session_version=3,
    )
    session.scalar.return_value = user
    await setup.ensure_viewer(session, "viewer@example.com", PASSWORD)
    assert user.session_version == 4
    assert bcrypt.checkpw(PASSWORD.encode(), user.hashed_password.encode())
    assert user.role == DEMO_VIEWER_ROLE
    await setup.ensure_viewer(session, "viewer@example.com", PASSWORD)
    assert user.session_version == 4


async def test_saved_catalogue_and_recording_policy_survive_reinitialization(
    monkeypatch,
):
    service = Mock(
        read=AsyncMock(return_value=SimpleNamespace(storage_origin="saved")),
        save=AsyncMock(),
        apply_collection=AsyncMock(),
    )
    monkeypatch.setattr(setup, "SystemService", lambda _: service)
    assert await setup.seed_catalogue(Mock(), FeedSelection()) == {"status": "kept"}
    service.save.assert_not_awaited()
    service.apply_collection.assert_not_awaited()


async def test_initial_catalogue_records_exactly_the_selected_readings(monkeypatch):
    service = Mock(
        read=AsyncMock(return_value=SimpleNamespace(storage_origin="empty")),
        save=AsyncMock(
            return_value=SimpleNamespace(
                revision=1, runtime=SimpleNamespace(collection_revision=0)
            )
        ),
        apply_collection=AsyncMock(),
    )
    monkeypatch.setattr(setup, "SystemService", lambda _: service)
    assert await setup.seed_catalogue(Mock(), FeedSelection()) == {
        "status": "loaded",
        "readings": 8,
    }
    document = service.save.call_args.args[0].document
    request = service.apply_collection.call_args.args[0]
    assert set(request.stream_ids) == {reading.id for reading in document.streams}
    assert request.policy.mode == "sample" and request.policy.interval_seconds == 5


def dojo(monkeypatch, *, dataset_id):
    scalars_side = [dataset_id, 1] if dataset_id is None else [dataset_id]
    session = Mock(scalar=AsyncMock(side_effect=scalars_side))
    datasets = Mock(
        import_values=AsyncMock(
            return_value=SimpleNamespace(id="d1", series=[SimpleNamespace(id="ser1")])
        )
    )
    monkeypatch.setattr(setup, "DojoDatasets", lambda _: datasets)
    return session, datasets


async def test_the_dojo_gets_a_sample_telemetry_dataset(monkeypatch):
    session, datasets = dojo(monkeypatch, dataset_id=None)
    assert await setup.seed_dojo(session) == "dataset loaded"
    args = datasets.import_values.await_args.args
    kwargs = datasets.import_values.await_args.kwargs
    assert args[0] == setup.DEMO_DATASET
    assert args[2] == "csv"
    assert len(args[4]["value"]) == setup.DEMO_POINTS
    assert kwargs["created_by"] == 1
    assert len(kwargs["labels"]) == 1


async def test_a_seeded_dojo_dataset_is_kept(monkeypatch):
    session, datasets = dojo(monkeypatch, dataset_id="d0")
    assert await setup.seed_dojo(session) == "kept"
    datasets.import_values.assert_not_awaited()
