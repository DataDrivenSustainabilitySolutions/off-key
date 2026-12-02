"""Experiments: designs × grid values × suites as studies, read as one table."""

import csv
import io

import pytest
import pytest_asyncio
from off_key_core.db.models import DojoRun, DojoStudy
from off_key_core.models.dojo_runs import ENGINE_KEY
from off_key_core.schemas.dojo import (
    ExperimentCreate,
    ExperimentDesign,
    ExperimentFrontQuery,
    ExperimentListQuery,
    ExperimentTableQuery,
    SuiteCreate,
)
from off_key_tactic_middleware.domain import ConflictError, ValidationError
from off_key_tactic_middleware.services.dojo.experiments import (
    METRICS,
    DojoExperiments,
    apply_setting,
    arm_name,
    export_csv,
)
from off_key_tactic_middleware.services.dojo.suites import DojoSuites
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


async def suite_of(factory, creator, name, peaks):
    views = [
        await labelled(factory, creator, f"{name} {index}", peak)
        for index, peak in enumerate(peaks)
    ]
    async with factory() as session:
        return await DojoSuites(session).create_suite(
            SuiteCreate(name=name, dataset_ids=[view.id for view in views]),
            created_by=creator,
        )


def request(suite_ids, **changes):
    return ExperimentCreate.model_validate(
        {
            "name": "Seeds and windows",
            "designs": [ExperimentDesign(name="mahalanobis", definition=one_input())],
            "suite_ids": suite_ids,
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
                .join(DojoStudy, DojoStudy.id == DojoRun.study_id)
                .where(DojoStudy.experiment_id == experiment_id)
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
        request(["s"], grid={"detector.window_size": [1]})
    with pytest.raises(SchemaError, match="outside the grid"):
        request(["s"], repeat_over=["settings.seed", "settings.other"])
    with pytest.raises(SchemaError, match="its own name"):
        request(
            ["s"],
            designs=[
                ExperimentDesign(name="a", definition=one_input()),
                ExperimentDesign(name="a", definition=one_input()),
            ],
        )
    with pytest.raises(SchemaError, match="at most 200 fit"):
        request(
            ["s"], grid={"settings.seed": list(range(20)), "settings.x": [*range(11)]}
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
async def test_an_experiment_queues_a_study_per_arm_repeat_and_suite(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    first = await suite_of(factory, creator, "First", [30, 50])
    second = await suite_of(factory, creator, "Second", [70])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([first.id, second.id]), created_by=creator
        )
    # Two windows make two arms; two seeds are repeats of each.
    assert [arm.name for arm in view.arm_list] == [
        "mahalanobis · window_size=5",
        "mahalanobis · window_size=10",
    ]
    assert (view.arms, view.suites, view.studies) == (2, 2, 8)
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
    suite = await suite_of(factory, creator, "Four", [30, 40, 50, 60])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([suite.id]), created_by=creator
        )
    by_study = {cell.study_id: cell for cell in view.cells}
    peaks = {item.dataset_id: 30 + 10 * index for index, item in enumerate(suite.items)}
    for run in await runs_of(factory, view.id):
        good = by_study[run.study_id].arm.endswith("=10")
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
    poor, good = (
        next(cell for cell in table.cells if cell.arm == arm.name)
        for arm in view.arm_list
    )
    # Two seeds per arm, each a study's mean over its four datasets.
    assert (good.value.repeats, poor.value.repeats) == (2, 2)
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
    suite = await suite_of(factory, creator, "One", [30])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([suite.id], grid={}, repeat_over=[]), created_by=creator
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
    from off_key_tactic_middleware.services.dojo import runs as runs_module

    monkeypatch.setattr(runs_module, "MAX_ACTIVE_RUNS", 2)
    _, factory = sessions
    creator = await bootstrap(factory)
    suite = await suite_of(factory, creator, "Two", [30, 50])
    async with factory() as session:
        experiments = DojoExperiments(session)
        await experiments.create(request([suite.id]), created_by=creator)
        # Eight runs over four studies, one place: a second experiment fits.
        await experiments.create(request([suite.id]), created_by=creator)
        with pytest.raises(ConflictError, match="At most 2"):
            await experiments.create(request([suite.id]), created_by=creator)


@pytest.mark.asyncio
async def test_a_bad_setting_queues_nothing(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    suite = await suite_of(factory, creator, "One", [30])
    async with factory() as session:
        with pytest.raises(ValidationError):
            await DojoExperiments(session).create(
                request(
                    [suite.id],
                    grid={"settings.training_window_size": [20, -1]},
                    repeat_over=[],
                ),
                created_by=creator,
            )
    async with factory() as session:
        assert (await session.scalars(select(DojoStudy))).all() == []


@pytest.mark.asyncio
async def test_a_key_cancels_and_deletes_only_its_own_experiment(sessions):
    _, factory = sessions
    creator = await bootstrap(factory)
    suite = await suite_of(factory, creator, "Two", [30, 50])
    agent = await agent_named(factory, "Researcher")
    other = await agent_named(factory, "Other")
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([suite.id]), created_by=None, created_by_agent=agent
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
        assert (await session.scalars(select(DojoStudy))).all() == []
        assert (await session.scalars(select(DojoRun))).all() == []


def test_ranks_peel_the_front_layer_by_layer():
    from off_key_tactic_middleware.services.dojo.experiments import _ranks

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
    suite = await suite_of(factory, creator, "Two", [30, 60])
    async with factory() as session:
        view = await DojoExperiments(session).create(
            request([suite.id], repeat_over=[], grid={"settings.seed": [1, 2, 3]}),
            created_by=creator,
        )
    arms = [arm.name for arm in view.arm_list]
    by_study = {cell.study_id: cell for cell in view.cells}
    peaks = {item.dataset_id: 30 + 30 * index for index, item in enumerate(suite.items)}
    for run in await runs_of(factory, view.id):
        arm = by_study[run.study_id].arm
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
