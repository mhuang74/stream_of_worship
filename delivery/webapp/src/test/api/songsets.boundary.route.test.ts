import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/db", () => ({ db: {} }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));
vi.mock("@/lib/auth", () => ({ auth: { api: { getSession: vi.fn() } } }));
vi.mock("@/lib/db/songsets", () => ({
  getSongsetEditorData: vi.fn(async () => ({ id: "songset-1" })),
  updateSongset: vi.fn(),
  deleteSongset: vi.fn(),
}));
vi.mock("@/lib/glue/boundaries", () => ({ updateSongsetBoundary: vi.fn() }));

import { PATCH } from "@/app/api/songsets/[id]/route";
import { auth } from "@/lib/auth";
import { updateSongsetBoundary } from "@/lib/glue/boundaries";

const params = { params: Promise.resolve({ id: "songset-1" }) };
function req(body: unknown): NextRequest {
  const request = new Request("http://localhost/api/songsets/songset-1", {
    method: "PATCH",
    headers: new Headers(),
  }) as unknown as NextRequest;
  Object.defineProperty(request, "json", { value: async () => body, writable: false });
  return request;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 7 } } as never);
  process.env.SOW_SONGSET_BOUNDARIES_ENABLED = "1";
});

describe("PATCH /api/songsets/[id] boundary selection", () => {
  it("accepts null to turn a boundary off", async () => {
    vi.mocked(updateSongsetBoundary).mockResolvedValue("saved");
    const response = await PATCH(
      req({ boundary: { target: "intro", takeId: null } }),
      params
    );
    expect(response.status).toBe(200);
    expect(updateSongsetBoundary).toHaveBeenCalledWith("songset-1", 7, "intro", {
      takeId: null,
    });
  });

  it("accepts a take id without the removed enabled/beats fields", async () => {
    vi.mocked(updateSongsetBoundary).mockResolvedValue("saved");
    const response = await PATCH(
      req({
        boundary: {
          target: "outro",
          takeId: "6b7f9c34-1c2b-4c4d-8a3a-1b2c3d4e5f60",
        },
      }),
      params
    );
    expect(response.status).toBe(200);
    expect(updateSongsetBoundary).toHaveBeenCalledWith("songset-1", 7, "outro", {
      takeId: "6b7f9c34-1c2b-4c4d-8a3a-1b2c3d4e5f60",
    });
  });

  it("rejects old enabled/beats or missing takeId writes", async () => {
    for (const boundary of [
      { target: "intro", enabled: true },
      { target: "intro", beats: 8 },
      { target: "intro", takeId: "not-a-uuid" },
    ]) {
      const response = await PATCH(req({ boundary }), params);
      expect(response.status).toBe(400);
    }
    expect(updateSongsetBoundary).not.toHaveBeenCalled();
  });

  it("refuses selecting a boundary while the feature is off", async () => {
    process.env.SOW_SONGSET_BOUNDARIES_ENABLED = "0";
    const response = await PATCH(
      req({
        boundary: {
          target: "intro",
          takeId: "6b7f9c34-1c2b-4c4d-8a3a-1b2c3d4e5f60",
        },
      }),
      params
    );
    expect(response.status).toBe(409);
    expect(updateSongsetBoundary).not.toHaveBeenCalled();
  });

  it("maps a stale descriptor to 409 and not-found to 404", async () => {
    vi.mocked(updateSongsetBoundary).mockResolvedValue("stale");
    let response = await PATCH(
      req({ boundary: { target: "intro", takeId: null } }),
      params
    );
    expect(response.status).toBe(409);
    vi.mocked(updateSongsetBoundary).mockResolvedValue("not-found");
    response = await PATCH(req({ boundary: { target: "intro", takeId: null } }), params);
    expect(response.status).toBe(404);
  });
});
