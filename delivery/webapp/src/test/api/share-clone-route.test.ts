import { describe, it, expect, vi, beforeEach } from "vitest";
import { POST } from "@/app/api/share/[token]/clone/route";
import { auth } from "@/lib/auth";
import type { NextRequest } from "next/server";

/* eslint-disable @typescript-eslint/no-explicit-any */

vi.mock("@/lib/auth", () => ({
  auth: { api: { getSession: vi.fn() } },
}));

const mockFindActiveShare = vi.fn();
const mockCopy = vi.fn();
const mockEnforceRateLimit = vi.fn();

vi.mock("@/lib/share-access", () => ({
  findActiveShare: (...args: unknown[]) => mockFindActiveShare(...args),
}));

vi.mock("@/lib/db/shared-songset-clone", () => ({
  copySongsetFromShare: (...args: unknown[]) => mockCopy(...args),
}));

vi.mock("@/lib/rate-limit", () => ({
  enforceRateLimit: (...args: unknown[]) => mockEnforceRateLimit(...args),
}));

function makeRequest(): NextRequest {
  return new Request("http://localhost/api/share/tok/clone", {
    method: "POST",
  }) as unknown as NextRequest;
}

function makeParams(token: string) {
  return { params: Promise.resolve({ token }) };
}

const activeShare = {
  token: "tok",
  songsetId: "songset-1",
  renderJobId: null,
  createdByUserId: 1,
  allowDownload: false,
  revokedAt: null,
  expiresAt: null,
  createdAt: new Date("2026-01-01"),
};

describe("POST /api/share/[token]/clone", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: "9" } } as any);
    mockEnforceRateLimit.mockResolvedValue(true);
    mockFindActiveShare.mockResolvedValue({ kind: "ok", share: activeShare });
    mockCopy.mockResolvedValue({
      id: "new-songset",
      name: "Sunday Worship",
      skippedGeneratedTransitions: 0,
    });
  });

  it("returns 401 when unauthenticated", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(401);
    expect((await res.json()).error).toBe("Unauthorized");
    expect(mockCopy).not.toHaveBeenCalled();
  });

  it("returns 429 when the per-user limit is exhausted", async () => {
    mockEnforceRateLimit.mockResolvedValue(false);
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(429);
    expect(mockEnforceRateLimit).toHaveBeenCalledWith("clone-user:9", "sow:share-clone", 5);
    expect(mockCopy).not.toHaveBeenCalled();
  });

  it("returns 404 for an unknown token", async () => {
    mockFindActiveShare.mockResolvedValue({ kind: "not-found" });
    const res = await POST(makeRequest(), makeParams("missing"));
    expect(res.status).toBe(404);
    expect((await res.json()).error).toBe("Share not found");
  });

  it("returns 410 for a revoked token", async () => {
    mockFindActiveShare.mockResolvedValue({ kind: "revoked" });
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(410);
    expect((await res.json()).error).toBe("This share link has been revoked");
  });

  it("returns 410 for an expired token", async () => {
    mockFindActiveShare.mockResolvedValue({ kind: "expired" });
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(410);
    expect((await res.json()).error).toBe("This share link has expired");
  });

  it("returns 404 when the shared Songset no longer exists", async () => {
    mockCopy.mockResolvedValue(null);
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(404);
    expect((await res.json()).error).toBe("Shared songset not found");
  });

  it("returns 201 with the new Songset id and skipped count", async () => {
    mockCopy.mockResolvedValue({
      id: "new-songset",
      name: "Sunday Worship",
      skippedGeneratedTransitions: 2,
    });
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({
      id: "new-songset",
      name: "Sunday Worship",
      skippedGeneratedTransitions: 2,
    });
    // The token is the only source identity.
    expect(mockCopy).toHaveBeenCalledWith("songset-1", 9);
  });

  it("returns 500 when the copy throws", async () => {
    mockCopy.mockRejectedValue(new Error("db down"));
    const res = await POST(makeRequest(), makeParams("tok"));
    expect(res.status).toBe(500);
    expect((await res.json()).error).toBe("Failed to copy shared songset");
  });
});
