ALTER TABLE "render_jobs" ALTER COLUMN "template" SET DEFAULT 'midnight';--> statement-breakpoint
ALTER TABLE "user_settings" ALTER COLUMN "default_video_template" SET DEFAULT 'midnight';--> statement-breakpoint
UPDATE "user_settings" SET "default_video_template" = 'midnight' WHERE "default_video_template" IN ('dark', 'gradient_warm', 'gradient_blue');
