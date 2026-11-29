CREATE TABLE "glue_notifications" (
	"id" uuid PRIMARY KEY NOT NULL,
	"job_id" uuid NOT NULL,
	"user_id" bigint NOT NULL,
	"songset_id" text NOT NULL,
	"kind" text NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "glue_notifications_job_id_unique" UNIQUE("job_id"),
	CONSTRAINT "glue_notifications_kind_check" CHECK ("glue_notifications"."kind" IN ('ready', 'failed'))
);
--> statement-breakpoint
ALTER TABLE "glue_jobs" DROP CONSTRAINT "glue_jobs_target_items_check";--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD COLUMN "mode" text DEFAULT 'standard' NOT NULL;--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD COLUMN "version_number" integer;--> statement-breakpoint
UPDATE "glue_jobs" AS j SET "version_number" = numbered.rn
FROM (
  SELECT "id", row_number() OVER (
    PARTITION BY "songset_id", "target", coalesce("from_item_id", '')
    ORDER BY "created_at", "id"
  ) AS rn
  FROM "glue_jobs"
) AS numbered
WHERE j."id" = numbered."id";--> statement-breakpoint
ALTER TABLE "glue_jobs" ALTER COLUMN "take_mode" SET DEFAULT 'new-take';--> statement-breakpoint
ALTER TABLE "glue_jobs" ALTER COLUMN "pending_take_id" DROP NOT NULL;--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD COLUMN "next_poll_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD COLUMN "dismissed_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "glue_paid_attempts" ADD COLUMN "mode" text DEFAULT 'standard' NOT NULL;--> statement-breakpoint
ALTER TABLE "glue_takes" ADD COLUMN "purged_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "glue_takes" ADD COLUMN "audio_bytes" bigint;--> statement-breakpoint
UPDATE "glue_takes" SET "audio_bytes" = NULLIF("metrics_json"::jsonb -> 'audioBytes', 'null')::bigint
WHERE "metrics_json" <> '{}' AND jsonb_typeof("metrics_json"::jsonb -> 'audioBytes') = 'number';--> statement-breakpoint
UPDATE "glue_paid_attempts" AS a SET "state" = 'released', "released_at" = now()
WHERE a."state" = 'reserved' AND (
  a."glue_job_id" IS NULL OR NOT EXISTS (
    SELECT 1 FROM "glue_jobs" j WHERE j."id" = a."glue_job_id" AND j."active"
  )
);--> statement-breakpoint
ALTER TABLE "glue_notifications" ADD CONSTRAINT "glue_notifications_job_id_glue_jobs_id_fk" FOREIGN KEY ("job_id") REFERENCES "public"."glue_jobs"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "glue_notifications" ADD CONSTRAINT "glue_notifications_user_id_user_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."user"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "glue_notifications" ADD CONSTRAINT "glue_notifications_songset_id_songsets_id_fk" FOREIGN KEY ("songset_id") REFERENCES "public"."songsets"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "idx_glue_notifications_user_created" ON "glue_notifications" USING btree ("user_id","created_at" DESC NULLS LAST);--> statement-breakpoint
UPDATE "glue_jobs" SET "boundary_item_id" = NULL
WHERE "boundary_item_id" IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM "songset_items" i WHERE i."id" = "glue_jobs"."boundary_item_id");--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_boundary_item_id_songset_items_id_fk" FOREIGN KEY ("boundary_item_id") REFERENCES "public"."songset_items"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
CREATE UNIQUE INDEX "uq_glue_jobs_version" ON "glue_jobs" USING btree ("songset_id","target",coalesce("from_item_id", ''),"version_number");--> statement-breakpoint
CREATE INDEX "idx_glue_jobs_poll_due" ON "glue_jobs" USING btree ("next_poll_at") WHERE "glue_jobs"."active";--> statement-breakpoint
CREATE INDEX "idx_glue_paid_attempts_user_mode_window" ON "glue_paid_attempts" USING btree ("user_id","mode","state","created_at" DESC NULLS LAST,"consumed_at" DESC NULLS LAST);--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_mode_check" CHECK ("glue_jobs"."mode" IN ('fast', 'standard'));--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_version_number_check" CHECK ("glue_jobs"."version_number" IS NULL OR "glue_jobs"."version_number" >= 1);--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_dismissed_check" CHECK ("glue_jobs"."dismissed_at" IS NULL OR "glue_jobs"."active" = false);--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_target_items_check" CHECK (
      ("glue_jobs"."target" = 'junction' AND "glue_jobs"."from_item_id" IS NOT NULL AND "glue_jobs"."to_item_id" IS NOT NULL AND "glue_jobs"."boundary_item_id" IS NULL)
      OR ("glue_jobs"."target" IN ('intro', 'outro') AND "glue_jobs"."from_item_id" IS NULL AND "glue_jobs"."to_item_id" IS NULL)
    );--> statement-breakpoint
ALTER TABLE "glue_paid_attempts" ADD CONSTRAINT "glue_paid_attempts_mode_check" CHECK ("glue_paid_attempts"."mode" IN ('fast', 'standard'));
