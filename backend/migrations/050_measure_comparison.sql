-- Versioned signed follow-up reports.
-- followup_reports keeps exactly one current row per order (the existing API
-- shape); every signature, including superseded ones, is retained here so a
-- signed order can never be overwritten without a recoverable history.
CREATE TABLE followup_report_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_code text NOT NULL REFERENCES retrofit_orders(code),
    version integer NOT NULL CHECK (version >= 1),
    observed_effect double precision NOT NULL,
    disposition text NOT NULL CHECK (disposition IN ('close_out','follow_up')),
    paired_rounds jsonb NOT NULL CHECK (jsonb_typeof(paired_rounds) = 'array'),
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    signed_by text NOT NULL,
    signed_at timestamptz NOT NULL DEFAULT now(),
    restored_from_version integer,
    superseded_at timestamptz,
    superseded_by text,
    UNIQUE (order_code, version)
);

CREATE INDEX followup_report_versions_order_version
    ON followup_report_versions (order_code, version DESC);

ALTER TABLE followup_reports
    ADD COLUMN IF NOT EXISTS report_version integer NOT NULL DEFAULT 1;
ALTER TABLE followup_reports
    ADD COLUMN IF NOT EXISTS restored_from_version integer;

-- Persisted measure-comparison recommendations: the exact cohort, per-order
-- effects, both weightings and the adoption basis at issue time.
CREATE TABLE measure_recommendation_snapshots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_pane_code text NOT NULL REFERENCES facade_panes(code),
    building_code text NOT NULL REFERENCES buildings(code),
    weighting text NOT NULL CHECK (weighting IN ('equal_order','patrol_volume')),
    measures_filter jsonb NOT NULL CHECK (jsonb_typeof(measures_filter) = 'array'),
    status text NOT NULL CHECK (status IN ('recommended','insufficient_evidence')),
    recommendation jsonb,
    comparison jsonb NOT NULL CHECK (jsonb_typeof(comparison) = 'object'),
    basis jsonb NOT NULL CHECK (jsonb_typeof(basis) = 'object'),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX measure_recommendation_target
    ON measure_recommendation_snapshots (target_pane_code, id DESC);
