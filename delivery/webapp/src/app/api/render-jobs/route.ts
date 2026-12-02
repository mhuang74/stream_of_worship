import { NextRequest, NextResponse } from "next/server";
import { auth } from "@/lib/auth";
import {
  createRenderJob,
  deleteRenderGlueArtifacts,
  failRenderJob,
} from "@/lib/render/job-manager";
import { dispatchToRenderWorker } from "@/lib/render/dispatcher";
import {
  SONGSET_MAX_SONGS,
  SONGSET_MAX_DURATION_SECONDS,
  VALID_FONT_FAMILIES,
  VALID_TEMPLATES,
} from "@/lib/constants";
import { normalizeTitleCardLines } from "@/lib/render/title-card-text";
import { ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE } from "@/lib/arrangements";
import {
  getSongsetRenderMetrics,
  SongsetRenderValidationError,
  type SongsetRenderMetrics,
} from "@/lib/db/songsets";
import { db } from "@/db";
import { renderJobs } from "@/db/schema";
import { eq, and, or, gte } from "drizzle-orm";
import { z } from "zod";
import { arrangedVideoLeadIn } from "@/lib/render/opening-timing";

const createRenderJobSchema = z.object({
  songsetId: z.string().min(1),
  template: z.enum(VALID_TEMPLATES as [string, ...string[]]).optional(),
  resolution: z.enum(["720p", "1080p"]).optional(),
  audioEnabled: z.boolean().optional(),
  videoEnabled: z.boolean().optional(),
  fontSizePreset: z.enum(["S", "M", "L", "XL"]).optional(),
  fontFamily: z.enum(VALID_FONT_FAMILIES as [string, ...string[]]).optional(),
  includeTitleCard: z.boolean().optional(),
  titleCardDurationSeconds: z.number().min(5).max(30).optional(),
  titleCardLines: z.array(z.string().max(200)).min(1).max(20).optional(),
});

/**
 * True when the insert lost the admission race on the partial unique index.
 *
 * Drizzle wraps driver failures: the constraint name and SQLSTATE 23505 live on
 * `err.cause`, not on the outer "Failed query: insert into ..." message, so a
 * plain `err.message.includes(...)` check turned a documented 409 into a 500.
 */
function isActiveRenderJobConflict(err: unknown): boolean {
  let current: unknown = err;
  for (let depth = 0; depth < 5 && current; depth += 1) {
    const candidate = current as {
      message?: unknown;
      constraint?: unknown;
      code?: unknown;
      cause?: unknown;
    };
    if (candidate.constraint === "uq_render_jobs_active_per_songset_user") {
      return true;
    }
    if (
      typeof candidate.message === "string" &&
      candidate.message.includes("uq_render_jobs_active_per_songset_user")
    ) {
      return true;
    }
    current = candidate.cause;
  }
  return false;
}

export async function POST(request: NextRequest) {
  try {
    const session = await auth.api.getSession({
      headers: request.headers,
    });

    if (!session?.user) {
      return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
    }

    const body = await request.json();
    const parsed = createRenderJobSchema.safeParse(body);

    if (!parsed.success) {
      return NextResponse.json(
        { error: "Invalid input", details: parsed.error.issues },
        { status: 400 }
      );
    }

    // Owner-scoped admission read (spec §2.7): arranged durations plus full
    // analysis validation for every saved arrangement.
    let metrics: SongsetRenderMetrics;
    try {
      metrics = await getSongsetRenderMetrics(
        parsed.data.songsetId,
        Number(session.user.id)
      );
    } catch (error) {
      if (error instanceof SongsetRenderValidationError) {
        if (error.code === "GLUE_NOT_READY") {
          // Blocking AI-transition preflight (spec §5.5): every unresolved
          // Junction and its remedies, ordered by Songset position.
          return NextResponse.json(
            { code: error.code, glues: error.glue?.glues ?? [] },
            { status: 409 }
          );
        }
        if (error.code !== "SONGSET_NOT_FOUND") {
          // Analysis/staleness failure: the stored arrangement must be
          // repaired or reset. Existing concurrent-job 409s are separate.
          return NextResponse.json(
            { error: ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE, code: error.code },
            { status: 409 }
          );
        }
      }
      // SONGSET_NOT_FOUND keeps its existing "Songset not found" 404 mapping
      // in the catch below.
      throw error;
    }

    if (metrics.songCount > SONGSET_MAX_SONGS) {
      return NextResponse.json(
        { error: `Songset exceeds maximum of ${SONGSET_MAX_SONGS} songs` },
        { status: 400 }
      );
    }

    if (
      metrics.songsetDurationSeconds != null &&
      metrics.songsetDurationSeconds + arrangedVideoLeadIn(metrics, parsed.data) >
        SONGSET_MAX_DURATION_SECONDS
    ) {
      return NextResponse.json(
        { error: `Songset exceeds maximum duration of ${Math.floor(SONGSET_MAX_DURATION_SECONDS / 60)} minutes` },
        { status: 400 }
      );
    }

    const twentyMinutesAgo = new Date(Date.now() - 20 * 60 * 1000);
    const activeJob = await db.query.renderJobs.findFirst({
      where: and(
        eq(renderJobs.songsetId, parsed.data.songsetId),
        eq(renderJobs.userId, Number(session.user.id)),
        or(eq(renderJobs.status, "queued"), eq(renderJobs.status, "running")),
        gte(renderJobs.createdAt, twentyMinutesAgo)
      ),
    });

    if (activeJob) {
      return NextResponse.json(
        {
          error: "A render job is already in progress for this songset",
          jobId: activeJob.id,
          estimatedTotalSeconds: activeJob.estimatedTotalSeconds,
          config: {
            audioEnabled: activeJob.audioEnabled,
            videoEnabled: activeJob.videoEnabled,
            fontFamily: activeJob.fontFamily,
          },
        },
        { status: 409 }
      );
    }

    let job;
    try {
      const titleCardLines = normalizeTitleCardLines(parsed.data.titleCardLines ?? []);
      job = await createRenderJob(Number(session.user.id), {
        ...parsed.data,
        titleCardLines: titleCardLines.length > 0 ? titleCardLines : undefined,
      });
    } catch (err) {
      // The arrangement can change between the admission read above and this
      // write; a second-pass analysis failure is the same client-visible 409.
      if (err instanceof SongsetRenderValidationError && err.code === "GLUE_NOT_READY") {
        return NextResponse.json(
          { code: err.code, glues: err.glue?.glues ?? [] },
          { status: 409 }
        );
      }
      if (err instanceof SongsetRenderValidationError && err.code === "SONGSET_TOO_LONG") {
        return NextResponse.json({ error: err.message }, { status: 400 });
      }
      if (
        err instanceof SongsetRenderValidationError &&
        err.code === "GLUE_SNAPSHOT_COPY_FAILED"
      ) {
        return NextResponse.json(
          { error: err.message, code: err.code },
          { status: 503 }
        );
      }
      if (
        err instanceof SongsetRenderValidationError &&
        err.code !== "SONGSET_NOT_FOUND"
      ) {
        return NextResponse.json(
          { error: err.message, code: err.code },
          { status: 409 }
        );
      }
      if (isActiveRenderJobConflict(err)) {
        return NextResponse.json(
          { error: "A render job is already in progress for this songset" },
          { status: 409 }
        );
      }
      throw err;
    }

    try {
      await dispatchToRenderWorker({
        jobId: job.id,
        songsetId: job.songsetId,
        userId: Number(session.user.id),
      });
    } catch (dispatchError) {
      console.error("Failed to dispatch render job to worker:", dispatchError);
      let failedJob = null;
      try {
        failedJob = await failRenderJob(
          job.id,
          Number(session.user.id),
          "Failed to dispatch render job to worker"
        );
      } catch (cleanupError) {
        console.error("Failed to mark orphaned job as failed:", cleanupError);
      }
      // Only a Render we proved was still queued never reached the worker. If
      // failRenderJob returned null the worker may already own the job, so its
      // snapshot copies must stay until that invocation finishes.
      if (failedJob) {
        await deleteRenderGlueArtifacts(job.id);
      }
      return NextResponse.json(
        { error: "Failed to dispatch render job" },
        { status: 500 }
      );
    }

    return NextResponse.json(job, { status: 201 });
  } catch (error) {
    console.error("Error creating render job:", error);
    
    if (error instanceof Error && error.message.includes("Songset not found")) {
      return NextResponse.json(
        { error: "Songset not found or access denied" },
        { status: 404 }
      );
    }
    
    return NextResponse.json(
      { error: "Failed to create render job" },
      { status: 500 }
    );
  }
}
