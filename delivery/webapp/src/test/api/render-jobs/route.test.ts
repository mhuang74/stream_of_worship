import { describe, it, expect, beforeEach, vi } from "vitest";

import { POST } from "@/app/api/render-jobs/route";
import { auth } from "@/lib/auth";
import {
  createRenderJob,
  deleteRenderGlueArtifacts,
  failRenderJob,
} from "@/lib/render/job-manager";
import { NextRequest } from "next/server";

/* eslint-disable @typescript-eslint/no-explicit-any */

vi.mock("@/lib/auth", () => ({
  auth: {
    api: {
      getSession: vi.fn(),
    },
  },
}));

vi.mock("@/lib/render/job-manager", () => ({
  createRenderJob: vi.fn(),
  failRenderJob: vi.fn().mockResolvedValue(null),
  deleteRenderGlueArtifacts: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/lib/render/dispatcher", () => ({
  dispatchToRenderWorker: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/db", () => ({
  db: {
    query: {
      renderJobs: {
        findFirst: vi.fn().mockResolvedValue(null),
      },
    },
  },
}));

// The real songsets module imports the Pool-backed mutation client; stub it so
// these route tests never require a database URL.
vi.mock("@/db/mutation-db", () => ({ mutationDb: { transaction: vi.fn() } }));

// Admission now reads items/durations through the shared render-metrics seam;
// mock the seam (keeping the real typed error class) and exercise the route's
// status mapping of its codes.
vi.mock("@/lib/db/songsets", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/db/songsets")>();
  return {
    ...actual,
    getSongsetRenderMetrics: vi.fn(),
  };
});

import { dispatchToRenderWorker } from "@/lib/render/dispatcher";
import { db } from "@/db";
import {
  SongsetRenderValidationError,
  getSongsetRenderMetrics,
} from "@/lib/db/songsets";
import { ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE } from "@/lib/arrangements";

const mockDispatchToRenderWorker = vi.mocked(dispatchToRenderWorker);
const mockFindFirst = vi.mocked(db.query.renderJobs.findFirst);
const mockGetMetrics = vi.mocked(getSongsetRenderMetrics);

const defaultMetrics = {
  items: [{ id: "item-1" }, { id: "item-2" }],
  songCount: 2,
  songsetDurationSeconds: 380,
};

function createMockRequest(url: string, options?: RequestInit): NextRequest {
  const request = new Request(url, options) as unknown as NextRequest;
  const urlObj = new URL(url);
  Object.defineProperty(request, "nextUrl", {
    value: urlObj,
    writable: false,
  });
  return request;
}

describe("POST /api/render-jobs", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetMetrics.mockResolvedValue(defaultMetrics);
  });

  it("returns 401 when not authenticated", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(401);
    const data = await response.json();
    expect(data.error).toBe("Unauthorized");
  });

  it("creates render job and enqueues to SQS with minimal input", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const mockJob = {
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    };

    vi.mocked(createRenderJob).mockResolvedValue(mockJob);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(201);
    const data = await response.json();
    expect(data.id).toBe("job-1");
    expect(data.songsetId).toBe("songset-1");
    expect(data.status).toBe("queued");
    expect(data.phase).toBe("preparing");
    expect(createRenderJob).toHaveBeenCalledWith(1, { songsetId: "songset-1" });
    expect(mockDispatchToRenderWorker).toHaveBeenCalledWith({
      jobId: "job-1",
      songsetId: "songset-1",
      userId: 1,
    });
  });

  it("creates render job with all options and enqueues to SQS", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const mockJob = {
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "sanctuary",
      resolution: "1080p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "L",
      includeTitleCard: true,
      titleCardDurationSeconds: 15,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    };

    vi.mocked(createRenderJob).mockResolvedValue(mockJob);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        template: "sanctuary",
        resolution: "1080p",
        audioEnabled: true,
        videoEnabled: true,
        fontSizePreset: "L",
        includeTitleCard: true,
        titleCardDurationSeconds: 15,
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(201);
    const data = await response.json();
    expect(data.template).toBe("sanctuary");
    expect(data.resolution).toBe("1080p");
    expect(data.fontSizePreset).toBe("L");
    expect(data.includeTitleCard).toBe(true);
    expect(data.titleCardDurationSeconds).toBe(15);
    expect(mockDispatchToRenderWorker).toHaveBeenCalledWith({
      jobId: "job-1",
      songsetId: "songset-1",
      userId: 1,
    });
  });

  it("returns 500 when dispatch fails", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const mockJob = {
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    };

    vi.mocked(createRenderJob).mockResolvedValue(mockJob);
    vi.mocked(failRenderJob).mockResolvedValueOnce({
      ...mockJob,
      status: "failed",
      errorMessage: "Failed to dispatch render job to worker",
    } as any);
    mockDispatchToRenderWorker.mockRejectedValueOnce(new Error("Worker service error"));

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(500);
    const data = await response.json();
    expect(data.error).toBe("Failed to dispatch render job");
    expect(failRenderJob).toHaveBeenCalledWith("job-1", 1, "Failed to dispatch render job to worker");
    expect(deleteRenderGlueArtifacts).toHaveBeenCalledWith("job-1");
  });

  it("keeps glue copies when dispatch failed after the worker claimed the job", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const mockJob = {
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    };

    vi.mocked(createRenderJob).mockResolvedValue(mockJob);
    vi.mocked(failRenderJob).mockResolvedValueOnce(null);
    mockDispatchToRenderWorker.mockRejectedValueOnce(new Error("timeout"));

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(500);
    expect(deleteRenderGlueArtifacts).not.toHaveBeenCalled();
  });

  it("returns 400 when songsetId is missing", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({}),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 400 when template is invalid", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        template: "invalid_template",
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 400 when resolution is invalid", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        resolution: "4k",
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 400 when fontSizePreset is invalid", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        fontSizePreset: "XXL",
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("accepts valid fontFamily values", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const mockJob = {
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      fontFamily: "lxgw_wenkai_tc",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    };

    vi.mocked(createRenderJob).mockResolvedValue(mockJob);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        fontFamily: "lxgw_wenkai_tc",
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(201);
    const data = await response.json();
    expect(data.fontFamily).toBe("lxgw_wenkai_tc");
  });

  it("rejects invalid fontFamily values", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        fontFamily: "invalid_font",
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 400 when titleCardDurationSeconds is too low", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        includeTitleCard: true,
        titleCardDurationSeconds: 3,
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 400 when titleCardDurationSeconds is too high", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({
        songsetId: "songset-1",
        includeTitleCard: true,
        titleCardDurationSeconds: 35,
      }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toBe("Invalid input");
  });

  it("returns 404 when songset not found", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    vi.mocked(createRenderJob).mockRejectedValue(
      new Error("Songset not found or access denied")
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "nonexistent" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(404);
    const data = await response.json();
    expect(data.error).toBe("Songset not found or access denied");
  });

  it("returns 500 on unexpected error", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    vi.mocked(createRenderJob).mockRejectedValue(new Error("Database error"));

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(500);
    const data = await response.json();
    expect(data.error).toBe("Failed to create render job");
  });

  it("returns 400 when songset exceeds maximum songs", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    mockGetMetrics.mockResolvedValueOnce({
      items: Array.from({ length: 6 }, (_, i) => ({ id: `item-${i}` })),
      songCount: 6,
      songsetDurationSeconds: 1080,
    });

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toContain("maximum of 5 songs");
  });

  it("passes song count validation with six songs' worth of steps across five items", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    // Five items, each with a repeated-Step arrangement totalling more than a
    // full recording would suggest: item count is the admission dimension.
    mockGetMetrics.mockResolvedValueOnce({
      items: Array.from({ length: 5 }, (_, i) => ({ id: `item-${i}` })),
      songCount: 5,
      songsetDurationSeconds: 1400,
    });
    vi.mocked(createRenderJob).mockResolvedValue({
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      fontFamily: "noto_serif_tc",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      titleCardLines: null,
      songCount: 5,
      songsetDurationSeconds: 1400,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    } as unknown as Awaited<ReturnType<typeof createRenderJob>>);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(201);
    expect(mockGetMetrics).toHaveBeenCalledWith("songset-1", 1);
  });

  it("returns 409 ARRANGEMENT_ANALYSIS_UNAVAILABLE when analysis is missing", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    mockGetMetrics.mockRejectedValueOnce(
      new SongsetRenderValidationError("ARRANGEMENT_ANALYSIS_UNAVAILABLE")
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data.error).toBe(ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE);
    expect(data.code).toBe("ARRANGEMENT_ANALYSIS_UNAVAILABLE");
    expect(createRenderJob).not.toHaveBeenCalled();
  });

  it("returns 409 ARRANGEMENT_STALE when the saved arrangement no longer matches", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    mockGetMetrics.mockRejectedValueOnce(
      new SongsetRenderValidationError("ARRANGEMENT_STALE")
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data.code).toBe("ARRANGEMENT_STALE");
    expect(data.error).toBe(ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE);
  });

  it("returns 409 ARRANGEMENT_STALE when the arrangement goes stale before the job insert", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    // Admission passed, then a concurrent save/analysis change made the
    // persisted arrangement stale inside createRenderJob's own validation.
    vi.mocked(createRenderJob).mockRejectedValueOnce(
      new SongsetRenderValidationError(
        "ARRANGEMENT_STALE",
        ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE
      )
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data.error).toBe(ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE);
    expect(data.code).toBe("ARRANGEMENT_STALE");
    expect(mockDispatchToRenderWorker).not.toHaveBeenCalled();
  });

  it("returns 409 GLUE_NOT_READY with the ordered preflight payload", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const glues = [
      {
        fromItemId: "item-a",
        toItemId: "item-b",
        fromTitle: "Song A",
        toTitle: "Song B",
        reasonCode: "GLUE_PROVIDER_UNKNOWN",
        jobId: "job-1",
        jobPhase: "failed",
        retryKind: "paid",
      },
    ];
    mockGetMetrics.mockRejectedValueOnce(
      new SongsetRenderValidationError("GLUE_NOT_READY", "blocked", {
        code: "GLUE_NOT_READY",
        glues,
      })
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    // Junction readiness wins over the duration cap: this is not a 400.
    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data).toEqual({ code: "GLUE_NOT_READY", glues });
    expect(createRenderJob).not.toHaveBeenCalled();
    expect(mockDispatchToRenderWorker).not.toHaveBeenCalled();
  });

  it("returns 409 GLUE_NOT_READY when the snapshot check rejects at create", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    const glues = [
      {
        fromItemId: "item-a",
        toItemId: "item-b",
        fromTitle: "Song A",
        toTitle: "Song B",
        reasonCode: "GLUE_NOT_READY",
        jobId: null,
        jobPhase: null,
        retryKind: null,
      },
    ];
    vi.mocked(createRenderJob).mockRejectedValueOnce(
      new SongsetRenderValidationError("GLUE_NOT_READY", "blocked", {
        code: "GLUE_NOT_READY",
        glues,
      })
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ code: "GLUE_NOT_READY", glues });
    expect(mockDispatchToRenderWorker).not.toHaveBeenCalled();
  });

  it("enqueues exactly one worker message for an all-ready Songset", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);
    vi.mocked(createRenderJob).mockResolvedValueOnce({
      id: "job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      phase: "preparing",
      phaseIndex: 0,
      totalPhases: 5,
      elapsedSeconds: 0,
      errorMessage: null,
      estimatedTotalSeconds: null,
      totalDurationSeconds: null,
      startedAt: null,
      template: "midnight",
      resolution: "720p",
      audioEnabled: true,
      videoEnabled: true,
      fontSizePreset: "M",
      fontFamily: "noto_serif_tc",
      includeTitleCard: false,
      titleCardDurationSeconds: null,
      titleCardLines: null,
      songCount: 2,
      songsetDurationSeconds: 200,
      mp3R2Key: null,
      mp4R2Key: null,
      chaptersR2Key: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      completedAt: null,
    } as unknown as Awaited<ReturnType<typeof createRenderJob>>);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(201);
    expect(mockDispatchToRenderWorker).toHaveBeenCalledTimes(1);
    expect(mockDispatchToRenderWorker).toHaveBeenCalledWith({
      jobId: "job-1",
      songsetId: "songset-1",
      userId: 1,
    });
  });

  it("returns 409 when active job already exists", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    mockFindFirst.mockResolvedValueOnce({
      id: "existing-job-1",
      songsetId: "songset-1",
      userId: 1,
      status: "queued",
      estimatedTotalSeconds: 300,
      audioEnabled: true,
      videoEnabled: true,
    } as any);

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data.error).toBe("A render job is already in progress for this songset");
    expect(data.jobId).toBe("existing-job-1");
    expect(data.estimatedTotalSeconds).toBe(300);
    expect(data.config).toEqual({ audioEnabled: true, videoEnabled: true });
    expect(createRenderJob).not.toHaveBeenCalled();
    expect(mockDispatchToRenderWorker).not.toHaveBeenCalled();
  });

  it("returns 409 on unique constraint violation (TOCTOU race)", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    // Real shape: Drizzle wraps the pg error, so the constraint name and
    // SQLSTATE live on `cause` rather than on the outer query message.
    vi.mocked(createRenderJob).mockRejectedValueOnce(
      Object.assign(new Error('Failed query: insert into "render_jobs" ...'), {
        cause: Object.assign(
          new Error('duplicate key value violates unique constraint "uq_render_jobs_active_per_songset_user"'),
          { code: "23505", constraint: "uq_render_jobs_active_per_songset_user" },
        ),
      }),
    );

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(409);
    const data = await response.json();
    expect(data.error).toBe("A render job is already in progress for this songset");
    expect(mockDispatchToRenderWorker).not.toHaveBeenCalled();
  });

  it("returns 400 when the arranged songset exceeds maximum duration", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue({
      user: { id: 1 },
    } as any);

    mockGetMetrics.mockResolvedValueOnce({
      items: [{ id: "item-1" }, { id: "item-2" }, { id: "item-3" }],
      songCount: 3,
      songsetDurationSeconds: 1600,
    });

    const request = createMockRequest("http://localhost:3000/api/render-jobs", {
      method: "POST",
      body: JSON.stringify({ songsetId: "songset-1" }),
    });
    const response = await POST(request);

    expect(response.status).toBe(400);
    const data = await response.json();
    expect(data.error).toContain("maximum duration");
    expect(createRenderJob).not.toHaveBeenCalled();
  });
});

const MOCK_JOB = {
  id: "job-1",
  songsetId: "songset-1",
  userId: 1,
  status: "queued",
  phase: "preparing",
  phaseIndex: 0,
  totalPhases: 5,
  elapsedSeconds: 0,
  errorMessage: null,
  estimatedTotalSeconds: null,
  totalDurationSeconds: null,
  startedAt: null,
  template: "midnight",
  resolution: "720p",
  audioEnabled: true,
  videoEnabled: true,
  fontSizePreset: "M",
  fontFamily: "noto_serif_tc",
  includeTitleCard: true,
  titleCardDurationSeconds: 10,
  titleCardLines: null,
  songCount: 2,
  songsetDurationSeconds: 200,
  mp3R2Key: null,
  mp4R2Key: null,
  chaptersR2Key: null,
  createdAt: new Date(),
  updatedAt: new Date(),
  completedAt: null,
} as unknown as Awaited<ReturnType<typeof createRenderJob>>;

async function postRenderJob(body: Record<string, unknown>) {
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 1 } } as any);
  vi.mocked(createRenderJob).mockResolvedValue(MOCK_JOB);
  const request = createMockRequest("http://localhost:3000/api/render-jobs", {
    method: "POST",
    body: JSON.stringify(body),
  });
  return POST(request);
}

describe("POST /api/render-jobs title card and template contract", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetMetrics.mockResolvedValue(defaultMetrics);
  });

  it("keeps interior blank title card lines", async () => {
    const response = await postRenderJob({
      songsetId: "songset-1",
      titleCardLines: ["第一行", "", "第二行"],
    });

    expect(response.status).toBe(201);
    expect(vi.mocked(createRenderJob).mock.calls[0][1].titleCardLines).toEqual([
      "第一行",
      "",
      "第二行",
    ]);
  });

  it("trims lines and drops trailing blanks before storing", async () => {
    const response = await postRenderJob({
      songsetId: "songset-1",
      titleCardLines: [" 第一行 ", "", ""],
    });

    expect(response.status).toBe(201);
    expect(vi.mocked(createRenderJob).mock.calls[0][1].titleCardLines).toEqual(["第一行"]);
  });

  it("omits titleCardLines when every line is blank", async () => {
    const response = await postRenderJob({
      songsetId: "songset-1",
      titleCardLines: ["   "],
    });

    expect(response.status).toBe(201);
    expect(vi.mocked(createRenderJob).mock.calls[0][1].titleCardLines).toBeUndefined();
  });

  it("rejects more than 20 lines, blank ones included", async () => {
    const response = await postRenderJob({
      songsetId: "songset-1",
      titleCardLines: Array.from({ length: 21 }, () => ""),
    });

    expect(response.status).toBe(400);
    expect(createRenderJob).not.toHaveBeenCalled();
  });

  it("rejects an entry longer than 200 characters", async () => {
    const response = await postRenderJob({
      songsetId: "songset-1",
      titleCardLines: ["字".repeat(201)],
    });

    expect(response.status).toBe(400);
    expect(createRenderJob).not.toHaveBeenCalled();
  });

  it("accepts midnight and rejects the retired dark name", async () => {
    const accepted = await postRenderJob({ songsetId: "songset-1", template: "midnight" });
    expect(accepted.status).toBe(201);

    vi.clearAllMocks();
    mockGetMetrics.mockResolvedValue(defaultMetrics);
    const rejected = await postRenderJob({ songsetId: "songset-1", template: "dark" });
    expect(rejected.status).toBe(400);
  });
});
