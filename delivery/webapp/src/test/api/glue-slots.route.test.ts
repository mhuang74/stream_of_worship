import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import type * as ResolveModule from "@/lib/glue/resolve";

vi.mock("@/db", () => ({ db: {} }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));
vi.mock("@/lib/auth", () => ({ auth: { api: { getSession: vi.fn() } } }));
vi.mock("@/lib/glue/resolve", async (importOriginal) => {
  const actual = await importOriginal<typeof ResolveModule>();
  return { ...actual, loadResolvedGlueTargets: vi.fn() };
});

import { GET } from "@/app/api/songsets/[id]/glue-slots/route";
import { auth } from "@/lib/auth";
import { loadResolvedGlueTargets } from "@/lib/glue/resolve";

const params = { params: Promise.resolve({ id: "songset-1" }) };
const request = new Request("http://localhost/api/songsets/songset-1/glue-slots") as NextRequest;

const TARGET = {
  target: "junction" as const,
  fromItemId: "item-a",
  toItemId: "item-b",
  inUseTakeId: null,
  versions: [],
  history: null,
  unavailableReason: null,
};
const QUOTA = {
  fast: { limit: 2, used: 0, remaining: 2, resetAt: null },
  standard: { limit: 10, used: 1, remaining: 9, resetAt: null },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 7 } } as never);
});

describe("GET /api/songsets/[id]/glue-slots", () => {
  it("requires an owner session", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    const response = await GET(request, params);
    expect(response.status).toBe(401);
    expect(loadResolvedGlueTargets).not.toHaveBeenCalled();
  });

  it("returns one no-store slots projection with a single quota snapshot", async () => {
    vi.mocked(loadResolvedGlueTargets).mockResolvedValue({
      targets: [TARGET],
      quota: QUOTA,
      standardInFlight: { used: 2, limit: 6 },
    });
    const response = await GET(request, params);
    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(await response.json()).toEqual({
      songsetId: "songset-1",
      targets: [TARGET],
      quota: QUOTA,
      standardInFlight: { used: 2, limit: 6 },
    });
    expect(loadResolvedGlueTargets).toHaveBeenCalledWith("songset-1", 7);
  });

  it("hides another user's Songset behind 404", async () => {
    vi.mocked(loadResolvedGlueTargets).mockRejectedValue(new Error("Songset not found"));
    const response = await GET(request, params);
    expect(response.status).toBe(404);
  });
});
