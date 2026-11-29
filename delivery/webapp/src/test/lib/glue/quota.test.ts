import { describe, it, expect, vi } from "vitest";

vi.mock("@/db", () => ({ db: {} }));

import {
  buildGlueModeQuota,
  buildGlueQuota,
  GLUE_FAST_DAILY_LIMIT,
  GLUE_QUOTA_EXEMPT_USER_IDS,
  GLUE_STANDARD_DAILY_LIMIT,
  isGlueQuotaExempt,
} from "@/lib/glue/quota";

const NOW = new Date("2026-11-22T12:00:00.000Z");
const HOUR = 60 * 60 * 1000;

function hoursAgo(hours: number): Date {
  return new Date(NOW.getTime() - hours * HOUR);
}

describe("buildGlueModeQuota", () => {
  it("counts used slots and never reports a reset while capacity remains", () => {
    expect(buildGlueModeQuota([hoursAgo(1), hoursAgo(2)], 5, NOW)).toEqual({
      limit: 5,
      used: 2,
      remaining: 3,
      resetAt: null,
    });
  });

  it("returns the oldest counted expiry only when full", () => {
    const quota = buildGlueModeQuota(
      [hoursAgo(2), hoursAgo(3), hoursAgo(4), hoursAgo(5), hoursAgo(6)],
      5,
      NOW
    );
    expect(quota.used).toBe(5);
    expect(quota.remaining).toBe(0);
    expect(quota.resetAt).toBe("2026-11-23T06:00:00.000Z");
  });

  it("ignores attempts older than the rolling 24 hours", () => {
    expect(
      buildGlueModeQuota([hoursAgo(25), hoursAgo(26), hoursAgo(1), hoursAgo(2)], 5, NOW)
    ).toEqual({ limit: 5, used: 2, remaining: 3, resetAt: null });
  });

  it("never reports negative remaining for an over-full ledger", () => {
    const quota = buildGlueModeQuota(
      [hoursAgo(1), hoursAgo(2), hoursAgo(3), hoursAgo(4), hoursAgo(5), hoursAgo(6)],
      5,
      NOW
    );
    expect(quota.used).toBe(6);
    expect(quota.remaining).toBe(0);
  });
});

describe("mode windows", () => {
  it("keeps Fast and Standard windows independent with their own limits", () => {
    const quota = buildGlueQuota(
      { fast: [hoursAgo(1), hoursAgo(2)], standard: [hoursAgo(1)] },
      NOW
    );
    expect(quota.fast).toEqual({
      limit: GLUE_FAST_DAILY_LIMIT,
      used: 2,
      remaining: 0,
      resetAt: new Date(hoursAgo(2).getTime() + 24 * HOUR).toISOString(),
    });
    expect(quota.standard).toEqual({
      limit: GLUE_STANDARD_DAILY_LIMIT,
      used: 1,
      remaining: 9,
      resetAt: null,
    });
  });
});

describe("QA quota exemption", () => {
  it("exempts only the QA account", () => {
    expect(isGlueQuotaExempt(15)).toBe(true);
    expect(isGlueQuotaExempt(3)).toBe(false);
    expect(GLUE_QUOTA_EXEMPT_USER_IDS.size).toBe(1);
  });
});
