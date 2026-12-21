-- Allow component_graph strategy rows in monitoring_evidence on databases
-- upgraded from the v1.0.0 baseline.
ALTER TABLE monitoring_evidence
    DROP CONSTRAINT IF EXISTS ck_monitoring_evidence_strategy_payload,
    ADD CONSTRAINT ck_monitoring_evidence_strategy_payload CHECK (
        (strategy = 'static_baseline' AND p_value IS NOT NULL) OR
        (strategy IN ('adaptive_stream', 'component_graph')
         AND anomaly_score IS NOT NULL
         AND anomaly_score <> 'NaN'::double precision
         AND anomaly_score NOT IN ('Infinity'::double precision, '-Infinity'::double precision))
    );
