import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/db", () => ({ db: { select: vi.fn(), delete: vi.fn() } }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));
vi.mock("@/lib/glue/dispatch", () => ({ dispatchGlueMessage: vi.fn() }));
vi.mock("@/lib/db/songsets", () => ({ selectGlueTake: vi.fn() }));
vi.mock("@/lib/auth", () => ({ auth: { api: { getSession: vi.fn() } } }));

import { db } from "@/db";
import { auth } from "@/lib/auth";
import { GET } from "@/app/api/glue-notifications/route";
import { POST } from "@/app/api/glue-notifications/[id]/read/route";

function chain(result: unknown) {
  const builder: Record<string, unknown> = {
    from: () => builder,
    innerJoin: () => builder,
    where: () => builder,
    orderBy: () => builder,
    limit: () => Promise.resolve(result),
    returning: () => Promise.resolve(result),
    then: (resolve: (value: unknown) => unknown, reject: (reason: unknown) => unknown) =>
      Promise.resolve(result).then(resolve, reject),
  };
  return builder;
}

function params(id = "notice-1") {
  return { params: Promise.resolve({ id }) };
}

function req() {
  return new Request("http://localhost/api/glue-notifications") as unknown as NextRequest;
}

const ROW = {
  id: "notice-1",
  jobId: "job-1",
  songsetId: "songset-1",
  kind: "ready",
  createdAt: new Date("2026-11-22T10:00:00.000Z"),
  songsetName: "Sunday",
  target: "junction",
  fromItemId: "item-a",
  descriptorJson: JSON.stringify({ beats: 8 }),
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 7 } } as never);
});

describe("GET /api/glue-notifications", () => {
  it("requires a session", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    expect((await GET(req())).status).toBe(401);
  });

  it("returns unread notices with target-aware links and no store", async () => {
    vi.mocked(db.select).mockReturnValue(chain([ROW]) as never);
    const response = await GET(req());
    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(await response.json()).toEqual({
      notifications: [
        {
          id: "notice-1",
          jobId: "job-1",
          songsetId: "songset-1",
          songsetName: "Sunday",
          kind: "ready",
          beats: 8,
          target: "junction",
          url: "/songsets/songset-1?glueItem=item-a",
          createdAt: "2026-11-22T10:00:00.000Z",
        },
      ],
    });
  });

  it("links boundary notices to the boundary target", async () => {
    vi.mocked(db.select).mockReturnValue(chain([{ ...ROW, target: "intro", kind: "failed" }]) as never);
    const body = await (await GET(req())).json();
    expect(body.notifications[0]).toMatchObject({
      kind: "failed",
      url: "/songsets/songset-1?glueTarget=intro",
    });
  });
});

describe("POST /api/glue-notifications/[id]/read", () => {
  it("deletes only an owned notice", async () => {
    vi.mocked(db.delete).mockReturnValue(chain([{ id: "notice-1" }]) as never);
    vi.mocked(db.select).mockReturnValue(chain([]) as never);
    const response = await POST(req(), params());
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ id: "notice-1", read: true });
  });

  it("returns 404 for another user's or missing notice", async () => {
    vi.mocked(db.delete).mockReturnValue(chain([]) as never);
    const response = await POST(req(), params("foreign"));
    expect(response.status).toBe(404);
  });

  it("requires a session", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    expect((await POST(req(), params())).status).toBe(401);
  });
});
