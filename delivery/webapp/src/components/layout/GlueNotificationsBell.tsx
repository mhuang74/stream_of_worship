"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Bell } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useLocale } from "@/hooks/useLocale";
import {
  GLUE_NOTIFICATIONS_REFRESH_EVENT,
  type GlueNotification,
  type GlueNotificationsPayload,
} from "@/lib/glue/notifications";

/**
 * Header unread Generated Transition notices (spec §10). Opening a notice
 * consumes only the notice; the version it points at stays untouched.
 */
export function GlueNotificationsBell() {
  const router = useRouter();
  const { t } = useLocale();
  const [notifications, setNotifications] = useState<GlueNotification[]>([]);
  const [open, setOpen] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    const response = await fetch("/api/glue-notifications", {
      signal,
      cache: "no-store",
    }).catch(() => null);
    if (!response?.ok) return;
    const payload = (await response.json().catch(() => null)) as
      | GlueNotificationsPayload
      | null;
    if (payload && !signal?.aborted) setNotifications(payload.notifications);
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
    return () => {
      controller.abort();
      window.removeEventListener(GLUE_NOTIFICATIONS_REFRESH_EVENT, refresh);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [load]);

  const openNotification = async (notification: GlueNotification) => {
    setOpen(false);
    await fetch(
      `/api/glue-notifications/${encodeURIComponent(notification.id)}/read`,
      { method: "POST" }
    ).catch(() => null);
    setNotifications((previous) =>
      previous.filter((candidate) => candidate.id !== notification.id)
    );
    router.push(notification.url);
  };

  const count = notifications.length;

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          className="relative rounded-full"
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
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72">
        <DropdownMenuGroup>
          <DropdownMenuLabel>{t("glue.notifications.title")}</DropdownMenuLabel>
          <DropdownMenuSeparator />
          {count === 0 ? (
            <p className="px-2 py-3 text-xs text-muted-foreground">
              {t("glue.notifications.empty")}
            </p>
          ) : (
            notifications.map((notification) => (
              <DropdownMenuItem
                key={notification.id}
                className="items-start gap-2 py-2 text-xs"
                data-testid={`glue-notification-${notification.id}`}
                onSelect={(event) => {
                  event.preventDefault();
                  void openNotification(notification);
                }}
              >
                <span
                  className={
                    notification.kind === "failed"
                      ? "mt-1 size-2 shrink-0 rounded-full bg-amber-500"
                      : "mt-1 size-2 shrink-0 rounded-full bg-sky-500"
                  }
                  aria-hidden="true"
                />
                <span className="min-w-0 leading-relaxed">
                  {t(
                    notification.kind === "failed"
                      ? "glue.notifications.failed"
                      : "glue.notifications.ready"
                  )
                    .replace("{songset}", notification.songsetName)
                    .replace("{beats}", String(notification.beats))}
                </span>
              </DropdownMenuItem>
            ))
          )}
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
