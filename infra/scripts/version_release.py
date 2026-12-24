#!/usr/bin/env python3
"""Publish a tested main commit as a semantic version.

The application images CI tested and published for the commit get the version as
an extra tag, which image retention never deletes, and a GitHub release named
v<version> marks the commit and lists those images by digest. An appliance sets
ABERRATION_TAG to the version and runs exactly what CI tested.
"""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from pin_release import (
    APPLICATION_IMAGES,
    RELEASE_WORKFLOW,
    REPOSITORY,
    github,
    main_runs,
    select_revision,
    tested_release,
)

VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def parse(version: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(version)
    if match is None:
        raise ValueError(f"Version {version!r} is not like 1.4.0")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def released_versions() -> set[tuple[int, int, int]]:
    versions, page = set(), 1
    while names := [tag["name"] for tag in github(f"tags?per_page=100&page={page}")]:
        versions |= {
            parse(name[1:])
            for name in names
            if name.startswith("v") and VERSION.fullmatch(name[1:])
        }
        page += 1
    return versions


def require_newer(version: str, released: set[tuple[int, int, int]]) -> None:
    if released and parse(version) <= max(released):
        latest = ".".join(map(str, max(released)))
        raise ValueError(f"Version {version} must be newer than v{latest}")


def versioned(reference: str, version: str) -> str:
    """`repository[:tag]@digest` -> `repository:version`."""
    repository = reference.split("@", 1)[0]
    if ":" in repository.rsplit("/", 1)[-1]:
        repository = repository.rsplit(":", 1)[0]
    return f"{repository}:{version}"


def tag(reference: str, version: str) -> None:
    """Point the version tag at the tested digest itself, without pulling or
    rebuilding, so retention keeps that digest for as long as the tag exists."""
    subprocess.run(
        [
            "docker",
            "buildx",
            "imagetools",
            "create",
            "--prefer-index=false",
            "--tag",
            versioned(reference, version),
            reference,
        ],
        check=True,
        timeout=300,
    )


def notes(version: str, revision: str, images: dict[str, str]) -> str:
    lines = [
        f"Aberration {version}, built from {revision}.",
        "",
        "To run it on the appliance, set this in `.env` and restart:",
        "",
        "```",
        f"ABERRATION_TAG={version}",
        "```",
        "",
        "```",
        "docker compose -f compose.appliance.yml pull",
        "docker compose -f compose.appliance.yml up -d",
        "```",
        "",
        "Use `compose.appliance.yml` from this release's source. Monitors keep what",
        "they learned unless the release changes their model runtime.",
        "",
        "Images as CI tested them:",
        "",
    ]
    for name, reference in sorted(images.items()):
        digest = reference.split("@", 1)[1]
        lines.append(f"- `{versioned(reference, version)}` (`{digest}`)")
    return "\n".join(lines) + "\n"


def publish(version: str, revision: str, body: str) -> str:
    result = subprocess.run(
        [
            "gh",
            "api",
            "-X",
            "POST",
            f"repos/{REPOSITORY}/releases",
            "-f",
            f"tag_name=v{version}",
            "-f",
            f"target_commitish={revision}",
            "-f",
            f"name=v{version}",
            "-f",
            f"body={body}",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)["html_url"]


def release(version: str, revision: str) -> str:
    parse(version)
    require_newer(version, released_versions())
    revision = select_revision(revision)
    tested = tested_release(revision)["images"]
    images = {name: tested[name] for name in sorted(APPLICATION_IMAGES)}
    for reference in images.values():
        tag(reference, version)
    return publish(version, revision, notes(version, revision, images))


def promote_latest(revision: str, run_id: int, attempt: int) -> bool:
    """Recheck the triggering attempt and main after verifying all four images."""
    images = tested_release(revision)["images"]
    run = main_runs(RELEASE_WORKFLOW, revision).get(revision)
    if (
        not run
        or run["id"] != run_id
        or run["run_attempt"] != attempt
        or run["status"] != "completed"
        or run["conclusion"] != "success"
        or github("commits/main")["sha"] != revision
    ):
        return False
    for name in sorted(APPLICATION_IMAGES):
        tag(images[name], "latest")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="Semantic version, for example 1.4.0")
    parser.add_argument("revision", help="Full main commit SHA that CI released")
    args = parser.parse_args()
    if (
        args.version == "latest"
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
    ):
        run = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())[
            "workflow_run"
        ]
        if promote_latest(args.revision, run["id"], run["run_attempt"]):
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
                output.write("promoted=true\n")
        else:
            print("This CI attempt has been superseded. Keeping the current tags.")
    else:
        print(release(args.version, args.revision))


if __name__ == "__main__":
    main()
