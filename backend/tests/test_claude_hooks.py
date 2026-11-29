"""The journey-text hook flags removed text that a browser journey still needs."""

import importlib.util
from pathlib import Path

import pytest

HOOK = Path(__file__).parents[2] / ".claude" / "hooks" / "journey_text.py"


@pytest.fixture
def hook(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("journey_text", HOOK)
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


def removed(hook, before, after):
    return hook.texts(before) - hook.texts(after)


def test_a_reworded_jsx_label_is_reported_with_its_journey_line(hook, tmp_path):
    journey(
        tmp_path,
        'await expect(page.getByText("Measured at (UTC)", { exact: true }))'
        ".toBeVisible();",
    )
    lost = removed(hook, "<th>Measured at (UTC)</th>", "<th>Measured at</th>")

    assert hook.broken(lost, sources="<th>Measured at</th>") == [
        ("frontend/e2e/reading.spec.ts", 2, "Measured at (UTC)")
    ]


def test_a_regex_fragment_matches_a_removed_template(hook, tmp_path):
    journey(tmp_path, "const scoreLabel = /^Anomaly score: .+ · Threshold: /u;")
    lost = removed(hook, "{` · Threshold: ${format(value)}`}", "{`× threshold`}")

    assert hook.broken(lost, sources="{`× threshold`}") == [
        ("frontend/e2e/reading.spec.ts", 2, "· Threshold:")
    ]


def test_a_removed_class_is_reported_for_a_css_locator(hook, tmp_path):
    journey(
        tmp_path,
        'await expect(page.locator(".ex-preview-value strong")).toHaveText("42");',
    )
    lost = removed(hook, '<div className="ex-preview-fact ex-preview-value">', "<div>")

    assert [hit[2] for hit in hook.broken(lost, sources="<div>")] == [
        "ex-preview-value"
    ]


def test_text_that_still_exists_elsewhere_is_not_reported(hook, tmp_path):
    journey(
        tmp_path, 'await page.getByRole("button", { name: "Show values" }).click();'
    )
    lost = removed(hook, "<Button>Show values</Button>", "<Button>Values</Button>")

    assert hook.broken(lost, sources='<Other aria-label="Show values" />') == []


def test_journey_settings_are_not_lookups(hook, tmp_path):
    journey(tmp_path, 'test.use({ locale: "en-US" });')
    lost = removed(hook, 'format(value, "en-US")', "format(value)")

    assert hook.broken(lost, sources="format(value)") == []
