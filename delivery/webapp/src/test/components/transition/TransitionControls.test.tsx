import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent } from "@testing-library/react";
import { renderWithLocale as render } from "@/test/render";
import { TransitionControls } from "@/components/transition/TransitionControls";
import { TransitionSettings } from "@/components/songset/TransitionPanel";

const defaultSettings: TransitionSettings = {
  gapBeats: 2,
  crossfadeEnabled: false,
  crossfadeDurationSeconds: 2,
  keyShiftSemitones: 0,
  tempoRatio: 1.0,
};

const defaultProps = {
  settings: defaultSettings,
  onChange: vi.fn(),
};

function renderControls(props?: Partial<React.ComponentProps<typeof TransitionControls>>) {
  return render(<TransitionControls {...defaultProps} {...props} />);
}

describe("TransitionControls", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe("gap control", () => {
    it("displays the gap in beats at any tempo", () => {
      renderControls({ fromSong: { title: "Song A", tempoBpm: 60 } });
      expect(screen.getByLabelText("gap value")).toHaveTextContent(/^2 beats$/);
    });

    it("renders decrease button", () => {
      renderControls();
      expect(
        screen.getByRole("button", { name: /decrease gap by 0.5 beats/i })
      ).toBeInTheDocument();
    });

    it("renders increase button", () => {
      renderControls();
      expect(
        screen.getByRole("button", { name: /increase gap by 0.5 beats/i })
      ).toBeInTheDocument();
    });

    it("calls onChange with decreased gap on minus click", () => {
      const onChange = vi.fn();
      renderControls({ onChange });
      fireEvent.click(screen.getByRole("button", { name: /decrease gap by 0.5 beats/i }));
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ gapBeats: 1.5 }));
    });

    it("calls onChange with increased gap on plus click", () => {
      const onChange = vi.fn();
      renderControls({ onChange });
      fireEvent.click(screen.getByRole("button", { name: /increase gap by 0.5 beats/i }));
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ gapBeats: 2.5 }));
    });

    it("disables decrease button when gap is 0", () => {
      renderControls({ settings: { ...defaultSettings, gapBeats: 0 } });
      expect(
        screen.getByRole("button", { name: /decrease gap by 0.5 beats/i })
      ).toBeDisabled();
    });

    it("disables increase button when gap is 8", () => {
      renderControls({ settings: { ...defaultSettings, gapBeats: 8 } });
      expect(
        screen.getByRole("button", { name: /increase gap by 0.5 beats/i })
      ).toBeDisabled();
    });

    it("clamps decrease at 0 beats", () => {
      const onChange = vi.fn();
      renderControls({ settings: { ...defaultSettings, gapBeats: 0.5 }, onChange });
      fireEvent.click(screen.getByRole("button", { name: /decrease gap by 0.5 beats/i }));
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ gapBeats: 0 }));
    });

    it("clamps increase at 8 beats", () => {
      const onChange = vi.fn();
      renderControls({ settings: { ...defaultSettings, gapBeats: 7.5 }, onChange });
      fireEvent.click(screen.getByRole("button", { name: /increase gap by 0.5 beats/i }));
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ gapBeats: 8 }));
    });
  });

  describe("crossfade toggle", () => {
    it.each([
      [120, 1, 10, 4, "4 beats"],
      [90, 0.75, 7.5, 3, "3 beats"],
      [null, 0.5, 5, 2, "2 beats"],
    ])("converts bounds and increments at incoming BPM %s", (tempoBpm, min, max, current, label) => {
      const onChange = vi.fn();
      renderControls({
        fromSong: { title: "Outgoing", tempoBpm: 180 },
        toSong: { title: "Incoming", tempoBpm },
        settings: { ...defaultSettings, crossfadeEnabled: true },
        onChange,
      });
      const slider = screen.getByRole("slider", { name: "Crossfade duration" });
      expect(slider).toHaveAttribute("min", String(min));
      expect(slider).toHaveAttribute("max", String(max));
      expect(slider).toHaveAttribute("aria-valuenow", String(current));
      expect(slider).toHaveAttribute("aria-valuetext", label);
      fireEvent.keyDown(slider, { key: "ArrowRight" });
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ crossfadeDurationSeconds: 2.5 }));
    });

    it("uses two seconds only when enabling without a saved duration", () => {
      const onChange = vi.fn();
      renderControls({ settings: { ...defaultSettings, crossfadeDurationSeconds: null }, onChange });
      fireEvent.click(screen.getByRole("switch"));
      expect(onChange).toHaveBeenCalledWith(expect.objectContaining({
        crossfadeEnabled: true, crossfadeDurationSeconds: 2,
      }));
    });

    it("renders crossfade switch", () => {
      renderControls();
      expect(screen.getByRole("switch")).toBeInTheDocument();
    });

    it("reflects crossfade enabled state", () => {
      renderControls({ settings: { ...defaultSettings, crossfadeEnabled: true } });
      expect(screen.getByRole("switch")).toBeChecked();
    });

    it("reflects crossfade disabled state", () => {
      renderControls({ settings: { ...defaultSettings, crossfadeEnabled: false } });
      expect(screen.getByRole("switch")).not.toBeChecked();
    });

    it("calls onChange with toggled crossfade", () => {
      const onChange = vi.fn();
      renderControls({ onChange });
      fireEvent.click(screen.getByRole("switch"));
      expect(onChange).toHaveBeenCalledWith(
        expect.objectContaining({ crossfadeEnabled: true })
      );
    });
  });

  describe("preview button", () => {
    it("renders preview button when onPreview provided", () => {
      renderControls({ onPreview: vi.fn() });
      expect(
        screen.getByRole("button", { name: /preview transition audio/i })
      ).toBeInTheDocument();
    });

    it("does not render preview button when onPreview is not provided", () => {
      renderControls({ onPreview: undefined });
      expect(
        screen.queryByRole("button", { name: /preview transition audio/i })
      ).not.toBeInTheDocument();
    });

    it("calls onPreview when clicked", () => {
      const onPreview = vi.fn();
      renderControls({ onPreview });
      fireEvent.click(screen.getByRole("button", { name: /preview transition audio/i }));
      expect(onPreview).toHaveBeenCalledTimes(1);
    });

    it("disables button when isPreviewLoading is true", () => {
      renderControls({ onPreview: vi.fn(), isPreviewLoading: true });
      expect(
        screen.getByRole("button", { name: /preview transition audio/i })
      ).toBeDisabled();
    });
  });

  describe("waveform panel", () => {
    it("renders waveform preview element", () => {
      renderControls();
      // Waveform is hidden on mobile via CSS but present in DOM
      expect(screen.getByRole("img", { name: /waveform preview/i })).toBeInTheDocument();
    });
  });

  describe("gap progress bar", () => {
    it("renders progress bar for gap", () => {
      renderControls();
      expect(screen.getByRole("progressbar")).toBeInTheDocument();
    });

    it("sets aria-valuenow to gap beats", () => {
      renderControls({ settings: { ...defaultSettings, gapBeats: 4 } });
      const bar = screen.getByRole("progressbar");
      expect(bar).toHaveAttribute("aria-valuenow", "4");
    });
  });

  describe("localization", () => {
    it("renders translated labels in zh-Hant", () => {
      render(<TransitionControls {...defaultProps} />, "zh-Hant");
      expect(screen.getByText("間隔")).toBeInTheDocument();
      expect(screen.getByText("交叉淡入淡出")).toBeInTheDocument();
    });
  });
});
