"""Dojo labels, event metrics and the test report: labels as events, alarms
scored against them, and what each caller may see of them."""

import asyncio
import math
import random
import tracemalloc
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from off_key_core.db.locks import DOJO_METRICS_LOCK
from off_key_core.db.models import (
    Agent,
    DojoDataset,
    DojoLabel,
    DojoRun,
    DojoRunResult,
    User,
)
from off_key_core.models.pipeline_calibration import CALIBRATORS
from off_key_core.schemas.dojo import (
    MAX_COMPARED_RUNS,
    ComparisonQuery,
    CsvImportQuery,
    LabelChange,
    LabelCreate,
    RunResultsQuery,
    ScoreFollows,
)
from off_key_domain.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from off_key_domain.services.dojo import labels as labels_module
from off_key_domain.services.dojo import metrics as metrics_module
from off_key_domain.services.dojo import score_metrics as score_module
from off_key_domain.services.dojo.datasets import DojoDatasets
from off_key_domain.services.dojo.labels import DojoLabels
from off_key_domain.services.dojo.metrics import (
    Alarm,
    DojoMetrics,
    Interval,
    evaluate,
)
from off_key_domain.services.dojo.report import DojoReports
from off_key_domain.services.dojo.runs import DojoRuns
from pydantic import ValidationError as SchemaError
from sqlalchemy import func, select, text

from tests.support.dojo import create_dojo_tables
from tests.support.dojo_studies import agent_named
from tests.support.env import set_auth_env
from tests.support.gateway import gateway_app
from tests.support.http import asgi_client
from tests.support.membership import bootstrap
from tests.support.tokens import access_token

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def alarms(*minutes: float) -> list[Alarm]:
    """Alarm rows at whole minutes; consecutive minutes continue one alarm."""
    return [
        Alarm(at(minute), onset=index == 0 or minutes[index - 1] != minute - 1)
        for index, minute in enumerate(minutes)
    ]


# --- evaluation ---------------------------------------------------------------


def test_a_label_is_detected_by_its_first_alarm_and_missed_without_one():
    labels = [Interval("a", at(10), at(20)), Interval("b", at(40), at(50))]
    result = evaluate(labels, alarms(14, 15, 16), at(0), at(100))
    assert [(item.outcome, item.delay_seconds) for item in result.labels] == [
        ("detected", 240.0),
        ("missed", None),
    ]
    assert result.labels[0].first_alarm_at == at(14)
    assert (result.labels_scored, result.labels_detected) == (2, 1)
    assert (result.false_alarms, result.evaluated_seconds) == (0, 80 * 60.0)


def test_label_ends_count_as_inside():
    labels = [Interval("a", at(10), at(20)), Interval("b", at(20), at(30))]
    result = evaluate(labels, alarms(10) + alarms(30), at(0), at(60))
    assert [item.delay_seconds for item in result.labels] == [0.0, 600.0]
    assert result.false_alarms == 0


def test_false_alarms_count_onsets_outside_labels_once():
    labels = [Interval("a", at(10), at(20))]
    # Two alarms outside (one held for three results), one alarm that starts
    # in the label and outlasts it, which is not a false alarm.
    result = evaluate(labels, alarms(2, 3, 4, 7, 19, 20, 21, 22), at(0), at(60))
    assert result.false_alarms == 2
    assert result.labels[0].first_alarm_at == at(19)


def test_an_alarm_held_into_a_label_detects_it():
    labels = [Interval("a", at(10), at(20))]
    result = evaluate(labels, alarms(8, 9, 10, 11), at(0), at(60))
    assert result.labels[0].outcome == "detected"
    assert result.labels[0].delay_seconds == 0.0
    assert result.false_alarms == 1


def test_labels_without_scores_are_unscored_and_leave_the_rate_out():
    labels = [
        Interval("learning", at(0), at(5)),
        Interval("scored", at(30), at(40)),
        Interval("after", at(200), at(210)),
    ]
    result = evaluate(labels, [], at(10), at(100))
    assert [item.outcome for item in result.labels] == [
        "unscored",
        "missed",
        "unscored",
    ]
    assert result.labels_scored == 1
    assert result.evaluated_seconds == (90 - 10) * 60.0


def test_a_run_without_scores_evaluates_nothing():
    result = evaluate([Interval("a", at(0), at(5))], [], None, None)
    assert result.labels[0].outcome == "unscored"
    assert (result.labels_scored, result.evaluated_seconds) == (0, 0.0)


# --- labels and metrics in the database ---------------------------------------


@pytest_asyncio.fixture
async def sessions(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, factory = member_database
    async with engine.begin() as connection:
        await connection.run_sync(create_dojo_tables)
    return engine, factory


async def dataset(factory, minutes=120):
    creator = await bootstrap(factory)
    rows = "\n".join(f"{at(i).isoformat()},{i % 7}" for i in range(minutes))
    async with factory() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,u\n{rows}\n".encode(),
            CsvImportQuery(name="Trips"),
            created_by=creator,
        )
    return creator, view


async def finished_run(
    factory,
    view,
    *,
    alarm_minutes,
    name="",
    status="succeeded",
    comparison=None,
    method_minutes=(),
    withheld_minutes=(),
    learning=None,
):
    """A run as the worker leaves it: learning for 10 minutes, then scoring.

    `method_minutes` are the minutes on which each compared method alarmed.
    """
    run_id = f"run-{name or 'x'}"
    async with factory() as session:
        session.add(
            DojoRun(
                id=run_id,
                dataset_id=view.id,
                name=name,
                status=status,
                config={
                    "execution": {
                        "definition": {
                            "nodes": [{"component": "policy.martingale"}],
                            **(
                                {"settings": {"learning": learning}} if learning else {}
                            ),
                        }
                    },
                    **({"calibration_comparison": comparison} if comparison else {}),
                },
                cancel_requested=False,
                points_total=120,
                points_read=120,
                result_count=120,
                alarm_count=len(alarm_minutes),
                stats={},
            )
        )
        session.add_all(
            DojoRunResult(
                run_id=run_id,
                sequence=minute + 1,
                timestamp=at(minute),
                phase="collecting" if minute < 10 else "ready",
                score=None if minute < 10 else 0.5,
                threshold=None,
                alarm=minute in alarm_minutes,
                withheld=minute in withheld_minutes,
                method_alarms=(
                    sum(
                        1 << position
                        for position, minutes in enumerate(method_minutes)
                        if minute in minutes
                    )
                    if comparison and minute >= 10
                    else None
                ),
            )
            for minute in range(120)
        )
        await session.commit()
    return run_id


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_maximum_run_metrics_keep_python_memory_bounded(sessions):
    _, factory = sessions
    _, view = await dataset(factory)
    methods = ["fixed_split", *[method for method in CALIBRATORS if method != "aci"]]
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes=set(),
        comparison={"own": "aci", "methods": methods, "alpha": 0.05, "consecutive": 1},
    )
    size = 5_000_000
    label_count = labels_module.MAX_DATASET_LABELS
    label_seconds = size // label_count
    async with factory() as session:
        await session.execute(
            text("DELETE FROM dojo_run_results WHERE run_id = :id"), {"id": run_id}
        )
        await session.execute(
            text("""
                INSERT INTO dojo_run_results
                    (run_id, sequence, timestamp, phase, score, alarm, method_alarms)
                SELECT :id, n, CAST(:start AS timestamptz)
                    + (n - 1) * interval '1 second',
                    'ready', 1.0, true, :mask
                FROM generate_series(1, :size) n
            """),
            {"id": run_id, "start": T0, "size": size, "mask": (1 << len(methods)) - 1},
        )
        run = await session.get(DojoRun, run_id)
        run.points_total = run.points_read = run.result_count = run.alarm_count = size
        session.add_all(
            DojoLabel(
                id=f"label-{index}",
                dataset_id=view.id,
                start_at=T0 + timedelta(seconds=index * label_seconds),
                end_at=T0 + timedelta(seconds=(index + 1) * label_seconds),
                note="",
            )
            for index in range(label_count)
        )
        await session.commit()
    tracemalloc.start()
    try:
        async with factory() as session:
            service = DojoMetrics(session)
            result = await service.run(run_id)
            compared = await service.calibration(run_id)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.labels_detected == result.labels_scored == label_count
    assert result.false_alarms == 0
    assert result.max_delay_seconds == 0
    assert result.alarm_count == size
    assert peak < 64 * 1024 * 1024

    assert compared.results == size
    assert len(compared.methods) == len(methods) + 1
    assert all(
        method.alarm_count == size
        and method.labels_detected == label_count
        and method.false_alarms == 0
        for method in compared.methods
    )


def label(start, end, note=""):
    return LabelCreate(start_at=at(start), end_at=at(end), note=note)


@pytest.mark.asyncio
async def test_labels_are_kept_in_order_and_may_touch_but_not_overlap(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    async with factory() as session:
        service = DojoLabels(session)
        late = await service.create(
            view.id, label(60, 70, " pump "), created_by=creator
        )
        early = await service.create(view.id, label(20, 30), created_by=creator)
        await service.create(view.id, label(30, 40), created_by=creator)
        with pytest.raises(ConflictError, match="may not overlap"):
            await service.create(view.id, label(25, 35), created_by=creator)
        with pytest.raises(ConflictError, match="may not overlap"):
            await service.change(view.id, early.id, LabelChange(end_at=at(65)))
        moved = await service.change(
            view.id, late.id, LabelChange(start_at=at(50), note="valve")
        )
        with pytest.raises(ValidationError, match="end_at must be after"):
            await service.change(view.id, late.id, LabelChange(end_at=at(45)))
        listed = await service.list(view.id)
    assert late.note == "pump" and late.created_by == creator
    assert (moved.start_at, moved.end_at, moved.note) == (at(50), at(70), "valve")
    assert [item.start_at for item in listed.items] == [at(20), at(30), at(50)]


@pytest.mark.asyncio
async def test_labels_must_touch_the_dataset_and_have_a_valid_interval(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    async with factory() as session:
        service = DojoLabels(session)
        with pytest.raises(ValidationError, match="outside the dataset"):
            await service.create(view.id, label(500, 510), created_by=creator)
        with pytest.raises(NotFoundError, match="Dataset not found"):
            await service.create("missing", label(1, 2), created_by=creator)
        with pytest.raises(NotFoundError, match="Label not found"):
            await service.remove(view.id, "missing")
    with pytest.raises(SchemaError, match="end_at must be after"):
        label(10, 10)
    with pytest.raises(SchemaError, match="time zone"):
        LabelCreate(start_at=datetime(2024, 1, 1), end_at=at(10))


@pytest.mark.asyncio
async def test_a_dataset_holds_a_bounded_number_of_labels(sessions, monkeypatch):
    _, factory = sessions
    creator, view = await dataset(factory)
    monkeypatch.setattr(labels_module, "MAX_DATASET_LABELS", 1)
    async with factory() as session:
        service = DojoLabels(session)
        await service.create(view.id, label(1, 2), created_by=creator)
        with pytest.raises(ConflictError, match="at most 1 labels"):
            await service.create(view.id, label(3, 4), created_by=creator)


@pytest.mark.asyncio
async def test_metrics_score_a_finished_run_against_the_current_labels(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={5, 33, 34, 80, 81})
    async with factory() as session:
        labels = DojoLabels(session)
        problem = await labels.create(view.id, label(30, 40), created_by=creator)
        learning = await labels.create(view.id, label(0, 8), created_by=creator)
        quiet = await labels.create(view.id, label(100, 110), created_by=creator)
        metrics = await DojoMetrics(session).run(run_id)
        await labels.change(view.id, quiet.id, LabelChange(start_at=at(78)))
        rescored = await DojoMetrics(session).run(run_id)
    assert [(item.label_id, item.outcome) for item in metrics.labels] == [
        (learning.id, "detected"),
        (problem.id, "detected"),
        (quiet.id, "missed"),
    ]
    assert (metrics.scored_from, metrics.scored_to) == (at(10), at(119))
    assert (metrics.labels_total, metrics.labels_scored) == (3, 3)
    assert metrics.labels_detected == 2
    assert metrics.median_delay_seconds == 240.0
    assert metrics.max_delay_seconds == 300.0
    assert metrics.alarm_count == 5
    # The alarm at minute 80 is the only onset outside every label; scored
    # time outside labels is 109 minutes less the 10 inside 30-40 and 100-110.
    assert metrics.false_alarms == 1
    assert metrics.evaluated_seconds == (109 - 20) * 60.0
    assert metrics.false_alarms_per_day == pytest.approx(86_400 / (89 * 60))
    assert metrics.strategy == "static_baseline"
    # Moving a label re-scores the run: the alarm at 80 now detects it.
    assert rescored.false_alarms == 0 and rescored.labels_detected == 3


@pytest.mark.asyncio
async def test_alarms_are_split_before_inside_after_and_away_from_labels(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(
        factory, view, alarm_minutes={25, 33, 34, 41, 42, 43, 80, 112}
    )
    async with factory() as session:
        labels = DojoLabels(session)
        await labels.create(view.id, label(30, 40), created_by=creator)
        await labels.create(view.id, label(100, 110), created_by=creator)
        metrics = await DojoMetrics(session).run(run_id)
    # 20-29 lie before 30-40, which holds 11 scored results, and 41-50 after
    # it; 90-99 lie before 100-110 and 111-119 after it, cut by the run's end.
    assert [
        (item.alarm_share_before, item.alarm_share_inside, item.alarm_share_after)
        for item in metrics.labels
    ] == [(1 / 10, 2 / 11, 3 / 10), (0.0, 0.0, 1 / 9)]
    regions = metrics.alarm_regions
    assert regions.before == pytest.approx(1 / 20)
    assert regions.inside == pytest.approx(2 / 22)
    assert regions.after == pytest.approx(4 / 19)
    assert regions.clean == pytest.approx(1 / (110 - 20 - 22 - 19))
    # A design that learns everything reports no learning.
    assert metrics.learning is None


@pytest.mark.asyncio
async def test_the_stretches_around_a_label_end_at_its_neighbours(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={45, 46})
    async with factory() as session:
        labels = DojoLabels(session)
        await labels.create(view.id, label(30, 40), created_by=creator)
        await labels.create(view.id, label(45, 50), created_by=creator)
        metrics = await DojoMetrics(session).run(run_id)
    # 41-44 lie after the first label, so nothing is left before the second.
    assert [
        (item.alarm_share_before, item.alarm_share_inside, item.alarm_share_after)
        for item in metrics.labels
    ] == [(0.0, 0.0, 0.0), (None, 2 / 6, 0.0)]


@pytest.mark.asyncio
async def test_a_learning_policy_reports_what_it_withheld(sessions):
    _, factory = sessions
    _, view = await dataset(factory)
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes=set(),
        withheld_minutes={33, 34, 35, 60, 61},
        learning={"kind": "skip_alarms", "accept_after": 360},
    )
    async with factory() as session:
        metrics = await DojoMetrics(session).run(run_id)
    assert metrics.learning.model_dump() == {
        "withheld": 5,
        "withheld_share": 5 / 110,
        "episodes": 2,
        "median_episode_results": 2.5,
        "longest_episode_results": 3,
    }


@pytest.mark.asyncio
async def test_each_compared_calibration_method_is_scored_like_a_run(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes={33, 34, 80},
        comparison={
            "own": "aci",
            "methods": ["fixed_split", "pid", "nig"],
            "alpha": 0.05,
            "consecutive": 2,
            "failed": {"nig": "ArithmeticError: no boundary"},
        },
        # The fixed split holds one alarm from the label into quiet time and
        # alarms twice more; PID is late in the label and quiet elsewhere; NIG
        # alarmed once in the label before it stopped.
        method_minutes=({39, 40, 41, 60, 61, 90}, {38}, {35}),
    )
    plain = await finished_run(factory, view, alarm_minutes={33}, name="plain")
    async with factory() as session:
        await DojoLabels(session).create(view.id, label(30, 40), created_by=creator)
        await DojoLabels(session).create(view.id, label(0, 8), created_by=creator)
        metrics = DojoMetrics(session)
        comparison = await metrics.calibration(run_id)
        with pytest.raises(ConflictError, match="compared no calibration methods"):
            await metrics.calibration(plain)
        with pytest.raises(NotFoundError, match="Run not found"):
            await metrics.calibration("missing")

    assert (comparison.alpha, comparison.consecutive) == (0.05, 2)
    # The methods judged from minute 10, after the learning label.
    assert (comparison.scored_from, comparison.scored_to) == (at(10), at(119))
    assert (comparison.results, comparison.labels_total) == (110, 2)
    assert comparison.evaluated_seconds == (109 - 10) * 60.0
    own, fixed, pid, nig = comparison.methods
    assert [(item.method, item.name, item.family, item.own) for item in (own, pid)] == [
        ("aci", "ACI", "conformal", True),
        ("pid", "Conformal PID", "conformal", False),
    ]
    assert (fixed.name, fixed.family) == ("Fixed split", "fixed")
    assert (own.alarm_count, own.labels_scored, own.labels_detected) == (3, 1, 1)
    assert (own.median_delay_seconds, own.false_alarms) == (180.0, 1)
    assert own.alarm_share == pytest.approx(3 / 110)
    assert own.false_alarms_per_day == pytest.approx(86_400 / (99 * 60))
    # Held from 39 past the label's end at 40: detected late, and only the
    # onsets at 60 and 90 are false alarms.
    assert (fixed.alarm_count, fixed.labels_detected, fixed.false_alarms) == (6, 1, 2)
    assert fixed.median_delay_seconds == 540.0
    assert (pid.alarm_count, pid.detection_rate, pid.false_alarms) == (1, 1.0, 0)
    assert pid.false_alarms_per_day == 0.0
    # A method that stopped keeps what it found, but has no share or rate:
    # those would be over results it never judged.
    assert nig.failed == "ArithmeticError: no boundary" and own.failed is None
    assert (nig.alarm_count, nig.labels_detected, nig.false_alarms) == (1, 1, 0)
    assert nig.median_delay_seconds == 300.0
    assert (nig.alarm_share, nig.detection_rate, nig.false_alarms_per_day) == (
        None,
        None,
        None,
    )


@pytest.mark.asyncio
async def test_a_comparison_puts_runs_of_one_dataset_side_by_side(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    _, other = await dataset_of(factory, creator)
    eager = await finished_run(factory, view, alarm_minutes={31, 60}, name="eager")
    calm = await finished_run(factory, view, alarm_minutes=set(), name="calm")
    busy = await finished_run(
        factory, view, alarm_minutes=set(), name="busy", status="running"
    )
    foreign = await finished_run(factory, other, alarm_minutes=set(), name="foreign")
    async with factory() as session:
        await DojoLabels(session).create(view.id, label(30, 40), created_by=creator)
        service = DojoMetrics(session)
        comparison = await service.compare(
            view.id, ComparisonQuery(run_ids=[eager, calm])
        )
        with pytest.raises(ValidationError, match="ran on another"):
            await service.compare(view.id, ComparisonQuery(run_ids=[eager, foreign]))
        with pytest.raises(ConflictError, match="is running"):
            await service.compare(view.id, ComparisonQuery(run_ids=[busy]))
        with pytest.raises(NotFoundError, match="Run not found"):
            await service.run("missing")
    assert [item.run_name for item in comparison.runs] == ["eager", "calm"]
    assert [item.detection_rate for item in comparison.runs] == [1.0, 0.0]
    assert [item.false_alarms for item in comparison.runs] == [1, 0]
    assert [item.start_at for item in comparison.labels] == [at(30)]
    with pytest.raises(SchemaError, match="only once"):
        ComparisonQuery(run_ids=[eager, eager])
    ids = [f"r{index}" for index in range(MAX_COMPARED_RUNS)]
    assert ComparisonQuery(run_ids=ids).run_ids == ids
    with pytest.raises(SchemaError, match=f"at most {MAX_COMPARED_RUNS}"):
        ComparisonQuery(run_ids=[*ids, "one more"])


async def dataset_of(factory, creator):
    async with factory() as session:
        view = await DojoDatasets(session).import_csv(
            f"time,u\n{at(0).isoformat()},1\n{at(1).isoformat()},2\n".encode(),
            CsvImportQuery(name="Other"),
            created_by=creator,
        )
    return creator, view


@pytest.mark.asyncio
async def test_results_can_be_read_as_alarms_only(sessions):
    _, factory = sessions
    _, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={12, 40, 41})
    async with factory() as session:
        service = DojoRuns(session)
        first = await service.results(run_id, RunResultsQuery(alarm=True, limit=2))
        rest = await service.results(
            run_id, RunResultsQuery(alarm=True, after=first.next_after)
        )
    assert [item.timestamp for item in first.items + rest.items] == [
        at(12),
        at(40),
        at(41),
    ]
    assert rest.next_after is None


async def test_metrics_cache_avoids_rescanning_and_label_edits_invalidate_it(
    sessions, monkeypatch
):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={20, 21, 22})
    async with factory() as session:
        label_service = DojoLabels(session)
        problem = await label_service.create(view.id, label(20, 25), created_by=creator)
        service = DojoMetrics(session)
        scan = service._scan
        calls = []

        async def counted(*args):
            calls.append(args[0])
            return await scan(*args)

        monkeypatch.setattr(service, "_scan", counted)
        first = await service.run(run_id)
        assert await service.run(run_id) == first
        assert (
            await service.compare(view.id, ComparisonQuery(run_ids=[run_id]))
        ).runs == [first]
        assert len(calls) == 1
        await label_service.change(view.id, problem.id, LabelChange(start_at=at(23)))
        assert (await service.run(run_id)).labels_detected == 0
        assert len(calls) == 2


@pytest.mark.parametrize("endpoint", ["run", "calibration"])
async def test_uncached_metrics_fail_fast_when_another_replica_is_scanning(
    sessions, endpoint
):
    engine, factory = sessions
    _, view = await dataset(factory)
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes=set(),
        comparison={"own": "aci", "methods": ["pid"], "alpha": 0.05, "consecutive": 1},
        method_minutes=(set(),),
    )
    async with engine.begin() as blocker:
        await blocker.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": DOJO_METRICS_LOCK}
        )
        async with factory() as session:
            with pytest.raises(ConflictError, match="retry shortly"):
                await asyncio.wait_for(
                    getattr(DojoMetrics(session), endpoint)(run_id), 1
                )


@pytest.mark.parametrize("endpoint", ["run", "calibration"])
async def test_metrics_deadline_releases_its_database_slot(
    sessions, monkeypatch, endpoint
):
    from off_key_domain.services.dojo import metrics

    engine, factory = sessions
    _, view = await dataset(factory)
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes=set(),
        comparison={"own": "aci", "methods": ["pid"], "alpha": 0.05, "consecutive": 1},
        method_minutes=(set(),),
    )
    monkeypatch.setattr(metrics, "METRICS_TIMEOUT_SECONDS", 0.1)
    async with factory() as session:
        service = DojoMetrics(session)

        async def stuck(*args, **kwargs):
            await asyncio.sleep(60)

        monkeypatch.setattr(service, "_scan", stuck)
        with pytest.raises(ConflictError, match="time limit"):
            await getattr(service, endpoint)(run_id)
    async with engine.begin() as connection:
        assert await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": DOJO_METRICS_LOCK}
        )


@pytest.mark.asyncio
async def test_deleting_a_dataset_removes_its_labels(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    async with factory() as session:
        await DojoLabels(session).create(view.id, label(1, 2), created_by=creator)
        await DojoDatasets(session).remove(view.id)
        remaining = await session.scalar(select(func.count()).select_from(DojoLabel))
    assert remaining == 0


def app(factory):
    return gateway_app(sessions=factory)


@pytest.mark.asyncio
async def test_routes_label_a_dataset_and_compare_runs(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={35})
    async with factory() as session:
        admin = await session.get(User, creator)
    headers = {"Authorization": f"Bearer {access_token(admin)}"}
    base = f"/v1/dojo/datasets/{view.id}"
    async with asgi_client(app(factory)) as client:
        created = await client.post(
            f"{base}/labels",
            json={"start_at": at(30).isoformat(), "end_at": at(40).isoformat()},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        label_id = created.json()["id"]
        changed = await client.patch(
            f"{base}/labels/{label_id}", json={"note": "fault"}, headers=headers
        )
        listed = await client.get(f"{base}/labels", headers=headers)
        metrics = await client.get(f"/v1/dojo/runs/{run_id}/metrics", headers=headers)
        compared = await client.get(
            f"{base}/comparison", params={"run_ids": [run_id]}, headers=headers
        )
        too_many = await client.get(
            f"{base}/comparison",
            params={"run_ids": [f"r{index}" for index in range(MAX_COMPARED_RUNS + 1)]},
            headers=headers,
        )
        overlapping = await client.post(
            f"{base}/labels",
            json={"start_at": at(35).isoformat(), "end_at": at(45).isoformat()},
            headers=headers,
        )
        deleted = await client.delete(f"{base}/labels/{label_id}", headers=headers)
        anonymous = await client.get(f"{base}/labels")
    assert changed.json()["note"] == "fault"
    assert [item["id"] for item in listed.json()["items"]] == [label_id]
    assert metrics.json()["labels"][0]["outcome"] == "detected"
    assert metrics.json()["labels"][0]["delay_seconds"] == 300.0
    assert compared.status_code == 200, compared.text
    assert [item["run_id"] for item in compared.json()["runs"]] == [run_id]
    assert too_many.status_code == 422
    assert overlapping.status_code == 409
    assert deleted.status_code == 204
    assert anonymous.status_code == 401


async def test_calibration_and_run_caches_survive_alternating_reads_and_label_changes(
    sessions, monkeypatch
):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(
        factory,
        view,
        alarm_minutes={20, 21},
        comparison={"own": "aci", "methods": ["pid"], "alpha": 0.05, "consecutive": 1},
        method_minutes=({23, 24},),
    )
    async with factory() as session:
        service = DojoMetrics(session)
        scan = service._scan
        calls = []

        async def counted(*args, **kwargs):
            calls.append(kwargs.get("method_count"))
            return await scan(*args, **kwargs)

        monkeypatch.setattr(service, "_scan", counted)
        first = await service.run(run_id)
        compared = await service.calibration(run_id)
        assert await service.run(run_id) == first
        assert await service.calibration(run_id) == compared
        assert calls == [None, 1]
        labels = DojoLabels(session)
        problem = await labels.create(view.id, label(20, 25), created_by=creator)
        compared = await service.calibration(run_id)
        assert [m.labels_detected for m in compared.methods] == [1, 1]
        first = await service.run(run_id)
        assert first.labels_detected == 1
        await labels.change(view.id, problem.id, LabelChange(note="clarified"))
        assert await service.calibration(run_id) == compared
        assert await service.run(run_id) == first
        assert len(calls) == 4
        await labels.change(view.id, problem.id, LabelChange(start_at=at(22)))
        assert [
            m.labels_detected for m in (await service.calibration(run_id)).methods
        ] == [0, 1]
        await labels.remove(view.id, problem.id)
        compared = await service.calibration(run_id)
        assert compared.labels_total == 0
        assert [m.false_alarms for m in compared.methods] == [1, 1]
        # Failed-method metadata is also part of the calibration cache identity.
        run = await session.get(DojoRun, run_id)
        run.config = run.config | {
            "calibration_comparison": run.config["calibration_comparison"]
            | {"failed": {"pid": "stopped"}}
        }
        await session.commit()
        assert (await service.calibration(run_id)).methods[1].alarm_share is None


# ---------------------------------------------------------------------------
# Threshold-free metrics of the scores
# ---------------------------------------------------------------------------


def test_reference_score_metrics_match_scikit_learn():
    metrics = pytest.importorskip("sklearn.metrics")
    scores = [0.1, 0.4, 0.35, 0.8, 0.8, 0.2, 0.9, 0.05, 0.4, 0.6]
    distances = [3, 0, 2, 0, 1, 5, 0, 4, 6, 1]
    labelled = [distance <= 0 for distance in distances]
    pr_auc, auroc, vus_pr = score_module.reference(scores, distances)
    assert pr_auc == pytest.approx(metrics.average_precision_score(labelled, scores))
    assert auroc == pytest.approx(metrics.roc_auc_score(labelled, scores))
    # Widened labels can only help scores that peak next to a label.
    assert vus_pr is not None and vus_pr >= pr_auc


def test_soft_labels_fade_within_half_the_buffer():
    assert score_module.soft_weight(0, 0) == 1
    assert score_module.soft_weight(1, 0) == 0
    assert score_module.soft_weight(1, 10) == pytest.approx((1 - 1 / 6) ** 0.5)
    assert score_module.soft_weight(5, 10) > 0
    assert score_module.soft_weight(6, 10) == 0


async def scored_run(factory, view, scores, *, run_id="run-scored", nodes=()):
    """A finished run with one result a minute; None scores are warm-up."""
    async with factory() as session:
        session.add(
            DojoRun(
                id=run_id,
                dataset_id=view.id,
                name="scored",
                status="succeeded",
                config={"execution": {"definition": {"nodes": list(nodes)}}},
                cancel_requested=False,
                points_total=len(scores),
                points_read=len(scores),
                result_count=len(scores),
                alarm_count=0,
                stats={},
            )
        )
        session.add_all(
            DojoRunResult(
                run_id=run_id,
                sequence=minute + 1,
                timestamp=at(minute),
                phase="ready",
                score=score,
                threshold=None,
                alarm=False,
            )
            for minute, score in enumerate(scores)
        )
        await session.commit()
    return run_id


@pytest.mark.asyncio
async def test_score_metrics_in_sql_match_the_reference(sessions):
    _, factory = sessions
    creator, view = await dataset(factory)
    # Warm-up first, ties, a peak beside one label and a hit inside another.
    scores = [None] * 10 + [
        round(0.1 + 0.37 * ((minute * 7919) % 13) / 13, 3) for minute in range(110)
    ]
    scores[40] = scores[41] = 0.95
    scores[78] = 0.99
    labels = [(42, 45), (80, 84)]
    async with factory() as session:
        await DojoLabels(session).create_many(
            view.id, [label(start, end) for start, end in labels], created_by=creator
        )
    run_id = await scored_run(factory, view, scores)
    async with factory() as session:
        result = await DojoMetrics(session).run(run_id)
    scored = [
        (minute, score) for minute, score in enumerate(scores) if score is not None
    ]

    def distance(minute):
        gaps = [
            0 if start <= minute <= end else min(abs(minute - start), abs(minute - end))
            for start, end in labels
        ]
        return min(gaps)

    pr_auc, auroc, vus_pr = score_module.reference(
        [score for _, score in scored], [distance(minute) for minute, _ in scored]
    )
    assert result.scores is not None
    assert result.scores.scored_results == 110
    assert result.scores.labelled_results == 9
    assert result.scores.pr_auc == pytest.approx(pr_auc)
    assert result.scores.auroc == pytest.approx(auroc)
    assert result.scores.vus_pr == pytest.approx(vus_pr)
    assert result.scores.vus_pr > result.scores.pr_auc
    assert result.scores.top_score_at == at(78)
    # Two labels: the archive's top-1 rule does not apply.
    assert result.scores.top1_hit is None


@pytest.mark.asyncio
async def test_a_static_baseline_ranks_its_lowest_p_values_first(sessions):
    """A static baseline stores p-values, which are low where it is surprised:
    the same ranking as scores high there."""
    _, factory = sessions
    creator, view = await dataset(factory, minutes=200)
    scores = [None] * 10 + [0.1 + 0.002 * (minute % 50) for minute in range(190)]
    for minute in range(118, 125):
        scores[minute] = 0.8
    scores[120] = 0.9
    async with factory() as session:
        await DojoLabels(session).create_many(
            view.id, [label(118, 124)], created_by=creator
        )
    adaptive = await scored_run(factory, view, scores)
    static = await scored_run(
        factory,
        view,
        [None if score is None else 1 - score for score in scores],
        run_id="run-p-values",
        nodes=[{"component": "policy.martingale"}],
    )
    async with factory() as session:
        by_score = await DojoMetrics(session).run(adaptive)
        by_p_value = await DojoMetrics(session).run(static)
    assert by_p_value.strategy == "static_baseline"
    assert by_score.scores is not None and by_p_value.scores is not None
    assert by_score.scores.auroc is not None and by_score.scores.auroc == 1.0
    for field in ("pr_auc", "auroc", "vus_pr"):
        assert getattr(by_p_value.scores, field) == pytest.approx(
            getattr(by_score.scores, field)
        ), field
    assert by_p_value.scores.top_score_at == at(120)
    assert by_p_value.scores.top1_hit is True


@pytest.mark.asyncio
async def test_top1_hit_allows_one_hundred_intervals_around_a_single_label(sessions):
    _, factory = sessions
    creator, view = await dataset(factory, minutes=400)
    scores = [0.1] * 400
    scores[150] = 1.0
    async with factory() as session:
        await DojoLabels(session).create_many(
            view.id, [label(260, 270)], created_by=creator
        )
    run_id = await scored_run(factory, view, scores)
    async with factory() as session:
        far = await DojoMetrics(session).run(run_id)
    async with factory() as session:
        await session.execute(
            text("UPDATE dojo_run_results SET score = 0.1 WHERE run_id = :id"),
            {"id": run_id},
        )
        await session.execute(
            text(
                "UPDATE dojo_run_results SET score = 1.0 "
                "WHERE run_id = :id AND sequence = 161"
            ),
            {"id": run_id},
        )
        run = await session.get(DojoRun, run_id)
        # A changed result count invalidates the cached metrics.
        run.result_count += 0
        run.metrics_cache = None
        await session.commit()
    async with factory() as session:
        near = await DojoMetrics(session).run(run_id)
    assert far.scores is not None and far.scores.top1_hit is False
    assert near.scores is not None and near.scores.top1_hit is True
    assert near.scores.top_score_at == at(160)


@pytest.mark.asyncio
async def test_a_run_without_labels_or_scores_has_no_ranking_metrics(sessions):
    _, factory = sessions
    _, view = await dataset(factory)
    run_id = await scored_run(factory, view, [None] * 5 + [0.2] * 115)
    async with factory() as session:
        result = await DojoMetrics(session).run(run_id)
    assert result.scores is not None
    assert result.scores.labelled_results == 0
    assert (result.scores.pr_auc, result.scores.auroc, result.scores.vus_pr) == (
        None,
        None,
        None,
    )


@pytest.mark.asyncio
async def test_scores_that_follow_a_slow_level_are_said_to_persist(sessions):
    _, factory = sessions
    _, view = await dataset(factory, minutes=200)
    # A score that drifts with the level, and one that stands apart each time.
    drifting = [round(math.sin(minute / 30), 4) for minute in range(200)]
    noise = random.Random(5)
    apart = [round(noise.random(), 4) for _ in range(200)]
    slow = await scored_run(factory, view, drifting)
    quick = await scored_run(factory, view, apart, run_id="run-apart")
    flat = await scored_run(factory, view, [0.2] * 200, run_id="run-flat")
    async with factory() as session:
        metrics = DojoMetrics(session)
        slow_scores = (await metrics.run(slow)).scores
        quick_scores = (await metrics.run(quick)).scores
        flat_scores = (await metrics.run(flat)).scores
    assert slow_scores is not None and slow_scores.score_autocorrelation > 0.7
    assert quick_scores is not None and abs(quick_scores.score_autocorrelation) < 0.2
    assert flat_scores is not None and flat_scores.score_autocorrelation is None


@pytest.mark.asyncio
async def test_event_metrics_come_back_when_the_score_metrics_run_out_of_time(
    sessions, monkeypatch
):
    _, factory = sessions
    _, view = await dataset(factory)
    run_id = await scored_run(factory, view, [0.2] * 120)
    # A 1 ms limit can cancel the statement while it is still being parsed,
    # which leaves asyncpg mid-error; only the sleep should outlast this one.
    monkeypatch.setattr(metrics_module, "SCORES_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(
        score_module,
        "SPAN",
        text("SELECT count(*), min(now()), max(now()) FROM pg_sleep(1)"),
    )
    async with factory() as session:
        result = await DojoMetrics(session).run(run_id)
        limit = await session.scalar(text("SHOW statement_timeout"))
    assert result.scores is None
    assert result.labels_total == 0
    assert limit == "0"


@pytest.mark.asyncio
async def test_extra_calculations_give_way_when_the_budget_runs_low(
    sessions, monkeypatch
):
    """Score metrics and diagnostics take only what the request's budget has
    left, so the event metrics come back however long the scan took."""
    _, factory = sessions
    _, view = await dataset(factory)
    run_id = await scored_run(factory, view, [0.2] * 120)
    monkeypatch.setattr(
        metrics_module, "BUDGET_RESERVE_SECONDS", metrics_module.METRICS_TIMEOUT_SECONDS
    )
    async with factory() as session:
        result = await DojoMetrics(session).run(run_id)
    assert result.scores is None and result.diagnostics is None
    assert result.alarm_count == 0 and result.labels_total == 0


async def diagnosed_run(factory, view, minutes, score, alarm_minutes, name):
    run_id = f"run-{name}"
    async with factory() as session:
        session.add(
            DojoRun(
                id=run_id,
                dataset_id=view.id,
                name=name,
                status="succeeded",
                config={
                    "execution": {"definition": {"nodes": []}},
                    "series": [{"id": view.series[0].id, "name": "u"}],
                },
                cancel_requested=False,
                points_total=120,
                points_read=120,
                result_count=len(minutes),
                alarm_count=len(alarm_minutes),
                stats={},
            )
        )
        session.add_all(
            DojoRunResult(
                run_id=run_id,
                sequence=index + 1,
                timestamp=at(minute),
                phase="collecting" if minute < 10 else "ready",
                score=None if minute < 10 else score(minute),
                threshold=None,
                alarm=minute in alarm_minutes,
            )
            for index, minute in enumerate(minutes)
        )
        await session.commit()
    return run_id


@pytest.mark.asyncio
async def test_metrics_carry_diagnostics_of_the_scores_and_alarms(sessions):
    _, factory = sessions
    _, view = await dataset(factory)
    # The input is minute % 7; a gap of twenty minutes in the results at 60.
    minutes = [minute for minute in range(120) if not 60 <= minute < 80]
    following = await diagnosed_run(
        factory, view, minutes, lambda minute: minute % 7, {30, 80, 81, 100}, "level"
    )
    rising = await diagnosed_run(
        factory, view, minutes, lambda minute: float(minute), set(), "trend"
    )
    async with factory() as session:
        level = (await DojoMetrics(session).run(following)).diagnostics
        trend = (await DojoMetrics(session).run(rising)).diagnostics
    assert level is not None and trend is not None
    assert (level.results, level.scored_share, level.warm_up_seconds) == (100, 0.9, 600)
    assert level.alarm_share == pytest.approx(4 / 90, abs=1e-4)
    assert (level.alarm_episodes, level.longest_episode_seconds) == (3, 60)
    # The alarm at 80 began right after the gap; 5 of 90 scored results lie there.
    assert (level.episodes_after_gaps, level.after_gap_share) == (1, 0.0556)
    assert level.follows == [ScoreFollows(series="u", correlation=1.0)]
    assert abs(level.score_trend) < 0.1
    assert any("value of u" in item for item in level.findings)
    assert trend.score_trend == 1 and trend.alarm_episodes == 0
    assert trend.commonest_score_share == pytest.approx(1 / 90, abs=1e-3)
    assert any("gather at the end" in item for item in trend.findings)


@pytest.mark.asyncio
async def test_alarms_that_flap_and_alarms_no_other_run_raised_need_no_labels(
    sessions,
):
    _, factory = sessions
    _, view = await dataset(factory)
    # Three alarms a minute apart flap; 60 to 61 and 100 stand apart.
    flapping = await finished_run(
        factory, view, alarm_minutes={20, 22, 24, 60, 61, 100}, name="flapping"
    )
    other = await finished_run(factory, view, alarm_minutes={21, 105}, name="other")
    quiet = await finished_run(factory, view, alarm_minutes=set(), name="quiet")
    async with factory() as session:
        metrics = DojoMetrics(session)
        single = (await metrics.run(flapping)).diagnostics
        comparison = await metrics.compare(
            view.id, ComparisonQuery(run_ids=[flapping, other, quiet])
        )
    assert single is not None
    assert (single.alarm_episodes, single.quick_returns) == (5, 0.5)
    assert single.alarms_alone is None
    found = {item.run_id: item.diagnostics for item in comparison.runs}
    # Within ten minutes of an alarm of the other run: 20 to 24 and 100 are
    # shared, 60 to 61 is not; the quiet run has nothing to share.
    assert found[flapping].alarms_alone == 1
    assert found[other].alarms_alone == 0
    assert (found[quiet].quick_returns, found[quiet].alarms_alone) == (None, 0)


def test_a_runs_cost_is_its_replay_time_and_pace():
    from types import SimpleNamespace

    start = datetime(2024, 1, 1, tzinfo=UTC)
    run = SimpleNamespace(
        started_at=start, finished_at=start + timedelta(seconds=4), points_read=10_000
    )
    cost = metrics_module._cost(run)
    assert cost is not None
    assert (cost.replay_seconds, cost.values_per_second) == (4.0, 2500.0)
    assert (
        metrics_module._cost(SimpleNamespace(started_at=None, finished_at=None)) is None
    )


# --- the test report ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_report_counts_alarms_false_ones_first_with_results_around(
    sessions,
):
    _, factory = sessions
    creator, view = await dataset(factory)
    run_id = await finished_run(factory, view, alarm_minutes={20, 21, 22, 35, 36, 80})
    async with factory() as session:
        await DojoLabels(session).create(view.id, label(30, 40), created_by=creator)
        member = await session.get(User, creator)
        report = await DojoReports(session).run(run_id, member)
    alarms = report.alarms
    assert not report.labels_hidden
    assert (alarms.count, alarms.complete) == (3, True)
    # The two alarms outside the label come first, in time order.
    assert [
        (item.start, item.end, item.results, item.false_alarm) for item in alarms.listed
    ] == [
        (at(20), at(22), 3, True),
        (at(80), at(80), 1, True),
        (at(35), at(36), 2, False),
    ]
    assert alarms.per_day == round(3 * 86400 / report.metrics.evaluated_seconds, 2)
    # Six results either side of the first alarm, read in order.
    first = alarms.excerpts[0]
    assert first.start == at(20)
    assert [item.timestamp for item in first.results] == [
        at(minute) for minute in range(14, 29)
    ]
    assert [item.alarm for item in first.results].count(True) == 3


async def suite_copy(factory):
    """A dataset as a test suite leaves it: one injected fault as a label,
    and one label the source had."""
    creator, view = await dataset(factory)
    async with factory() as session:
        labels = DojoLabels(session)
        known = await labels.create(view.id, label(60, 70), created_by=creator)
        fault = await labels.create(
            view.id, label(30, 40, "Injected step"), created_by=creator
        )
        row = await session.get(DojoDataset, view.id)
        row.source = {
            **row.source,
            "protocol": {"purpose": "test", "role": "faulted"},
            "faults": [{"label_id": fault.id, "start_at": at(30).isoformat()}],
        }
        await session.commit()
    return creator, view, known, fault


@pytest.mark.asyncio
async def test_a_test_suite_keeps_where_its_faults_lie_from_keys(sessions):
    _, factory = sessions
    creator, view, known, fault = await suite_copy(factory)
    run_id = await finished_run(factory, view, alarm_minutes={35, 80})
    key = await agent_named(factory, "Designer")
    async with factory() as session:
        member = await session.get(User, creator)
        held = await session.get(Agent, key.id)

    async def read(caller):
        base = f"/v1/dojo/datasets/{view.id}"
        async with asgi_client(gateway_app(caller, sessions=factory)) as client:
            return {
                name: (await client.get(path, params=params)).json()
                for name, path, params in (
                    ("dataset", base, None),
                    ("labels", f"{base}/labels", None),
                    ("metrics", f"/v1/dojo/runs/{run_id}/metrics", None),
                    ("comparison", f"{base}/comparison", {"run_ids": [run_id]}),
                    ("report", f"/v1/dojo/runs/{run_id}/report", None),
                )
            }

    seen = await read(member)
    assert {item["id"] for item in seen["labels"]["items"]} == {known.id, fault.id}
    assert seen["dataset"]["source"]["faults"]
    assert len(seen["metrics"]["labels"]) == 2
    assert seen["report"]["labels_hidden"] is False
    assert [item["false_alarm"] for item in seen["report"]["alarms"]["listed"]] == [
        True,
        False,
    ]

    hidden = await read(held)
    # The source's own label stays; the injected one and where it lies go.
    assert [item["id"] for item in hidden["labels"]["items"]] == [known.id]
    assert "faults" not in hidden["dataset"]["source"]
    assert hidden["metrics"]["labels"] == []
    assert hidden["comparison"]["labels"] == []
    assert hidden["comparison"]["runs"][0]["labels"] == []
    report = hidden["report"]
    assert report["labels_hidden"] is True and report["metrics"]["labels"] == []
    # The same alarms, none called false.
    assert report["alarms"]["count"] == seen["report"]["alarms"]["count"] == 2
    assert [item["false_alarm"] for item in report["alarms"]["listed"]] == [None, None]
