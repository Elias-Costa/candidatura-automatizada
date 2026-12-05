import psycopg


def initialize_database(database_url: str) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        # Serializa a inicialização se dois processos subirem ao mesmo tempo.
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtext('candidatura.schema_migrations'))"
        )
        connection.execute("CREATE SCHEMA IF NOT EXISTS candidatura")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS candidatura.schema_migrations (
                version integer PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO candidatura.schema_migrations (version) VALUES (1)
            ON CONFLICT (version) DO NOTHING
            """
        )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 2"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.settings (
                    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                    enabled_sources text[] NOT NULL DEFAULT '{}',
                    blocked_data text[] NOT NULL DEFAULT '{RG,CPF}',
                    authorized_destinations text[] NOT NULL DEFAULT '{}',
                    requirements text[] NOT NULL DEFAULT '{}',
                    preferences text[] NOT NULL DEFAULT '{}'
                )
                """
            )
            connection.execute("INSERT INTO candidatura.settings DEFAULT VALUES")
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (2)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 3"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.jobs (
                    source text NOT NULL,
                    external_id text NOT NULL,
                    title text NOT NULL,
                    company text NOT NULL,
                    description text NOT NULL,
                    link text NOT NULL,
                    collected_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (source, external_id)
                )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (3)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 4"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.jobs
                    ADD COLUMN triage_status text NOT NULL DEFAULT 'pending',
                    ADD COLUMN triage_reason text,
                    ADD CONSTRAINT jobs_triage_state CHECK (
                        (triage_status IN ('pending', 'ready_for_screening') AND triage_reason IS NULL)
                        OR (triage_status = 'awaiting_review' AND triage_reason IS NOT NULL)
                    )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (4)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 5"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.jobs
                    ADD COLUMN work_mode text CHECK (work_mode IN ('remoto', 'híbrido', 'presencial')),
                    DROP CONSTRAINT jobs_triage_state,
                    ADD CONSTRAINT jobs_triage_state CHECK (
                        (triage_status = 'pending' AND triage_reason IS NULL)
                        OR triage_status = 'ready_for_screening'
                        OR (triage_status IN ('awaiting_review', 'discarded') AND triage_reason IS NOT NULL)
                    )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (5)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 6"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.profile_assessments (
                    source text NOT NULL,
                    external_id text NOT NULL,
                    decision text NOT NULL CHECK (decision IN ('selected', 'discarded', 'awaiting_review')),
                    reason text NOT NULL,
                    evidence text[] NOT NULL,
                    PRIMARY KEY (source, external_id),
                    FOREIGN KEY (source, external_id) REFERENCES candidatura.jobs (source, external_id)
                )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (6)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 7"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.resume_versions (
                    version_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                    source text NOT NULL,
                    external_id text NOT NULL,
                    claims jsonb NOT NULL,
                    UNIQUE (source, external_id),
                    FOREIGN KEY (source, external_id) REFERENCES candidatura.jobs (source, external_id)
                )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (7)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 8"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.resume_versions
                    ADD COLUMN fidelity_checked boolean NOT NULL DEFAULT false
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (8)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 9"
        ).fetchone() is None:
            connection.execute(
                "ALTER TABLE candidatura.jobs ADD COLUMN resume_usage_paused_at timestamptz"
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (9)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 10"
        ).fetchone() is None:
            connection.execute(
                "ALTER TABLE candidatura.jobs ADD COLUMN application_review_reason text"
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (10)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 11"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.jobs
                    ADD COLUMN application_closed_at timestamptz,
                    ADD COLUMN application_closed_reason text,
                    ADD CONSTRAINT jobs_application_closure CHECK (
                        (application_closed_at IS NULL) = (application_closed_reason IS NULL)
                    )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (11)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 12"
        ).fetchone() is None:
            connection.execute(
                "ALTER TABLE candidatura.settings ADD COLUMN application_answers jsonb NOT NULL DEFAULT '[]'"
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (12)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 13"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.resume_versions
                    ADD CONSTRAINT resume_versions_job_version_key UNIQUE (source, external_id, version_id);
                ALTER TABLE candidatura.jobs
                    ADD COLUMN application_attempt_id uuid UNIQUE,
                    ADD COLUMN application_resume_version_id uuid,
                    ADD COLUMN application_started_at timestamptz,
                    ADD COLUMN application_confirmed_at timestamptz,
                    ADD COLUMN application_receipt text,
                    ADD CONSTRAINT jobs_application_resume_version_fkey
                        FOREIGN KEY (source, external_id, application_resume_version_id)
                        REFERENCES candidatura.resume_versions (source, external_id, version_id),
                    ADD CONSTRAINT jobs_application_attempt CHECK (
                        (application_attempt_id IS NULL) = (application_resume_version_id IS NULL)
                        AND (application_attempt_id IS NULL) = (application_started_at IS NULL)
                        AND (application_confirmed_at IS NULL) = (application_receipt IS NULL)
                        AND (application_confirmed_at IS NULL OR application_attempt_id IS NOT NULL)
                    )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (13)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 14"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.daily_collections (
                    local_date date PRIMARY KEY,
                    started_at timestamptz NOT NULL,
                    status text NOT NULL DEFAULT 'started',
                    queried_sources text[],
                    new_job_count integer,
                    CHECK (
                        (status = 'completed' AND queried_sources IS NOT NULL
                            AND new_job_count IS NOT NULL AND new_job_count >= 0)
                        OR (status IN ('started', 'paused', 'failed')
                            AND queried_sources IS NULL AND new_job_count IS NULL)
                    )
                )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (14)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 15"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.jobs
                    ADD COLUMN application_link text,
                    ADD COLUMN manual_status text,
                    ADD COLUMN manual_decided_at timestamptz,
                    ADD CONSTRAINT jobs_manual_decision CHECK (
                        (manual_status IS NULL) = (manual_decided_at IS NULL)
                        AND manual_status IN ('discarded', 'completed')
                    )
                """
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (15)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 16"
        ).fetchone() is None:
            connection.execute(
                "ALTER TABLE candidatura.settings ADD COLUMN filter_blocked_data boolean NOT NULL DEFAULT false"
            )
            connection.execute(
                "INSERT INTO candidatura.schema_migrations (version) VALUES (16)"
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 17"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.jobs
                    ADD COLUMN expires_at timestamptz,
                    ADD COLUMN listing_revision bigint NOT NULL DEFAULT 1,
                    ADD COLUMN matched_preferences text[] NOT NULL DEFAULT '{}';
                ALTER TABLE candidatura.profile_assessments
                    ADD COLUMN listing_revision bigint NOT NULL DEFAULT 1;
                UPDATE candidatura.jobs SET matched_preferences = ARRAY['trabalho remoto']
                WHERE work_mode = 'remoto';
                INSERT INTO candidatura.schema_migrations (version) VALUES (17);
                """
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 18"
        ).fetchone() is None:
            connection.execute(
                """
                CREATE TABLE candidatura.candidate_profile (
                    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                    revision bigint NOT NULL DEFAULT 0,
                    selection_condition text NOT NULL,
                    portfolio_url text,
                    resumes jsonb NOT NULL DEFAULT '[]'::jsonb
                );
                INSERT INTO candidatura.candidate_profile (selection_condition) VALUES (
                    'Recomendar quando os currículos demonstrarem experiência com os requisitos técnicos obrigatórios da vaga.'
                );
                ALTER TABLE candidatura.settings
                    ADD COLUMN requirement_options text[] NOT NULL DEFAULT ARRAY['Trabalho remoto'],
                    ADD COLUMN preference_options text[] NOT NULL DEFAULT ARRAY['Trabalho remoto'];
                UPDATE candidatura.settings
                SET requirement_options = requirement_options || requirements,
                    preference_options = preference_options || preferences;
                ALTER TABLE candidatura.profile_assessments ADD COLUMN profile_revision bigint;
                INSERT INTO candidatura.schema_migrations (version) VALUES (18);
                """
            )
        if connection.execute(
            "SELECT 1 FROM candidatura.schema_migrations WHERE version = 19"
        ).fetchone() is None:
            connection.execute(
                """
                ALTER TABLE candidatura.settings ADD COLUMN publication_period text NOT NULL DEFAULT '7d'
                    CHECK (publication_period IN ('24h', '7d', '15d'));
                ALTER TABLE candidatura.jobs ADD COLUMN published_at timestamptz;
                ALTER TABLE candidatura.candidate_profile ADD COLUMN prepared_search jsonb;
                INSERT INTO candidatura.schema_migrations (version) VALUES (19);
                """
            )


def read_schema_version(database_url: str) -> int | None:
    with psycopg.connect(database_url, connect_timeout=5) as connection:
        row = connection.execute(
            "SELECT max(version) FROM candidatura.schema_migrations"
        ).fetchone()
        return row[0] if row is not None else None
