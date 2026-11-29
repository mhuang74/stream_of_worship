import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithLocale as render } from "@/test/render";
import {
  GlueVersionList,
  type GlueVersionListProps,
} from "@/components/songset/GlueVersionList";
import type {
  ResolvedGlueSlot,
  ResolvedGlueTargetSlots,
} from "@/lib/glue/resolve";
import type { GlueApiError } from "@/lib/glue/client";

const QUOTE = {
  fromItemId: "item-a",
  toItemId: "item-b",
  descriptorKey: "descriptor-a",
  beats: 4,
  seconds: 3,
  fast: { available: true, reason: null, remaining: 2, limit: 2, resetAt: null },
  standard: {
    available: true,
    reason: null,
    remaining: 10,
    limit: 10,
    resetAt: null,
  },
};

function slot(overrides: Partial<ResolvedGlueSlot> = {}): ResolvedGlueSlot {
  return {
    jobId: "job-1",
    mode: "standard",
    beats: 4,
    phase: "ready",
    active: false,
    elapsedSeconds: 0,
    createdAt: "2026-11-29T10:00:00.000Z",
    errorCode: null,
    errorDetail: null,
    take: {
      id: "take-1",
      seconds: 3,
      createdAt: "2026-11-29T10:00:00.000Z",
      status: "ready",
      stale: false,
    },
    inUse: false,
    ...overrides,
  };
}

function target(
  overrides: Partial<ResolvedGlueTargetSlots> = {}
): ResolvedGlueTargetSlots {
  return {
    target: "junction",
    fromItemId: "item-a",
    toItemId: "item-b",
    inUseTakeId: null,
    versions: [slot()],
    history: null,
    unavailableReason: null,
    ...overrides,
  };
}

function props(
  overrides: Partial<GlueVersionListProps> = {}
): GlueVersionListProps {
  return {
    songsetId: "songset-1",
    target: target(),
    headingId: "glue-heading",
    title: "Amazing Grace → Holy Holy Holy",
    quota: null,
    reveal: true,
    onGenerate: vi.fn(async () => null),
    onUse: vi.fn(async () => null),
    onTurnOff: vi.fn(async () => null),
    onDelete: vi.fn(async () => null),
    onCancel: vi.fn(async () => null),
    onFinish: vi.fn(async () => null),
    onRetryPaid: vi.fn(async () => null),
    onRedispatch: vi.fn(async () => null),
    isJobPending: () => false,
    ...overrides,
  };
}

const readyQuote = vi.fn(async () => ({
  ok: true,
  json: async () => QUOTE,
}));

describe("GlueVersionList", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", readyQuote);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("auditions a candidate without selecting it", () => {
    const onPreview = vi.fn();
    const onUse = vi.fn(async () => null);
    render(<GlueVersionList {...props({ onPreview, onUse })} />);

    fireEvent.click(screen.getByTestId("glue-version-preview"));
    expect(onPreview).toHaveBeenCalledWith("take-1");
    expect(onUse).not.toHaveBeenCalled();
  });

  it("selects an unused version and turns off the selected one", async () => {
    const onUse = vi.fn(async () => null);
    const { unmount } = render(<GlueVersionList {...props({ onUse })} />);
    fireEvent.click(screen.getByTestId("glue-version-use"));
    await waitFor(() => expect(onUse).toHaveBeenCalledWith("take-1"));
    unmount();

    const onTurnOff = vi.fn(async () => null);
    render(
      <GlueVersionList
        {...props({
          target: target({ inUseTakeId: "take-1", versions: [slot({ inUse: true })] }),
          onTurnOff,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("glue-version-turn-off"));
    await waitFor(() => expect(onTurnOff).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("glue-version-delete")).toBeDisabled();
  });

  it("deletes an unused version and dismisses cancelled history", async () => {
    const onDelete = vi.fn(async () => null);
    const { unmount } = render(<GlueVersionList {...props({ onDelete })} />);
    fireEvent.click(screen.getByTestId("glue-version-delete"));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("job-1"));
    unmount();

    render(
      <GlueVersionList
        {...props({
          target: target({
            versions: [],
            history: slot({ jobId: "job-2", phase: "cancelled", take: null }),
          }),
          onDelete,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("glue-version-dismiss"));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith("job-2"));
  });

  it("offers free finish and paid retry for failed history", async () => {
    const onFinish = vi.fn(async () => null);
    const onRetryPaid = vi.fn(async () => null);
    const history = slot({
      jobId: "job-2",
      phase: "failed",
      take: null,
      errorCode: "GLUE_PROVIDER_UNKNOWN",
    });
    const { unmount } = render(
      <GlueVersionList
        {...props({
          target: target({ versions: [], history }),
          historyStatus: {
            jobId: "job-2",
            phase: "failed",
            retryKind: "free",
          } as never,
          onFinish,
          onRetryPaid,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("glue-version-finish"));
    await waitFor(() => expect(onFinish).toHaveBeenCalledWith("job-2"));
    expect(screen.queryByTestId("glue-version-retry")).not.toBeInTheDocument();
    unmount();

    render(
      <GlueVersionList
        {...props({
          target: target({ versions: [], history }),
          historyStatus: {
            jobId: "job-2",
            phase: "failed",
            retryKind: "paid",
          } as never,
          onFinish,
          onRetryPaid,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("glue-version-retry"));
    await waitFor(() => expect(onRetryPaid).toHaveBeenCalledWith("job-2"));
  });

  it("blocks generation at the three-version cap and in-flight cap", () => {
    const { unmount } = render(
      <GlueVersionList
        {...props({
          target: target({
            versions: [
              slot({ jobId: "job-1" }),
              slot({ jobId: "job-2" }),
              slot({ jobId: "job-3" }),
            ],
          }),
        })}
      />
    );
    expect(screen.getByTestId("glue-generate-fast")).toBeDisabled();
    expect(screen.getByTestId("glue-generate-standard")).toBeDisabled();
    expect(screen.getByTestId("glue-generate-blocked")).toHaveTextContent(
      "The 3-version limit is reached."
    );
    unmount();

    render(
      <GlueVersionList
        {...props({ target: target({ versions: [] }), standardInFlight: { used: 6, limit: 6 } })}
      />
    );
    expect(screen.getByTestId("glue-generate-standard")).toBeDisabled();
  });

  it("quotes and starts the chosen length and mode", async () => {
    const onGenerate = vi.fn(async () => null);
    render(<GlueVersionList {...props({ target: target({ versions: [] }), onGenerate })} />);

    expect(screen.getByTestId("glue-beats-8")).toBeChecked();
    expect(screen.queryByTestId("glue-quote-seconds")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("glue-generate-standard")).toBeEnabled());
    fireEvent.click(screen.getByTestId("glue-generate-standard"));
    expect(onGenerate).not.toHaveBeenCalled();
    const dialog = within(screen.getByRole("alertdialog"));
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(onGenerate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("glue-generate-standard"));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Generate · Standard" }));

    await waitFor(() =>
      expect(onGenerate).toHaveBeenCalledWith({
        beats: 8,
        mode: "standard",
        expectedDescriptorKey: "descriptor-a",
      })
    );
  });

  it("surfaces a failed action instead of provider vocabulary", async () => {
    const error: GlueApiError = {
      httpStatus: 429,
      code: "GLUE_IN_FLIGHT_LIMIT",
      message: "too many",
    };
    const onUse = vi.fn(async () => error);
    render(<GlueVersionList {...props({ onUse })} />);

    fireEvent.click(screen.getByTestId("glue-version-use"));
    await waitFor(() =>
      expect(screen.getByTestId("glue-action-error")).toHaveTextContent(
        "Six Standard Generated Transitions are already running. Wait for one to finish."
      )
    );
  });
});
