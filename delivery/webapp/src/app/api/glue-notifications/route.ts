import { NextRequest, NextResponse } from "next/server";
import { desc, eq } from "drizzle-orm";

import { db } from "@/db";
import { glueJobs, glueNotifications, songsets } from "@/db/schema";
import { auth } from "@/lib/auth";
import { glueJobBeats } from "@/lib/glue/jobs";

export const dynamic = "force-dynamic";

export interface GlueNotificationRow {
  id: string;
  jobId: string;
  songsetId: string;
  songsetName: string;
  kind: "ready" | "failed";
  beats: 2 | 4 | 8 | 16;
  target: "junction" | "intro" | "outro";
  url: string;
  createdAt: string;
}

/** Unread completion notices, newest first (spec §10). */
export async function GET(request: NextRequest) {
  const session = await auth.api.getSession({ headers: request.headers });
  if (!session?.user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const userId = Number(session.user.id);
  const rows = await db
    .select({
      id: glueNotifications.id,
      jobId: glueNotifications.jobId,
      songsetId: glueNotifications.songsetId,
      kind: glueNotifications.kind,
      createdAt: glueNotifications.createdAt,
      songsetName: songsets.name,
      target: glueJobs.target,
      fromItemId: glueJobs.fromItemId,
      descriptorJson: glueJobs.descriptorJson,
    })
    .from(glueNotifications)
    .innerJoin(songsets, eq(songsets.id, glueNotifications.songsetId))
    .innerJoin(glueJobs, eq(glueJobs.id, glueNotifications.jobId))
    .where(eq(glueNotifications.userId, userId))
    .orderBy(desc(glueNotifications.createdAt))
    .limit(50);

  const notifications: GlueNotificationRow[] = rows.map((row) => {
    const target = row.target === "intro" || row.target === "outro" ? row.target : "junction";
    const url =
      target === "junction"
        ? `/songsets/${encodeURIComponent(row.songsetId)}?glueItem=${encodeURIComponent(row.fromItemId ?? "")}`
        : `/songsets/${encodeURIComponent(row.songsetId)}?glueTarget=${target}`;
    return {
      id: row.id,
      jobId: row.jobId,
      songsetId: row.songsetId,
      songsetName: row.songsetName,
      kind: row.kind === "failed" ? "failed" : "ready",
      beats: glueJobBeats(row.descriptorJson),
      target,
      url,
      createdAt: row.createdAt.toISOString(),
    };
  });
  return NextResponse.json({ notifications }, { headers: { "Cache-Control": "no-store" } });
}
