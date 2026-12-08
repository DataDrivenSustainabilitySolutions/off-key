"""The journey-text check flags removed text that a browser journey still needs."""

import importlib.util
from pathlib import Path

import pytest

CHECK = Path(__file__).parents[3] / "dev" / "journey_text.py"


@pytest.fixture
def check(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("journey_text", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "JOURNEYS", tmp_path / "frontend" / "e2e")
    module.JOURNEYS.mkdir(parents=True)
    return module


def journey(tmp_path, line):
    (tmp_path / "frontend" / "e2e" / "reading.spec.ts").write_text(
        f"test('x', async () => {{\n{line}\n}});\n"
    )


def removed(check, before, after):
    return check.texts(before) - check.texts(after)


def test_a_reworded_jsx_label_is_reported_with_its_journey_line(check, tmp_path):
    journey(
        tmp_path,
        'await expect(page.getByText("Measured at (UTC)", { exact: true }))'
        ".toBeVisible();",
    )
    lost = removed(check, "<th>Measured at (UTC)</th>", "<th>Measured at</th>")

    assert check.broken(lost, sources="<th>Measured at</th>") == [
        ("frontend/e2e/reading.spec.ts", 2, "Measured at (UTC)")
    ]


def test_a_regex_fragment_matches_a_removed_template(check, tmp_path):
    journey(tmp_path, "const scoreLabel = /^Anomaly score: .+ · Threshold: /u;")
    lost = removed(check, "{` · Threshold: ${format(value)}`}", "{`× threshold`}")

    assert check.broken(lost, sources="{`× threshold`}") == [
        ("frontend/e2e/reading.spec.ts", 2, "· Threshold:")
    ]


def test_a_removed_class_is_reported_for_a_css_locator(check, tmp_path):
    journey(
        tmp_path,
        'await expect(page.locator(".ex-preview-value strong")).toHaveText("42");',
    )
    lost = removed(check, '<div className="ex-preview-fact ex-preview-value">', "<div>")

    assert [hit[2] for hit in check.broken(lost, sources="<div>")] == [
        "ex-preview-value"
    ]


def test_text_that_still_exists_elsewhere_is_not_reported(check, tmp_path):
    journey(
        tmp_path, 'await page.getByRole("button", { name: "Show values" }).click();'
    )
    lost = removed(check, "<Button>Show values</Button>", "<Button>Values</Button>")

    assert check.broken(lost, sources='<Other aria-label="Show values" />') == []


def test_journey_settings_are_not_lookups(check, tmp_path):
    journey(tmp_path, 'test.use({ locale: "en-US" });')
    lost = removed(check, 'format(value, "en-US")', "format(value)")

    assert check.broken(lost, sources="format(value)") == []


def test_an_absence_assertion_needs_no_text(check, tmp_path):
    journey(
        tmp_path,
        'await expect(page.getByTestId("application-header")).toHaveCount(0);',
    )
    lost = removed(check, 'data-testid="application-header"', "")

    assert check.broken(lost, sources="") == []


def test_removing_a_unit_test_file_does_not_count_as_removed_app_text(
    check, monkeypatch
):
    monkeypatch.setattr(check, "base_revision", lambda: "base")
    monkeypatch.setattr(
        check,
        "git",
        lambda *args: (
            "frontend/src/Tests/Old.test.tsx\n"
            if args[:2] == ("diff", "--name-only")
            else ""
        ),
    )
    monkeypatch.setattr(
        check,
        "committed",
        lambda _rev, _path: 'expect(screen.getByText("Max Feature Cache Size"))',
    )

    assert check.removed_by_branch() == set()
