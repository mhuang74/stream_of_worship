import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor, fireEvent } from "@testing-library/react";
import { renderWithLocale as render } from "@/test/render";

const mockPush = vi.fn();
const mockRouterInstance = { push: mockPush, replace: vi.fn() };
vi.mock("next/navigation", () => ({
  useRouter: () => mockRouterInstance,
  useParams: () => ({ token: "share-tok" }),
}));

const { mockUseSession } = vi.hoisted(() => ({ mockUseSession: vi.fn() }));
vi.mock("@/lib/auth-client", () => ({
  useSession: (...args: unknown[]) => mockUseSession(...args),
}));

const { mockToast } = vi.hoisted(() => ({
  mockToast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));
vi.mock("sonner", () => ({ toast: mockToast }));

const { mockGetShareOfflineRecord } = vi.hoisted(() => ({
  mockGetShareOfflineRecord: vi.fn(),
}));
vi.mock("@/lib/offline/share-offline-index", () => ({
  getShareOfflineRecord: (...args: unknown[]) => mockGetShareOfflineRecord(...args),
}));

import SharePage from "@/app/share/[token]/page";

const baseShareResponse = {
  token: "share-tok",
  shareType: "songset" as const,
  songset: {
    id: "ss-1",
    name: "Shared Set Name",
    description: null,
    totalDurationSeconds: 600,
    renderState: "unrendered" as const,
    latestRenderJobId: null,
    lastCompletedRenderJobId: null,
  },
  items: [],
  playback: {
    selectedRenderJobId: null,
    isStale: false,
    staleStatus: null,
    mp3Url: null,
    mp4Url: null,
    chaptersUrl: null,
    chaptersData: null,
    mp3SizeBytes: null,
    mp4SizeBytes: null,
  },
  allowDownload: false,
  viewerAuthenticated: true,
  createdAt: new Date().toISOString(),
  expiresAt: null,
};

const signedInSession = {
  data: { user: { id: "9", name: "Reader", email: "reader@example.com" } },
  isPending: false,
};

function mockFetchSequence(cloneResponse: { status: number; body: unknown }) {
  global.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/clone")) {
      return {
        ok: cloneResponse.status >= 200 && cloneResponse.status < 300,
        status: cloneResponse.status,
        json: () => Promise.resolve(cloneResponse.body),
      } as Response;
    }
    return {
      ok: true,
      status: 200,
      json: () => Promise.resolve(baseShareResponse),
    } as Response;
  }) as unknown as typeof fetch;
}

describe("SharePage copy to my account", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSession.mockReturnValue(signedInSession);
    mockGetShareOfflineRecord.mockResolvedValue(null);
  });

  it("shows the copy CTA to a signed-in viewer and navigates to the new Songset", async () => {
    mockFetchSequence({
      status: 201,
      body: { id: "new-songset", name: "Shared Set Name", skippedGeneratedTransitions: 0 },
    });

    render(<SharePage />);

    const button = await screen.findByTestId("copy-songset-button");
    expect(button).toHaveTextContent("Copy to my account");

    fireEvent.click(button);

    await waitFor(() => {
      expect(mockPush).toHaveBeenCalledWith("/songsets/new-songset");
    });
    expect(global.fetch).toHaveBeenCalledWith("/api/share/share-tok/clone", { method: "POST" });
    expect(mockToast.success).toHaveBeenCalledWith("Copied to your account");
    expect(mockToast.info).not.toHaveBeenCalled();
  });

  it("offers the CTA for a server-verified viewer even before the client session settles", async () => {
    mockUseSession.mockReturnValue({ data: null, isPending: true });
    mockFetchSequence({ status: 201, body: { id: "new-songset" } });

    render(<SharePage />);

    expect(await screen.findByTestId("copy-songset-button")).toBeInTheDocument();
  });

  it("hides the copy CTA from an anonymous viewer", async () => {
    mockUseSession.mockReturnValue({ data: null, isPending: false });
    global.fetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ ...baseShareResponse, viewerAuthenticated: false }),
    })) as unknown as typeof fetch;

    render(<SharePage />);

    await waitFor(() => {
      expect(screen.getByTestId("songset-name")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("copy-songset-button")).not.toBeInTheDocument();
  });

  it("reports skipped transitions as an info toast", async () => {
    mockFetchSequence({
      status: 201,
      body: { id: "new-songset", name: "Shared Set Name", skippedGeneratedTransitions: 2 },
    });

    render(<SharePage />);
    fireEvent.click(await screen.findByTestId("copy-songset-button"));

    await waitFor(() => {
      expect(mockToast.info).toHaveBeenCalledWith(
        "Copied to your account, but 2 generated transition(s) could not be copied and need regeneration",
      );
    });
    expect(mockPush).toHaveBeenCalledWith("/songsets/new-songset");
  });

  it("sends an unauthenticated copy attempt through login", async () => {
    mockFetchSequence({ status: 401, body: { error: "Unauthorized" } });

    render(<SharePage />);
    fireEvent.click(await screen.findByTestId("copy-songset-button"));

    await waitFor(() => {
      expect(mockPush).toHaveBeenCalledWith(
        "/login?callbackUrl=%2Fshare%2Fshare-tok",
      );
    });
    expect(mockPush).not.toHaveBeenCalledWith(expect.stringContaining("/songsets/"));
  });

  it("surfaces a server failure as an error toast", async () => {
    mockFetchSequence({ status: 500, body: { error: "Failed to copy shared songset" } });

    render(<SharePage />);
    fireEvent.click(await screen.findByTestId("copy-songset-button"));

    await waitFor(() => {
      expect(mockToast.error).toHaveBeenCalledWith("Failed to copy shared songset");
    });
    expect(mockPush).not.toHaveBeenCalled();
  });

  it("renders the zh-Hant label", async () => {
    mockFetchSequence({ status: 201, body: { id: "new-songset" } });

    render(<SharePage />, "zh-Hant");

    expect(await screen.findByTestId("copy-songset-button")).toHaveTextContent("複製到我的帳戶");
  });
});
