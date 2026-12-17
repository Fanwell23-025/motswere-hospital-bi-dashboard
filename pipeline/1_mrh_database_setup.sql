-- 1_mrh_database_setup.sql : run ONCE on an empty PostgreSQL database (create it first: CREATE DATABASE mrh_bi_proto;)
-- It creates the tables, the four access roles with row-level security, and a Power BI view.
-- Passwords for the roles are not set here. Add them yourself if you want to log in as those roles.

-- ===== PART 1: TABLES =====
-- 01_schema.sql : star schema for the hospital BI prototype.
-- Run once against an empty database:  psql -d mrh_bi_proto -f sql/01_schema.sql
-- Safe to re-run: every statement is idempotent.

CREATE SCHEMA IF NOT EXISTS bi;

-- ---------------------------------------------------------------- dimensions

CREATE TABLE IF NOT EXISTS bi.dim_date (
    date_key     integer PRIMARY KEY,           -- yyyymmdd
    date         date    NOT NULL UNIQUE,
    year         smallint NOT NULL,
    quarter      smallint NOT NULL,
    month        smallint NOT NULL,
    month_name   text    NOT NULL,
    year_month   text    NOT NULL,              -- e.g. 2025-03, sorts correctly
    week         smallint NOT NULL,
    day_of_week  smallint NOT NULL,             -- 1 = Monday
    day_name     text    NOT NULL,
    is_weekend   boolean NOT NULL
);

CREATE TABLE IF NOT EXISTS bi.dim_department (
    department_key  serial PRIMARY KEY,
    department_code text   NOT NULL UNIQUE,
    department_name text   NOT NULL,
    bed_capacity    integer NOT NULL CHECK (bed_capacity >= 0),
    is_inpatient    boolean NOT NULL
);

CREATE TABLE IF NOT EXISTS bi.dim_triage_category (
    triage_key                  smallint PRIMARY KEY,
    category                    text NOT NULL UNIQUE,
    target_minutes_to_clinician integer NOT NULL
);

CREATE TABLE IF NOT EXISTS bi.dim_diagnosis_group (
    diagnosis_key   smallint PRIMARY KEY,
    diagnosis_group text NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS bi.dim_disposition (
    disposition_key smallint PRIMARY KEY,
    disposition     text NOT NULL UNIQUE
);

-- ---------------------------------------------------------------- facts

-- One row per episode: an A&E attendance, or an inpatient admission.
CREATE TABLE IF NOT EXISTS bi.fact_encounter (
    encounter_key       bigserial PRIMARY KEY,
    encounter_id        text     NOT NULL UNIQUE,
    encounter_type      text     NOT NULL CHECK (encounter_type IN ('AE', 'IP')),
    patient_hash        text     NOT NULL,        -- salted hash only. No name, no national ID.
    department_key      integer  NOT NULL REFERENCES bi.dim_department,
    start_date_key      integer  NOT NULL REFERENCES bi.dim_date,
    start_ts            timestamp NOT NULL,       -- A&E arrival, or inpatient admission
    triage_ts           timestamp,                -- A&E only
    seen_ts             timestamp,                -- A&E only: first clinician review
    end_ts              timestamp,                -- departure or discharge; NULL while still admitted
    triage_key          smallint REFERENCES bi.dim_triage_category,   -- A&E only
    diagnosis_key       smallint NOT NULL REFERENCES bi.dim_diagnosis_group,
    disposition_key     smallint NOT NULL REFERENCES bi.dim_disposition,
    wait_minutes        numeric(8,1) CHECK (wait_minutes >= 0),        -- triage to clinician, A&E only
    length_of_stay_hours numeric(9,2) CHECK (length_of_stay_hours >= 0),
    readmitted_30d      boolean,                  -- inpatient only
    is_carry_over       boolean NOT NULL DEFAULT false,  -- admitted before the extract period began
    source_encounter_id text,                     -- inpatient episodes that began in A&E
    data_origin         text    NOT NULL CHECK (data_origin IN ('kaggle', 'synthetic')),
    CONSTRAINT chk_end_after_start CHECK (end_ts IS NULL OR end_ts >= start_ts)
);
CREATE INDEX IF NOT EXISTS ix_fact_encounter_dept_date ON bi.fact_encounter (department_key, start_date_key);

-- One row per department per day. Precomputed so bed occupancy is cheap in Power BI.
CREATE TABLE IF NOT EXISTS bi.fact_daily_activity (
    date_key        integer NOT NULL REFERENCES bi.dim_date,
    department_key  integer NOT NULL REFERENCES bi.dim_department,
    arrivals        integer NOT NULL CHECK (arrivals >= 0),   -- A&E attendances, or inpatient admissions
    departures      integer NOT NULL CHECK (departures >= 0), -- A&E departures, or inpatient discharges (all exits)
    occupied_beds   integer,                                  -- inpatient: census at end of day
    available_beds  integer,                                  -- inpatient only
    data_origin     text NOT NULL CHECK (data_origin IN ('kaggle', 'synthetic')),
    PRIMARY KEY (date_key, department_key)
);

CREATE TABLE IF NOT EXISTS bi.fact_staffing (
    date_key        integer NOT NULL REFERENCES bi.dim_date,
    shift           text    NOT NULL CHECK (shift IN ('morning', 'afternoon', 'night')),
    department_key  integer NOT NULL REFERENCES bi.dim_department,
    nurses_on_duty  integer NOT NULL CHECK (nurses_on_duty >= 0),
    doctors_on_duty integer NOT NULL CHECK (doctors_on_duty >= 0),
    overtime_hours  numeric(6,1) NOT NULL CHECK (overtime_hours >= 0),
    patients_covered integer NOT NULL CHECK (patients_covered >= 0), -- inpatient: census that day; A&E: arrivals in the shift
    data_origin     text NOT NULL CHECK (data_origin IN ('kaggle', 'synthetic')),
    PRIMARY KEY (date_key, shift, department_key)
);

-- ---------------------------------------------------------------- pipeline logs

CREATE TABLE IF NOT EXISTS bi.etl_run_log (
    log_id     bigserial PRIMARY KEY,
    run_id     uuid NOT NULL,
    step       text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    rows_in    integer,
    rows_out   integer,
    notes      text
);

CREATE TABLE IF NOT EXISTS bi.dq_issue_log (
    log_id        bigserial PRIMARY KEY,
    run_id        uuid NOT NULL,
    table_name    text NOT NULL,
    issue_type    text NOT NULL,
    rows_affected integer NOT NULL,
    action_taken  text NOT NULL
);

-- Which departments each BI role may see. Used by the row-level security policies.
CREATE TABLE IF NOT EXISTS bi.role_department_access (
    role_name       text NOT NULL,
    department_code text NOT NULL,
    PRIMARY KEY (role_name, department_code)
);

-- ---------------------------------------------------------------- reference data
-- South African Triage Scale target times to first clinician contact (EMSSA, 2012).
INSERT INTO bi.dim_triage_category VALUES
    (1, 'red', 0), (2, 'orange', 10), (3, 'yellow', 60), (4, 'green', 240)
ON CONFLICT DO NOTHING;

INSERT INTO bi.dim_diagnosis_group VALUES
    (1, 'Infectious and parasitic'), (2, 'Respiratory'), (3, 'Circulatory'),
    (4, 'Injury and trauma'), (5, 'Digestive'), (6, 'Maternal and obstetric'),
    (7, 'Perinatal and neonatal'), (8, 'Neoplasms'), (9, 'Other'),
    (10, 'Unclassified')
ON CONFLICT DO NOTHING;

INSERT INTO bi.dim_disposition VALUES
    (1, 'discharged'), (2, 'admitted'), (3, 'referred'),
    (4, 'left_without_being_seen'), (5, 'died'), (6, 'in_hospital'), (7, 'unknown')
ON CONFLICT DO NOTHING;

-- Comments, so the model documents itself (shown by most database tools).
COMMENT ON SCHEMA bi IS 'Analytical store for the CET3009 BI prototype. All patient data is synthetic.';
COMMENT ON COLUMN bi.fact_encounter.patient_hash IS 'Salted SHA-256 of the patient reference. The raw reference and any national ID never enter this database.';
COMMENT ON COLUMN bi.fact_encounter.wait_minutes IS 'A&E only: minutes from triage to first clinician review.';
COMMENT ON COLUMN bi.fact_encounter.readmitted_30d IS 'Inpatient only: true if the same patient was discharged alive within the previous 30 days.';
COMMENT ON COLUMN bi.fact_encounter.is_carry_over IS 'True for patients already in hospital when the extract period began.';
COMMENT ON COLUMN bi.fact_encounter.data_origin IS 'kaggle or synthetic. This build uses synthetic only.';
COMMENT ON COLUMN bi.fact_daily_activity.occupied_beds IS 'Inpatient census at the end of the day. Can exceed available_beds: the hospital runs over capacity.';
COMMENT ON COLUMN bi.fact_staffing.patients_covered IS 'Inpatient wards: census that day. A&E: arrivals during the shift.';
COMMENT ON TABLE bi.dim_triage_category IS 'South African Triage Scale colours and target minutes to first clinician (EMSSA, 2012).';

-- ===== PART 2: ROLES AND ROW-LEVEL SECURITY =====
-- 02_roles.sql : role-based access and row-level security.
-- Run as a superuser after 01_schema.sql. Passwords are set separately (never in this file):
--   ALTER ROLE bi_exec PASSWORD '...';  (and so on)
-- Design (see Section 3 of Assignment 1): the IT administrator keeps the system running but has no
-- business reading clinical records, so that role gets NO select on any fact table.

DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['bi_exec','bi_ops','bi_clinical','bi_it_admin'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN EXECUTE format('CREATE ROLE %I NOLOGIN', r); END IF;
  END LOOP;
END $$;

GRANT USAGE ON SCHEMA bi TO bi_exec, bi_ops, bi_clinical, bi_it_admin;

-- Dimensions are reference data: everyone who reports can read them.
GRANT SELECT ON bi.dim_date, bi.dim_department, bi.dim_triage_category, bi.dim_diagnosis_group, bi.dim_disposition
  TO bi_exec, bi_ops, bi_clinical;

-- Executive and operations: aggregates across all departments. No patient_hash.
GRANT SELECT ON bi.fact_daily_activity, bi.fact_staffing TO bi_exec, bi_ops;
GRANT SELECT (encounter_key, encounter_id, encounter_type, department_key, start_date_key, start_ts, triage_ts,
              seen_ts, end_ts, triage_key, diagnosis_key, disposition_key, wait_minutes, length_of_stay_hours,
              readmitted_30d, is_carry_over, data_origin)
  ON bi.fact_encounter TO bi_exec, bi_ops, bi_clinical;

-- Clinical / M&E: encounter detail for their own departments only, still without patient_hash.
GRANT SELECT ON bi.fact_daily_activity TO bi_clinical;

-- IT administration: pipeline logs only.
GRANT SELECT ON bi.etl_run_log, bi.dq_issue_log TO bi_it_admin, bi_exec;

-- Row-level security
ALTER TABLE bi.fact_encounter ENABLE ROW LEVEL SECURITY;
ALTER TABLE bi.fact_encounter FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS p_all_depts ON bi.fact_encounter;
CREATE POLICY p_all_depts ON bi.fact_encounter FOR SELECT TO bi_exec, bi_ops USING (true);

DROP POLICY IF EXISTS p_clinical_own_depts ON bi.fact_encounter;
CREATE POLICY p_clinical_own_depts ON bi.fact_encounter FOR SELECT TO bi_clinical
  USING (department_key IN (
    SELECT d.department_key FROM bi.dim_department d
    JOIN bi.role_department_access a ON a.department_code = d.department_code
    WHERE a.role_name = current_user));

-- The access table drives the policy. For the prototype the clinical analyst sees A&E and Medical only,
-- which lets the demo show the policy working. Change these rows to change who sees what.
INSERT INTO bi.role_department_access VALUES ('bi_clinical','AE'), ('bi_clinical','MED') ON CONFLICT DO NOTHING;
GRANT SELECT ON bi.role_department_access TO bi_clinical;
GRANT SELECT ON bi.dim_department TO bi_clinical;

-- ===== PART 3: POWER BI VIEW =====
-- powerbi_views.sql : optional friendly views. Power BI can also import the tables directly.
-- Views expose NO patient_hash. Run after 01 and 02.
CREATE OR REPLACE VIEW bi.v_ae_encounter AS
SELECT e.encounter_key, e.encounter_id, e.start_date_key, e.start_ts, e.triage_ts, e.seen_ts, e.end_ts,
       t.category AS triage, t.target_minutes_to_clinician, g.diagnosis_group, o.disposition,
       e.wait_minutes, e.length_of_stay_hours,
       (e.wait_minutes <= t.target_minutes_to_clinician) AS within_target
FROM bi.fact_encounter e
JOIN bi.dim_triage_category t USING (triage_key)
JOIN bi.dim_diagnosis_group g USING (diagnosis_key)
JOIN bi.dim_disposition o USING (disposition_key)
WHERE e.encounter_type = 'AE';
GRANT SELECT ON bi.v_ae_encounter TO bi_exec, bi_ops, bi_clinical;

-- ===== PART 4: REAL BENCHMARK DATA (NHS England, Public Health Scotland) AND KAGGLE DRILL-THROUGH TABLES =====
-- The simulated MRH A&E activity is stored in the same monthly table as the real NHS and Scottish data,
-- so the MRH prototype can be benchmarked against thousands of real provider-months.

CREATE TABLE IF NOT EXISTS bi.dim_provider (
    provider_key   serial PRIMARY KEY,
    provider_code  text NOT NULL UNIQUE,
    provider_name  text NOT NULL,
    region         text,
    country        text NOT NULL,
    source         text NOT NULL,
    is_simulated   boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS bi.fact_ae_monthly (
    provider_key         integer NOT NULL REFERENCES bi.dim_provider,
    month_date_key       integer NOT NULL REFERENCES bi.dim_date,      -- first day of the month, yyyymmdd
    attendances_all      integer NOT NULL CHECK (attendances_all >= 0),
    attendances_type1    integer,                                      -- major A&E departments (England only)
    breaches_4h          integer,                                      -- attendances that took longer than 4 hours
    breaches_4h_type1    integer,
    emergency_admissions integer,
    dta_waits_4h         integer,                                      -- waits over 4 h from decision to admit to admission (England only)
    dta_waits_12h        integer,                                      -- waits over 12 h from decision to admit (England only)
    breaches_12h_arrival integer,                                      -- stays over 12 h from arrival (Scotland and MRH simulation)
    data_origin          text NOT NULL CHECK (data_origin IN ('nhs_england', 'phs_scotland', 'simulated_mrh')),
    PRIMARY KEY (provider_key, month_date_key)
);

CREATE TABLE IF NOT EXISTS bi.dim_doctor (
    doctor_key      serial PRIMARY KEY,
    doctor_id       text NOT NULL UNIQUE,
    specialization  text,
    years_experience integer,
    hospital_branch text,
    data_origin     text NOT NULL DEFAULT 'kaggle'
);

CREATE TABLE IF NOT EXISTS bi.fact_appointment (
    appointment_key  serial PRIMARY KEY,
    appointment_id   text NOT NULL UNIQUE,
    doctor_key       integer REFERENCES bi.dim_doctor,
    date_key         integer NOT NULL REFERENCES bi.dim_date,
    appointment_time time,
    reason_for_visit text,
    status           text,
    data_origin      text NOT NULL DEFAULT 'kaggle'
);

CREATE TABLE IF NOT EXISTS bi.fact_kaggle_admission (
    admission_key        bigserial PRIMARY KEY,
    patient_hash         text NOT NULL,           -- hash of name, gender and blood type. Names are never loaded.
    hospital_name        text,
    medical_condition    text,
    admission_type       text,
    test_result          text,
    room_number          integer,
    admit_date_key       integer NOT NULL REFERENCES bi.dim_date,
    discharge_date_key   integer NOT NULL REFERENCES bi.dim_date,
    length_of_stay_days  integer NOT NULL CHECK (length_of_stay_days >= 0),
    readmitted_30d       boolean NOT NULL,
    data_origin          text NOT NULL DEFAULT 'kaggle'
);

-- Access: benchmark and drill-through tables are readable by the reporting roles. No patient_hash for anyone but the owner.
GRANT SELECT ON bi.dim_provider, bi.fact_ae_monthly, bi.dim_doctor, bi.fact_appointment TO bi_exec, bi_ops, bi_clinical;
GRANT SELECT (admission_key, hospital_name, medical_condition, admission_type, test_result, room_number,
              admit_date_key, discharge_date_key, length_of_stay_days, readmitted_30d, data_origin)
  ON bi.fact_kaggle_admission TO bi_exec, bi_ops, bi_clinical;

COMMENT ON TABLE bi.fact_ae_monthly IS 'Monthly A&E activity per provider. Real: NHS England (OGL v3.0) and Public Health Scotland (OGL v3.0). Simulated: MRH.';
COMMENT ON COLUMN bi.fact_ae_monthly.breaches_4h IS 'Attendances where the patient was not admitted, transferred or discharged within 4 hours of arrival.';

-- Percent within 4 hours, benchmark-ready (what Power BI reads).
CREATE OR REPLACE VIEW bi.v_ae_benchmark AS
SELECT p.provider_code, p.provider_name, p.region, p.country, p.is_simulated,
       d.date AS month, d.year, d.month AS month_no, f.data_origin,
       f.attendances_all, f.attendances_type1, f.breaches_4h, f.breaches_4h_type1, f.emergency_admissions, f.dta_waits_4h, f.dta_waits_12h, f.breaches_12h_arrival,
       CASE WHEN f.breaches_4h IS NOT NULL AND f.attendances_all > 0
            THEN round(100.0 * (f.attendances_all - f.breaches_4h) / f.attendances_all, 2) END AS pct_within_4h,
       CASE WHEN f.breaches_4h_type1 IS NOT NULL AND f.attendances_type1 > 0
            THEN round(100.0 * (f.attendances_type1 - f.breaches_4h_type1) / f.attendances_type1, 2) END AS pct_within_4h_type1
FROM bi.fact_ae_monthly f
JOIN bi.dim_provider p USING (provider_key)
JOIN bi.dim_date d ON d.date_key = f.month_date_key;
GRANT SELECT ON bi.v_ae_benchmark TO bi_exec, bi_ops, bi_clinical;
