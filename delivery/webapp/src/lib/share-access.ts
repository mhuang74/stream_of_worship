import "server-only";

import { eq } from "drizzle-orm";

import { db } from "@/db";
import { songsetShares } from "@/db/schema";

/**
 * One token lookup shared by every /share route so "is this link usable?"
 * has a single definition. `ok` carries the row the caller needs (songset id,
 * render job id, allowDownload) so a caller never re-queries it.
 */
export type ActiveShareLookup =
  | { kind: "ok"; share: typeof songsetShares.$inferSelect }
  | { kind: "not-found" }
  | { kind: "revoked" }
  | { kind: "expired" };

export async function findActiveShare(token: string): Promise<ActiveShareLookup> {
  const share = await db.query.songsetShares.findFirst({
    where: eq(songsetShares.token, token),
  });

  if (!share) return { kind: "not-found" };
  if (share.revokedAt) return { kind: "revoked" };
  if (share.expiresAt && share.expiresAt < new Date()) return { kind: "expired" };
  return { kind: "ok", share };
}
