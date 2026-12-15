"""Compare the starter designs on the same recorded week of one reading.

Every starter that takes one reading replays the same copy of the last seven
days in the Dojo; the script prints how often each would have alarmed, so only
the summary reaches whoever runs it, not the values.

    ABERRATION_URL=https://<dashboard>/api ABERRATION_KEY=offkey_... \\
        python compare_starters.py <reading_id>
"""

import sys

from aberration import Client


def main(reading: str) -> None:
    with Client() as client:
        profile = client.profile_reading(reading, days=14)
        recent = profile.get("recent") or {}
        print(
            f"{reading}: a value every {recent.get('interval_seconds')} s, "
            f"{(profile.get('coverage') or 0):.0%} covered over 14 days"
        )

        runs = {}
        dataset_id = None
        for starter in client.list_pipeline_components()["templates"]:
            slots = starter["definition"].get("input_slots", [])
            if len(slots) != 1:
                continue
            run = client.test_design(
                starter["definition"],
                {slots[0]["id"]: reading},
                days=7,
                dataset_id=dataset_id,
                name=f"Compare · {starter['name']}",
            )
            dataset_id = run["dataset_id"]
            runs[starter["name"]] = run["id"]

        rows = []
        for name, run_id in runs.items():
            run = client.wait_for_run(run_id)
            if run["status"] != "succeeded":
                rows.append((name, run["status"], None, None))
                continue
            metrics = client.get_dojo_run_report(run_id)["metrics"]
            rows.append(
                (
                    name,
                    run["status"],
                    metrics["false_alarms_per_day"],
                    metrics.get("alarm_share"),
                )
            )

        print(f"\n{'starter':32} {'status':10} {'alarms/day':>10} {'share':>8}")
        for name, status, per_day, share in sorted(
            rows, key=lambda row: (row[2] is None, row[2] or 0)
        ):
            day = "" if per_day is None else f"{per_day:.2f}"
            part = "" if share is None else f"{share:.2%}"
            print(f"{name:32} {status:10} {day:>10} {part:>8}")
        print(f"\nAll ran on dataset {dataset_id}; pass it on to compare more.")


if __name__ == "__main__":
    main(sys.argv[1])
