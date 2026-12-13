"""Pin the migration ledger so a byte change cannot strand deployed databases.

``migration_status`` refuses to start when an applied migration's checksum
differs from the release. Fresh test databases always compute the current
checksum, so only a deploy onto real data would notice an edited migration.
"""

from off_key_core.db.migrate import BASELINE, migration_checksum, migration_files

APPLIED_CHECKSUMS = {
    BASELINE: "dcd5666da2ed1466cf0b4ece3cf02f05c2dcb0180bfa62e603e28f85863a88ab",
    "001_proposal_rationale.sql": (
        "6097980cc9eb9f8d0d1b5ec6557f9b89a4d6004c15afe7563f70585e4a6fafcd"
    ),
    "002_dojo_agent_owner.sql": (
        "3f632463ce68189351f00ab9618febd51457abe28b732cff658657412787af6b"
    ),
    "003_session_persistence.sql": (
        "1b812d875f62d022c530010b3d8dc9b12354c70b41195c9bda2033ca7721872e"
    ),
    "004_dojo_pending_labels.sql": (
        "ea43cb766cc073b55a192932cc7d66d2e75cf12c2ab0e1d299f27b80a29c38c9"
    ),
    "005_dojo_benchmark_origin.sql": (
        "1990dc1fcfa9406218ee9e468bfdab5a84ede89492b4ccf203c85b5909772b09"
    ),
    "006_dojo_suites.sql": (
        "728e3266cd58f065ec08412c2ddfefe8871f31b0d56d45cd847827b2e0ad98d8"
    ),
    "007_dojo_dataset_request_id.sql": (
        "6d02d76c0c642397b4caa11907db8d85508d27dec39ccdd6dce8077b4a1074ed"
    ),
    "008_pipeline_runs_only.sql": (
        "36386d54aa53717b49c1608588c7a63638a1b12f7f73d18758f3116f1f84f9f5"
    ),
    "009_schema_2_designs.sql": (
        "4a748e5af48b0fbdbb29ed91dba332b1989b78d741442f1fd5c29107bc64b19b"
    ),
    "010_derived_monitor_status.sql": (
        "fabfa6a6b4cd86f80d23eb88d4db1e1d48eb3fb4aa1ae6431f623f7f19f005e8"
    ),
    "011_catalogue_without_appearance.sql": (
        "191bff6c9f276a7f7670a8711a732c5bab4e560b941c357e044936145e55a331"
    ),
    "012_dojo_withheld_results.sql": (
        "bdf769ea81f7427d51c2af08e51e24e02b16dd0376b8fba3bac3ba7c5746a756"
    ),
    "013_dojo_experiments.sql": (
        "c49153819ef58095ee07dcc8aa63a51d430227d005e8bfc3a3a40f06402d3393"
    ),
    "014_dojo_investigations.sql": (
        "7b5601bd6f6555b286749f53ac9e7f0daf0b5d4d4d0f260ec1779a5a7adcaa2e"
    ),
    "015_block_authors.sql": (
        "f6423264dcc825f660fa1bf25271318979f7d696467555e58953f5304ede17c5"
    ),
    "016_typed_workload_launch.sql": (
        "ac3094794e79abc0f66ed10aaf27f15979351e696f6e820d53d39fa290f18dc1"
    ),
    "017_reading_identity.sql": (
        "bdb14b504afcf57d0d4d63128b2a2a3494d0a19835d72e700a3e6f94119ae9a4"
    ),
    "018_alarm_readings.sql": (
        "cedb6f8066195b74078242dbde9ac350d646831aa2b34f1859f9b89d39ae6b5a"
    ),
    "019_drop_mqtt_topics.sql": (
        "ed91f313ead7b1fa24fdd7e54d061d4cbc26b05253ae2b3c03084863eb77fc9a"
    ),
    "020_wave_b1_ingest_and_credentials.sql": (
        "3fa5bc2c7ec7fcd520c5e61739f33707dd1c1fa3738bd6e31f2025c416a82909"
    ),
    "021_wave_b2_event_time_and_discrete_streams.sql": (
        "940da49daf85d8b8f53d476bf6f3f2fce42a83593261aa70c5af6a0fd5b7b488"
    ),
    "022_dojo_delivery_order.sql": (
        "ede2de153c81fdab8b84634e850a10b0c0880538e63a0ae32f6ed4eb376688bb"
    ),
}


def test_the_baseline_comes_first():
    assert next(iter(migration_files())) == BASELINE


def test_released_migrations_keep_their_applied_checksums():
    migrations = migration_files()

    assert list(migrations) == list(APPLIED_CHECKSUMS), (
        "Add a pin for every new migration; never rename or remove a released one"
    )
    changed = [
        version
        for version, sql in migrations.items()
        if migration_checksum(sql) != APPLIED_CHECKSUMS[version]
    ]
    assert not changed, (
        f"{changed} changed after release. Every database that applied them would "
        "refuse to start ('Applied migration history differs from this release'). "
        "Revert the edit and add a new migration instead."
    )
