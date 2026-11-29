"use client";

import { useEffect } from "react";

const REFRESH_INTERVAL_MS = 30_000;

/** Refresh list counts while generation is active and the tab is visible. */
export function useActiveGlueRefresh(
  active: boolean,
  refresh: (signal: AbortSignal) => void | Promise<void>
): void {
  useEffect(() => {
    if (!active) return;
    let timer: ReturnType<typeof setInterval> | undefined;
    let pending: AbortController | undefined;

    function syncVisibility() {
      clearInterval(timer);
      if (document.visibilityState !== "visible") {
        pending?.abort();
        pending = undefined;
        return;
      }
      timer = setInterval(async () => {
        if (document.visibilityState !== "visible" || pending) return;
        const controller = new AbortController();
        pending = controller;
        try {
          await refresh(controller.signal);
        } finally {
          if (pending === controller) pending = undefined;
        }
      }, REFRESH_INTERVAL_MS);
    }

    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      clearInterval(timer);
      pending?.abort();
      document.removeEventListener("visibilitychange", syncVisibility);
    };
  }, [active, refresh]);
}
