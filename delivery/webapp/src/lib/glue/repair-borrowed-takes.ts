import { and, asc, eq, isNotNull } from "drizzle-orm";
import { mutationDb } from "@/db/mutation-db";
import { glueJobs, songsetItems, songsets, users } from "@/db/schema";
import { songsetBoundaries } from "./boundary-types";
import { loadGlueItemRows } from "./quote";
import { currentBoundaryTakeId } from "./resolve";

export async function repairBorrowedTakes(userId: number, apply: boolean) {
  return mutationDb.transaction(async (tx) => {
    const [owner] = await tx.select({ id: users.id }).from(users)
      .where(eq(users.id, userId)).for("update");
    const counts = { junctions: 0, boundaries: 0 };
    if (!owner) return counts;
    const sets = await tx.select({ id: songsets.id, settings: songsets.boundarySettings })
      .from(songsets).where(eq(songsets.userId, userId)).orderBy(asc(songsets.id)).for("update");
    const jobs = await tx.select({
      takeId: glueJobs.resultingTakeId,
      songsetId: glueJobs.songsetId,
      target: glueJobs.target,
      itemId: glueJobs.fromItemId,
    }).from(glueJobs).where(and(eq(glueJobs.userId, userId), isNotNull(glueJobs.resultingTakeId)));
    const origins = new Map<string, typeof jobs>();
    for (const job of jobs) {
      if (!job.takeId) continue;
      const matches = origins.get(job.takeId) ?? [];
      matches.push(job);
      origins.set(job.takeId, matches);
    }
    const now = new Date();
    for (const { id, settings } of sets) {
      let itemChanged = false;
      let boundaryChanged = false;
      let selectionChanged = false;
      // A missing origin can be a legacy orphan after an item was removed.
      // Leave it available for explicit Turn off.
      const borrowed = (takeId: string | null, target: typeof glueJobs.$inferSelect.target, itemId: string | null) => {
        const matches = takeId ? origins.get(takeId) : undefined;
        return matches !== undefined &&
          !matches.some((job) => job.songsetId === id && job.target === target && job.itemId === itemId);
      };
      const items = (await loadGlueItemRows([id], userId, tx)).get(id) ?? [];
      const selectedItems = await tx.select({ id: songsetItems.id, takeId: songsetItems.glueActiveTakeId })
        .from(songsetItems).where(and(eq(songsetItems.songsetId, id), isNotNull(songsetItems.glueActiveTakeId)));
      for (const item of selectedItems) {
        if (!borrowed(item.takeId, "junction", item.id)) continue;
        counts.junctions += 1;
        itemChanged = true;
        if (apply) await tx.update(songsetItems)
          .set({ glueEnabled: false, glueActiveTakeId: null, updatedAt: now })
          .where(eq(songsetItems.id, item.id));
      }
      for (const target of songsetBoundaries) {
        const config = settings[target];
        if (!config) continue;
        const entries = Object.entries(config.selections ?? {});
        const retained = entries.filter(([, value]) => !borrowed(value, target, null));
        const borrowedPrimary = borrowed(config.takeId, target, null);
        if (!borrowedPrimary && retained.length === entries.length) continue;
        const turnOff = borrowed(currentBoundaryTakeId(target, items, config), target, null);
        settings[target] = {
          ...config,
          enabled: config.enabled && !turnOff,
          takeId: borrowedPrimary || turnOff ? null : config.takeId,
          selections: config.selections && Object.fromEntries(retained),
        };
        counts.boundaries += 1;
        boundaryChanged = true;
        selectionChanged ||= turnOff;
      }
      if (apply && (itemChanged || boundaryChanged)) await tx.update(songsets)
        .set({
          updatedAt: now,
          ...(boundaryChanged ? { boundarySettings: settings } : {}),
          ...(selectionChanged ? { boundaryUpdatedAt: now } : {}),
        }).where(eq(songsets.id, id));
    }
    return counts;
  });
}
