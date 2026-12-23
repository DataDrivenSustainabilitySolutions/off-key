"""Check the published documentation and the public landing page exports."""

import re
import subprocess
import tempfile
import tomllib
import unittest
from html import unescape
from pathlib import Path

import yaml
from support import ROOT, load_script

REPOSITORY = ROOT.parent
DOCS = REPOSITORY / "docs"
LINK = re.compile(r"\]\(([^)\s]+)\)|(?:src|href)=\"([^\"]+)\"")


def nav_pages(entries):
    for entry in entries:
        for value in entry.values():
            if isinstance(value, list):
                yield from nav_pages(value)
            else:
                yield value


def inventory_rows():
    text = (DOCS / "development/contributing-ci.md").read_text()
    section = text.split("## Current automated checks", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 5 and cells[0].startswith("`"):
            rows[cells[0].strip("`")] = cells
    return rows


# Markdown outside docs/ that belongs in the repository. Plans, research notes,
# patches and agent scratch files stay outside it.
REPOSITORY_NOTES = {
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "assets/brand/README.md",
    "backend/libs/sdk/README.md",
    "components/README.md",
    "infra/README.md",
}


class DocsTests(unittest.TestCase):
    def test_landing_page_publishes_llms_txt_and_markdown(self):
        builder = load_script("check_static")._load_landing_builder()
        with tempfile.TemporaryDirectory() as directory:
            built = builder.build_landing(Path(directory) / "landing")
            llms = (built / "llms.txt").read_text()
            markdown = (built / "index.md").read_text()
            html = (built / "index.html").read_text()

        title = re.search(r"<title>Aberration – (\S[^<\n]*)</title>", html)
        self.assertIsNotNone(
            title, "Expected Aberration and a description in the title"
        )
        heading = f"# Aberration — {unescape(title[1])}"
        self.assertRegex(llms, r"^# [^\n]+\n\n> \S")
        for name, text in (("llms.txt", llms), ("index.md", markdown)):
            with self.subTest(file=name):
                self.assertEqual(text.partition("\n")[0], heading)
                self.assertNotIn("{{", text)
                self.assertIn("https://dashboard.aberration.app/api/openapi.json", text)
                self.assertIn(
                    "[Public demo](https://demo.aberration.app/sources)", text
                )
        self.assertIn("(https://aberration.app/index.md)", llms)
        self.assertIn("https://docs.aberration.app/llms.txt", llms)
        self.assertIn('href="/llms.txt"', html)
        self.assertIn('type="text/markdown" href="/index.md"', html)

    def test_no_notes_outside_the_docs(self):
        tracked = subprocess.run(
            ["git", "ls-files", "*.md", "*.patch", "*.diff"],
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        stray = sorted(
            path
            for path in tracked
            if not path.startswith("docs/") and path not in REPOSITORY_NOTES
        )
        self.assertEqual(
            stray,
            [],
            "Publish this under docs/ (and its nav) or keep it out of the "
            "repository: plans, notes and patches are not committed.",
        )

    def test_every_page_is_in_the_nav(self):
        config = tomllib.loads((REPOSITORY / "zensical.toml").read_text())
        nav = set(nav_pages(config["project"]["nav"]))
        pages = {str(path.relative_to(DOCS)) for path in DOCS.rglob("*.md")}
        self.assertEqual(pages, nav)

    def test_relative_links_stay_inside_the_docs(self):
        escaping = []
        for page in sorted(DOCS.rglob("*.md")):
            for match in LINK.finditer(page.read_text()):
                target = (match.group(1) or match.group(2)).split("#", 1)[0]
                if not target or re.match(r"[a-z]+:", target):
                    continue
                resolved = (page.parent / target).resolve()
                if not resolved.is_relative_to(DOCS.resolve()):
                    escaping.append(f"{page.relative_to(DOCS)}: {target}")
        self.assertEqual(escaping, [])

    def test_ci_inventory_documents_every_workflow(self):
        rows = inventory_rows()
        workflows = sorted(
            path.name for path in (REPOSITORY / ".github/workflows").glob("*.yml")
        )
        self.assertEqual(
            sorted(name for name in rows if name.endswith(".yml")), workflows
        )
        release = load_script("pin_release")
        for filename in workflows:
            with self.subTest(workflow=filename):
                workflow = yaml.load(
                    (REPOSITORY / ".github/workflows" / filename).read_text(),
                    Loader=yaml.BaseLoader,
                )
                self.assertEqual(rows[filename][1], workflow["name"])
                expected = "yes" if filename == release.RELEASE_WORKFLOW else "no"
                self.assertEqual(rows[filename][4], expected)


if __name__ == "__main__":
    unittest.main()
