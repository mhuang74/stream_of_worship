"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Bell } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useLocale } from "@/hooks/useLocale";
import {
  GLUE_NOTIFICATIONS_REFRESH_EVENT,
  type GlueNotification,
  type GlueNotificationsPayload,
} from "@/lib/glue/notifications";

/**
 * Header unread Generated Transition notices (spec §10).
 */
export function GlueNotificationsBell() {
  const router = useRouter();
  const { t } = useLocale();
  const [notifications, setNotifications] = useState<GlueNotification[]>([]);
  const [open, setOpen] = useState(false);
  const [readStates, setReadStates] = useState<Record<string, "pending" | "failed">>({});
  const pendingReads = useRef(new Set<string>());
  const latestLoad = useRef(0);
  const inboxId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    const loadId = ++latestLoad.current;
    const response = await fetch("/api/glue-notifications", {
      signal,
      cache: "no-store",
    }).catch(() => null);
    if (!response?.ok) return;
    const payload = (await response.json().catch(() => null)) as
      | GlueNotificationsPayload
      | null;
    if (payload && !signal?.aborted && loadId === latestLoad.current) {
      setNotifications(payload.notifications);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => void load(controller.signal);
    const onVisibility = () => {
      if (document.visibilityState === "visible") refresh();
    };
    void Promise.resolve().then(() => {
      if (!controller.signal.aborted) refresh();
    });
    window.addEventListener(GLUE_NOTIFICATIONS_REFRESH_EVENT, refresh);
    document.addEventListener("visibilitychange", onVisibility);
    const poll = window.setInterval(onVisibility, 60_000);
    return () => {
      controller.abort();
      window.clearInterval(poll);
      window.removeEventListener(GLUE_NOTIFICATIONS_REFRESH_EVENT, refresh);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [load]);

  const clearNotification = async (
    notification: GlueNotification,
    action: "open" | "dismiss",
    row?: HTMLLIElement | null
  ) => {
    const { id } = notification;
    if (pendingReads.current.has(id)) return;
    pendingReads.current.add(id);
    setReadStates((previous) => ({ ...previous, [id]: "pending" }));

    const response = await fetch(
      `/api/glue-notifications/${encodeURIComponent(id)}/read`,
      { method: "POST" }
    ).catch(() => null);
    pendingReads.current.delete(id);
    if (response?.status !== 200 && response?.status !== 404) {
      setReadStates((previous) => ({ ...previous, [id]: "failed" }));
      return;
    }

    // Any list request already in flight can still contain this notice.
    latestLoad.current++;
    if (action === "dismiss" && row?.contains(document.activeElement)) {
      const dismissSelector = "[data-notice-dismiss]";
      const focusTarget =
        row.nextElementSibling?.querySelector<HTMLButtonElement>(dismissSelector) ??
        row.previousElementSibling?.querySelector<HTMLButtonElement>(dismissSelector) ??
        headingRef.current;
      focusTarget?.focus();
    }
    setNotifications((previous) =>
      previous.filter((candidate) => candidate.id !== id)
    );
    setReadStates((previous) => {
      const remaining = { ...previous };
      delete remaining[id];
      return remaining;
    });
    if (action === "open") {
      setOpen(false);
      router.push(notification.url);
    }
  };

  const count = notifications.length;

  return (
    <Popover
      open={open}
      onOpenChange={(nextOpen) => {
        setOpen(nextOpen);
        if (nextOpen) void load();
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          className="relative size-11 rounded-full"
          aria-label={
            count > 0
              ? t("glue.notifications.aria").replace("{count}", String(count))
              : t("glue.notifications.title")
          }
          data-testid="glue-notifications-trigger"
        >
          <Bell className="size-5" aria-hidden="true" />
          {count > 0 && (
            <span
              className="absolute -right-0.5 -top-0.5 flex min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-semibold leading-4 text-primary-foreground"
              data-testid="glue-notifications-count"
            >
              {count > 99 ? "99+" : count}
            </span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        aria-labelledby={inboxId}
        className="w-80 max-w-[calc(100vw-1.5rem)] p-2"
      >
        <h2 ref={headingRef} id={inboxId} tabIndex={-1} className="px-2 py-1 text-sm font-medium">
          {t("glue.notifications.title")}
        </h2>
        {count === 0 ? (
          <p className="border-t px-2 py-3 text-xs text-muted-foreground">
            {t("glue.notifications.empty")}
          </p>
        ) : (
          <ul className="divide-y border-t">
            {notifications.map((notification) => {
              const noticeId = `${inboxId}-${notification.id}`;
              const pending = readStates[notification.id] === "pending";
              const failed = readStates[notification.id] === "failed";
              const text = t(
                notification.kind === "failed"
                  ? "glue.notifications.failed"
                  : "glue.notifications.ready"
              )
                .replace("{songset}", notification.songsetName)
                .replace("{beats}", String(notification.beats));
              return (
                <li key={notification.id} className="py-1">
                  <div className="flex items-start gap-1">
                    <Button
                      type="button"
                      variant="ghost"
                      aria-disabled={pending}
                      className="h-auto min-h-11 min-w-0 flex-1 justify-start gap-2 px-2 py-2 text-left text-xs whitespace-normal aria-disabled:opacity-50"
                      data-testid={`glue-notification-${notification.id}`}
                      onClick={() => void clearNotification(notification, "open")}
                    >
                      <span
                        className={
                          notification.kind === "failed"
                            ? "size-2 shrink-0 rounded-full bg-amber-500"
                            : "size-2 shrink-0 rounded-full bg-sky-500"
                        }
                        aria-hidden="true"
                      />
                      <span id={noticeId} className="min-w-0 leading-relaxed wrap-anywhere">
                        {text}
                      </span>
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      aria-describedby={noticeId}
                      aria-disabled={pending}
                      data-notice-dismiss
                      className="h-11 min-w-11 px-2 text-xs aria-disabled:opacity-50"
                      onClick={(event) =>
                        void clearNotification(notification, "dismiss", event.currentTarget.closest("li"))
                      }
                    >
                      {t("glue.notifications.dismiss")}
                    </Button>
                  </div>
                  {failed && (
                    <p role="alert" className="px-2 pb-1 text-xs text-destructive">
                      {t("glue.notifications.readFailed")}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}
