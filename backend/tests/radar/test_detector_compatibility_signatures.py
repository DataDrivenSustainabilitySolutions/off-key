"""Pin the hashes that decide whether a saved detector state may be restored.

A changed digest silently discards every checkpoint written by the previous
release, so each one is a literal here. They last changed when designs were
stored as schema 2 only, which changes every design's fingerprint.
"""

import json
from importlib import metadata

from off_key_core.schemas.radar import AdaptiveStreamConfig, StaticBaselineConfig
from off_key_mqtt_radar.adaptive_detector import AdaptiveStreamDetectionService
from off_key_mqtt_radar.config.config import AnomalyDetectionConfig
from off_key_mqtt_radar.detector import StaticConformalDetectionService
from off_key_mqtt_radar.runtime_checkpoint import RuntimeCheckpointCodec

from tests.support.form_pipeline import form_radar_config
from tests.support.pipelines import minimal_static_execution

TOPICS = ["telemetry/c1/L2", "telemetry/c1/L1"]


def _static():
    return form_radar_config(
        StaticBaselineConfig(
            model_type="pyod_knn",
            model_params={"n_neighbors": 7, "contamination": 0.08},
            training_window_size=20,
            calibration_window_size=5,
        ),
        TOPICS,
        minimum_hold_seconds=20.0,
    )


def _adaptive():
    return form_radar_config(
        AdaptiveStreamConfig(
            model_type="aberrant_online_isolation_forest",
            model_params={"n_trees": 2},
            training_window_size=1200,
            calibration_window_size=360,
        ),
        TOPICS,
        hold_intervals=2.5,
    )


def _pipeline():
    return AnomalyDetectionConfig(
        pipeline=minimal_static_execution(),
        subscription_topics=["telemetry/entity/a"],
    )


def test_static_detector_schema_signature_is_unchanged():
    assert (
        StaticConformalDetectionService._build_schema_signature_from_config(_static())
        == "09c9662aff6b0820a73bbdb94b61778479febc5cd8a6e32e3c32618bbfc55011"
    )


def test_adaptive_detector_schema_signature_requires_relearning_on_upgrade():
    # Includes the installed Aberrant version: an upgrade invalidates states.
    assert AdaptiveStreamDetectionService._build_schema_signature(_adaptive()) == (
        "752abeb3cccb0411958066ab856657d0a786f6998310f02eb5c2b34c042d71fa"
    )


def test_checkpoint_fingerprints_preserve_static_and_upgrade_adaptive():
    fingerprints = {
        name: RuntimeCheckpointCodec(
            "svc", config(), b"secret"
        ).configuration_fingerprint
        for name, config in (
            ("static", _static),
            ("adaptive", _adaptive),
            ("pipeline", _pipeline),
        )
    }

    assert fingerprints == {
        "static": "8c439a10e74dc1900e53dce80a366d2a0e871b36586cea01cbdeb019fa38ac46",
        # The explicit library version is the migration boundary: 1.5.0 -> 2.0.0.
        "adaptive": "470baa6cc1e43a07d79fa0a90c368d8edbb3bd0b23de1650137de2a357de618e",
        "pipeline": "37503943b07ed3df557576be5aade82a0e05a705d35928a8e98293d72985f7f0",
    }


def test_a_new_commit_of_a_git_installed_library_invalidates_checkpoints(monkeypatch):
    installed = metadata.distribution

    def pinned(commit):
        class Pinned:
            version = installed("aberrant").version

            def read_text(self, name):
                return (
                    json.dumps(
                        {
                            "url": "https://example.invalid/aberrant.git",
                            "vcs_info": {"vcs": "git", "commit_id": commit},
                        }
                    )
                    if name == "direct_url.json"
                    else None
                )

        def distribution(name):
            return Pinned() if name == "aberrant" else installed(name)

        monkeypatch.setattr(metadata, "distribution", distribution)
        return RuntimeCheckpointCodec("svc", _pipeline(), b"secret").runtime_fingerprint

    assert pinned("a" * 40) != pinned("b" * 40)
