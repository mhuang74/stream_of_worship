import "server-only";

import { randomUUID } from "node:crypto";
import { and, eq, inArray, or, exists, isNull } from "drizzle-orm";
import { db } from "@/db";
import { glueJobs, glueTakes, songsets, users } from "@/db/schema";
import { defaultBoundarySettings, songsetBoundaries, type BoundarySettings, type SongsetBoundary, type SongsetBoundarySettings } from "./boundary-types";
import { deriveGlueTarget, getGlueTargetItems, loadExcerptKeySets, loadGlueItemRows, type GlueResolverItem } from "./quote";
import type { GlueBeats } from "./descriptor";
import { readGlueQuota } from "./quota";
import { jobRowFromDb, resolveSongsetBoundaries, takeRowFromDb, type ResolvedSongsetBoundary } from "./resolve";

export async function loadSongsetBoundaries(
  songsetId: string,
  userId: number,
  settings: SongsetBoundarySettings,
  savedItems?: GlueResolverItem[]
): Promise<ResolvedSongsetBoundary[]> {
  const items = savedItems ?? (await loadGlueItemRows([songsetId], userId)).get(songsetId) ?? [];
  const ids = new Set<string>();
  const keys: string[] = [];
  const hashes: string[] = [];
  for (const target of songsetBoundaries) {
    const config = settings[target];
    if (config?.takeId) ids.add(config.takeId);
    for (const id of Object.values(config?.selections ?? {})) ids.add(id);
    const inputs = getGlueTargetItems(items, target);
    if (!inputs) continue;
    const derivation = deriveGlueTarget(target, inputs.from, inputs.to);
    if (!derivation.ok) continue;
    keys.push(derivation.descriptorKey);
    hashes.push(derivation.fromSide.contentHash);
  }
  const clauses = [
    ids.size ? inArray(glueTakes.id, [...ids]) : undefined,
    keys.length ? inArray(glueTakes.descriptorKey, keys) : undefined,
  ];
  const [takes, jobs, quota, excerpts] = await Promise.all([
    ids.size || keys.length
      ? db.select().from(glueTakes).where(and(eq(glueTakes.userId, userId), or(...clauses)))
      : [],
    db.select().from(glueJobs).where(and(eq(glueJobs.songsetId, songsetId), eq(glueJobs.userId, userId))),
    readGlueQuota(userId),
    loadExcerptKeySets(userId, hashes),
  ]);
  return resolveSongsetBoundaries({
    items,
    takes: takes.map(takeRowFromDb),
    jobs: jobs.map(jobRowFromDb),
    scopeAvailableTakes: true,
    quota,
    cachedExcerptKeys: excerpts.cached,
    rejectedExcerptKeys: excerpts.rejected,
  }, settings);
}

export async function updateSongsetBoundary(
  songsetId: string,
  userId: number,
  target: SongsetBoundary,
  patch: { takeId: string | null }
): Promise<"saved" | "not-found" | "stale"> {
  const { mutationDb } = await import("@/db/mutation-db");
  return mutationDb.transaction(async (tx) => {
    const [owner] = await tx
      .select({ id: users.id })
      .from(users)
      .where(eq(users.id, userId))
      .for("update");
    if (!owner) return "not-found";
    const ownerClause = and(eq(songsets.id, songsetId), eq(songsets.userId, userId));
    const [row] = await tx
      .select({ settings: songsets.boundarySettings })
      .from(songsets)
      .where(ownerClause)
      .for("update");
    if (!row) return "not-found";
    const previous = row.settings[target] ?? defaultBoundarySettings;
    const next = { ...previous, revision: randomUUID() };
    const now = new Date();

    if (patch.takeId === null) {
      next.enabled = false;
      next.takeId = null;
      if (next.selections) {
        const cleared = new Set([previous.takeId]);
        const items = (await loadGlueItemRows([songsetId], userId, tx)).get(songsetId) ?? [];
        const inputs = getGlueTargetItems(items, target);
        const current = inputs ? deriveGlueTarget(target, inputs.from, inputs.to) : null;
        if (current?.ok) {
          cleared.add(next.selections[current.descriptorKey] ?? null);
        }
        next.selections = Object.fromEntries(
          Object.entries(next.selections).filter(
            ([, value]) => !cleared.has(value)
          )
        );
      }
    } else {
      const items = (await loadGlueItemRows([songsetId], userId, tx)).get(songsetId) ?? [];
      const inputs = getGlueTargetItems(items, target);
      if (!inputs) return "stale";
      const [take] = await tx
        .select()
        .from(glueTakes)
        .where(and(
          eq(glueTakes.id, patch.takeId),
          eq(glueTakes.userId, userId),
          exists(tx.select({ id: glueJobs.id }).from(glueJobs).where(and(
            eq(glueJobs.resultingTakeId, glueTakes.id),
            eq(glueJobs.userId, userId),
            eq(glueJobs.songsetId, songsetId),
            eq(glueJobs.target, target),
            isNull(glueJobs.dismissedAt)
          )))
        ))
        .for("share");
      if (!take || take.status !== "ready" || take.purgedAt !== null || take.r2Key === null) {
        return "stale";
      }
      const beats = boundaryTakeBeats(take);
      const audioSha256 = boundaryTakeChecksum(take);
      if (!((take.seconds ?? 0) > 0) || audioSha256 === null) return "stale";
      const derivation = deriveGlueTarget(
        target,
        { ...inputs.from, glueEnabled: true, glueBeats: beats },
        inputs.to
      );
      if (!derivation.ok || derivation.descriptorJson !== take.descriptorJson) {
        return "stale";
      }
      next.enabled = true;
      next.beats = beats;
      next.takeId = take.id;
      next.selections = {
        ...previous.selections,
        [derivation.descriptorKey]: take.id,
      };
    }

    await tx
      .update(songsets)
      .set({
        boundarySettings: { ...row.settings, [target]: next },
        boundaryUpdatedAt: now,
        updatedAt: now,
      })
      .where(ownerClause);
    return "saved";
  });
}

function boundaryTakeBeats(take: typeof glueTakes.$inferSelect): GlueBeats {
  try {
    const descriptor: unknown = JSON.parse(take.descriptorJson);
    if (typeof descriptor === "object" && descriptor !== null && "beats" in descriptor) {
      const value = descriptor.beats;
      if (value === 2 || value === 4 || value === 8 || value === 16) return value;
    }
  } catch {
    // fall through
  }
  return 8;
}

function boundaryTakeChecksum(take: typeof glueTakes.$inferSelect): string | null {
  try {
    const metrics: unknown = JSON.parse(take.metricsJson);
    if (
      typeof metrics === "object" &&
      metrics !== null &&
      "audioSha256" in metrics &&
      typeof metrics.audioSha256 === "string"
    ) {
      return metrics.audioSha256;
    }
  } catch {
    return null;
  }
  return null;
}
