"use client";

import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { Play, RotateCcw } from "lucide-react";
import styles from "./ArrangementDemo.module.css";

const DURATION_MS = 5000;
const subscribe = () => () => {};
const getClientSnapshot = () => true;
const getServerSnapshot = () => false;

type ArrangementPlaybackProps = {
  title: string;
  caption: string;
  play: string;
  playing: string;
  replay: string;
  children: ReactNode;
};

export function ArrangementPlayback({
  title, caption, play, playing, replay, children,
}: ArrangementPlaybackProps) {
  const hydrated = useSyncExternalStore(subscribe, getClientSnapshot, getServerSnapshot);
  const [phase, setPhase] = useState<"ready" | "playing" | "finished">("ready");

  useEffect(() => {
    if (phase !== "playing") return;
    const timer = window.setTimeout(() => setPhase("finished"), DURATION_MS);
    return () => window.clearTimeout(timer);
  }, [phase]);

  const isPlaying = phase === "playing";
  const Icon = phase === "finished" ? RotateCcw : Play;

  return (
    <figure className={styles.demo} data-playing={isPlaying} style={{ "--playback-duration": `${DURATION_MS}ms` } as React.CSSProperties}>
      <div className={styles.header}>
        <p className={styles.label}>{title}</p>
        {hydrated && (
          <button
            type="button"
            className={styles.play}
            aria-disabled={isPlaying}
            onClick={() => { if (!isPlaying) setPhase("playing"); }}
          >
            <Icon aria-hidden="true" size={14} />
            {isPlaying ? playing : phase === "finished" ? replay : play}
          </button>
        )}
      </div>
      {children}
      <figcaption className={styles.caption}>{caption}</figcaption>
    </figure>
  );
}
