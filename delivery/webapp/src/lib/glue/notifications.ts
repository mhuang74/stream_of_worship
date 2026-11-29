/** Window event fired when a slot settles so the header refetches unread notices. */
export const GLUE_NOTIFICATIONS_REFRESH_EVENT = "glue-notifications:refresh";

export interface GlueNotification {
  id: string;
  jobId: string;
  songsetId: string;
  songsetName: string;
  kind: "ready" | "failed";
  beats: number;
  target: "junction" | "intro" | "outro";
  url: string;
  createdAt: string;
}

export interface GlueNotificationsPayload {
  notifications: GlueNotification[];
}
