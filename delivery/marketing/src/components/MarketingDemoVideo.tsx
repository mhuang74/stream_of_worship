"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { Play } from "lucide-react";
import { t, type Locale } from "@/messages";

const demos = [
  { id: "webapp", label: "home.signedOut.demoWebapp" },
  { id: "animation", label: "home.signedOut.demoAnimation" },
] as const;

export function MarketingDemoVideo({ locale }: { locale: Locale }) {
  const [selected, setSelected] = useState<(typeof demos)[number]["id"]>("webapp");
  const asset = `/demo/${selected === "webapp" ? "webapp-" : ""}${locale}`;

  return (
    <>
      <div className="mb-4 flex flex-wrap justify-center gap-2">
        {demos.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            aria-pressed={selected === id}
            onClick={() => setSelected(id)}
            className="min-h-11 rounded-full border border-border px-4 text-sm font-semibold hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring aria-pressed:bg-primary aria-pressed:text-primary-foreground"
          >
            {t(locale, label)}
          </button>
        ))}
      </div>
      <DemoPlayer key={asset} locale={locale} asset={asset} />
    </>
  );
}

function DemoPlayer({ locale, asset }: { locale: Locale; asset: string }) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [started, setStarted] = useState(false);
  const [failed, setFailed] = useState(false);
  const title = t(locale, "home.signedOut.demoTitle");

  useLayoutEffect(() => {
    const video = videoRef.current;
    return () => {
      if (video?.hasAttribute("src")) video.pause();
    };
  }, []);

  function start() {
    const video = videoRef.current;
    if (!video) return;

    if (!started) video.src = `${asset}.mp4`;
    if (failed) video.load();
    setStarted(true);
    setFailed(false);
    void video.play().then(
      () => video.focus({ preventScroll: true }),
      () => setFailed(true),
    );
  }

  return (
    <div className="relative aspect-video overflow-hidden rounded-2xl border border-border bg-[#141a2b] shadow-xl">
      <video
        ref={videoRef}
        aria-label={title}
        tabIndex={started && !failed ? 0 : -1}
        className="block size-full [&::cue]:text-[length:clamp(0.8125rem,2.6vw,1.125rem)]"
        poster={`${asset}.webp`}
        preload="none"
        controls={started && !failed}
        playsInline
        onError={() => setFailed(true)}
      >
        {started && (
          <track
            default
            kind="captions"
            src={`${asset}.vtt`}
            srcLang={locale}
            label={t(locale, "home.signedOut.demoCaptions")}
          />
        )}
      </video>
      {(!started || failed) && (
        <div className="absolute inset-0 grid place-items-center bg-black/25 p-3">
          <div className="text-center">
            <button
              type="button"
              onClick={start}
              className="inline-flex min-h-12 items-center gap-2 rounded-full bg-white px-4 py-2 text-sm font-semibold text-[#141a2b] shadow-lg hover:bg-[#f0ebff] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-white sm:px-6 sm:text-base"
            >
              <Play aria-hidden="true" className="size-4 fill-current" />
              {t(locale, failed ? "home.signedOut.demoRetry" : "home.signedOut.demoPlay")}
            </button>
            {failed && (
              <p role="status" className="mt-2 rounded bg-black/80 px-2 py-1 text-sm text-white">
                {t(locale, "home.signedOut.demoError")}
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
