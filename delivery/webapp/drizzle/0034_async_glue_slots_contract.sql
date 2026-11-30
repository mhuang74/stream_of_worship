ALTER TABLE "glue_jobs" DROP CONSTRAINT "glue_jobs_version_number_check";--> statement-breakpoint
WITH target_max AS (
  SELECT "songset_id", "target", coalesce("from_item_id", '') AS "target_key", coalesce(max("version_number"), 0) AS "max_version"
  FROM "glue_jobs"
  GROUP BY "songset_id", "target", coalesce("from_item_id", '')
), numbered AS (
  SELECT j."id",
         m."max_version" + row_number() OVER (
           PARTITION BY j."songset_id", j."target", coalesce(j."from_item_id", '')
           ORDER BY j."version_number" NULLS LAST, j."created_at", j."id"
         ) AS "version_number"
  FROM "glue_jobs" j
  JOIN target_max m
    ON m."songset_id" = j."songset_id"
   AND m."target" = j."target"
   AND m."target_key" = coalesce(j."from_item_id", '')
  WHERE j."version_number" IS NULL
)
UPDATE "glue_jobs" j SET "version_number" = n."version_number"
FROM numbered n WHERE j."id" = n."id";--> statement-breakpoint
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM "glue_jobs" WHERE "version_number" IS NULL) THEN
    RAISE EXCEPTION 'glue_jobs.version_number still contains NULL after backfill';
  END IF;
END $$;--> statement-breakpoint
ALTER TABLE "glue_jobs" ALTER COLUMN "version_number" SET NOT NULL;--> statement-breakpoint
DROP INDEX IF EXISTS "uq_glue_jobs_active_per_user";--> statement-breakpoint
ALTER TABLE "glue_jobs" DROP CONSTRAINT IF EXISTS "glue_jobs_take_mode_check";--> statement-breakpoint
ALTER TABLE "glue_jobs" DROP COLUMN "take_mode";--> statement-breakpoint
ALTER TABLE "glue_jobs" ADD CONSTRAINT "glue_jobs_version_number_check" CHECK ("glue_jobs"."version_number" >= 1);