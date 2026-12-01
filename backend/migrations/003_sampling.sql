ALTER TABLE users DROP CONSTRAINT users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('analyst','reviewer','reader','inspector'));

CREATE TABLE sampling_plans (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL UNIQUE REFERENCES runs(id),
    created_by uuid NOT NULL REFERENCES users(id),
    strata_count integer NOT NULL CHECK (strata_count BETWEEN 1 AND 8),
    per_stratum integer NOT NULL CHECK (per_stratum BETWEEN 1 AND 50),
    slots_per_shift integer NOT NULL CHECK (slots_per_shift BETWEEN 1 AND 12),
    seed bigint NOT NULL,
    population integer NOT NULL CHECK (population >= 1),
    sample_size integer NOT NULL CHECK (sample_size >= 1),
    frame_sha256 char(64) NOT NULL,
    basis jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE inspection_tasks (
    id uuid PRIMARY KEY,
    plan_id uuid NOT NULL REFERENCES sampling_plans(id),
    item_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('sampled','urgent')),
    urgent boolean NOT NULL DEFAULT false,
    stratum integer,
    inclusion_prob double precision,
    weight double precision,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','claimed','receipted')),
    shift_no integer NOT NULL CHECK (shift_no >= 1),
    slot_no integer CHECK (slot_no >= 1),
    deferred_from integer,
    claimed_by uuid REFERENCES users(id),
    claimed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (plan_id, item_id),
    CHECK (kind = 'sampled' OR urgent),
    CHECK ((kind = 'sampled') = (stratum IS NOT NULL AND inclusion_prob IS NOT NULL AND weight IS NOT NULL)),
    CHECK ((state = 'pending') = (claimed_by IS NULL AND claimed_at IS NULL AND slot_no IS NULL))
);
CREATE UNIQUE INDEX tasks_slot ON inspection_tasks (plan_id, shift_no, slot_no) WHERE slot_no IS NOT NULL;
CREATE INDEX tasks_board ON inspection_tasks (plan_id, shift_no, created_at, id);
CREATE INDEX tasks_open ON inspection_tasks (plan_id, shift_no) WHERE state <> 'receipted';

CREATE TABLE receipts (
    id uuid PRIMARY KEY,
    task_id uuid NOT NULL UNIQUE REFERENCES inspection_tasks(id),
    plan_id uuid NOT NULL REFERENCES sampling_plans(id),
    item_id text NOT NULL,
    result text NOT NULL CHECK (result IN ('pass','defect')),
    note text,
    shift_no integer NOT NULL,
    submitted_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX receipts_plan ON receipts (plan_id, created_at, id);

CREATE TABLE urgent_reports (
    id uuid PRIMARY KEY,
    plan_id uuid NOT NULL REFERENCES sampling_plans(id),
    task_id uuid NOT NULL REFERENCES inspection_tasks(id),
    item_id text NOT NULL,
    workstation text NOT NULL,
    note text,
    reported_by uuid NOT NULL REFERENCES users(id),
    receipt_id uuid REFERENCES receipts(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (plan_id, item_id)
);
CREATE INDEX urgent_reports_plan ON urgent_reports (plan_id, created_at, id);
