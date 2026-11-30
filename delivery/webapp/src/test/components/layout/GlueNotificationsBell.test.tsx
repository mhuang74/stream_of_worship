import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { GlueNotificationsBell } from "@/components/layout/GlueNotificationsBell";
import {
  GLUE_NOTIFICATIONS_REFRESH_EVENT,
  type GlueNotification,
} from "@/lib/glue/notifications";
import { renderWithLocale } from "@/test/render";

const mockPush = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }));

const originalFetch = global.fetch;
const fetchMock = vi.fn<typeof fetch>();
const trigger = () => screen.getByTestId("glue-notifications-trigger");
const readRequests = () => fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
const notice = (target: GlueNotification["target"]): GlueNotification => ({
  id: target,
  jobId: `job-${target}`,
  songsetId: "set",
  songsetName: target,
  kind: "ready",
  beats: 4,
  target,
  url: target === "junction" ? "/songsets/set?glueItem=item" : `/songsets/set?glueTarget=${target}`,
  createdAt: "2026-12-01T00:00:00Z",
});

function mockInbox(...notifications: GlueNotification[]) {
  let unread = notifications;
  fetchMock.mockImplementation(async (url, init) => {
    if (init?.method === "POST") {
      unread = unread.filter(({ id }) => url !== `/api/glue-notifications/${id}/read`);
      return new Response();
    }
    return Response.json({ notifications: unread });
  });
}

beforeEach(() => {
  mockPush.mockReset();
  fetchMock.mockReset();
  global.fetch = fetchMock;
  mockInbox();
});

afterEach(() => {
  global.fetch = originalFetch;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("GlueNotificationsBell", () => {
  it("refreshes the Inbox when opened", async () => {
    const user = userEvent.setup();
    renderWithLocale(<GlueNotificationsBell />);

    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/glue-notifications",
        expect.objectContaining({ cache: "no-store" })
      )
    );

    await user.click(trigger());

    expect(await screen.findByText("Generated Transitions")).toBeInTheDocument();
    expect(screen.getByText("No unread Generated Transition notices.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    { target: "junction", key: null },
    { target: "intro", key: "{Enter}" },
    { target: "outro", key: " " },
  ] as const)("reads and opens a $target notice", async ({ target, key }) => {
    const user = userEvent.setup();
    const notification = notice(target);
    mockInbox(notification);
    renderWithLocale(<GlueNotificationsBell />);
    await user.click(trigger());
    const openNotice = await screen.findByTestId(`glue-notification-${target}`);

    if (key) {
      openNotice.focus();
      await user.keyboard(key);
    } else {
      await user.click(openNotice);
    }

    expect(readRequests()).toEqual([
      [`/api/glue-notifications/${target}/read`, { method: "POST" }],
    ]);
    expect(mockPush).toHaveBeenCalledExactlyOnceWith(notification.url);
    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByTestId("glue-notifications-count")).not.toBeInTheDocument();
  });

  it("keeps the Inbox open and preserves keyboard focus when dismissing notices", async () => {
    const user = userEvent.setup();
    mockInbox(notice("junction"), notice("outro"));
    renderWithLocale(<GlueNotificationsBell />);
    await user.click(trigger());
    const [first, second] = await screen.findAllByRole("button", { name: "Dismiss" });

    first.focus();
    await user.keyboard("{Enter}");
    expect(second).toHaveFocus();
    expect(screen.getByTestId("glue-notifications-count")).toHaveTextContent("1");
    expect(trigger()).toHaveAttribute("aria-expanded", "true");
    expect(mockPush).not.toHaveBeenCalled();

    await user.keyboard("{Escape}");
    expect(trigger()).toHaveFocus();
    await user.keyboard("{Enter}");
    const remaining = await screen.findByRole("button", { name: "Dismiss" });
    expect(remaining).toHaveAccessibleDescription("outro · 4 beats ready to audition");

    remaining.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("heading", { name: "Generated Transitions" })).toHaveFocus();
    expect(screen.getByText("No unread Generated Transition notices.")).toBeInTheDocument();
    expect(screen.queryByTestId("glue-notifications-count")).not.toBeInTheDocument();
  });

  it("keeps failed reads retryable, blocks duplicate reads, and clears stale rows on 404", async () => {
    const user = userEvent.setup();
    mockInbox(notice("intro"));
    renderWithLocale(<GlueNotificationsBell />);
    await user.click(trigger());
    const openNotice = await screen.findByTestId("glue-notification-intro");
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    let respond!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => { respond = resolve; }));

    await user.click(openNotice);
    await user.click(dismiss);
    expect(readRequests()).toHaveLength(1);
    expect(openNotice).toHaveAttribute("aria-disabled", "true");
    expect(dismiss).toHaveAttribute("aria-disabled", "true");

    await act(async () => respond(new Response(null, { status: 500 })));
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t clear this notice. Try again.");
    expect(screen.getByTestId("glue-notifications-count")).toHaveTextContent("1");
    expect(mockPush).not.toHaveBeenCalled();

    fetchMock.mockRejectedValueOnce(new Error("offline"));
    await user.click(dismiss);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(openNotice).toBeInTheDocument();

    fetchMock.mockResolvedValueOnce(new Response(null, { status: 404 }));
    await user.click(dismiss);
    expect(readRequests()).toHaveLength(3);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByTestId("glue-notification-intro")).not.toBeInTheDocument();
  });

  it("discards a delayed list response after a dismissal", async () => {
    const user = userEvent.setup();
    const notification = notice("junction");
    mockInbox(notification);
    renderWithLocale(<GlueNotificationsBell />);
    await user.click(trigger());
    const dismiss = await screen.findByRole("button", { name: "Dismiss" });
    let respond!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => { respond = resolve; }));
    window.dispatchEvent(new Event(GLUE_NOTIFICATIONS_REFRESH_EVENT));

    await user.click(dismiss);
    await act(async () => respond(Response.json({ notifications: [notification] })));
    expect(screen.getByText("No unread Generated Transition notices.")).toBeInTheDocument();
    expect(screen.queryByTestId("glue-notifications-count")).not.toBeInTheDocument();
  });

  it("refreshes on visibility return and polls every minute while visible", async () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    renderWithLocale(<GlueNotificationsBell />);
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(fetchMock).toHaveBeenCalledTimes(1);

    visibility.mockReturnValue("visible");
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
