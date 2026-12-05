import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { MarketingDemoVideo } from "@/components/MarketingDemoVideo";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it.each([
  { locale: "en", playLabel: "Play video", captions: "English", webapp: "Webapp demo" },
  { locale: "zh-Hant", playLabel: "播放影片", captions: "繁體中文", webapp: "網頁版操作示範" },
] as const)("keeps the $locale clip unloaded until playback", async ({ locale, playLabel, captions, webapp }) => {
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const { container } = render(<MarketingDemoVideo locale={locale} />);
  const video = container.querySelector("video");
  expect(screen.getByRole("button", { name: webapp })).toHaveAttribute("aria-pressed", "true");
  expect(video).toHaveAttribute("poster", `/demo/webapp-${locale}.webp`);
  expect(video).toHaveAttribute("preload", "none");
  expect(video).not.toHaveAttribute("src");
  expect(video).not.toHaveAttribute("controls");
  expect(video?.querySelector("track")).toBeNull();
  expect(play).not.toHaveBeenCalled();

  const user = userEvent.setup();
  await user.tab();
  await user.tab();
  await user.tab();
  expect(screen.getByRole("button", { name: playLabel })).toHaveFocus();
  await user.keyboard("{Enter}");

  const track = video?.querySelector("track");
  expect(video).toHaveAttribute("src", `/demo/webapp-${locale}.mp4`);
  expect(video).toHaveAttribute("controls");
  expect(track).toHaveAttribute("default");
  expect(track).toHaveAttribute("kind", "captions");
  expect(track).toHaveAttribute("src", `/demo/webapp-${locale}.vtt`);
  expect(track).toHaveAttribute("srclang", locale);
  expect(track).toHaveAttribute("label", captions);
  expect(play).toHaveBeenCalledOnce();
});

it("stops playback on keyboard selection and retries the selected video", async () => {
  const play = vi.spyOn(HTMLMediaElement.prototype, "play")
    .mockResolvedValueOnce()
    .mockRejectedValueOnce(new Error("Could not play"))
    .mockResolvedValueOnce();
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  const user = userEvent.setup();
  const { container } = render(<MarketingDemoVideo locale="en" />);

  await user.click(screen.getByRole("button", { name: "Play video" }));
  const webapp = container.querySelector("video");
  await user.tab({ shift: true });
  const animation = screen.getByRole("button", { name: "Animated overview" });
  expect(animation).toHaveFocus();
  await user.keyboard("{Enter}");

  expect(pause.mock.instances[0]).toBe(webapp);
  expect(animation).toHaveAttribute("aria-pressed", "true");
  const video = container.querySelector("video");
  expect(video).toHaveAttribute("poster", "/demo/en.webp");
  expect(video).not.toHaveAttribute("src");
  expect(video?.querySelector("track")).toBeNull();

  await user.click(screen.getByRole("button", { name: "Play video" }));
  expect(video).toHaveAttribute("src", "/demo/en.mp4");
  expect(video?.querySelector("track")).toHaveAttribute("src", "/demo/en.vtt");
  await user.click(await screen.findByRole("button", { name: "Try playback again" }));
  expect(load).toHaveBeenCalledOnce();
  expect(play).toHaveBeenCalledTimes(3);
  expect(video).toHaveAttribute("controls");
});
