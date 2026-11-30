import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { GlueNotificationsBell } from "@/components/layout/GlueNotificationsBell";
import { renderWithLocale } from "@/test/render";

const mockPush = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }));

const originalFetch = global.fetch;

beforeEach(() => {
  mockPush.mockReset();
  global.fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ notifications: [] }),
  } as unknown as Response);
});

afterEach(() => {
  global.fetch = originalFetch;
});

describe("GlueNotificationsBell", () => {
  it("opens the notifications menu without crashing", async () => {
    const user = userEvent.setup();
    renderWithLocale(<GlueNotificationsBell />);

    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/glue-notifications",
        expect.objectContaining({ cache: "no-store" })
      )
    );

    await user.click(screen.getByTestId("glue-notifications-trigger"));

    expect(await screen.findByText("Generated Transitions")).toBeInTheDocument();
    expect(screen.getByText("No unread Generated Transition notices.")).toBeInTheDocument();
  });
});
