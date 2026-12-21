"""Compare built components from the library on the same recorded week of one reading.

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

        rows = []
        seen_names: set[str] = set()
        for summary in client.list_components():
            if summary["build_state"] != "built" or summary["name"] in seen_names:
                continue
            detail = client.get_component(summary["id"])
            inputs = (detail.get("card") or {}).get("inputs") or []
            if len(inputs) != 1 or inputs[0].get("type") != "value":
                continue
            seen_names.add(summary["name"])
            replay = client.replay_component(
                summary["id"], {"reading_id": reading, "days": 7}
            )
            fired = replay["summary"]["fired_count"]
            rows.append((summary["name"], replay["passed"], replay["ticks"], fired))

        print(f"\n{'component':32} {'passed':8} {'ticks':>8} {'fired':>8}")
        for name, passed, ticks, fired in sorted(
            rows, key=lambda row: (not row[1], row[3])
        ):
            print(f"{name:32} {passed!s:8} {ticks:>8} {fired:>8}")


if __name__ == "__main__":
    main(sys.argv[1])
