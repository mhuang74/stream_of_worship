CREATE TABLE "glue_standard_admission" (
	"id" integer PRIMARY KEY DEFAULT 1 NOT NULL,
	"closed" boolean DEFAULT false NOT NULL,
	"verified" jsonb,
	"pending_release_id" bigint,
	CONSTRAINT "glue_standard_admission_singleton" CHECK ("glue_standard_admission"."id" = 1)
);
--> statement-breakpoint
CREATE TABLE "glue_standard_releases" (
	"id" bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY (sequence name "glue_standard_releases_id_seq" INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 START WITH 1 CACHE 1),
	"fingerprint" text NOT NULL,
	"candidate" jsonb NOT NULL,
	"previous" jsonb NOT NULL,
	"status" text NOT NULL,
	"intents" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"finished_at" timestamp with time zone,
	CONSTRAINT "glue_standard_releases_status_check" CHECK ("glue_standard_releases"."status" IN ('staging', 'draining', 'promoting', 'recovering', 'verified', 'failed', 'deferred'))
);
--> statement-breakpoint
CREATE INDEX "idx_glue_standard_releases_fingerprint" ON "glue_standard_releases" USING btree ("fingerprint","status");
--> statement-breakpoint
INSERT INTO glue_standard_admission (id) VALUES (1);
--> statement-breakpoint
CREATE FUNCTION check_glue_standard_admission() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    paused boolean;
BEGIN
    -- Share the same row lock with other admissions, conflict with closure.
    -- Serializable writers that raced a closure retry against the new row.
    IF NEW.mode <> 'standard' OR NOT NEW.active THEN
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.active AND OLD.mode = 'standard' THEN
            RETURN NEW;
        END IF;
        -- Staging retries use a previously stored provider response.
        IF NEW.phase = 'staging' AND NEW.raw_response_r2_key IS NOT NULL
            AND NEW.raw_response_sha256 IS NOT NULL AND NEW.raw_response_bytes > 0 THEN
            RETURN NEW;
        END IF;
    END IF;

    SELECT closed INTO STRICT paused FROM glue_standard_admission WHERE id = 1 FOR SHARE;
    IF paused THEN
        RAISE EXCEPTION 'Standard generation is paused for deployment'
            USING ERRCODE = 'P0001', CONSTRAINT = 'glue_standard_admission_closed';
    END IF;
    RETURN NEW;
END;
$$;
--> statement-breakpoint
CREATE TRIGGER glue_standard_admission
BEFORE INSERT OR UPDATE OF active, mode ON glue_jobs
FOR EACH ROW EXECUTE FUNCTION check_glue_standard_admission();
