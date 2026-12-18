"""Experiments: designs × grid values × datasets as runs, read as one table."""

import csv
import io

import pytest
import pytest_asyncio
from off_key_core.db.models import DojoExperiment, DojoRun
from off_key_core.models.dojo_runs import ENGINE_KEY
from off_key_core.schemas.dojo import (
    DojoDeletion,
    ExperimentCreate,
    ExperimentDesign,
    ExperimentFrontQuery,
    ExperimentListQuery,
    ExperimentTableQuery,
)
from off_key_domain.errors import ConflictError, ValidationError
from off_key_domain.services.dojo.deletions import DojoDeletions
from off_key_domain.services.dojo.experiments import (
    METRICS,
    DojoExperiments,
    apply_setting,
    arm_name,
    export_csv,
)
from pydantic import ValidationError as SchemaError
from sqlalchemy import select

from tests.support.dojo import create_dojo_tables
from tests.support.dojo_studies import agent_named, finish, labelled, one_input
from tests.support.env import set_auth_env
from tests.support.membership import bootstrap


@pytest_asyncio.fixture
async def sessions(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, factory = member_database
    async with engine.begin() as connection:
        await connection.run_sync(create_dojo_tables)
    return engine, factory


async def datasets_of(factory, creator, name, peaks):
    return [
        await labelled(factory, creator, f"{name} {index}", peak)
        for index, peak in enumerate(peaks)
    ]


def request(dataset_ids, **changes):
    return ExperimentCreate.model_validate(
        {
            "name": "Seeds and windows",
            "designs": [ExperimentDesign(name="mahalanobis", definition=one_input())],
            "dataset_ids": dataset_ids,
            "grid": {
                "nodes.detector.params.window_size": [5, 10],
                "settings.seed": [1, 2],
            },
            "repeat_over": ["settings.seed"],
        }
        | changes
    )


async def runs_of(factory, experiment_id):
    async with factory() as session:
        return (
            await session.scalars(
                select(DojoRun)
                .where(DojoRun.experiment_id == experiment_id)
                .order_by(DojoRun.created_at, DojoRun.id)
            )
        ).all()


def test_a_grid_key_is_a_path_into_the_design():
    design = one_input().model_dump(mode="json")
    changed = apply_setting(design, "nodes.detector.params.window_size", 9)
    detector = next(node for node in changed["nodes"] if node["id"] == "detector")
    assert detector["params"]["window_size"] == 9
    assert apply_setting(design, "settings.seed", 7)["settings"]["seed"] == 7
    # The design it came from is untouched.
    assert design["settings"]["seed"] != 7
    with pytest.raises(ValidationError, match="no step 'missing'"):
        apply_setting(design, "nodes.missing.params.window_size", 9)


def test_an_experiment_is_checked_before_anything_is_queued():
    with pytest.raises(SchemaError, match="no design path"):
        request(["d1"], grid={"detector.window_size": [1]})
    with pytest.raises(SchemaError, match="outside the grid"):
        request(["d1"], repeat_over=["settings.seed", "settings.other"])
    with pytest.raises(SchemaError, match="its own name"):
        request(
            ["d1"],
            designs=[
                ExperimentDesign(name="a", definition=one_input()),
                ExperimentDesign(name="a", definition=one_input()),
            ],
        )
    with pytest.raises(SchemaError, match="at most 500 fit"):
        request(
            ["d1", "d2"],
            grid={"settings.seed": list(range(20)), "settings.x": list(range(13))},
        )


def test_every_number_of_a_runs_metrics_can_be_read_by_path():
    assert {"scores.vus_pr", "false_alarms_per_day", "alarm_regions.after"} <= set(
        METRICS
    )
    assert "learning.withheld_share" in METRICS


def test_an_arm_is_named_the_way_a_reader_says_its_settings():
    assert (
        arm_name(
            "Adaptive",
            {
                "settings.learning": {"kind": "skip_alarms", "accept_after": 12},
                "nodes.lags.params.lags": [1, 5],
            },
        )
        == "Adaptive · learning=skip_alarms (accept_after 12) · lags=[1, 5]"
    )
    assert arm_name("A", {"settings.learning": {"kind": "everything"}}) == (
        "A · learning=everything"
    )
    # Two steps' settings of one name keep their paths apart.
    assert arm_name(
        "A", {"nodes.a.params.window_size": 5, "nodes.b.params.window_size": 9}
    ) == ("A · nodes.a.params.window_size=5 · nodes.b.params.window_size=9")


@pytest.mark.asyncio
async def test_an_experiment_queues_a_run_per_arm_repeat_and_dataset(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Pump", [30, 50, 70])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([item.id for item in datasets]), created_by=creator
        )
    # Two windows make two arms; two seeds are repeats of each.
    assert [arm.name for arm in view.arm_list] == [
        "mahalanobis · window_size=5",
        "mahalanobis · window_size=10",
    ]
    assert (view.arms, view.datasets) == (2, 3)
    assert len(view.cells) == 12
    assert view.runs == {"queued": 12} and not view.complete
    runs = await runs_of(factory, view.id)
    designs = {
        (
            run.config["execution"]["definition"]["settings"]["seed"],
            next(
                node["params"]["window_size"]
                for node in run.config["execution"]["definition"]["nodes"]
                if node["id"] == "detector"
            ),
        )
        for run in runs
    }
    assert designs == {(1, 5), (1, 10), (2, 5), (2, 10)}
    async with factory() as session:
        listed = await DojoExperiments(session).list_experiments(ExperimentListQuery())
    assert [item.id for item in listed.items] == [view.id]


@pytest.mark.asyncio
async def test_the_table_reads_any_metric_and_pairs_arms_with_the_baseline(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Four", [30, 40, 50, 60])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([item.id for item in datasets]), created_by=creator
        )
    by_run = {cell.run_id: cell for cell in view.cells}
    peaks = {item.id: 30 + 10 * index for index, item in enumerate(datasets)}
    for run in await runs_of(factory, view.id):
        good = by_run[run.id].arm.endswith("=10")
        await finish(factory, run.id, peak_at=peaks[run.dataset_id] if good else 100)
    async with factory() as session:
        experiments = DojoExperiments(session)
        table = await experiments.table(view.id, ExperimentTableQuery())
        detected = await experiments.table(
            view.id,
            ExperimentTableQuery(
                metric="labels_detected", baseline=view.arm_list[1].name
            ),
        )
        with pytest.raises(ValidationError, match="No metric 'nope'"):
            await experiments.table(view.id, ExperimentTableQuery(metric="nope"))
        export = await experiments.export(view.id)
    assert table.complete and table.metric == "scores.vus_pr"
    assert table.baseline == view.arm_list[0].name
    assert len(table.datasets) == 4
    assert all(cell.value.repeats == 2 for cell in table.cells)
    poor, good = (
        next(cell for cell in table.overall if cell.arm == arm.name)
        for arm in view.arm_list
    )
    # Four datasets × two seeds per arm overall.
    assert (good.value.repeats, poor.value.repeats) == (8, 8)
    assert good.value.mean > poor.value.mean
    comparison = table.comparisons[0]
    assert comparison.arm == good.arm
    # Four datasets × two repeats, every pair higher.
    assert (comparison.compared, comparison.higher, comparison.lower) == (8, 8, 0)
    # The seeds replay alike, so the differences tie and the test is approximate.
    assert comparison.p_value < 0.05
    assert detected.baseline == good.arm
    assert detected.comparisons[0].mean_delta == -1.0
    # Every run, pinned to its dataset, design and the code that replayed it.
    assert len(export.runs) == 16
    item = export.runs[0]
    assert item.dataset_points == 120 and item.design_fingerprint
    assert item.repeat in ({"settings.seed": 1}, {"settings.seed": 2})
    assert set(item.metrics) == set(METRICS)
    rows = list(csv.DictReader(io.StringIO(export_csv(export))))
    assert len(rows) == 16
    assert rows[0]["run_id"] == item.run_id
    assert float(rows[0]["scores.vus_pr"]) == item.metrics["scores.vus_pr"]


@pytest.mark.asyncio
async def test_the_export_names_the_engine_that_replayed_each_run(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "One", [30])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([datasets[0].id], grid={}, repeat_over=[]), created_by=creator
        )
    (run,) = await runs_of(factory, view.id)
    await finish(factory, run.id, peak_at=30)
    async with factory() as session:
        stored = await session.get(DojoRun, run.id)
        stored.config = {
            **stored.config,
            ENGINE_KEY: {"revision": "abc123", "aberrant": "1.2.3"},
        }
        await session.commit()
        export = await DojoExperiments(session).export(view.id)
    assert export.runs[0].engine == {"revision": "abc123", "aberrant": "1.2.3"}


@pytest.mark.asyncio
async def test_an_experiment_takes_one_place_in_the_queue(sessions, monkeypatch):
    from off_key_domain.services.dojo import runs as runs_module

    monkeypatch.setattr(runs_module, "MAX_ACTIVE_RUNS", 2)
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Two", [30, 50])
    ids = [item.id for item in datasets]
    async with factory() as session:
        experiments = DojoExperiments(session)
        await experiments.create(request(ids), created_by=creator)
        # Eight runs in one experiment, one place: a second experiment fits.
        await experiments.create(request(ids), created_by=creator)
        with pytest.raises(ConflictError, match="At most 2"):
            await experiments.create(request(ids), created_by=creator)


@pytest.mark.asyncio
async def test_a_bad_setting_queues_nothing(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "One", [30])
    async with factory() as session:
        with pytest.raises(ValidationError):
            await DojoExperiments(session).create(
                request(
                    [datasets[0].id],
                    grid={"settings.training_window_size": [20, -1]},
                    repeat_over=[],
                ),
                created_by=creator,
            )
    async with factory() as session:
        assert (await session.scalars(select(DojoRun))).all() == []
        assert (await session.scalars(select(DojoExperiment))).all() == []


@pytest.mark.asyncio
async def test_a_key_cancels_and_deletes_only_its_own_experiment(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Two", [30, 50])
    ids = [item.id for item in datasets]
    agent = await agent_named(factory, "Researcher")
    other = await agent_named(factory, "Other")
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request(ids), created_by=None, created_by_agent=agent
        )
    assert view.created_by_agent == "Researcher"
    async with factory() as session:
        experiments = DojoExperiments(session)
        with pytest.raises(Exception, match="experiments"):
            await experiments.cancel(view.id, other)
        cancelled = await experiments.cancel(view.id, agent)
    assert set(cancelled.runs) == {"cancelled"}
    async with factory() as session:
        await DojoExperiments(session).remove(view.id, agent)
    async with factory() as session:
        assert (await session.scalars(select(DojoExperiment))).all() == []
        assert (await session.scalars(select(DojoRun))).all() == []


def test_ranks_peel_the_front_layer_by_layer():
    from off_key_domain.services.dojo.experiments import _ranks

    # Higher is better on both: a and b trade off, c is beaten by b, d by c.
    ranks = _ranks({"a": [3, 1], "b": [1, 3], "c": [1, 2], "d": [0, 2]})
    assert ranks == {"a": 1, "b": 1, "c": 2, "d": 3}
    # Equal points beat neither.
    assert _ranks({"a": [1, 1], "b": [1, 1]}) == {"a": 1, "b": 1}


def test_a_front_names_metrics_with_their_direction():
    query = ExperimentFrontQuery(
        objective=["scores.vus_pr:max", "false_alarms_per_day:min"],
        constraint=["alarm_share<=0.05"],
    )
    assert [item.direction for item in query.objectives()] == ["max", "min"]
    (limit,) = query.constraints()
    assert limit.holds(0.01) and not limit.holds(0.1) and not limit.holds(None)
    with pytest.raises(SchemaError, match="no objective"):
        ExperimentFrontQuery(objective=["scores.vus_pr", "alarm_share:min"])
    with pytest.raises(SchemaError, match="each metric once"):
        ExperimentFrontQuery(objective=["alarm_share:max", "alarm_share:min"])


@pytest.mark.asyncio
async def test_the_front_keeps_to_constraints_and_ranks_the_rest(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Two", [30, 60])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request(
                [item.id for item in datasets],
                repeat_over=[],
                grid={"settings.seed": [1, 2, 3]},
            ),
            created_by=creator,
        )
    arms = [arm.name for arm in view.arm_list]
    by_run = {cell.run_id: cell for cell in view.cells}
    peaks = {item.id: 30 + 30 * index for index, item in enumerate(datasets)}
    for run in await runs_of(factory, view.id):
        arm = by_run[run.id].arm
        # The first arm finds the labels, the second alarms away from them,
        # the third finds them too but replays slower.
        peak = 100 if arm == arms[1] else peaks[run.dataset_id]
        await finish(factory, run.id, peak_at=peak)
    async with factory() as session:
        front = await DojoExperiments(session).front(
            view.id,
            ExperimentFrontQuery(
                objective=["scores.vus_pr:max", "false_alarms_per_day:min"],
                constraint=["labels_detected>=1"],
            ),
        )
    points = {item.arm: item for item in front.points}
    assert not points[arms[1]].feasible
    assert points[arms[1]].violations == ["labels_detected>=1"]
    assert points[arms[1]].rank is None
    assert set(front.front) == {arms[0], arms[2]}
    assert all(points[arm].rank == 1 for arm in front.front)
    assert front.complete and len(points[arms[0]].values) == 2


@pytest.mark.asyncio
async def test_bulk_deletion_removes_experiments_then_datasets_and_reports_refusals(
    sessions,
):
    _, factory = sessions
    creator = await bootstrap(factory)
    datasets = await datasets_of(factory, creator, "Bulk", [30])
    agent = await agent_named(factory, "Researcher")
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([datasets[0].id], grid={}, repeat_over=[]),
            created_by=None,
            created_by_agent=agent,
        )
        await DojoExperiments(session).cancel(view.id, agent)
    # Agent may delete its own experiment, but not the member's dataset.
    async with factory() as session:
        result = await DojoDeletions(session).remove(
            DojoDeletion(experiment_ids=[view.id], dataset_ids=[datasets[0].id]),
            caller=agent,
        )
    assert result.deleted == 1
    assert len(result.refused) == 1
    assert (result.refused[0].kind, result.refused[0].id) == ("dataset", datasets[0].id)
    # Member deletes the remaining dataset.
    async with factory() as session:
        cleaned = await DojoDeletions(session).remove(
            DojoDeletion(dataset_ids=[datasets[0].id])
        )
    assert cleaned.deleted == 1 and cleaned.refused == []
