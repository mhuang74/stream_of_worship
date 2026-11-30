"use client";

import { useState, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import dynamic from "next/dynamic";
import { SongsetList, Songset } from "@/components/songset/SongsetList";
import { RenderState } from "@/components/songset/RenderStatusBadge";
import { toast } from "sonner";
import { useLocale } from "@/hooks/useLocale";
import { useConnectivity } from "@/hooks/useConnectivity";
import { useOfflineRedirect } from "@/hooks/useOfflineRedirect";
import { useActiveGlueRefresh } from "@/hooks/useActiveGlueRefresh";
import { sanitizeFilename, fetchSignedUrlAndDownload } from "@/lib/download";
import { buildSongsetsUrl, saveSongsetListState } from "@/lib/songset-list-state";
import { removeOfflineSongset, listOfflineRecords } from "@/lib/offline/offline-index";
import { downloadOfflineArtifacts, NoArtifactsError } from "@/lib/offline/download-offline";
import { unlockAudioContext } from "@/lib/audio/audio-context";
import { useSongsetListen } from "@/contexts/SongsetListenContext";

const ShareDialog = dynamic(
  () => import("@/components/share/ShareDialog").then((m) => ({ default: m.ShareDialog })),
  { ssr: false }
);

interface ApiSongset {
  id: string;
  name: string;
  description: string | null;
  createdAt: string;
  updatedAt: string;
  renderState: RenderState;
  itemCount: number;
  durationSeconds: number | null;
  latestRenderJobId: string | null;
  lastFailedRenderJobId: string | null;
  lastCompletedRenderJobId: string | null;
  renderErrorMessage: string | null;
  failedAt: string | null;
  themes: string[];
  glueCounts: { active: number; ready: number; failed: number };
}

interface ApiResponse {
  songsets: ApiSongset[];
  total: number;
}

/**
 * Offline badge merge (issue #207): the offline index lives client-side
 * (IndexedDB), so it merges into the freshly fetched rows. Staleness is the
 * row's existing value (renderState out of date) OR the cached copy's
 * renderJobId no longer matching the songset's latest renderJobId. Runs
 * inside the fetch choke point so every setSongsets (refetch, search,
 * pagination) re-merges; rows without an index record keep the transform's
 * defaults untouched.
 */
async function transformSongsetsWithOffline(
  songsets: ApiSongset[]
): Promise<Songset[]> {
  const rows = transformSongsets(songsets);
  const records = await listOfflineRecords();
  if (records.length === 0) return rows;
  return rows.map((songset) => {
    const record = records.find((r) => r.songsetId === songset.id);
    if (!record) return songset;
    return {
      ...songset,
      isOfflineAvailable: true,
      isArtifactsStale:
        songset.isArtifactsStale ||
        record.renderJobId !== songset.latestRenderJobId,
    };
  });
}

function transformSongsets(songsets: ApiSongset[]): Songset[] {
  return songsets.map((songset) => ({
    id: songset.id,
    name: songset.name,
    description: songset.description,
    itemCount: songset.itemCount,
    durationSeconds: songset.durationSeconds ?? undefined,
    updatedAt: new Date(songset.updatedAt),
    renderState: songset.renderState,
    latestRenderJobId: songset.latestRenderJobId,
    lastCompletedRenderJobId: songset.lastCompletedRenderJobId,
    renderErrorMessage: songset.renderErrorMessage,
    failedAt: songset.failedAt ? new Date(songset.failedAt) : null,
    themes: songset.themes ?? [],
    glueCounts: songset.glueCounts ?? { active: 0, ready: 0, failed: 0 },
    isOfflineAvailable: false,
    isArtifactsStale: songset.renderState === "stale",
  }));
}

interface SongsetsClientProps {
  initialData: ApiResponse;
  currentPage: number;
  pageSize: number;
  initialSearch: string;
  enableGlueVersions?: boolean;
}

export function SongsetsClient({
  initialData,
  currentPage,
  pageSize,
  initialSearch,
  enableGlueVersions = false,
}: SongsetsClientProps) {
  const router = useRouter();
  const { t } = useLocale();
  const connectivity = useConnectivity();
  const { open } = useSongsetListen();
  useOfflineRedirect();
  const [songsets, setSongsets] = useState<Songset[]>(() =>
    transformSongsets(initialData.songsets)
  );
  const [total, setTotal] = useState(initialData.total);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [page, setPage] = useState(currentPage);
  const [search, setSearch] = useState(initialSearch);
  const [committedSearch, setCommittedSearch] = useState(initialSearch);
  const [shareDialogOpen, setShareDialogOpen] = useState(false);
  const [offlineDownloadId, setOfflineDownloadId] = useState<string | null>(null);
  /** Songset ids whose DELETE is in flight (disables the kebab item). */
  const [cancellingRenderIds, setCancellingRenderIds] = useState<string[]>([]);
  const [shareTarget, setShareTarget] = useState<{
    id: string; name: string; durationSeconds: number | null;
  } | null>(null);

  const loadSongsets = useCallback(async (signal: AbortSignal, background = false) => {
    try {
      if (!background) {
        setIsLoading(true);
        setError(null);
      }

      const offset = (page - 1) * pageSize;
      const params = new URLSearchParams({
        limit: String(pageSize),
        offset: String(offset),
      });
      if (committedSearch.trim()) {
        params.set("search", committedSearch.trim());
      }

      const response = await fetch(`/api/songsets?${params}`, { signal, cache: "no-store" });

      if (!response.ok) {
        if (response.status === 401) {
          throw new Error(t("songsets.error.signIn"));
        }
        throw new Error(t("songsets.error.loadFailed"));
      }

      const data: ApiResponse = await response.json();

      const rows = await transformSongsetsWithOffline(data.songsets);

      if (signal.aborted) return;

      setSongsets(rows);
      setTotal(data.total);
    } catch (err) {
      if (!signal.aborted && !background) {
        setError(err instanceof Error ? err.message : t("songsets.error.loadFailed"));
      }
    } finally {
      if (!signal.aborted && !background) {
        setIsLoading(false);
      }
    }
  }, [page, committedSearch, pageSize, t]);

  useEffect(() => {
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- show loading as soon as the current page request starts
    void loadSongsets(controller.signal);
    return () => controller.abort();
  }, [loadSongsets, refreshKey]);

  const refreshActiveGlue = useCallback(
    (signal: AbortSignal) => loadSongsets(signal, true),
    [loadSongsets]
  );
  useActiveGlueRefresh(
    enableGlueVersions && !isLoading && songsets.some((songset) => (songset.glueCounts?.active ?? 0) > 0),
    refreshActiveGlue
  );

  useEffect(() => {
    const { pathname, search } = window.location;
    const listUrl = buildSongsetsUrl(page, committedSearch);
    // A redundant replace can interrupt an editor navigation from the Inbox.
    if (pathname === "/songsets" && pathname + search !== listUrl) {
      router.replace(listUrl);
    }
  }, [page, committedSearch, router]);

  // Persist the list's current page + committed search so back-to-list
  // navigations from the editor subtree can restore the same page/query.
  useEffect(() => {
    saveSongsetListState(page, committedSearch);
  }, [page, committedSearch]);

  const refreshSongsets = useCallback(() => {
    setRefreshKey((k) => k + 1);
  }, []);

  const handlePageChange = useCallback((newPage: number) => {
    setPage(newPage);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  const handleSearchChange = useCallback((value: string) => {
    setSearch(value);
  }, []);

  const handleSearch = useCallback(() => {
    setCommittedSearch(search);
    setPage(1);
  }, [search]);

  const handleCreateSongset = useCallback(
    async (name: string, description?: string) => {
      const response = await fetch("/api/songsets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, description }),
      });

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || t("songsets.error.createFailed"));
      }

      let songset: { id?: string };
      try {
        songset = await response.json();
      } catch {
        refreshSongsets();
        toast.error(t("songsets.toast.createdButEditorFailed"));
        router.push("/songsets");
        return;
      }

      if (!songset?.id) {
        refreshSongsets();
        toast.error(t("songsets.toast.createdButEditorFailed"));
        router.push("/songsets");
        return;
      }

      refreshSongsets();
      toast.success(t("songsets.toast.created"));
      router.push(`/songsets/${songset.id}?new=true`);
    },
    [refreshSongsets, router, t]
  );

  const handleRender = useCallback((id: string) => {
    router.push(`/songsets/${id}/render`);
  }, [router]);

  // Cancel is best-effort: the DELETE flips the job's status and the worker
  // aborts at its next phase boundary. The list re-reads the server-derived
  // renderState afterwards (cancelled ⇒ unrendered), so no local patching.
  const handleCancelRender = useCallback(
    async (id: string) => {
      const jobId = songsets.find((songset) => songset.id === id)?.latestRenderJobId;
      if (!jobId) return;

      setCancellingRenderIds((prev) => [...prev, id]);
      try {
        const response = await fetch(`/api/render-jobs/${jobId}`, { method: "DELETE" });
        if (!response.ok) {
          // The 400/404 body names the reason the cancel was refused; fall back
          // to the localized string only when the body carries none.
          const data = (await response.json().catch(() => null)) as { error?: string } | null;
          toast.error(data?.error || t("render.toast.failedToCancelJob"));
        } else {
          toast.info(t("render.toast.cancelled"));
        }
        refreshSongsets();
      } catch {
        toast.error(t("render.toast.failedToCancelJob"));
        refreshSongsets();
      } finally {
        setCancellingRenderIds((prev) => prev.filter((candidate) => candidate !== id));
      }
    },
    [songsets, refreshSongsets, t]
  );

  const handleWorshipPlayback = useCallback(
    (id: string) => {
      // Cached ⇒ offline copy (cache-first controller boot): a full document
      // navigation is deterministic regardless of connectivity — the SW
      // document route serves the pre-cached controller. SPA navigation
      // needs an RSC fetch that cannot be pre-cached and dead-ends offline
      // (issue #206's trap, at list granularity).
      const songset = songsets.find((s) => s.id === id);
      if (songset?.isOfflineAvailable || connectivity !== "online") {
        window.location.assign(`/songsets/${id}/play/controller`);
        return;
      }
      router.push(`/songsets/${id}/play/controller`);
    },
    [songsets, connectivity, router]
  );

  const handleListen = useCallback(
    (id: string) => {
      // iOS/Chrome only unlock audio inside the click gesture, so resume the
      // shared context synchronously before any state update.
      unlockAudioContext();
      const songset = songsets.find((s) => s.id === id);
      if (songset) {
        open({ songsetId: songset.id, name: songset.name });
      }
    },
    [open, songsets]
  );

  const handleRetry = useCallback((id: string) => {
    router.push(`/songsets/${id}/render`);
  }, [router]);

  const handleRename = useCallback(
    async (id: string, name: string) => {
      const response = await fetch(`/api/songsets/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || t("songsets.error.renameFailed"));
      }

      refreshSongsets();
      toast.success(t("songsets.toast.renamed"));
    },
    [refreshSongsets, t]
  );

  const handleDuplicate = useCallback(
    async (id: string) => {
      const response = await fetch(`/api/songsets/${id}/duplicate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: t("songsets.defaultDuplicateName"),
          description: null,
        }),
      });

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || t("songsets.error.duplicateFailed"));
      }

      refreshSongsets();
      toast.success(t("songsets.toast.duplicated"));
    },
    [refreshSongsets, t]
  );

  const handleShare = useCallback((id: string) => {
    const songset = songsets.find(s => s.id === id);
    if (songset) {
      setShareTarget({ id, name: songset.name, durationSeconds: songset.durationSeconds ?? null });
      setShareDialogOpen(true);
    }
  }, [songsets]);

  const handleDownloadAudio = useCallback(async (id: string) => {
    const songset = songsets.find((s) => s.id === id);
    if (!songset?.lastCompletedRenderJobId) return;
    const toastId = toast.loading(t("songsets.toast.preparingDownload"));
    try {
      await fetchSignedUrlAndDownload(
        songset.lastCompletedRenderJobId,
        "audio",
        sanitizeFilename(songset.name),
        "mp3"
      );
      toast.success(t("songsets.toast.downloadStarted"), { id: toastId });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("songsets.error.downloadAudioFailed"), { id: toastId });
    }
  }, [songsets, t]);

  const handleDownloadVideo = useCallback(async (id: string) => {
    const songset = songsets.find((s) => s.id === id);
    if (!songset?.lastCompletedRenderJobId) return;
    const toastId = toast.loading(t("songsets.toast.preparingDownload"));
    try {
      await fetchSignedUrlAndDownload(
        songset.lastCompletedRenderJobId,
        "video",
        sanitizeFilename(songset.name),
        "mp4"
      );
      toast.success(t("songsets.toast.downloadStarted"), { id: toastId });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("songsets.error.downloadVideoFailed"), { id: toastId });
    }
  }, [songsets, t]);

  // Download for Offline (issue #212 follow-up): the kebab-menu path into the
  // same downloadOfflineArtifacts pipeline the /offline list and render
  // completion use. renderJobId mirrors the /offline Update semantics: the
  // server's latest render, so re-downloading a stale row refreshes it (the
  // NoArtifactsError path covers a latest render without artifacts).
  const handleDownloadOffline = useCallback(
    async (id: string) => {
      const songset = songsets.find((s) => s.id === id);
      // Prefer the last COMPLETED render: the latest job may be queued,
      // running, or failed, and /api/offline/cache 409s on non-completed
      // jobs. Only use the latest when the render state says it completed
      // (fresh/stale ⇒ latest == lastCompleted) — e.g. a stale row
      // refreshing onto a just-re-rendered set.
      const renderJobId =
        songset && (songset.renderState === "fresh" || songset.renderState === "stale")
          ? songset.latestRenderJobId ?? songset.lastCompletedRenderJobId
          : songset?.lastCompletedRenderJobId ?? songset?.latestRenderJobId;
      if (!songset || !renderJobId) return;

      setOfflineDownloadId(id);
      const toastId = toast.loading(`${t("songsets.toast.downloadingOffline")} 0%`);
      try {
        await downloadOfflineArtifacts(
          { songsetId: id, songsetName: songset.name, renderJobId },
          (percent) => toast.loading(`${t("songsets.toast.downloadingOffline")} ${percent}%`, { id: toastId })
        );
        toast.success(t("songsets.toast.offlineReady"), { id: toastId });
        // In-place merge (mirrors handleRemoveOffline): a fresh row's cached
        // renderJobId equals latestRenderJobId, so offline staleness clears.
        setSongsets((prev) =>
          prev.map((s) =>
            s.id === id
              ? {
                  ...s,
                  isOfflineAvailable: true,
                  isArtifactsStale: renderJobId !== s.latestRenderJobId || s.renderState === "stale",
                }
              : s
          )
        );
      } catch (err) {
        if (err instanceof NoArtifactsError) {
          toast.error(t("audio.offline.noArtifacts"), { id: toastId });
        } else {
          toast.error(t("audio.offline.downloadFailed"), { id: toastId });
        }
      } finally {
        setOfflineDownloadId(null);
      }
    },
    [songsets, t]
  );

  const handleRemoveOffline = useCallback(
    async (id: string) => {
      try {
        // removeOfflineSongset invalidates the cached artifacts, then deletes
        // the index record (issue #203 semantics).
        await removeOfflineSongset(id);
        setSongsets((prev) =>
          prev.map((songset) =>
            songset.id === id
              ? {
                  ...songset,
                  isOfflineAvailable: false,
                  // Back to the no-record default (transformSongsets): the
                  // render's own staleness survives, offline staleness goes.
                  isArtifactsStale: songset.renderState === "stale",
                }
              : songset
          )
        );
        toast.success(t("songsets.toast.offlineRemoved"));
      } catch (err) {
        toast.error(
          err instanceof Error ? err.message : t("songsets.error.removeOfflineFailed")
        );
      }
    },
    [t]
  );

  const handleDelete = useCallback(
    async (id: string) => {
      const response = await fetch(`/api/songsets/${id}`, {
        method: "DELETE",
      });

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || t("songsets.error.deleteFailed"));
      }

      // Best-effort: clear the songset's offline cache copy (issue #203).
      await removeOfflineSongset(id);

      refreshSongsets();
      toast.success(t("songsets.toast.deleted"));
    },
    [refreshSongsets, t]
  );
  return (
    <div className="px-4 py-6 pb-24 lg:pb-6">
      <div className="mb-6">
        <h1 className="text-2xl font-bold">{t("songsets.page.title")}</h1>
        <p className="text-muted-foreground mt-1">
          {t("songsets.page.subtitle")}
        </p>
      </div>

      <SongsetList
        songsets={songsets}
        showGlueCounts={enableGlueVersions}
        isLoading={isLoading}
        error={error}
        onCreateSongset={handleCreateSongset}
        onRender={handleRender}
        onCancelRender={handleCancelRender}
        cancellingRenderIds={cancellingRenderIds}
        onWorshipPlayback={handleWorshipPlayback}
        onListen={handleListen}
        onRetry={handleRetry}
        onRename={handleRename}
        onDuplicate={handleDuplicate}
        onShare={handleShare}
        onDownloadAudio={handleDownloadAudio}
        onDownloadVideo={handleDownloadVideo}
        onDownloadOffline={handleDownloadOffline}
        isOfflineDownloadInProgress={offlineDownloadId !== null}
        onRemoveOffline={handleRemoveOffline}
        onDelete={handleDelete}
        currentPage={page}
        totalPages={Math.max(1, Math.ceil(total / pageSize))}
        onPageChange={handlePageChange}
        search={search}
        onSearchChange={handleSearchChange}
        onSearch={handleSearch}
        isSearching={isLoading && committedSearch.trim().length > 0}
      />

      {shareTarget && (
        <ShareDialog
          open={shareDialogOpen}
          onOpenChange={setShareDialogOpen}
          songsetId={shareTarget.id}
          songsetName={shareTarget.name}
          durationSeconds={shareTarget.durationSeconds}
        />
      )}
    </div>
  );
}
