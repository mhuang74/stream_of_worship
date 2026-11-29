import "server-only";

import { and, asc, eq, isNotNull, or, sql } from "drizzle-orm";

import { db } from "@/db";
import type { mutationDb } from "@/db/mutation-db";
import { gluePaidAttempts } from "@/db/schema";

// Mode-scoped rolling 24-hour Glue quota (spec:
// specs/async_ai_transition_with_slots_v2.md §3). Fast and Standard are
// independent windows; reservations count against their own window until they
// are released, and consumption is recording when a take becomes ready.

export type GlueMode = "fast" | "standard";

export const GLUE_FAST_DAILY_LIMIT = 2 as const;
export const GLUE_STANDARD_DAILY_LIMIT = 10 as const;
export const GLUE_STANDARD_IN_FLIGHT_LIMIT = 6 as const;

const QUOTA_WINDOW_MS = 24 * 60 * 60 * 1000;

/**
 * QA account exempt from both rolling quota windows so end-to-end testing is
 * never blocked. `tester@streamofworship.com` is the only QA user (Better Auth
 * id 15). This is deliberately a hardcoded server-side allowlist.
 */
export const GLUE_QUOTA_EXEMPT_USER_IDS: ReadonlySet<number> = new Set([15]);

export function isGlueQuotaExempt(userId: number): boolean {
  return GLUE_QUOTA_EXEMPT_USER_IDS.has(userId);
}

export interface GlueModeQuota {
  limit: number;
  used: number;
  remaining: number;
  /** Non-null only when the window is full (`remaining === 0`). */
  resetAt: string | null;
}

export interface GlueQuota {
  fast: GlueModeQuota;
  standard: GlueModeQuota;
}

export function glueModeLimit(mode: GlueMode): number {
  return mode === "fast" ? GLUE_FAST_DAILY_LIMIT : GLUE_STANDARD_DAILY_LIMIT;
}

/** Pure mode summary from the counted attempt timestamps in the window. */
export function buildGlueModeQuota(
  timestamps: readonly Date[],
  limit: number,
  now: Date = new Date()
): GlueModeQuota {
  const cutoff = now.getTime() - QUOTA_WINDOW_MS;
  const relevant = timestamps
    .filter((value) => value.getTime() > cutoff && value.getTime() <= now.getTime())
    .sort((left, right) => left.getTime() - right.getTime());
  const used = relevant.length;
  const remaining = Math.max(0, limit - used);
  return {
    limit,
    used,
    remaining,
    resetAt:
      remaining === 0 && relevant.length > 0
        ? new Date(relevant[0].getTime() + QUOTA_WINDOW_MS).toISOString()
        : null,
  };
}

/** Pure both-mode summary for tests and in-memory repositories. */
export function buildGlueQuota(
  attemptsByMode: { fast: readonly Date[]; standard: readonly Date[] },
  now: Date = new Date()
): GlueQuota {
  return {
    fast: buildGlueModeQuota(attemptsByMode.fast, GLUE_FAST_DAILY_LIMIT, now),
    standard: buildGlueModeQuota(attemptsByMode.standard, GLUE_STANDARD_DAILY_LIMIT, now),
  };
}

export type GlueQuotaClient =
  | typeof db
  | Parameters<Parameters<typeof mutationDb.transaction>[0]>[0];

/**
 * Reads the counted `glue_paid_attempts` rows for one mode: consumed rows by
 * `consumed_at`, reserved rows by `created_at`, both inside the rolling 24 h.
 * A released row is not counted.
 */
export async function readGlueModeQuota(
  userId: number,
  mode: GlueMode,
  now: Date = new Date(),
  client: GlueQuotaClient = db
): Promise<GlueModeQuota> {
  const limit = glueModeLimit(mode);
  if (isGlueQuotaExempt(userId)) return buildGlueModeQuota([], limit, now);
  // The Postgres smoke client binds Date only through column encoders; an ISO
  // string keeps this comparison portable across pg drivers.
  const cutoff = new Date(now.getTime() - QUOTA_WINDOW_MS).toISOString();
  const rows = await client
    .select({
      createdAt: gluePaidAttempts.createdAt,
      consumedAt: gluePaidAttempts.consumedAt,
      state: gluePaidAttempts.state,
    })
    .from(gluePaidAttempts)
    .where(
      and(
        eq(gluePaidAttempts.userId, userId),
        eq(gluePaidAttempts.mode, mode),
        or(
          and(
            eq(gluePaidAttempts.state, "consumed"),
            isNotNull(gluePaidAttempts.consumedAt),
            sql`${gluePaidAttempts.consumedAt} >= ${cutoff}::timestamptz`
          ),
          and(
            eq(gluePaidAttempts.state, "reserved"),
            sql`${gluePaidAttempts.createdAt} >= ${cutoff}::timestamptz`
          )
        )
      )
    )
    .orderBy(asc(gluePaidAttempts.createdAt));

  const counted = rows
    .map((row) => (row.state === "consumed" ? row.consumedAt : row.createdAt))
    .filter((value): value is Date => value instanceof Date);
  return buildGlueModeQuota(counted, limit, now);
}

/** Reads both mode windows in one pass (the slots API's quota snapshot). */
export async function readGlueQuota(
  userId: number,
  now: Date = new Date(),
  client: GlueQuotaClient = db
): Promise<GlueQuota> {
  const [fast, standard] = await Promise.all([
    readGlueModeQuota(userId, "fast", now, client),
    readGlueModeQuota(userId, "standard", now, client),
  ]);
  return { fast, standard };
}
