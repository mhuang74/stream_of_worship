import { headers } from "next/headers";
import { notFound, redirect } from "next/navigation";
import { auth } from "@/lib/auth";
import { getSongsetEditorData } from "@/lib/db/songsets";
import { isGlueVersionUiEnabled } from "@/lib/glue/rollout";
import { SongsetEditorClient } from "./SongsetEditorClient";

export default async function SongsetEditorPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const session = await auth.api.getSession({ headers: await headers() });

  if (!session?.user) {
    redirect("/login");
  }

  const { id } = await params;
  const songset = await getSongsetEditorData(id, Number(session.user.id));

  if (!songset) {
    notFound();
  }

  return (
    <SongsetEditorClient
      songsetId={id}
      enableGlueVersions={isGlueVersionUiEnabled()}
      enableSongsetBoundaries={process.env.SOW_SONGSET_BOUNDARIES_ENABLED === "1"}
      initialData={{
        id: songset.id,
        boundaries: songset.boundaries,
        edgeCrossfades: songset.edgeCrossfades,
        name: songset.name,
        description: songset.description,
        createdAt: songset.createdAt.toISOString(),
        updatedAt: songset.updatedAt.toISOString(),
        renderState: songset.renderState,
        latestRenderJobEstimatedTotalSeconds: songset.latestRenderJobEstimatedTotalSeconds,
        itemCount: songset.itemCount,
        durationSeconds: songset.durationSeconds,
        latestRenderJobId: songset.latestRenderJobId,
        lastFailedRenderJobId: songset.lastFailedRenderJobId,
        lastCompletedRenderJobId: songset.lastCompletedRenderJobId,
        renderErrorMessage: songset.renderErrorMessage,
        failedAt: songset.failedAt?.toISOString() ?? null,
        isArtifactsStale: songset.renderState === "stale",
        items: songset.items.map((item) => ({
          id: item.id,
          songId: item.songId,
          recordingHashPrefix: item.recordingHashPrefix,
          position: item.position,
          gapBeats: item.gapBeats ?? 2,
          crossfadeEnabled: item.crossfadeEnabled ?? 0,
          crossfadeDurationSeconds: item.crossfadeDurationSeconds,
          keyShiftSemitones: item.keyShiftSemitones ?? 0,
          tempoRatio: item.tempoRatio ?? 1,
          markedLineCount: item.markedLineCount,
          arrangementSteps: item.arrangementSteps,
          // Glue state is server-derived (spec §5.1): the editor renders the
          // saved switch/beats and the resolved junction so a reload, a second
          // tab, or a render preflight sees the same selection. Omitting these
          // made every reload read the switch as off.
          glueEnabled: item.glueEnabled,
          glueBeats: item.glueBeats,
          glue: item.glue,
          song: item.song,
          recording: item.recording
            ? {
                contentHash: item.recording.contentHash,
                durationSeconds: item.recording.durationSeconds,
                tempoBpm: item.recording.tempoBpm,
                musicalKey: item.recording.musicalKey,
                theme: item.recording.theme,
                sections: item.recording.sections,
                beats: item.recording.beats,
              }
            : null,
        })),
      }}
    />
  );
}
