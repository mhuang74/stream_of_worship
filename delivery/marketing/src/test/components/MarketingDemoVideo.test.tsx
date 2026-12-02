import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { MarketingDemoVideo } from "@/components/MarketingDemoVideo";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it.each([
  { locale: "en", playLabel: "Play the 54-second demo", captions: "English" },
  { locale: "zh-Hant", playLabel: "播放 54 秒示範影片", captions: "繁體中文" },
] as const)("keeps the $locale clip unloaded until playback", async ({ locale, playLabel, captions }) => {
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  const { container } = render(<MarketingDemoVideo locale={locale} />);
  const video = container.querySelector("video");
  expect(video).toHaveAttribute("poster", `/demo/${locale}.webp`);
  expect(video).toHaveAttribute("preload", "none");
  expect(video).not.toHaveAttribute("src");
  expect(video).not.toHaveAttribute("controls");
  expect(video?.querySelector("track")).toBeNull();
  expect(play).not.toHaveBeenCalled();

  const user = userEvent.setup();
  await user.tab();
  expect(screen.getByRole("button", { name: playLabel })).toHaveFocus();
  await user.keyboard("{Enter}");

  const track = video?.querySelector("track");
  expect(video).toHaveAttribute("src", `/demo/${locale}.mp4`);
  expect(video).toHaveAttribute("controls");
  expect(track).toHaveAttribute("kind", "captions");
  expect(track).toHaveAttribute("src", `/demo/${locale}.vtt`);
  expect(track).toHaveAttribute("srclang", locale);
  expect(track).toHaveAttribute("label", captions);
  expect(play).toHaveBeenCalledOnce();
});
