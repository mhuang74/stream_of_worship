"use client";

import { useState, useEffect, useCallback } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import {
  Play,
  Loader2,
  Monitor,
  AlertTriangle,
  Music,
  Clock,
  Download,
  Check,
  RefreshCw,
  Copy,
} from "lucide-react";
import { toast } from "sonner";
import { useLocale } from "@/hooks/useLocale";
import { useSession } from "@/lib/auth-client";
import { ThemeLabel, toSongTheme } from "@/components/songset/ThemeLabel";
import { formatTotalDuration } from "@/lib/i18n/format";
import { getMarketingUrl } from "@/lib/marketing-url";
import {
  downloadShareOfflineArtifacts,
  ShareNoArtifactsError,
} from "@/lib/offline/download-share-offline";
import {
  getShareOfflineRecord,
  type OfflineShareRecord,
} from "@/lib/offline/share-offline-index";
import { isOfflineSupportedOnCurrentDevice } from "@/lib/offline/artifact-cache";

interface PublicSongsetItem {
  id: string;
  position: number;
  songTitle: string | null;
  composer: string | null;
  lyricist: string | null;
  albumName: string | null;
  songMusicalKey: string | null;
  durationSeconds: number | null;
  tempoBpm: number | null;
  recordingMusicalKey: string | null;
  theme: string | null;
}

interface ShareData {
  token: string;
  shareType: "songset" | "renderJob";
  songset: {
    id: string;
    name: string;
    description: string | null;
    totalDurationSeconds: number | null;
    renderState: "unrendered" | "rendering" | "fresh" | "stale" | "failed";
    latestRenderJobId: string | null;
    lastCompletedRenderJobId: string | null;
  };
  items: PublicSongsetItem[];
  playback: {
    selectedRenderJobId: string | null;
    isStale: boolean;
    staleStatus: string | null;
    mediaKind?: "video" | "audio";
    chapterRecordingHashes?: (string | null)[];
    mp3Url: string | null;
    mp4Url: string | null;
    chaptersUrl: string | null;
    chaptersData: unknown;
    mp3SizeBytes: number | null;
    mp4SizeBytes: number | null;
  };
  allowDownload: boolean;
  /** Server-verified viewer session, so the copy CTA appears before a client fetch settles. */
  viewerAuthenticated: boolean;
  createdAt: string;
  expiresAt: string | null;
}

function formatDuration(seconds: number | null): string {
  if (!seconds) return "--:--";
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export default function SharePage() {
  const params = useParams();
  const router = useRouter();
  const { t, locale } = useLocale();
  const { data: session } = useSession();
  const token = params.token as string;
  const isAnonymous = !session?.user;

  const [shareData, setShareData] = useState<ShareData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isStarting, setIsStarting] = useState(false);
  const [downloadedRecord, setDownloadedRecord] = useState<OfflineShareRecord | null>(null);
  const [isDownloading, setIsDownloading] = useState(false);
  const [isCloning, setIsCloning] = useState(false);
  const [isDownloadSupported] = useState(isOfflineSupportedOnCurrentDevice);

  useEffect(() => {
    let cancelled = false;

    async function loadShare() {
      try {
        setIsLoading(true);
        setError(null);

        const res = await fetch(`/api/share/${token}`);

        if (!res.ok) {
          const data = await res.json();
          setErrorStatus(res.status);
          throw new Error(data.error ?? t("control.linkNoLongerAvailable"));
        }

        const data = await res.json();
        if (cancelled) return;
        setShareData(data);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : t("control.failedToLoadShare"));
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    }

    if (token) {
      loadShare();
    }

    return () => {
      cancelled = true;
    };
  }, [token, t]);

  // Cached-copy lookup for the Download affordance + staleness hint
  // (ADR-0009). Silent-failure convention: an unavailable IndexedDB simply
  // hides the "downloaded" state; the button then offers a plain download.
  useEffect(() => {
    let cancelled = false;
    getShareOfflineRecord(token).then((record) => {
      if (!cancelled) setDownloadedRecord(record);
    });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const handlePlay = () => {
    if (!shareData?.playback.mp4Url && !shareData?.playback.mp3Url) return;
    setIsStarting(true);
    // Both media kinds boot through the controller (issue #218): the
    // controller resolves mediaKind from the share API and plays an
    // MP3-only render as audio-only. The separate audio page is gone.
    router.push(`/share/${token}/play/controller`);
  };

  // Staleness hint (ADR-0009): the landing page is the only surface that
  // calls the API, so it is the only surface that can compare the current
  // render against the frozen snapshot. The controller never probes.
  const isStaleDownload =
    downloadedRecord != null &&
    shareData?.playback.selectedRenderJobId != null &&
    downloadedRecord.renderJobId !== shareData.playback.selectedRenderJobId;

  const handleDownload = useCallback(async () => {
    if (!shareData) return;
    const { playback, songset } = shareData;
    if (!playback.selectedRenderJobId) return;

    setIsDownloading(true);

    try {
      await downloadShareOfflineArtifacts({
        token,
        songsetName: songset.name,
        renderJobId: playback.selectedRenderJobId,
        mp3Url: playback.mp3Url,
        mp4Url: playback.mp4Url,
        chaptersUrl: playback.chaptersUrl,
        chapterContentHashes: playback.chapterRecordingHashes,
      });
      setDownloadedRecord({
        token,
        renderJobId: playback.selectedRenderJobId,
        songsetName: songset.name,
        cachedMp3: Boolean(playback.mp3Url),
        cachedMp4: Boolean(playback.mp4Url),
        cachedChapters: Boolean(playback.chaptersUrl),
        cachedAt: new Date().toISOString(),
        chapterContentHashes: playback.chapterRecordingHashes ?? [],
      });
      toast.success(t("share.downloadDone"));
    } catch (err) {
      if (err instanceof ShareNoArtifactsError) {
        toast.error(t("share.downloadNoArtifacts"));
      } else {
        console.error("Share download error:", err);
        toast.error(t("share.downloadFailed"));
      }
    } finally {
      setIsDownloading(false);
    }
  }, [shareData, token, t]);

  /**
   * Copy to my account (spec: shared Songset copy). The token is the only
   * source identity; a 401 means the viewer's session lapsed, so send them
   * through login and back to this share.
   */
  const handleCopy = async () => {
    setIsCloning(true);
    try {
      const res = await fetch(`/api/share/${token}/clone`, { method: "POST" });
      if (res.status === 401) {
        router.push(`/login?callbackUrl=${encodeURIComponent(`/share/${token}`)}`);
        return;
      }
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.error ?? t("share.copyFailed"));
      }
      const data = await res.json();
      if (data.skippedGeneratedTransitions > 0) {
        toast.info(
          t("share.copyDoneSkipped").replace(
            "{count}",
            String(data.skippedGeneratedTransitions),
          ),
        );
      } else {
        toast.success(t("share.copyDone"));
      }
      router.push(`/songsets/${data.id}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("share.copyFailed"));
    } finally {
      setIsCloning(false);
    }
  };

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <Loader2 className="size-8 animate-spin text-muted-foreground" role="status" aria-label={t("control.loading")} />
      </div>
    );
  }

  if (error) {
    const isRevoked = errorStatus === 410 && error?.toLowerCase().includes("revoked");
    const isExpired = errorStatus === 410 && error?.toLowerCase().includes("expired");

    return (
      <div className="min-h-screen flex flex-col items-center justify-center p-6 gap-4">
        <AlertTriangle className="size-12 text-muted-foreground" />
        <p className="text-center text-muted-foreground max-w-sm" role="alert">
          {isRevoked
            ? t("control.shareLinkRevoked")
            : isExpired
              ? t("control.shareLinkExpired")
              : error}
        </p>
      </div>
    );
  }

  if (!shareData) return null;

  const { songset, items, playback } = shareData;
  const hasVideo = !!playback.mp4Url;
  const hasAudio = !!playback.mp3Url;
  const hasArtifacts = hasVideo || hasAudio;
  // Copy requires a session: the server's own answer covers the first paint,
  // the client session keeps the CTA in sync when the viewer signs in.
  const canCopy = Boolean(session?.user) || shareData.viewerAuthenticated;

  const renderUnavailableMessage = () => {
    if (songset.renderState === "unrendered") {
      return t("control.songsetNotRendered");
    }
    if (songset.renderState === "rendering") {
      return t("control.songsetRendering");
    }
    if (songset.renderState === "failed") {
      return t("control.renderingFailed");
    }
    if (!hasArtifacts) {
      return t("control.noPlaybackArtifacts");
    }
    return null;
  };

  const unavailableMessage = renderUnavailableMessage();

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <header className="border-b px-4 py-3">
        <p className="text-sm text-muted-foreground font-medium">Stream of Worship</p>
      </header>

      <main className="flex-1 p-6 max-w-2xl mx-auto w-full space-y-6">
        <div className="space-y-2">
          <h1 className="text-2xl font-bold" data-testid="songset-name">
            {songset.name}
          </h1>
          {songset.description && (
            <p className="text-muted-foreground text-sm">
              {songset.description}
            </p>
          )}
          <div className="flex items-center gap-1 text-sm text-muted-foreground">
            <Clock className="size-3.5" />
            {t("control.total")}: {formatTotalDuration(t, songset.totalDurationSeconds)}
          </div>
        </div>

        <div className="space-y-3">
          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span className="font-medium">{t("control.songList")}</span>
            <span className="flex items-center gap-1">
              <Music className="size-3" />
              {items.length} {items.length === 1 ? t("control.song") : t("control.songs")}
            </span>
          </div>

          <div className="space-y-2">
            {items.map((item, index) => {
              const itemTheme = item.theme ? toSongTheme(item.theme) : null;
              return (
              <div
                key={item.id}
                className="flex items-center gap-3 p-3 rounded-lg bg-muted/50"
              >
                <span className="flex items-center justify-center w-6 h-6 rounded-full bg-primary/10 text-primary text-xs font-medium shrink-0">
                  {index + 1}
                </span>
                <div className="flex-1 min-w-0">
                  <p className="font-medium truncate">
                    {item.songTitle || t("control.unknownSong")}
                  </p>
                  <p className="text-xs text-muted-foreground truncate">
                    {[item.composer, item.lyricist].filter(Boolean).join(" • ") || item.albumName || ""}
                  </p>
                  {itemTheme && (
                    <div className="mt-1">
                      <ThemeLabel theme={itemTheme} />
                    </div>
                  )}
                </div>
                <div className="flex items-center gap-2 shrink-0 text-sm text-muted-foreground">
                  {item.songMusicalKey && (
                    <span className="text-xs">{item.songMusicalKey}</span>
                  )}
                  {item.durationSeconds != null && (
                    <span>{formatDuration(item.durationSeconds)}</span>
                  )}
                  {item.tempoBpm != null && (
                    <span className="text-xs">{Math.round(item.tempoBpm)} BPM</span>
                  )}
                </div>
              </div>
              );
            })}
          </div>
        </div>

        {playback.isStale && (
          <div className="flex items-start gap-2 p-3 rounded-lg bg-amber-50 dark:bg-amber-950/20 border border-amber-200">
            <AlertTriangle className="size-4 text-amber-600 shrink-0 mt-0.5" />
            <p className="text-sm text-amber-700 dark:text-amber-300">
              {t("control.playbackStaleWarning")}
            </p>
          </div>
        )}

        {/* Download affordance (issue #218 PR2, ADR-0009): explicit user
            action, never automatic. The staleness hint lives only here —
            the landing page is the only surface that calls the API and can
            compare the current render against the frozen snapshot. */}
        {playback.selectedRenderJobId && hasArtifacts && isDownloadSupported && (
          <div className="space-y-2">
            {isStaleDownload ? (
              <Button
                variant="outline"
                className="w-full gap-2"
                onClick={handleDownload}
                disabled={isDownloading}
                data-testid="redownload-button"
              >
                {isDownloading ? (
                  <Loader2 className="size-4 animate-spin" />
                ) : (
                  <RefreshCw className="size-4" />
                )}
                {t("share.redownload")}
              </Button>
            ) : downloadedRecord ? (
              <div
                className="flex items-center justify-center gap-2 text-sm text-muted-foreground"
                data-testid="downloaded-hint"
              >
                <Check className="size-4" />
                {t("share.downloaded")}
              </div>
            ) : (
              <Button
                variant="outline"
                className="w-full gap-2"
                onClick={handleDownload}
                disabled={isDownloading}
                data-testid="download-button"
              >
                {isDownloading ? (
                  <Loader2 className="size-4 animate-spin" />
                ) : (
                  <Download className="size-4" />
                )}
                {isDownloading
                  ? t("share.downloading")
                  : t("share.download")}
              </Button>
            )}
          </div>
        )}

        {unavailableMessage ? (
          <p className="text-sm text-muted-foreground text-center">
            {unavailableMessage}
          </p>
        ) : (
          <div className="flex flex-col gap-3 w-full max-w-xs mx-auto">
            {hasVideo && (
              <Button
                size="lg"
                className="w-full h-14 gap-3 text-lg"
                onClick={handlePlay}
                disabled={isStarting}
                aria-label={t("control.playWorshipVideo")}
                data-testid="play-button"
              >
                {isStarting ? (
                  <Loader2 className="size-5 animate-spin" />
                ) : (
                  <Monitor className="size-5" />
                )}
                {t("control.startWorship")}
              </Button>
            )}

            {hasAudio && !hasVideo && (
              <Button
                size="lg"
                className="w-full h-14 gap-3 text-lg"
                onClick={handlePlay}
                disabled={isStarting}
                aria-label={t("control.playAudio")}
                data-testid="play-button"
              >
                {isStarting ? (
                  <Loader2 className="size-5 animate-spin" />
                ) : (
                  <Play className="size-5" />
                )}
                {t("control.startWorship")}
              </Button>
            )}
          </div>
        )}

        {canCopy && (
          <div className="w-full max-w-xs mx-auto">
            <Button
              variant="outline"
              className="w-full gap-2"
              onClick={handleCopy}
              disabled={isCloning}
              data-testid="copy-songset-button"
            >
              {isCloning ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Copy className="size-4" />
              )}
              {isCloning ? t("share.copying") : t("share.copy")}
            </Button>
          </div>
        )}
      </main>
      {isAnonymous && (
        <footer className="border-t px-4 py-6 mt-6">
          <div className="max-w-2xl mx-auto text-center space-y-2">
            <p className="font-medium">{t("control.inviteTitle")}</p>
            <p className="text-sm text-muted-foreground">{t("control.inviteBody")}</p>
            <Link href={getMarketingUrl(locale)} className="text-sm text-primary hover:underline">
              {t("control.inviteCta")}
            </Link>
          </div>
        </footer>
      )}
    </div>
  );
}
