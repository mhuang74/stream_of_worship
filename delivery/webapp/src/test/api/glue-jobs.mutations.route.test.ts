import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import type * as GlueJobsModule from "@/lib/glue/jobs";

vi.mock("@/db", () => ({ db: {} }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));
vi.mock("@/lib/glue/dispatch", () => ({ dispatchGlueMessage: vi.fn() }));
vi.mock("@/lib/db/songsets", () => ({ selectGlueTake: vi.fn() }));
vi.mock("@/lib/auth", () => ({ auth: { api: { getSession: vi.fn() } } }));
vi.mock("@/lib/glue/jobs", async (importOriginal) => {
  const actual = await importOriginal<typeof GlueJobsModule>();
  return {
    ...actual,
    retryGlueJob: vi.fn(),
    deleteGlueVersion: vi.fn(),
    getGlueJobStatus: vi.fn(),
  };
});

import { DELETE, GET } from "@/app/api/glue-jobs/[id]/route";
import { POST } from "@/app/api/glue-jobs/[id]/retry/route";
import { auth } from "@/lib/auth";
import { deleteGlueVersion, retryGlueJob } from "@/lib/glue/jobs";
import { GlueJobRequestError } from "@/lib/glue/errors";

const params = { params: Promise.resolve({ id: "job-1" }) };
const CLIENT_REQUEST_ID = "11111111-1111-4111-8111-111111111111";

function request(url: string, body?: unknown): NextRequest {
  const init: RequestInit = { headers: new Headers() };
  if (body !== undefined) {
    init.method = "POST";
    init.body = JSON.stringify(body);
  }
  const req = new Request(url, init) as unknown as NextRequest;
  Object.defineProperty(req, "json", { value: async () => body, writable: false });
  return req;
}

const STATUS = {
  id: "job-2",
  songsetId: "songset-1",
  phase: "queued",
  active: true,
  quota: { limit: 10, used: 1, remaining: 9, resetAt: null },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 7 } } as never);
});

describe("POST /api/glue-jobs/[id]/retry", () => {
  it("requires a session", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    const res = await POST(request("http://localhost/api/glue-jobs/job-1/retry", {
      clientRequestId: CLIENT_REQUEST_ID,
    }), params);
    expect(res.status).toBe(401);
    expect(retryGlueJob).not.toHaveBeenCalled();
  });

  it("rejects extra or malformed body fields without creating a job", async () => {
    for (const body of [
      {},
      { clientRequestId: "not-uuid" },
      { clientRequestId: CLIENT_REQUEST_ID, mode: "fast" },
    ]) {
      const res = await POST(
        request("http://localhost/api/glue-jobs/job-1/retry", body),
        params
      );
      expect(res.status).toBe(400);
      expect((await res.json()).code).toBe("GLUE_INVALID_REQUEST");
    }
    expect(retryGlueJob).not.toHaveBeenCalled();
  });

  it("retries the old row atomically and returns 202 with the new status", async () => {
    vi.mocked(retryGlueJob).mockResolvedValue({
      kind: "job",
      job: STATUS as never,
    });
    const res = await POST(
      request("http://localhost/api/glue-jobs/job-1/retry", {
        clientRequestId: CLIENT_REQUEST_ID,
      }),
      params
    );
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ jobId: "job-2", status: STATUS });
    expect(retryGlueJob).toHaveBeenCalledWith({
      jobId: "job-1",
      userId: 7,
      clientRequestId: CLIENT_REQUEST_ID,
    });
  });

  it("maps a free-recoverable response to 409", async () => {
    vi.mocked(retryGlueJob).mockRejectedValue(
      new GlueJobRequestError("GLUE_RETRY_PROCESSING_FREE", "Finish it first.")
    );
    const res = await POST(
      request("http://localhost/api/glue-jobs/job-1/retry", {
        clientRequestId: CLIENT_REQUEST_ID,
      }),
      params
    );
    expect(res.status).toBe(409);
    expect((await res.json()).code).toBe("GLUE_RETRY_PROCESSING_FREE");
  });
});

describe("DELETE /api/glue-jobs/[id]", () => {
  it("purges a ready version", async () => {
    vi.mocked(deleteGlueVersion).mockResolvedValue({ jobId: "job-1", purged: true });
    const res = await DELETE(request("http://localhost/api/glue-jobs/job-1"), params);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ jobId: "job-1", purged: true });
    expect(deleteGlueVersion).toHaveBeenCalledWith({ jobId: "job-1", userId: 7 });
  });

  it("dismisses unsuccessful history", async () => {
    vi.mocked(deleteGlueVersion).mockResolvedValue({ jobId: "job-1", dismissed: true });
    const res = await DELETE(request("http://localhost/api/glue-jobs/job-1"), params);
    expect(await res.json()).toEqual({ jobId: "job-1", dismissed: true });
  });

  it("maps in-use and cancelled-but-not-deletable failures", async () => {
    for (const [code, status] of [
      ["GLUE_VERSION_IN_USE", 409],
      ["GLUE_ACTIVE_JOB", 409],
      ["GLUE_NOT_FOUND", 404],
    ] as const) {
      vi.mocked(deleteGlueVersion).mockRejectedValue(
        new GlueJobRequestError(code, "no")
      );
      const res = await DELETE(request("http://localhost/api/glue-jobs/job-1"), params);
      expect(res.status).toBe(status);
      expect((await res.json()).code).toBe(code);
    }
  });
});

describe("GET /api/glue-jobs/[id]", () => {
  it("returns the durable status without a percent", async () => {
    const { getGlueJobStatus } = await import("@/lib/glue/jobs");
    vi.mocked(getGlueJobStatus).mockResolvedValue(STATUS as never);
    const res = await GET(request("http://localhost/api/glue-jobs/job-1"), params);
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body).toEqual(STATUS);
    expect(body).not.toHaveProperty("percent");
  });
});
