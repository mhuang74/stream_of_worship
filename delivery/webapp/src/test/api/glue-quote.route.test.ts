import { describe, it, expect, beforeEach, vi } from "vitest";
import { NextRequest } from "next/server";

import { GET } from "@/app/api/songsets/[id]/glue-quote/route";
import { auth } from "@/lib/auth";
import { getGlueQuote, GlueQuoteError } from "@/lib/glue/quote";

vi.mock("@/lib/auth", () => ({ auth: { api: { getSession: vi.fn() } } }));
vi.mock("@/lib/glue/quote", () => {
  class MockGlueQuoteError extends Error {
    readonly code: string;
    readonly status: number;
    constructor(code: string, status: number, message: string) {
      super(message);
      this.name = "GlueQuoteError";
      this.code = code;
      this.status = status;
    }
  }
  return { getGlueQuote: vi.fn(), GlueQuoteError: MockGlueQuoteError };
});

const mockGetGlueQuote = vi.mocked(getGlueQuote);
const params = { params: Promise.resolve({ id: "songset-1" }) };

function request(query: string): NextRequest {
  const url = `http://localhost:3000/api/songsets/songset-1/glue-quote${query}`;
  const req = new Request(url) as unknown as NextRequest;
  Object.defineProperty(req, "nextUrl", { value: new URL(url), writable: false });
  return req;
}

const QUOTE = {
  target: "junction",
  descriptorKey: "a".repeat(64),
  fromItemId: "item-a",
  toItemId: "item-b",
  beats: 4,
  seconds: 8,
  fast: { available: true, reason: null, remaining: 2, limit: 2, resetAt: null },
  standard: {
    available: true,
    reason: null,
    remaining: 9,
    limit: 10,
    resetAt: null,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth.api.getSession).mockResolvedValue({ user: { id: 7 } } as never);
});

describe("GET /api/songsets/[id]/glue-quote", () => {
  it("requires a session", async () => {
    vi.mocked(auth.api.getSession).mockResolvedValue(null);
    const response = await GET(request("?fromItemId=item-a&beats=4"), params);
    expect(response.status).toBe(401);
    expect(mockGetGlueQuote).not.toHaveBeenCalled();
  });

  it("requires fromItemId, a target, and a valid beats length", async () => {
    for (const query of [
      "?beats=4",
      "?fromItemId=item-a",
      "?fromItemId=item-a&beats=3",
    ]) {
      const response = await GET(request(query), params);
      expect(response.status).toBe(400);
      expect((await response.json()).code).toBe("GLUE_INVALID_REQUEST");
    }
    expect(mockGetGlueQuote).not.toHaveBeenCalled();
  });

  it("returns 404 for an unknown or unowned Songset item", async () => {
    mockGetGlueQuote.mockResolvedValue(null);
    const response = await GET(request("?fromItemId=item-a&beats=4"), params);
    expect(response.status).toBe(404);
  });

  it("maps quote validation codes and statuses verbatim", async () => {
    for (const [code, status] of [
      ["GLUE_INPUTS_CHANGED", 409],
      ["GLUE_DURATION_TOO_LONG", 422],
    ] as const) {
      mockGetGlueQuote.mockRejectedValue(new GlueQuoteError(code, status, code));
      const response = await GET(request("?fromItemId=item-a&beats=4"), params);
      expect(response.status).toBe(status);
      expect(await response.json()).toEqual({ code, message: code });
    }
  });

  it("passes owner, item, target, and beats and returns the per-mode quote verbatim", async () => {
    mockGetGlueQuote.mockResolvedValue(QUOTE as never);
    const response = await GET(
      request("?fromItemId=item-a&target=junction&beats=4"),
      params
    );
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual(QUOTE);
    expect(mockGetGlueQuote).toHaveBeenCalledWith({
      songsetId: "songset-1",
      userId: 7,
      fromItemId: "item-a",
      target: "junction",
      beats: 4,
    });
  });

  it("refuses Intro/Outro quoting while boundaries are disabled", async () => {
    process.env.SOW_SONGSET_BOUNDARIES_ENABLED = "0";
    const response = await GET(
      request("?fromItemId=item-a&target=intro&beats=4"),
      params
    );
    expect(response.status).toBe(409);
    expect(mockGetGlueQuote).not.toHaveBeenCalled();
  });
});
