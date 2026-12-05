import {
  boundaryCrossfade, crossfadeLength, edgeKey, junctionCrossfades, resolvedEdgeCrossfades,
  type EdgeCrossfadeEdit, type EdgeCrossfadeMs, type EdgeCrossfades,
} from "@/lib/glue/edge-crossfade";
import { db } from "@/db";
import { mutationDb } from "@/db/mutation-db";
import {
  lyricMarks,
  songsets,
  songsetItems,
  renderJobs,
  songs,
  recordings,
  userSettings,
  users,
  glueJobs,
  glueTakes,
} from "@/db/schema";
import {
  loadResolvedGlueJunctions,
  loadResolvedGlueJunctionsForList,
  glueTakeSelectionError,
  resolveGlueJunctions,
  resolveSongsetBoundaries,
  takeRowFromDb,
  type GlueSelectionErrorCode,
  type GlueTakeRow,
  type ResolvedGlueJunction,
  type ResolvedSongsetBoundary,
} from "@/lib/glue/resolve";
import { loadSongsetBoundaries } from "@/lib/glue/boundaries";
import { hasEnabledBoundary, songsetBoundaries, type SongsetBoundary, type SongsetBoundarySettings } from "@/lib/glue/boundary-types";
import { buildGlueQuota } from "@/lib/glue/quota";
import { logGlueEvent } from "@/lib/glue/log";
import {
  deriveGlueJunction,
  deriveGlueTarget,
  getGlueTargetItems,
  loadGlueItemRows,
  type GlueJunctionDerivation,
  type GlueResolverItem,
} from "@/lib/glue/quote";
import { normalizeGlueBeats } from "@/lib/glue/timing";
import type { GlueBeats } from "@/lib/glue/descriptor";
import type { GlueStaleChangeDetail } from "@/lib/glue/stale";
import { eq, and, desc, gt, sql, asc, ilike, or, inArray, isNull, isNotNull, exists } from "drizzle-orm";
import { nanoid } from "nanoid";
import { SONGSET_MAX_DURATION_SECONDS, SONGSET_MAX_SONGS } from "@/lib/constants";
import {
  ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE,
  getItemDurationSeconds,
  getSongsetDurationSeconds,
  parseRecordingBeats,
  parseRecordingSections,
  parseSongArrangement,
  validateSongArrangement,
  type ArrangementItemInput,
  type ArrangementValidationCode,
  type RecordingSection,
  type SongArrangement,
} from "@/lib/arrangements";
import { sanitizeRenderErrorMessage } from "@/lib/render/error-message";
import { createR2ClientFromEnv } from "@/lib/r2/client";
import { getEffectiveKey, type EffectiveKey } from "@/lib/music/effective-key";
import { preciseTimestamp } from "@/lib/db/timestamps";

type GlueTakeRecord = typeof glueTakes.$inferSelect;

export type RenderState = "unrendered" | "rendering" | "fresh" | "stale" | "failed";

/** Collect non-null recording themes in item order. */
function collectThemes(
  items: { recording?: { theme?: string | null } | null }[]
): string[] {
  return items
    .map((item) => item.recording?.theme)
    .filter((t): t is string => t != null);
}

export interface PublicSongsetItem {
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
  effectiveKey: string | null;
  effectiveKeySource: EffectiveKey["source"];
  effectiveKeyStartRoot: string | null;
  effectiveKeyEndRoot: string | null;
  effectiveKeyMode: EffectiveKey["mode"];
  effectiveKeyStartPitchClass: number | null;
  effectiveKeyEndPitchClass: number | null;
  keyWarning: EffectiveKey["warning"];
  theme: string | null;
}

export interface SongsetPublicView {
  id: string;
  name: string;
  description: string | null;
  updatedAt: Date;
  totalDurationSeconds: number | null;
  renderState: RenderState;
  latestRenderJobId: string | null;
  lastCompletedRenderJobId: string | null;
  items: PublicSongsetItem[];
}

export async function getSongsetPublicView(songsetId: string): Promise<SongsetPublicView | null> {
  const songset = await db.query.songsets.findFirst({
    where: eq(songsets.id, songsetId),
  });

  if (!songset) return null;

  const items = await db
    .select({
      id: songsetItems.id,
      position: songsetItems.position,
      songTitle: songs.title,
      composer: songs.composer,
      lyricist: songs.lyricist,
      albumName: songs.albumName,
      songMusicalKey: songs.musicalKey,
      arrangementSteps: songsetItems.arrangementSteps,
      gapBeats: songsetItems.gapBeats,
      crossfadeEnabled: songsetItems.crossfadeEnabled,
      crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
      durationSeconds: recordings.durationSeconds,
      tempoBpm: recordings.tempoBpm,
      recordingSections: recordings.sections,
      recordingBeats: recordings.beats,
      recordingMusicalKey: recordings.musicalKey,
      recordingMusicalMode: recordings.musicalMode,
      keyConfidence: recordings.keyConfidence,
      keyScoreMargin: recordings.keyScoreMargin,
      keyWindowAgreement: recordings.keyWindowAgreement,
      recordingDeletedAt: recordings.deletedAt,
      recordingTheme: recordings.theme,
    })
    .from(songsetItems)
    .leftJoin(songs, eq(songsetItems.songId, songs.id))
    .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
    .where(eq(songsetItems.songsetId, songsetId))
    .orderBy(songsetItems.position);

  // Soft-deleted recordings are invisible everywhere, including the total
  // (pre-existing bug fixed here: the reduce used to run over `items`).
  const visibleItems = items.filter((item) => !item.recordingDeletedAt);

  const publicItems: PublicSongsetItem[] = visibleItems.map((item) => ({
    id: item.id,
    position: item.position,
    songTitle: item.songTitle,
    composer: item.composer,
    lyricist: item.lyricist,
    albumName: item.albumName,
    songMusicalKey: item.songMusicalKey,
    durationSeconds: getItemDurationSeconds(toArrangementInput(item)),
    tempoBpm: item.tempoBpm,
    recordingMusicalKey: item.recordingMusicalKey,
    ...effectiveKeyFields(item),
    theme: item.recordingTheme,
  }));

  const totalDurationSeconds =
    getSongsetDurationSeconds(visibleItems.map(toArrangementInput)) || null;

  const renderState = await computeRenderState(songsetId);

  return {
    id: songset.id,
    name: songset.name,
    description: songset.description,
    updatedAt: songset.updatedAt,
    totalDurationSeconds,
    renderState,
    latestRenderJobId: songset.latestRenderJobId,
    lastCompletedRenderJobId: songset.lastCompletedRenderJobId,
    items: publicItems,
  };
}

export interface SongsetContainingSong {
  id: string;
  name: string;
  description: string | null;
  updatedAt: Date;
  itemCount: number;
  /** How many Items in this Songset are the Song (>= 1). */
  occurrenceCount: number;
  /** Zero-based positions of every occurrence, ascending. */
  positions: number[];
  isOrigin: boolean;
  owner: {
    id: number;
    name: string;
  };
}

/**
 * Finds all songsets owned by `userId` that contain the given `songId`, one row
 * per Songset with the number of occurrences and their positions. When
 * `originSongsetId` is provided, that songset is sorted first.
 */
export async function findSongsetsContainingSong(
  songId: string,
  userId: number,
  originSongsetId?: string | null
): Promise<SongsetContainingSong[]> {
  return timePageLoad("findSongsetsContainingSong", async () => {
    const itemCountSubquery = db
      .$with("item_counts")
      .as(
        db
          .select({
            songsetId: songsetItems.songsetId,
            count: sql<number>`count(${songsetItems.id})::int`.as("count"),
          })
          .from(songsetItems)
          .innerJoin(songsets, eq(songsets.id, songsetItems.songsetId))
          .where(eq(songsets.userId, userId))
          .groupBy(songsetItems.songsetId)
      );

    const rows = await db
      .with(itemCountSubquery)
      .select({
        id: songsets.id,
        name: songsets.name,
        description: songsets.description,
        updatedAt: songsets.updatedAt,
        itemCount: itemCountSubquery.count,
        occurrenceCount: sql<number>`count(${songsetItems.id})::int`,
        positions: sql<number[]>`array_agg(${songsetItems.position} order by ${songsetItems.position})`,
        ownerId: users.id,
        ownerName: users.name,
      })
      .from(songsets)
      .innerJoin(songsetItems, eq(songsetItems.songsetId, songsets.id))
      .innerJoin(users, eq(users.id, songsets.userId))
      .leftJoin(itemCountSubquery, eq(itemCountSubquery.songsetId, songsets.id))
      .where(
        and(
          eq(songsets.userId, userId),
          eq(songsetItems.songId, songId)
        )
      )
      .groupBy(songsets.id, users.id, users.name, itemCountSubquery.count)
      .orderBy(desc(songsets.updatedAt))
      .limit(50);

    const sorted = [...rows].sort((a, b) => {
      if (originSongsetId) {
        if (a.id === originSongsetId && b.id !== originSongsetId) return -1;
        if (b.id === originSongsetId && a.id !== originSongsetId) return 1;
      }
      return b.updatedAt.getTime() - a.updatedAt.getTime();
    });

    return sorted.map((row) => ({
      id: row.id,
      name: row.name,
      description: row.description,
      updatedAt: row.updatedAt,
      itemCount: Number(row.itemCount ?? 0),
      occurrenceCount: Number(row.occurrenceCount ?? 0),
      positions: row.positions ?? [],
      isOrigin: row.id === originSongsetId,
      owner: {
        id: row.ownerId,
        name: row.ownerName ?? "Unknown",
      },
    }));
  });
}

export interface SongsetListItem {
  id: string;
  name: string;
  description: string | null;
  createdAt: Date;
  updatedAt: Date;
  renderState: RenderState;
  itemCount: number;
  durationSeconds: number | null;
  latestRenderJobId: string | null;
  lastFailedRenderJobId: string | null;
  lastCompletedRenderJobId: string | null;
  renderErrorMessage: string | null;
  failedAt: Date | null;
  themes: string[];
}

/** SongsetListItem plus list-only fields (listSongsetSummaries). */
export interface SongsetListSummary extends SongsetListItem {
  /** The last COMPLETED render produced an MP4 (audio-only renders don't). */
  lastCompletedRenderHasVideo: boolean;
  latestCompletedVideoRenderId?: string | null;
  /** Generated Transition counts for the list/dashboard at-a-glance row. */
  glueCounts: GlueCounts;
}

export interface GlueCounts {
  active: number;
  ready: number;
  failed: number;
}

const EMPTY_GLUE_COUNTS: GlueCounts = { active: 0, ready: 0, failed: 0 };

/**
 * One grouped query for the page's songsets (spec §9). Ready counts retained
 * versions awaiting audition and excludes whichever version the target
 * currently uses. Failed counts non-dismissed terminal history.
 */
async function loadGlueCountsForSongsets(
  songsetIds: readonly string[]
): Promise<Map<string, GlueCounts>> {
  if (songsetIds.length === 0) return new Map();
  const rows = await db
    .select({
      songsetId: glueJobs.songsetId,
      active: sql<number>`count(*) filter (where ${glueJobs.active})::int`,
      ready: sql<number>`count(distinct ${glueJobs.resultingTakeId}) filter (
        where ${glueJobs.active} = false
          and ${glueJobs.phase} = 'ready'
          and ${glueJobs.dismissedAt} is null
          and ${glueTakes.status} = 'ready'
          and ${glueTakes.purgedAt} is null
          and ${glueTakes.r2Key} is not null
          and ${glueTakes.seconds} > 0
          and not exists (
            select 1 from ${songsetItems} as selected_item
            where selected_item.songset_id = ${glueJobs.songsetId}
              and selected_item.glue_active_take_id = ${glueJobs.resultingTakeId}
          )
          and not exists (
            select 1 from ${songsets} as boundary_owner
            cross join lateral jsonb_each(boundary_owner.boundary_settings) as boundary(target, config)
            where boundary_owner.id = ${glueJobs.songsetId}
              and boundary.target in ('intro', 'outro')
              and boundary.config ->> 'enabled' = 'true'
              and (
                boundary.config ->> 'takeId' = ${glueJobs.resultingTakeId}::text
                or exists (
                  select 1
                  from jsonb_each_text(boundary.config -> 'selections') as selection(descriptor, take_id)
                  where selection.take_id = ${glueJobs.resultingTakeId}::text
                )
              )
          )
      )::int`,
      failed: sql<number>`count(*) filter (
        where ${glueJobs.active} = false
          and ${glueJobs.dismissedAt} is null
          and ${glueJobs.phase} in ('failed', 'dispatch-failed')
          and (${glueTakes.status} is null or ${glueTakes.status} <> 'ready')
      )::int`,
    })
    .from(glueJobs)
    .leftJoin(glueTakes, eq(glueTakes.id, glueJobs.resultingTakeId))
    .where(inArray(glueJobs.songsetId, [...songsetIds]))
    .groupBy(glueJobs.songsetId);
  return new Map(
    rows.map((row) => [
      row.songsetId,
      {
        active: Number(row.active ?? 0),
        ready: Number(row.ready ?? 0),
        failed: Number(row.failed ?? 0),
      },
    ])
  );
}

export interface SongsetItemRecording {
  contentHash: string;
  durationSeconds: number | null;
  tempoBpm: number | null;
  musicalKey: string | null;
  effectiveKey: string | null;
  effectiveKeySource: EffectiveKey["source"];
  effectiveKeyStartRoot: string | null;
  effectiveKeyEndRoot: string | null;
  effectiveKeyMode: EffectiveKey["mode"];
  effectiveKeyStartPitchClass: number | null;
  effectiveKeyEndPitchClass: number | null;
  r2AudioUrl: string | null;
  theme: string | null;
  /** Parsed analysis; NULL means the Recording has no readable sections. */
  sections: RecordingSection[] | null;
  /** Parsed beats; empty means analysis is unavailable (spec §1.2). */
  beats: number[];
}

export interface SongsetItemDetail {
  id: string;
  songId: string;
  recordingHashPrefix: string | null;
  position: number;
  gapBeats: number | null;
  crossfadeEnabled: number | null;
  crossfadeDurationSeconds: number | null;
  keyShiftSemitones: number | null;
  tempoRatio: number | null;
  /** Row timestamp; Generated Transition preconditions compare against it. */
  updatedAt: string;
  /** Outgoing Generated Transition switch. */
  glueEnabled: boolean;
  glueBeats: 2 | 4 | 8 | 16;
  /** The outgoing Generated Transition (spec §5.1), always present. */
  glue: ResolvedGlueJunction;
  /** Effective outgoing take id, or null when the junction is not ready. */
  glueTakeId: string | null;
  /** Actual staged seconds of that take, or null. */
  glueSeconds: number | null;
  /**
   * Raw persisted arrangement JSON. Kept verbatim even when malformed so
   * diagnostics and duplication never lose data (spec §2.2).
   */
  arrangementSteps: string | null;
  /** Parsed arrangement; NULL when absent or structurally invalid. */
  arrangement: SongArrangement | null;
  /** True when `arrangementSteps` is present but not the persisted schema. */
  arrangementInvalid: boolean;
  markedLineCount: number;
  song: {
    id: string;
    title: string;
    composer: string | null;
    lyricist: string | null;
    albumName: string | null;
    musicalKey: string | null;
    effectiveKey: string | null;
    effectiveKeySource: EffectiveKey["source"];
    effectiveKeyStartRoot: string | null;
    effectiveKeyEndRoot: string | null;
    effectiveKeyMode: EffectiveKey["mode"];
    effectiveKeyStartPitchClass: number | null;
    effectiveKeyEndPitchClass: number | null;
    keyWarning: EffectiveKey["warning"];
  } | null;
  recording: SongsetItemRecording | null;
}

export interface SongsetDetail extends SongsetListItem {
  boundarySettings?: SongsetBoundarySettings;
  edgeCrossfades?: EdgeCrossfades;
  items: SongsetItemDetail[];
  /** Items whose Recording is soft-deleted and therefore filtered from `items`. */
  deletedItemCount: number;
}

/**
 * `getSongsetEditorData` payload. The editor alone needs the in-flight render's
 * estimate, to show "Rendering · ~N minutes" without a second round trip.
 */
export interface SongsetEditorData extends SongsetDetail {
  latestRenderJobEstimatedTotalSeconds: number | null;
  /** One resolved outgoing Junction per item, in position order. */
  glue: ResolvedGlueJunction[];
  boundaries?: ResolvedSongsetBoundary[];
}

export interface RenderJobSummary {
  id: string;
  status: string;
  createdAt: Date | null;
  elapsedSeconds: number | null;
  estimatedTotalSeconds: number | null;
  template: string;
  resolution: string;
  audioEnabled: boolean;
  videoEnabled: boolean;
  fontFamily: string;
  fontSizePreset: string;
  includeTitleCard: boolean;
  titleCardDurationSeconds: number | null;
  titleCardLines: string[] | null;
  mp3R2Key: string | null;
  mp4R2Key: string | null;
  chaptersR2Key: string | null;
}

export interface RenderPageData {
  songset: {
    id: string;
    name: string;
    description: string | null;
    markedLineCount: number;
    renderState: RenderState;
    /** One entry per visible Item: the web preview dedupes by Song id. */
    songs: { id: string; title: string }[];
    lastCompletedRenderJobId: string | null;
    durationSeconds: number | null;
    arrangedOpening?: boolean;
    openingSilenceSeconds?: number;
  };
  userSettings: {
    defaultVideoTemplate: string;
    defaultResolution: string;
    defaultFontSizePreset: string;
    defaultFontFamily: string;
  } | null;
  latestJob: RenderJobSummary | null;
  previousCompletedJob: RenderJobSummary | null;
  /** Blocking Generated Transition preflight; non-null disables the render form. */
  gluePreflight?: GlueRenderPreflight | null;
}

function effectiveKeyFields(input: {
  songMusicalKey?: string | null;
  recordingMusicalKey?: string | null;
  recordingMusicalMode?: string | null;
  keyConfidence?: number | null;
  keyScoreMargin?: number | null;
  keyWindowAgreement?: number | null;
}) {
  const effective = getEffectiveKey({
    catalogKey: input.songMusicalKey,
    detectedKey: input.recordingMusicalKey,
    detectedMode: input.recordingMusicalMode,
    detectedConfidence: input.keyConfidence,
    detectedMargin: input.keyScoreMargin,
    detectedWindowAgreement: input.keyWindowAgreement,
  });

  return {
    effectiveKey: effective.display,
    effectiveKeySource: effective.source,
    effectiveKeyStartRoot: effective.startRoot,
    effectiveKeyEndRoot: effective.endRoot,
    effectiveKeyMode: effective.mode,
    effectiveKeyStartPitchClass: effective.startPitchClass,
    effectiveKeyEndPitchClass: effective.endPitchClass,
    keyWarning: effective.warning,
  };
}

/**
 * Raw persisted arrangement JSON plus its parsed form (spec §2.2). SQL NULL
 * means "original full Recording"; malformed JSON stays verbatim so it can be
 * repaired or duplicated, never silently dropped.
 */
function arrangementFieldsFromRaw(
  raw: string | null | undefined
): Pick<SongsetItemDetail, "arrangementSteps" | "arrangement" | "arrangementInvalid"> {
  const arrangementSteps = raw ?? null;
  const parsed = parseSongArrangement(arrangementSteps);
  if (!parsed.present) {
    return { arrangementSteps: null, arrangement: null, arrangementInvalid: false };
  }
  if ("invalid" in parsed) {
    return { arrangementSteps, arrangement: null, arrangementInvalid: true };
  }
  return { arrangementSteps, arrangement: parsed.arrangement, arrangementInvalid: false };
}

/** Recording analysis exposed through the editor detail shape. */
function recordingAnalysisFields(
  sectionsRaw: string | null | undefined,
  beatsRaw: string | null | undefined
): Pick<SongsetItemRecording, "sections" | "beats"> {
  return {
    sections: parseRecordingSections(sectionsRaw ?? null),
    beats: parseRecordingBeats(beatsRaw ?? null),
  };
}

/** Row shape shared by the three relational `songsetItems` queries. */
type RelationalSongsetItem = typeof songsetItems.$inferSelect & {
  song: typeof songs.$inferSelect | null;
  recording:
    | (typeof recordings.$inferSelect & { lyricMarks: { id: string }[] })
    | null;
};

/** Map a relational item row to the editor detail shape. */
function mapRelationalSongsetItem(
  item: RelationalSongsetItem,
  glue: ResolvedGlueJunction
): SongsetItemDetail {
  const keyFields = effectiveKeyFields({
    songMusicalKey: item.song?.musicalKey,
    recordingMusicalKey: item.recording?.musicalKey,
    recordingMusicalMode: item.recording?.musicalMode,
    keyConfidence: item.recording?.keyConfidence,
    keyScoreMargin: item.recording?.keyScoreMargin,
    keyWindowAgreement: item.recording?.keyWindowAgreement,
  });

  return {
    id: item.id,
    songId: item.songId,
    recordingHashPrefix: item.recordingHashPrefix,
    position: item.position,
    gapBeats: item.gapBeats ?? null,
    crossfadeEnabled: item.crossfadeEnabled ?? null,
    crossfadeDurationSeconds: item.crossfadeDurationSeconds ?? null,
    keyShiftSemitones: item.keyShiftSemitones ?? null,
    tempoRatio: item.tempoRatio ?? null,
    updatedAt: item.updatedAt.toISOString(),
    glueEnabled: item.glueEnabled,
    glueBeats: item.glueBeats as 2 | 4 | 8 | 16,
    glue,
    glueTakeId: glue.selectedTake?.id ?? null,
    glueSeconds: glue.selectedTake?.seconds ?? null,
    ...arrangementFieldsFromRaw(item.arrangementSteps),
    markedLineCount: item.recording?.lyricMarks.length ?? 0,
    song: item.song
      ? {
          id: item.song.id,
          title: item.song.title,
          composer: item.song.composer,
          lyricist: item.song.lyricist,
          albumName: item.song.albumName,
          musicalKey: item.song.musicalKey,
          ...keyFields,
        }
      : null,
    recording: item.recording
      ? {
          contentHash: item.recording.contentHash,
          durationSeconds: item.recording.durationSeconds,
          tempoBpm: item.recording.tempoBpm,
          musicalKey: item.recording.musicalKey,
          ...keyFields,
          r2AudioUrl: item.recording.r2AudioUrl,
          theme: item.recording.theme,
          ...recordingAnalysisFields(item.recording.sections, item.recording.beats),
        }
      : null,
  };
}

/** Duration-bearing view of an item for the canonical duration helpers. */
function toArrangementInput(item: {
  arrangementSteps: string | null;
  gapBeats: number | null;
  crossfadeEnabled: number | null;
  crossfadeDurationSeconds: number | null;
  tempoBpm?: number | null;
  durationSeconds?: number | null;
  glueTakeId?: string | null;
  glueSeconds?: number | null;
  glueEdgeMs?: ArrangementItemInput["glueEdgeMs"];
}): ArrangementItemInput {
  return {
    arrangementSteps: item.arrangementSteps,
    gapBeats: item.gapBeats,
    crossfadeEnabled: item.crossfadeEnabled,
    crossfadeDurationSeconds: item.crossfadeDurationSeconds,
    tempoBpm: item.tempoBpm ?? null,
    recordingDurationSeconds: item.durationSeconds ?? null,
    glueTakeId: item.glueTakeId ?? null,
    glueSeconds: item.glueSeconds ?? null,
    glueEdgeMs: item.glueEdgeMs,
  };
}

function selectedDuration(
  items: ArrangementItemInput[],
  boundaries: readonly ResolvedGlueJunction[],
  settings: EdgeCrossfades | undefined,
): number | null {
  const intro = boundaries.find((boundary) => boundary.target === "intro")?.selectedTake;
  const outro = boundaries.find((boundary) => boundary.target === "outro")?.selectedTake;
  return getSongsetDurationSeconds(items.map((item, index) => ({
    ...item,
    ...(index === 0 && intro ? { intro: { ...intro, edgeMs: boundaryCrossfade(settings, "intro") } } : {}),
    ...(index === items.length - 1 && outro ? { outro: { ...outro, edgeMs: boundaryCrossfade(settings, "outro") } } : {}),
  })));
}

function requireJunction(
  byItemId: ReadonlyMap<string, ResolvedGlueJunction>,
  itemId: string
): ResolvedGlueJunction {
  const glue = byItemId.get(itemId);
  if (glue) return glue;
  // A resolver miss means a join/projection did not line up for this Item.
  // Degrade to a disabled Junction instead of 500ing the editor, list or
  // render page: the server resolver stays the only source of take state.
  const known = byItemId.values().next().value;
  return {
    fromItemId: itemId,
    toItemId: null,
    glueEnabled: false,
    glueBeats: known?.glueBeats ?? 4,
    descriptorKey: null,
    state: "disabled",
    selectedTake: null,
    staleChange: null,
    staleTake: null,
    availableTakes: [],
    activeJob: null,
    quote: null,
    quotaLimit: known?.quotaLimit ?? 5,
    quotaUsed: known?.quotaUsed ?? 0,
    quotaRemaining: known?.quotaRemaining ?? 5,
    quotaResetAt: known?.quotaResetAt ?? null,
    expectedFromUpdatedAt: null,
    expectedToUpdatedAt: null,
    unavailableReason: null,
  };
}

async function timePageLoad<T>(label: string, fn: () => Promise<T>): Promise<T> {
  if (process.env.SOW_WEBAPP_TIMING !== "1") return fn();
  const startedAt = performance.now();
  try {
    return await fn();
  } finally {
    const elapsedMs = Math.round(performance.now() - startedAt);
    console.info(`[page-load] ${label} ${elapsedMs}ms`);
  }
}

/**
 * Derives the render state from snapshot fields already present on the songsets row
 * and the joined latest render job.
 *
 * Note: The "newer render job" staleness check from `computeRenderState` is intentionally
 * omitted here. That check looked for render jobs created after the latest job's completion,
 * but `latestRenderJobId` on the songsets row is updated whenever a new job is created, so
 * any newer job would already be the latest and caught by the "rendering" status check.
 * Do not re-add this check.
 */
export function mapRenderStateFromSnapshot(input: {
  latestRenderJobId: string | null;
  lastFailedRenderJobId: string | null;
  latestJobStatus: string | null;
  latestJobCompletedAt: Date | null;
  latestJobCreatedAt?: Date | null;
  latestItemUpdatedAt?: Date | null;
  boundaryUpdatedAt?: Date | null;
}): RenderState {
  if (!input.latestRenderJobId || !input.latestJobStatus) return "unrendered";
  if (input.latestJobStatus === "queued" || input.latestJobStatus === "running") return "rendering";
  if (
    input.latestJobStatus === "failed" ||
    input.lastFailedRenderJobId === input.latestRenderJobId
  ) {
    return "failed";
  }
  if (input.latestJobStatus === "completed") {
    const { latestJobCompletedAt, latestJobCreatedAt, latestItemUpdatedAt, boundaryUpdatedAt } = input;
    const boundaryCutoff = latestJobCreatedAt ?? latestJobCompletedAt;
    if ((latestJobCompletedAt && latestItemUpdatedAt && latestItemUpdatedAt > latestJobCompletedAt) ||
        (boundaryCutoff && boundaryUpdatedAt && boundaryUpdatedAt > boundaryCutoff)) {
      return "stale";
    }
    return "fresh";
  }
  return "unrendered";
}

function parseTitleCardLines(value: string | null): string[] | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value);
    return Array.isArray(parsed) && parsed.length > 0 ? parsed : null;
  } catch {
    return null;
  }
}

function mapRenderJobSummary(row: typeof renderJobs.$inferSelect | null | undefined): RenderJobSummary | null {
  if (!row) return null;
  return {
    id: row.id,
    status: row.status,
    createdAt: row.createdAt,
    elapsedSeconds: row.elapsedSeconds,
    estimatedTotalSeconds: row.estimatedTotalSeconds,
    template: row.template,
    resolution: row.resolution,
    audioEnabled: row.audioEnabled ?? true,
    videoEnabled: row.videoEnabled ?? true,
    fontFamily: row.fontFamily,
    fontSizePreset: row.fontSizePreset,
    includeTitleCard: row.includeTitleCard ?? false,
    titleCardDurationSeconds: row.titleCardDurationSeconds,
    titleCardLines: parseTitleCardLines(row.titleCardLines),
    mp3R2Key: row.mp3R2Key,
    mp4R2Key: row.mp4R2Key,
    chaptersR2Key: row.chaptersR2Key,
  };
}

/** One visible item's duration inputs inside the summaries JSON aggregate. */
interface SummaryItemDurationInput {
  itemId: string;
  glueEnabled: boolean;
  arrangementSteps: string | null;
  durationSeconds: number | null;
  gapBeats: number | null;
  crossfadeEnabled: number | null;
  crossfadeDurationSeconds: number | null;
  tempoBpm: number | null;
}

export async function listSongsetSummaries(
  userId: number,
  limit = 50,
  offset = 0,
  search?: string,
  worshipOnly = false
): Promise<{ songsets: SongsetListSummary[]; total: number }> {
  return timePageLoad("listSongsetSummaries", async () => {
    const trimmedSearch = search?.trim();
    const latestCompletedVideo = sql<string | null>`(
      select video_job.id
      from ${renderJobs} as video_job
      where video_job.songset_id = ${songsets.id}
        and video_job.user_id = ${songsets.userId}
        and video_job.status = 'completed'
        and video_job.video_enabled = true
        and video_job.mp4_r2_key is not null
      order by video_job.created_at desc, video_job.id desc
      limit 1
    )`;
    const ownedSearch = trimmedSearch
      ? and(
          eq(songsets.userId, userId),
          or(
            ilike(songsets.name, `%${trimmedSearch}%`),
            ilike(songsets.description, `%${trimmedSearch}%`),
            // Fuzzy search across song metadata of any song in the songset:
            // title, title_pinyin, composer, lyricist, album_name, album_series.
            // Correlated EXISTS avoids row inflation so the groupBy/aggregates
            // above are unaffected; the same condition feeds the count query.
            sql<boolean>`exists (
              select 1
              from ${songsetItems}
              join ${songs} on ${songs.id} = ${songsetItems.songId}
              where ${songsetItems.songsetId} = ${songsets.id}
                and (
                  ${ilike(songs.title, `%${trimmedSearch}%`)}
                  or ${ilike(songs.titlePinyin, `%${trimmedSearch}%`)}
                  or ${ilike(songs.composer, `%${trimmedSearch}%`)}
                  or ${ilike(songs.lyricist, `%${trimmedSearch}%`)}
                  or ${ilike(songs.albumName, `%${trimmedSearch}%`)}
                  or ${ilike(songs.albumSeries, `%${trimmedSearch}%`)}
                )
            )`
          )
        )
      : eq(songsets.userId, userId);
    const whereCondition = and(ownedSearch, worshipOnly ? sql`${latestCompletedVideo} is not null` : undefined);

    const rows = await db
      .select({
        id: songsets.id,
        name: songsets.name,
        description: songsets.description,
        createdAt: songsets.createdAt,
        updatedAt: songsets.updatedAt,
        boundaryUpdatedAt: songsets.boundaryUpdatedAt,
        edgeCrossfades: songsets.edgeCrossfades,
        latestRenderJobId: songsets.latestRenderJobId,
        lastFailedRenderJobId: songsets.lastFailedRenderJobId,
        lastCompletedRenderJobId: songsets.lastCompletedRenderJobId,
        itemCount: sql<number>`count(${songsetItems.id}) filter (where ${recordings.deletedAt} is null)::int`,
        // Per-visible-item duration inputs aggregated as JSON, then totaled in
        // TypeScript (spec §2.6): arrangement_steps stays a JSON *string*
        // inside json_build_object, so malformed data can never break the list
        // query, and a structurally invalid arrangement yields null.
        itemDurationInputs: sql<SummaryItemDurationInput[] | null>`json_agg(
          json_build_object(
            'itemId', ${songsetItems.id},
            'glueEnabled', ${songsetItems.glueEnabled},
            'arrangementSteps', ${songsetItems.arrangementSteps},
            'durationSeconds', ${recordings.durationSeconds},
            'gapBeats', ${songsetItems.gapBeats},
            'crossfadeEnabled', ${songsetItems.crossfadeEnabled},
            'crossfadeDurationSeconds', ${songsetItems.crossfadeDurationSeconds},
            'tempoBpm', ${recordings.tempoBpm}
          ) order by ${songsetItems.position}
        ) filter (where ${recordings.deletedAt} is null)`,
        latestItemUpdatedAt: sql<Date | null>`max(${songsetItems.updatedAt}) filter (where ${recordings.deletedAt} is null)`,
        latestJobStatus: renderJobs.status,
        latestJobCompletedAt: renderJobs.completedAt,
        renderErrorMessage: sql<string | null>`left(${renderJobs.errorMessage}, 4000)`,
        latestJobStartedAt: renderJobs.startedAt,
        latestJobCreatedAt: renderJobs.createdAt,
        // Correlated EXISTS avoids another renderJobs join (which would need
        // aliasing + groupBy changes); reads the completed job's own
        // videoEnabled/mp4R2Key rather than the latest job's.
        lastCompletedRenderHasVideo: sql<boolean>`exists (
          select 1
          from ${renderJobs} as completed_job
          where completed_job.id = ${songsets.lastCompletedRenderJobId}
            and completed_job.video_enabled = true
            and completed_job.mp4_r2_key is not null
        )`,
        latestCompletedVideoRenderId: latestCompletedVideo,
        themes: sql<string[]>`array_agg(${recordings.theme} order by ${songsetItems.position}) filter (where ${recordings.deletedAt} is null and ${recordings.theme} is not null)`,
      })
      .from(songsets)
      .leftJoin(songsetItems, eq(songsetItems.songsetId, songsets.id))
      .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
      .leftJoin(renderJobs, eq(renderJobs.id, songsets.latestRenderJobId))
      .where(whereCondition)
      .groupBy(
        songsets.id,
        renderJobs.id
      )
      .orderBy(desc(songsets.updatedAt), desc(songsets.id))
      .limit(limit)
      .offset(offset);

    const countResult = await db
      .select({ count: sql<number>`count(*)::int` })
      .from(songsets)
      .where(whereCondition);

    const glueBySongset = await loadResolvedGlueJunctionsForList(
      rows.map((row) => row.id),
      userId
    );
    const glueCountsBySongset = await loadGlueCountsForSongsets(rows.map((row) => row.id));

    return {
      total: Number(countResult[0]?.count ?? 0),
      songsets: rows.map((row) => {
        const renderState = mapRenderStateFromSnapshot({
          latestRenderJobId: row.latestRenderJobId,
          lastFailedRenderJobId: row.lastFailedRenderJobId,
          latestJobStatus: row.latestJobStatus,
          latestJobCompletedAt: row.latestJobCompletedAt,
          latestJobCreatedAt: row.latestJobCreatedAt,
          latestItemUpdatedAt: row.latestItemUpdatedAt,
          boundaryUpdatedAt: row.boundaryUpdatedAt,
        });
        const failedAt = row.latestJobStartedAt ?? row.latestJobCreatedAt;
        return {
          id: row.id,
          name: row.name,
          description: row.description,
          createdAt: row.createdAt,
          updatedAt: row.updatedAt,
          latestRenderJobId: row.latestRenderJobId,
          lastFailedRenderJobId: row.lastFailedRenderJobId,
          lastCompletedRenderJobId: row.lastCompletedRenderJobId,
          itemCount: Number(row.itemCount ?? 0),
          durationSeconds: row.itemDurationInputs
            ? selectedDuration(
                row.itemDurationInputs.map((input) => {
                  const glue = glueBySongset.get(row.id)?.get(input.itemId);
                  return toArrangementInput({
                    arrangementSteps: input.arrangementSteps,
                    gapBeats: input.gapBeats,
                    crossfadeEnabled: input.crossfadeEnabled,
                    crossfadeDurationSeconds: input.crossfadeDurationSeconds,
                    tempoBpm: input.tempoBpm,
                    durationSeconds: input.durationSeconds,
                    glueTakeId: glue?.selectedTake?.id ?? null,
                    glueSeconds: glue?.selectedTake?.seconds ?? null,
                    glueEdgeMs: junctionCrossfades(row.edgeCrossfades, input.itemId),
                  });
                }),
              [...(glueBySongset.get(row.id)?.values() ?? [])].filter((glue) => glue.target), row.edgeCrossfades)
            : null,
          renderState,
          renderErrorMessage:
            renderState === "failed" ? sanitizeRenderErrorMessage(row.renderErrorMessage) : null,
          failedAt: renderState === "failed" ? failedAt : null,
          themes: (row.themes ?? []).filter(Boolean),
          lastCompletedRenderHasVideo: Boolean(row.lastCompletedRenderHasVideo),
          latestCompletedVideoRenderId: row.latestCompletedVideoRenderId,
          glueCounts: glueCountsBySongset.get(row.id) ?? EMPTY_GLUE_COUNTS,
        };
      }),
    };
  });
}

export async function getSongsetEditorData(
  id: string,
  userId: number
): Promise<SongsetEditorData | null> {
  return timePageLoad("getSongsetEditorData", async () => {
    const [row] = await db
      .select({
        id: songsets.id,
        name: songsets.name,
        description: songsets.description,
        createdAt: songsets.createdAt,
        updatedAt: songsets.updatedAt,
        boundarySettings: songsets.boundarySettings,
        boundaryUpdatedAt: songsets.boundaryUpdatedAt,
        edgeCrossfades: songsets.edgeCrossfades,
        latestRenderJobId: songsets.latestRenderJobId,
        lastFailedRenderJobId: songsets.lastFailedRenderJobId,
        lastCompletedRenderJobId: songsets.lastCompletedRenderJobId,
        latestJobStatus: renderJobs.status,
        latestJobCompletedAt: renderJobs.completedAt,
        latestJobEstimatedTotalSeconds: renderJobs.estimatedTotalSeconds,
        renderErrorMessage: renderJobs.errorMessage,
        latestJobStartedAt: renderJobs.startedAt,
        latestJobCreatedAt: renderJobs.createdAt,
      })
      .from(songsets)
      .leftJoin(renderJobs, eq(renderJobs.id, songsets.latestRenderJobId))
      .where(and(eq(songsets.id, id), eq(songsets.userId, userId)))
      .limit(1);

    if (!row) return null;

    const itemRows = await db
      .select({
        id: songsetItems.id,
        songId: songsetItems.songId,
        recordingHashPrefix: songsetItems.recordingHashPrefix,
        position: songsetItems.position,
        gapBeats: songsetItems.gapBeats,
        crossfadeEnabled: songsetItems.crossfadeEnabled,
        crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
        keyShiftSemitones: songsetItems.keyShiftSemitones,
        tempoRatio: songsetItems.tempoRatio,
        arrangementSteps: songsetItems.arrangementSteps,
        updatedAt: songsetItems.updatedAt,
        glueEnabled: songsetItems.glueEnabled,
        glueBeats: songsetItems.glueBeats,
        songTitle: songs.title,
        composer: songs.composer,
        lyricist: songs.lyricist,
        albumName: songs.albumName,
        songMusicalKey: songs.musicalKey,
        recordingContentHash: recordings.contentHash,
        durationSeconds: recordings.durationSeconds,
        tempoBpm: recordings.tempoBpm,
        recordingSections: recordings.sections,
        recordingBeats: recordings.beats,
        recordingMusicalKey: recordings.musicalKey,
        recordingMusicalMode: recordings.musicalMode,
        keyConfidence: recordings.keyConfidence,
        keyScoreMargin: recordings.keyScoreMargin,
        keyWindowAgreement: recordings.keyWindowAgreement,
        r2AudioUrl: recordings.r2AudioUrl,
        recordingTheme: recordings.theme,
        recordingDeletedAt: recordings.deletedAt,
        markedLineCount: sql<number>`count(distinct ${lyricMarks.id})::int`,
      })
      .from(songsetItems)
      .leftJoin(songs, eq(songsetItems.songId, songs.id))
      .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
      .leftJoin(
        lyricMarks,
        and(
          eq(lyricMarks.userId, userId),
          eq(lyricMarks.recordingContentHash, recordings.contentHash)
        )
      )
      .where(eq(songsetItems.songsetId, id))
      .groupBy(
        songsetItems.id,
        songsetItems.songId,
        songsetItems.recordingHashPrefix,
        songsetItems.position,
        songsetItems.gapBeats,
        songsetItems.crossfadeEnabled,
        songsetItems.crossfadeDurationSeconds,
        songsetItems.keyShiftSemitones,
        songsetItems.tempoRatio,
        songsetItems.arrangementSteps,
        songsetItems.updatedAt,
        songs.id,
        songs.title,
        songs.composer,
        songs.lyricist,
        songs.albumName,
        songs.musicalKey,
        recordings.contentHash,
        recordings.durationSeconds,
        recordings.tempoBpm,
        recordings.sections,
        recordings.beats,
        recordings.musicalKey,
        recordings.musicalMode,
        recordings.keyConfidence,
        recordings.keyScoreMargin,
        recordings.keyWindowAgreement,
        recordings.r2AudioUrl,
        recordings.theme,
        recordings.deletedAt
      )
      .orderBy(asc(songsetItems.position));

    const visibleItemRows = itemRows.filter((item) => !item.recordingDeletedAt);
    const [glueJunctions, boundaries] = await Promise.all([
      loadResolvedGlueJunctions(id, userId),
      row.boundarySettings
        ? loadSongsetBoundaries(id, userId, row.boundarySettings)
        : Promise.resolve([]),
    ]);
    const glueByItemId = new Map(
      glueJunctions.map((junction) => [junction.fromItemId, junction] as const)
    );
    const latestItemUpdatedAt = visibleItemRows.reduce<Date | null>((latest, item) => {
      if (!latest || item.updatedAt > latest) return item.updatedAt;
      return latest;
    }, null);

    const items: SongsetItemDetail[] = visibleItemRows.map((item) => ({
      id: item.id,
      songId: item.songId,
      recordingHashPrefix: item.recordingHashPrefix,
      position: item.position,
      gapBeats: item.gapBeats ?? null,
      crossfadeEnabled: item.crossfadeEnabled ?? null,
      crossfadeDurationSeconds: item.crossfadeDurationSeconds ?? null,
      keyShiftSemitones: item.keyShiftSemitones ?? null,
      tempoRatio: item.tempoRatio ?? null,
      updatedAt: item.updatedAt.toISOString(),
      glueEnabled: item.glueEnabled,
      glueBeats: item.glueBeats as 2 | 4 | 8 | 16,
      glue: requireJunction(glueByItemId, item.id),
      glueTakeId: requireJunction(glueByItemId, item.id).selectedTake?.id ?? null,
      glueSeconds: requireJunction(glueByItemId, item.id).selectedTake?.seconds ?? null,
      ...arrangementFieldsFromRaw(item.arrangementSteps),
      markedLineCount: Number(item.markedLineCount ?? 0),
      song: item.songTitle
        ? {
            id: item.songId,
            title: item.songTitle,
            composer: item.composer,
            lyricist: item.lyricist,
            albumName: item.albumName,
            musicalKey: item.songMusicalKey,
            ...effectiveKeyFields(item),
          }
        : null,
      recording: item.recordingContentHash
        ? {
            contentHash: item.recordingContentHash,
            durationSeconds: item.durationSeconds,
            tempoBpm: item.tempoBpm,
            musicalKey: item.recordingMusicalKey,
            ...effectiveKeyFields(item),
            r2AudioUrl: item.r2AudioUrl,
            theme: item.recordingTheme,
            ...recordingAnalysisFields(item.recordingSections, item.recordingBeats),
          }
        : null,
    }));

    const renderState = mapRenderStateFromSnapshot({
      latestRenderJobId: row.latestRenderJobId,
      lastFailedRenderJobId: row.lastFailedRenderJobId,
      latestJobStatus: row.latestJobStatus,
      latestJobCompletedAt: row.latestJobCompletedAt,
      latestJobCreatedAt: row.latestJobCreatedAt,
      latestItemUpdatedAt,
      boundaryUpdatedAt: row.boundaryUpdatedAt,
    });
    const failedAt = row.latestJobStartedAt ?? row.latestJobCreatedAt;

    return {
      id: row.id,
      name: row.name,
      description: row.description,
      createdAt: row.createdAt,
      updatedAt: row.updatedAt,
      latestRenderJobId: row.latestRenderJobId,
      lastFailedRenderJobId: row.lastFailedRenderJobId,
      lastCompletedRenderJobId: row.lastCompletedRenderJobId,
      itemCount: items.length,
      deletedItemCount: itemRows.length - visibleItemRows.length,
      edgeCrossfades: resolvedEdgeCrossfades(row.edgeCrossfades, items.map((item) => item.id)),
      durationSeconds: selectedDuration(
        items.map((item) =>
          toArrangementInput({
            arrangementSteps: item.arrangementSteps,
            gapBeats: item.gapBeats,
            crossfadeEnabled: item.crossfadeEnabled,
            crossfadeDurationSeconds: item.crossfadeDurationSeconds,
            tempoBpm: item.recording?.tempoBpm ?? null,
            durationSeconds: item.recording?.durationSeconds ?? null,
            glueTakeId: item.glueTakeId,
            glueSeconds: item.glueSeconds,
            glueEdgeMs: junctionCrossfades(row.edgeCrossfades, item.id),
          })
        ),
        boundaries,
        row.edgeCrossfades,
      ),
      renderState,
      latestRenderJobEstimatedTotalSeconds: row.latestJobEstimatedTotalSeconds ?? null,
      renderErrorMessage:
        renderState === "failed" ? sanitizeRenderErrorMessage(row.renderErrorMessage) : null,
      failedAt: renderState === "failed" ? failedAt : null,
      themes: collectThemes(items),
      items,
      glue: glueJunctions,
      boundaries,
    };
  });
}

export async function getRenderPageData(
  id: string,
  userId: number
): Promise<RenderPageData | null> {
  return timePageLoad("getRenderPageData", async () => {
    const [row] = await db
      .select({
        id: songsets.id,
        name: songsets.name,
        description: songsets.description,
        boundarySettings: songsets.boundarySettings,
        boundaryUpdatedAt: songsets.boundaryUpdatedAt,
        edgeCrossfades: songsets.edgeCrossfades,
        latestRenderJobId: songsets.latestRenderJobId,
        lastFailedRenderJobId: songsets.lastFailedRenderJobId,
        lastCompletedRenderJobId: songsets.lastCompletedRenderJobId,
        latestJobStatus: renderJobs.status,
        latestJobCompletedAt: renderJobs.completedAt,
        latestJobCreatedAt: renderJobs.createdAt,
      })
      .from(songsets)
      .leftJoin(renderJobs, eq(renderJobs.id, songsets.latestRenderJobId))
      .where(and(eq(songsets.id, id), eq(songsets.userId, userId)))
      .limit(1);

    if (!row) return null;

    const itemRows = await db
      .select({
        id: songsetItems.id,
        position: songsetItems.position,
        songId: songsetItems.songId,
        songTitle: songs.title,
        markedLineCount: sql<number>`count(distinct ${lyricMarks.id})::int`,
        recordingDeletedAt: recordings.deletedAt,
        recordingDurationSeconds: recordings.durationSeconds,
        arrangementSteps: songsetItems.arrangementSteps,
        gapBeats: songsetItems.gapBeats,
        crossfadeEnabled: songsetItems.crossfadeEnabled,
        crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
        recordingSections: recordings.sections,
        recordingBeats: recordings.beats,
        tempoBpm: recordings.tempoBpm,
        updatedAt: songsetItems.updatedAt,
      })
      .from(songsetItems)
      .leftJoin(songs, eq(songsetItems.songId, songs.id))
      .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
      .leftJoin(
        lyricMarks,
        and(
          eq(lyricMarks.userId, userId),
          eq(lyricMarks.recordingContentHash, recordings.contentHash)
        )
      )
      .where(eq(songsetItems.songsetId, id))
      .groupBy(
        songsetItems.id,
        songsetItems.position,
        songsetItems.songId,
        songs.title,
        recordings.deletedAt,
        recordings.durationSeconds,
        songsetItems.arrangementSteps,
        songsetItems.gapBeats,
        songsetItems.crossfadeEnabled,
        songsetItems.crossfadeDurationSeconds,
        recordings.sections,
        recordings.beats,
        recordings.tempoBpm,
        songsetItems.updatedAt
      )
      .orderBy(asc(songsetItems.position));

    const visibleItems = itemRows.filter((item) => !item.recordingDeletedAt);
    const [glueJunctions, boundaries] = await Promise.all([
      loadResolvedGlueJunctions(id, userId),
      hasEnabledBoundary(row.boundarySettings)
        ? loadSongsetBoundaries(id, userId, row.boundarySettings)
        : Promise.resolve([]),
    ]);
    const renderTransitions = [...glueJunctions, ...boundaries.filter((boundary) => boundary.eligible)];
    const glueByItemId = new Map(
      glueJunctions.map((junction) => [junction.fromItemId, junction] as const)
    );
    const gluePreflight = renderTransitions.some(glueSelectionNeedsAttention)
      ? buildGlueRenderPreflight({
          junctions: renderTransitions,
          items: visibleItems.map((item) => ({
            id: item.id,
            position: item.position,
            title: item.songTitle ?? null,
          })),
        })
      : null;
    if (gluePreflight) reportGlueRenderPreflight(id, userId, gluePreflight);
    const latestItemUpdatedAt = visibleItems.reduce<Date | null>((latest, item) => {
      if (!latest || item.updatedAt > latest) return item.updatedAt;
      return latest;
    }, null);

    const renderState = mapRenderStateFromSnapshot({
      latestRenderJobId: row.latestRenderJobId,
      lastFailedRenderJobId: row.lastFailedRenderJobId,
      latestJobStatus: row.latestJobStatus,
      latestJobCompletedAt: row.latestJobCompletedAt,
      latestJobCreatedAt: row.latestJobCreatedAt,
      latestItemUpdatedAt,
      boundaryUpdatedAt: row.boundaryUpdatedAt,
    });

    const [settingsRow, latestJobRow, previousCompletedJobRow] = await Promise.all([
      db.query.userSettings.findFirst({
        where: eq(userSettings.userId, userId),
      }),
      row.latestRenderJobId
        ? db.query.renderJobs.findFirst({
            where: and(eq(renderJobs.id, row.latestRenderJobId), eq(renderJobs.userId, userId)),
          })
        : Promise.resolve(null),
      row.lastCompletedRenderJobId
        ? db.query.renderJobs.findFirst({
            where: and(
              eq(renderJobs.id, row.lastCompletedRenderJobId),
              eq(renderJobs.userId, userId)
            ),
          })
        : Promise.resolve(null),
    ]);

    return {
      songset: {
        id: row.id,
        name: row.name,
        description: row.description,
        markedLineCount: visibleItems.reduce(
          (sum, item) => sum + Number(item.markedLineCount ?? 0),
          0
        ),
        renderState,
        songs: visibleItems.map((item) => ({
          id: item.songId,
          title: item.songTitle ?? "Unknown Song",
        })),
        lastCompletedRenderJobId: row.lastCompletedRenderJobId,
        ...openingTiming(visibleItems[0], boundaries),
        durationSeconds: selectedDuration(
          visibleItems.map((item) => {
            const glue = glueByItemId.get(item.id);
            return toArrangementInput({
              arrangementSteps: item.arrangementSteps,
              gapBeats: item.gapBeats,
              crossfadeEnabled: item.crossfadeEnabled,
              crossfadeDurationSeconds: item.crossfadeDurationSeconds,
              tempoBpm: item.tempoBpm,
              durationSeconds: item.recordingDurationSeconds,
              glueTakeId: glue?.selectedTake?.id ?? null,
              glueSeconds: glue?.selectedTake?.seconds ?? null,
              glueEdgeMs: junctionCrossfades(row.edgeCrossfades, item.id),
            });
          }),
          boundaries,
          row.edgeCrossfades,
        ),
      },
      userSettings: settingsRow
        ? {
            defaultVideoTemplate: settingsRow.defaultVideoTemplate,
            defaultResolution: settingsRow.defaultResolution,
            defaultFontSizePreset: settingsRow.defaultFontSizePreset,
            defaultFontFamily: settingsRow.defaultFontFamily,
          }
        : null,
      latestJob: mapRenderJobSummary(latestJobRow),
      previousCompletedJob: mapRenderJobSummary(previousCompletedJobRow),
      gluePreflight,
    };
  });
}

/** @deprecated Use `mapRenderStateFromSnapshot` with snapshot fields instead to avoid extra DB queries. */
export async function computeRenderState(songsetId: string): Promise<RenderState> {
  const songset = await db.query.songsets.findFirst({
    where: eq(songsets.id, songsetId),
  });

  if (!songset) throw new Error("Songset not found");

  if (!songset.latestRenderJobId) return "unrendered";

  const job = await db.query.renderJobs.findFirst({
    where: eq(renderJobs.id, songset.latestRenderJobId),
  });

  if (!job) return "unrendered";

  if (job.status === "queued" || job.status === "running") return "rendering";

  if (job.status === "failed" || songset.lastFailedRenderJobId === songset.latestRenderJobId) {
    return "failed";
  }

  if (job.status === "completed") {
    if (job.completedAt) {
      if (songset.boundaryUpdatedAt && songset.boundaryUpdatedAt > (job.createdAt ?? job.completedAt)) return "stale";
      const newerItem = await db.query.songsetItems.findFirst({
        where: and(
          eq(songsetItems.songsetId, songsetId),
          gt(songsetItems.updatedAt, job.completedAt)
        ),
      });
      if (newerItem) return "stale";
      const newerJob = await db.query.renderJobs.findFirst({
        where: and(
          eq(renderJobs.songsetId, songsetId),
          gt(renderJobs.createdAt, job.completedAt)
        ),
      });
      if (newerJob) return "stale";
    }
    return "fresh";
  }

  return "unrendered";
}



/** @deprecated Use `getSongsetEditorData` for the editor page, or targeted queries for other use cases. */
export async function getSongset(
  id: string,
  userId: number
): Promise<SongsetDetail | null> {
  const row = await db.query.songsets.findFirst({
    where: and(eq(songsets.id, id), eq(songsets.userId, userId)),
    with: {
      items: {
        with: {
          song: true,
          recording: {
            with: {
              lyricMarks: {
                columns: { id: true },
                where: eq(lyricMarks.userId, userId),
              },
            },
          },
        },
      },
    },
  });

  if (!row) return null;

  const sortedItems = [...row.items].sort((a, b) => a.position - b.position);
  const [glueJunctions, boundaries] = await Promise.all([
    loadResolvedGlueJunctions(id, userId),
    hasEnabledBoundary(row.boundarySettings)
      ? loadSongsetBoundaries(id, userId, row.boundarySettings)
      : Promise.resolve([]),
  ]);
  const glueByItemId = new Map(
    glueJunctions.map((junction) => [junction.fromItemId, junction] as const)
  );

  const items: SongsetItemDetail[] = sortedItems
    .filter((item) => !item.recording?.deletedAt)
    .map((item) => mapRelationalSongsetItem(item, requireJunction(glueByItemId, item.id)));

  const renderState = await computeRenderState(id);

  return {
    id: row.id,
    name: row.name,
    description: row.description,
    boundarySettings: row.boundarySettings,
    edgeCrossfades: resolvedEdgeCrossfades(row.edgeCrossfades, items.map((item) => item.id)),
    createdAt: row.createdAt,
    updatedAt: row.updatedAt,
    latestRenderJobId: row.latestRenderJobId,
    lastFailedRenderJobId: row.lastFailedRenderJobId,
    lastCompletedRenderJobId: row.lastCompletedRenderJobId,
    itemCount: items.length,
    deletedItemCount: sortedItems.length - items.length,
    durationSeconds:
      selectedDuration(
        items.map((item) =>
          toArrangementInput({
            arrangementSteps: item.arrangementSteps,
            gapBeats: item.gapBeats,
            crossfadeEnabled: item.crossfadeEnabled,
            crossfadeDurationSeconds: item.crossfadeDurationSeconds,
            tempoBpm: item.recording?.tempoBpm ?? null,
            durationSeconds: item.recording?.durationSeconds ?? null,
            glueTakeId: item.glueTakeId,
            glueSeconds: item.glueSeconds,
            glueEdgeMs: junctionCrossfades(row.edgeCrossfades, item.id),
          })
        ),
        boundaries,
        row.edgeCrossfades,
      ) || null,
    renderState,
    renderErrorMessage: null,
    failedAt: null,
    themes: collectThemes(items),
    items,
  };
}

export interface CreateSongsetErrorResult {
  error: string;
  status: number;
}

export async function createSongset(
  userId: number,
  data: {
    name: string;
    description?: string;
    songIds?: string[];
  }
): Promise<Omit<SongsetListItem, "themes"> | CreateSongsetErrorResult> {
  const id = nanoid();

  if (data.songIds && data.songIds.length > 0) {
    // Verify every song exists before inserting (unknown songId → 400).
    const songRows = await db
      .select({ id: songs.id })
      .from(songs)
      .where(inArray(songs.id, data.songIds));
    const knownSongIds = new Set(songRows.map((row) => row.id));
    const unknownSongIds = data.songIds.filter((songId) => !knownSongIds.has(songId));
    if (unknownSongIds.length > 0) {
      return {
        error: `Unknown song id(s): ${unknownSongIds.join(", ")}`,
        status: 400,
      };
    }

    // All songs must have at least one visible recording (published/review).
    const visibleRows = await db
      .selectDistinct({ songId: recordings.songId })
      .from(recordings)
      .where(
        and(
          inArray(recordings.songId, data.songIds),
          isNull(recordings.deletedAt),
          inArray(recordings.visibilityStatus, ["published", "review"])
        )
      );
    const visibleSongIds = new Set(visibleRows.map((row) => row.songId));
    const noVisibleRecording = data.songIds.filter(
      (songId) => !visibleSongIds.has(songId)
    );
    if (noVisibleRecording.length > 0) {
      return {
        error: `No playable recording for song id(s): ${noVisibleRecording.join(", ")}`,
        status: 400,
      };
    }

    // Pick the recording the same way the editor's add-song flow does: the
    // first recording of that song, from the published/review set.
    const recordingRows = await db
      .select({ songId: recordings.songId, hashPrefix: recordings.hashPrefix })
      .from(recordings)
      .where(
        and(
          inArray(recordings.songId, data.songIds),
          isNull(recordings.deletedAt),
          inArray(recordings.visibilityStatus, ["published", "review"])
        )
      )
      .orderBy(asc(recordings.contentHash));
    const hashBySongId = new Map<string, string>();
    for (const row of recordingRows) {
      const { songId, hashPrefix } = row;
      if (songId === null || hashPrefix === null) continue;
      if (!hashBySongId.has(songId)) {
        hashBySongId.set(songId, hashPrefix);
      }
    }

    const itemsToInsert = data.songIds.map((songId, position) => ({
      id: nanoid(),
      songsetId: id,
      songId,
      recordingHashPrefix: hashBySongId.get(songId) ?? null,
      position,
      gapBeats: 2.0,
      crossfadeEnabled: 0,
      keyShiftSemitones: 0,
      tempoRatio: 1.0,
    }));

    await db.batch([
      db.insert(songsets).values({ id, userId, name: data.name, description: data.description ?? null }),
      db.insert(songsetItems).values(itemsToInsert),
    ]);
  } else {
    await db
      .insert(songsets)
      .values({ id, userId, name: data.name, description: data.description ?? null })
      .returning();
  }

  return {
    id,
    name: data.name,
    description: data.description ?? null,
    createdAt: new Date(),
    updatedAt: new Date(),
    latestRenderJobId: null,
    lastFailedRenderJobId: null,
    lastCompletedRenderJobId: null,
    itemCount: data.songIds?.length ?? 0,
    renderErrorMessage: null,
    failedAt: null,
    durationSeconds: null,
    renderState: "unrendered",
  };
}

export async function updateSongset(
  id: string,
  userId: number,
  patch: { name?: string; description?: string | null }
): Promise<Omit<SongsetListItem, "themes"> | null> {
  const existing = await db.query.songsets.findFirst({
    where: and(eq(songsets.id, id), eq(songsets.userId, userId)),
  });
  if (!existing) return null;

  await db
    .update(songsets)
    .set({ ...patch, updatedAt: new Date() })
    .where(and(eq(songsets.id, id), eq(songsets.userId, userId)))
    .returning();

  const updated = await db.query.songsets.findFirst({
    where: and(eq(songsets.id, id), eq(songsets.userId, userId)),
    with: {
      items: {
        columns: {
          id: true,
          arrangementSteps: true,
          gapBeats: true,
          crossfadeEnabled: true,
          crossfadeDurationSeconds: true,
        },
        with: {
          recording: {
            columns: { durationSeconds: true, tempoBpm: true, deletedAt: true },
          },
        },
      },
    },
  });

  if (!updated) return null;

  const visibleItems = updated.items.filter((item) => !item.recording?.deletedAt);
  const renderState = await computeRenderState(id);

  return {
    id: updated.id,
    name: updated.name,
    description: updated.description,
    createdAt: updated.createdAt,
    updatedAt: updated.updatedAt,
    latestRenderJobId: updated.latestRenderJobId,
    lastFailedRenderJobId: updated.lastFailedRenderJobId,
    lastCompletedRenderJobId: updated.lastCompletedRenderJobId,
    itemCount: visibleItems.length,
    durationSeconds: getSongsetDurationSeconds(
      visibleItems.map((item) =>
        toArrangementInput({
          arrangementSteps: item.arrangementSteps,
          gapBeats: item.gapBeats,
          crossfadeEnabled: item.crossfadeEnabled,
          crossfadeDurationSeconds: item.crossfadeDurationSeconds,
          durationSeconds: item.recording?.durationSeconds ?? null,
          tempoBpm: item.recording?.tempoBpm ?? null,
        })
      )
    ) || null,
    renderState,
    renderErrorMessage: null,
    failedAt: null,
  };
}


export async function deleteSongset(id: string, userId: number): Promise<boolean> {
  const existing = await db.query.songsets.findFirst({
    where: and(eq(songsets.id, id), eq(songsets.userId, userId)),
  });
  if (!existing) return false;

  await db.delete(songsets).where(and(eq(songsets.id, id), eq(songsets.userId, userId)));
  return true;
}

/**
 * Append one Item to the end of an owned Songset. The server owns the position:
 * `max(position) + 1` over the persisted rows, computed under the parent-row
 * lock so concurrent appends, duplicates, reorders, and deletes serialize on
 * the same cap/count read.
 */
export async function addSongsetItem(
  songsetId: string,
  userId: number,
  data: {
    songId: string;
    recordingHashPrefix?: string | null;
    gapBeats?: number | null;
    crossfadeEnabled?: number | null;
    crossfadeDurationSeconds?: number | null;
    keyShiftSemitones?: number | null;
    tempoRatio?: number | null;
  }
): Promise<SongsetItemDetail | null> {
  const insertedId = await mutationDb.transaction(async (tx) => {
    const [ownedSongset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
      .for("update");

    if (!ownedSongset) return null;

    const siblings = await tx
      .select({ id: songsetItems.id, position: songsetItems.position })
      .from(songsetItems)
      .where(eq(songsetItems.songsetId, songsetId));

    if (siblings.length >= SONGSET_MAX_SONGS) {
      throw new SongsetRenderValidationError(
        "SONGSET_FULL",
        `Songset already has maximum of ${SONGSET_MAX_SONGS} songs`
      );
    }

    const nextPosition = siblings.reduce((max, row) => Math.max(max, row.position), -1) + 1;
    const id = nanoid();
    await tx.insert(songsetItems).values({ id, songsetId, position: nextPosition, ...data });

    await tx.update(songsets).set({ updatedAt: new Date() }).where(eq(songsets.id, songsetId));

    return id;
  });

  if (!insertedId) return null;

  const item = await db.query.songsetItems.findFirst({
    where: eq(songsetItems.id, insertedId),
    with: {
      song: true,
      recording: {
        with: {
          lyricMarks: {
            columns: { id: true },
            where: eq(lyricMarks.userId, userId),
          },
        },
      },
    },
  });

  if (!item) return null;

  const glue = requireJunction(
    new Map(
      (await loadResolvedGlueJunctions(songsetId, userId)).map(
        (junction) => [junction.fromItemId, junction] as const
      )
    ),
    item.id
  );

  return mapRelationalSongsetItem(item, glue);
}

export async function updateSongsetEdgeCrossfade(
  songsetId: string,
  userId: number,
  edit: EdgeCrossfadeEdit,
): Promise<boolean> {
  return mutationDb.transaction(async (tx) => {
    // Serialize edge edits with take selection and Render submission.
    const [owner] = await tx.select({ id: users.id }).from(users)
      .where(eq(users.id, userId)).for("update");
    if (!owner) return false;
    const owned = and(eq(songsets.id, songsetId), eq(songsets.userId, userId));
    const [row] = await tx.select({
      settings: songsets.edgeCrossfades,
      boundaries: songsets.boundarySettings,
    }).from(songsets).where(owned).for("update");
    if (!row) return false;

    const items = (await loadGlueItemRows([songsetId], userId, tx)).get(songsetId) ?? [];
    const inputs = getGlueTargetItems(items, edit.target, edit.target === "junction" ? edit.itemId : undefined);
    if (edit.target === "junction" && !inputs?.to) return false;
    if (crossfadeLength(row.settings, edit) === edit.milliseconds) return true;

    const config = edit.target === "junction" ? undefined : row.boundaries[edit.target];
    const candidateIds = [inputs?.from.glueActiveTakeId, ...Object.values(config?.selections ?? {})]
      .filter((id): id is string => !!id);
    const takes = candidateIds.length
      ? (await tx.select().from(glueTakes).where(inArray(glueTakes.id, candidateIds))).map(takeRowFromDb)
      : [];
    const resolverArgs = {
      items, takes, jobs: [],
      quota: buildGlueQuota({ fast: [], standard: [] }),
      cachedExcerptKeys: new Set<string>(),
      rejectedExcerptKeys: new Set<string>(),
    };
    const selected = edit.target === "junction"
      ? resolveGlueJunctions(resolverArgs).find((junction) => junction.fromItemId === edit.itemId)
      : resolveSongsetBoundaries(resolverArgs, row.boundaries).find((boundary) => boundary.target === edit.target);
    const now = new Date();
    await tx.update(songsets).set({
      edgeCrossfades: { ...row.settings, [edgeKey(edit)]: edit.milliseconds },
      updatedAt: now,
      // This Songset-level marker already makes boundary audio edits stale
      // relative to submission without changing a snapshot's item timestamps.
      ...(selected?.selectedTake ? { boundaryUpdatedAt: now } : {}),
    }).where(owned);
    return true;
  });
}

export class GlueSelectionError extends Error {
  readonly code: GlueSelectionErrorCode;
  readonly status = 409;

  constructor(code: GlueSelectionErrorCode, message: string) {
    super(message);
    this.name = "GlueSelectionError";
    this.code = code;
  }
}

async function loadGlueTakeById(takeId: string): Promise<GlueTakeRow | null> {
  const [take] = await db
    .select()
    .from(glueTakes)
    .where(eq(glueTakes.id, takeId))
    .limit(1);
  return take ? takeRowFromDb(take) : null;
}

async function loadNewestReadyGlueTake(
  userId: number,
  descriptorKey: string
): Promise<GlueTakeRow | null> {
  const [take] = await db
    .select()
    .from(glueTakes)
    .where(
      and(
        eq(glueTakes.userId, userId),
        eq(glueTakes.descriptorKey, descriptorKey),
        eq(glueTakes.status, "ready"),
        isNotNull(glueTakes.r2Key),
        gt(glueTakes.seconds, 0)
      )
    )
    .orderBy(desc(glueTakes.createdAt))
    .limit(1);
  return take ? takeRowFromDb(take) : null;
}

function glueTakeBeatsAndChecksum(take: GlueTakeRecord): {
  beats: GlueBeats;
  audioSha256: string | null;
} {
  let beats: GlueBeats = 4;
  let audioSha256: string | null = null;
  try {
    const descriptor: unknown = JSON.parse(take.descriptorJson);
    if (typeof descriptor === "object" && descriptor !== null && "beats" in descriptor) {
      const value = descriptor.beats;
      if (value === 2 || value === 4 || value === 8 || value === 16) beats = value;
    }
  } catch {
    // malformed take descriptors fail validation below
  }
  try {
    const metrics: unknown = JSON.parse(take.metricsJson);
    if (
      typeof metrics === "object" &&
      metrics !== null &&
      "audioSha256" in metrics &&
      typeof metrics.audioSha256 === "string"
    ) {
      audioSha256 = metrics.audioSha256;
    }
  } catch {
    audioSha256 = null;
  }
  return { beats, audioSha256 };
}

/**
 * Copy one Songset Item into the same Songset immediately below itself,
 * carrying the Song, the Recording, the Transition settings, and the Song
 * Arrangement verbatim. A copy is a new occurrence, so the Songset Item cap
 * and the duration limit both apply to it.
 */
export async function duplicateSongsetItem(
  itemId: string,
  songsetId: string,
  userId: number
): Promise<SongsetItemDetail | null> {
  const insertedId = await mutationDb.transaction(async (tx) => {
    // Parent-row lock serializes duplicate/append writes per Songset: the cap
    // and duration admission read the siblings' persisted state.
    const [ownedSongset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
      .for("update");

    if (!ownedSongset) return null;

    const siblingRows = await tx
      .select({
        ...arrangementItemColumns,
        songId: songsetItems.songId,
        recordingHashPrefix: songsetItems.recordingHashPrefix,
        position: songsetItems.position,
        keyShiftSemitones: songsetItems.keyShiftSemitones,
        tempoRatio: songsetItems.tempoRatio,
        updatedAt: songsetItems.updatedAt,
        glueBeats: songsetItems.glueBeats,
        glueActiveTakeId: songsetItems.glueActiveTakeId,
        contentHash: recordings.contentHash,
      })
      .from(songsetItems)
      .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
      .where(eq(songsetItems.songsetId, songsetId))
      .orderBy(asc(songsetItems.position));

    const source = siblingRows.find((row) => row.id === itemId);
    if (!source) return null;

    // A Recording with a deletedAt is invisible to renders, so it neither counts
    // toward the cap nor contributes to the projected duration.
    const visibleRows = siblingRows.filter((row) => !row.recordingDeletedAt);
    if (visibleRows.length >= SONGSET_MAX_SONGS) {
      throw new SongsetRenderValidationError(
        "SONGSET_FULL",
        `Songset already has maximum of ${SONGSET_MAX_SONGS} songs`
      );
    }

    const nextId = nanoid();
    const now = new Date();
    const activeTakeIds = visibleRows
      .map((row) => row.glueActiveTakeId)
      .filter((id): id is string => id !== null);
    const takeRows = activeTakeIds.length > 0
      ? await tx
          .select()
          .from(glueTakes)
          .where(and(eq(glueTakes.userId, userId), inArray(glueTakes.id, [...new Set(activeTakeIds)])))
      : [];
    const takesById = new Map(takeRows.map((row) => [row.id, takeRowFromDb(row)] as const));
    // Resolve the prospective adjacency. The source and copy have distinct
    // outgoing junctions even when they play the same audio.
    const projectedRows = [...visibleRows];
    const sourceIndex = projectedRows.findIndex((row) => row.id === itemId);
    if (sourceIndex >= 0) {
      projectedRows.splice(sourceIndex + 1, 0, {
        ...source,
        id: nextId,
        position: source.position + 1,
        updatedAt: now,
        glueEnabled: false,
        glueActiveTakeId: null,
      });
    }
    const resolverItems: GlueResolverItem[] = projectedRows.map((row) => ({
      itemId: row.id,
      position: row.position,
      userId,
      glueEnabled: row.glueEnabled,
      glueBeats: normalizeGlueBeats(row.glueBeats),
      glueActiveTakeId: row.glueActiveTakeId,
      updatedAt: row.updatedAt.toISOString(),
      arrangementSteps: row.arrangementSteps,
      recording: row.contentHash === null
        ? null
        : {
            contentHash: row.contentHash,
            durationSeconds: row.durationSeconds,
            tempoBpm: row.tempoBpm,
            sections: parseRecordingSections(row.recordingSections),
            beats: parseRecordingBeats(row.recordingBeats),
          },
    }));
    const prospectiveTotalSeconds = getSongsetDurationSeconds(
      projectedRows.map((row, index) => {
        const from = resolverItems[index];
        const to = resolverItems[index + 1];
        const take = from.glueActiveTakeId && takesById.get(from.glueActiveTakeId);
        if (!from.glueEnabled || !to || !take) return toArrangementInput(row);
        const selectionError = glueTakeSelectionError({
          glueEnabled: true,
          hasSuccessor: true,
          derivation: deriveGlueJunction(from, to),
          take,
          ownerUserId: userId,
        });
        return selectionError === null
          ? toArrangementInput({ ...row, glueTakeId: take.id, glueSeconds: take.seconds })
          : toArrangementInput(row);
      })
    );
    if (
      prospectiveTotalSeconds != null &&
      prospectiveTotalSeconds > SONGSET_MAX_DURATION_SECONDS
    ) {
      throw new SongsetRenderValidationError(
        "SONGSET_TOO_LONG",
        `Songset exceeds maximum duration of ${Math.floor(SONGSET_MAX_DURATION_SECONDS / 60)} minutes`
      );
    }

    await tx
      .update(songsetItems)
      .set({ position: sql`${songsetItems.position} + 1`, updatedAt: now })
      .where(
        and(eq(songsetItems.songsetId, songsetId), gt(songsetItems.position, source.position))
      );

    await tx.insert(songsetItems).values({
      id: nextId,
      songsetId,
      songId: source.songId,
      recordingHashPrefix: source.recordingHashPrefix,
      position: source.position + 1,
      gapBeats: source.gapBeats,
      crossfadeEnabled: source.crossfadeEnabled,
      crossfadeDurationSeconds: source.crossfadeDurationSeconds,
      keyShiftSemitones: source.keyShiftSemitones,
      tempoRatio: source.tempoRatio,
      arrangementSteps: source.arrangementSteps,
      glueEnabled: false,
      glueBeats: source.glueBeats,
      glueActiveTakeId: null,
      updatedAt: now,
    });
    await tx.update(songsets).set({ updatedAt: now }).where(eq(songsets.id, songsetId));

    return nextId;
  });

  if (!insertedId) return null;

  const inserted = await db.query.songsetItems.findFirst({
    where: eq(songsetItems.id, insertedId),
    with: {
      song: true,
      recording: {
        with: {
          lyricMarks: {
            columns: { id: true },
            where: eq(lyricMarks.userId, userId),
          },
        },
      },
    },
  });

  if (!inserted) return null;

  // Resolve the copied selection against the committed successor.
  const glue = requireJunction(
    new Map(
      (await loadResolvedGlueJunctions(songsetId, userId)).map(
        (junction) => [junction.fromItemId, junction] as const
      )
    ),
    inserted.id
  );

  return mapRelationalSongsetItem(inserted, glue);
}

export async function updateSongsetItem(
  itemId: string,
  songsetId: string,
  userId: number,
  patch: Partial<{
    recordingHashPrefix: string | null;
    gapBeats: number | null;
    crossfadeEnabled: number | null;
    crossfadeDurationSeconds: number | null;
    keyShiftSemitones: number | null;
    tempoRatio: number | null;
    glueActiveTakeId: string | null;
  }>
): Promise<SongsetItemDetail | null> {
  const applied = await mutationDb.transaction(async (tx) => {
    // The user row is the single per-user generation lock shared by creation,
    // selection, retry, and deletion (spec §5).
    const [owner] = await tx
      .select({ id: users.id })
      .from(users)
      .where(eq(users.id, userId))
      .for("update");
    if (!owner) return false;

    const [item] = await tx
      .select({
        id: songsetItems.id,
        recordingHashPrefix: songsetItems.recordingHashPrefix,
        songsetUserId: songsets.userId,
      })
      .from(songsetItems)
      .innerJoin(songsets, eq(songsets.id, songsetItems.songsetId))
      .where(
        and(
          eq(songsetItems.id, itemId),
          eq(songsetItems.songsetId, songsetId),
          eq(songsets.userId, userId)
        )
      )
      .limit(1);
    if (!item) return false;

    const now = new Date();
    const {
      recordingHashPrefix,
      gapBeats,
      crossfadeEnabled,
      crossfadeDurationSeconds,
      keyShiftSemitones,
      tempoRatio,
      glueActiveTakeId,
    } = patch;
    const updateSet: Partial<typeof songsetItems.$inferInsert> = {
      recordingHashPrefix,
      gapBeats,
      crossfadeEnabled,
      crossfadeDurationSeconds,
      keyShiftSemitones,
      tempoRatio,
      updatedAt: now,
    };

    if (glueActiveTakeId !== undefined) {
      if (glueActiveTakeId === null) {
        updateSet.glueEnabled = false;
        updateSet.glueActiveTakeId = null;
      } else {
        const itemRows =
          (await loadGlueItemRows([songsetId], userId, tx)).get(songsetId) ?? [];
        const index = itemRows.findIndex((row) => row.itemId === itemId);
        const from = index === -1 ? undefined : itemRows[index];
        const to = index === -1 ? null : itemRows[index + 1] ?? null;
        if (!from || !to) {
          throw new GlueSelectionError(
            "GLUE_NO_SUCCESSOR",
            "The last Song has no next Song to transition into."
          );
        }
        const [take] = await tx
          .select()
          .from(glueTakes)
          .where(and(
            eq(glueTakes.id, glueActiveTakeId),
            eq(glueTakes.userId, userId),
            exists(tx.select({ id: glueJobs.id }).from(glueJobs).where(and(
              eq(glueJobs.resultingTakeId, glueTakes.id),
              eq(glueJobs.userId, userId),
              eq(glueJobs.songsetId, songsetId),
              eq(glueJobs.target, "junction"),
              eq(glueJobs.fromItemId, itemId),
              isNull(glueJobs.dismissedAt)
            )))
          ))
          .for("share");
        if (!take) {
          throw new GlueSelectionError(
            "GLUE_NOT_READY",
            "This Generated Transition is not available for selection."
          );
        }
        const { beats, audioSha256 } = glueTakeBeatsAndChecksum(take);
        if (
          take.status !== "ready" ||
          take.purgedAt !== null ||
          take.r2Key === null ||
          !((take.seconds ?? 0) > 0) ||
          audioSha256 === null
        ) {
          throw new GlueSelectionError(
            "GLUE_NOT_READY",
            "This Generated Transition is not available for selection."
          );
        }
        const derivation = deriveGlueTarget(
          "junction",
          { ...from, glueEnabled: true, glueBeats: beats },
          to
        );
        if (!derivation.ok || derivation.descriptorJson !== take.descriptorJson) {
          throw new GlueSelectionError(
            "GLUE_STALE_SNAPSHOT",
            "This Generated Transition belongs to a different version of the Song sequence."
          );
        }
        updateSet.glueEnabled = true;
        updateSet.glueBeats = beats;
        updateSet.glueActiveTakeId = take.id;
      }
    }

    if (recordingHashPrefix !== undefined && recordingHashPrefix !== item.recordingHashPrefix) {
      if (recordingHashPrefix !== null) {
        const [replacement] = await tx
          .select({ hashPrefix: recordings.hashPrefix })
          .from(recordings)
          .where(eq(recordings.hashPrefix, recordingHashPrefix))
          .limit(1);
        if (!replacement) return false;
      }
      updateSet.arrangementSteps = null;
    }

    await tx.update(songsetItems).set(updateSet).where(eq(songsetItems.id, itemId));
    await tx.update(songsets).set({ updatedAt: now }).where(eq(songsets.id, songsetId));
    return true;
  });

  if (!applied) return null;

  const updated = await db.query.songsetItems.findFirst({
    where: eq(songsetItems.id, itemId),
    with: {
      song: true,
      recording: {
        with: {
          lyricMarks: {
            columns: { id: true },
            where: eq(lyricMarks.userId, userId),
          },
        },
      },
    },
  });

  if (!updated) return null;

  const glue = requireJunction(
    new Map(
      (await loadResolvedGlueJunctions(songsetId, userId)).map(
        (junction) => [junction.fromItemId, junction] as const
      )
    ),
    itemId
  );

  return mapRelationalSongsetItem(updated, glue);
}

/**
 * Store a take selection for an item's outgoing Junction. Returns the flat
 * detail and the resolved outgoing Junction; validation lives in
 * `updateSongsetItem` (selection is free: no job, quota, or provider call).
 */
export async function selectGlueTake(
  itemId: string,
  songsetId: string,
  userId: number,
  takeId: string
): Promise<{ item: SongsetItemDetail; glue: ResolvedGlueJunction } | null> {
  const item = await updateSongsetItem(itemId, songsetId, userId, {
    glueActiveTakeId: takeId,
  });
  if (!item) return null;
  return { item, glue: item.glue };
}

export async function deleteSongsetItem(
  itemId: string,
  songsetId: string,
  userId: number
): Promise<boolean> {
  return mutationDb.transaction(async (tx) => {
    // Same parent-row lock as append/duplicate/reorder so a delete cannot
    // interleave with a cap or position read.
    const [ownedSongset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
      .for("update");

    if (!ownedSongset) return false;

    const [item] = await tx
      .select({ id: songsetItems.id })
      .from(songsetItems)
      .where(and(eq(songsetItems.id, itemId), eq(songsetItems.songsetId, songsetId)))
      .limit(1);

    if (!item) return false;

    const now = new Date();
    await tx.delete(songsetItems).where(eq(songsetItems.id, itemId));
    await tx.update(songsets).set({ updatedAt: now }).where(eq(songsets.id, songsetId));

    return true;
  });
}

/**
 * Apply caller-supplied Item positions atomically. Every target Item must
 * belong to the owned Songset; the whole update is rejected otherwise, so a
 * partial reorder never lands. Holds the shared parent-row lock.
 */
export async function reorderSongsetItems(
  songsetId: string,
  userId: number,
  updates: { itemId: string; position: number }[]
): Promise<"ok" | "songset-not-found" | "item-not-found"> {
  return mutationDb.transaction(async (tx) => {
    const [ownedSongset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
      .for("update");

    if (!ownedSongset) return "songset-not-found";

    if (updates.length === 0) return "ok";

    const targetIds = updates.map((update) => update.itemId);
    const ownedItems = await tx
      .select({ id: songsetItems.id })
      .from(songsetItems)
      .where(and(eq(songsetItems.songsetId, songsetId), inArray(songsetItems.id, targetIds)));
    const ownedIds = new Set(ownedItems.map((item) => item.id));

    if (targetIds.some((itemId) => !ownedIds.has(itemId))) return "item-not-found";

    const now = new Date();
    for (const update of updates) {
      await tx
        .update(songsetItems)
        .set({ position: update.position, updatedAt: now })
        .where(eq(songsetItems.id, update.itemId));
    }

    await tx.update(songsets).set({ updatedAt: now }).where(eq(songsets.id, songsetId));

    return "ok";
  });
}

export type SongsetRenderValidationCode =
  | "SONGSET_NOT_FOUND"
  | "SONGSET_TOO_LONG"
  | "SONGSET_FULL"
  | "ARRANGEMENT_ANALYSIS_UNAVAILABLE"
  | "ARRANGEMENT_STALE"
  | "ARRANGEMENT_INVALID"
  | "GLUE_NOT_READY"
  | "GLUE_SNAPSHOT_METADATA_MISSING"
  | "GLUE_SNAPSHOT_COPY_FAILED";

/**
 * One enabled-but-unavailable Glue Junction, ordered by the outgoing item's
 * Songset position (spec §5.5). `reasonCode` is a stable machine code derived
 * from the resolved Junction; the client localizes it.
 */
export interface GlueRenderPreflightGlue {
  target?: SongsetBoundary;
  fromItemId: string;
  toItemId: string;
  fromTitle: string;
  toTitle: string;
  reasonCode: string;
  /** What changed since the selected take was made; null unless stale. */
  staleChange: GlueStaleChangeDetail | null;
}

/** Blocking render preflight payload (spec §5.5). */
export interface GlueRenderPreflight {
  code: "GLUE_NOT_READY";
  glues: GlueRenderPreflightGlue[];
}

/**
 * Frozen, self-contained render snapshot entry written to
 * `render_jobs.glue_transitions` (spec §6). `r2_key` is the render-owned copy
 * (`renders/{renderJobId}/glue/{takeId}.wav`), never the library take's staged
 * key. Field names and order are part of the worker contract; `take_id` is
 * audit identity only and `descriptor_key` is retained for audit.
 */
export interface RenderGlueSnapshotEntry {
  target?: SongsetBoundary;
  from_item_id: string;
  from_updated_at: string;
  to_item_id: string;
  to_updated_at: string;
  take_id: string;
  descriptor_key: string;
  r2_key: string;
  seconds: number;
  sha256: string;
  audio_bytes: number;
  edge_treatment_version?: 1;
  entrance_crossfade_ms?: EdgeCrossfadeMs;
  exit_crossfade_ms?: EdgeCrossfadeMs;
}

export interface RenderGluePlan {
  preflight: GlueRenderPreflight | null;
  snapshot: RenderGlueSnapshotEntry[];
  durationSeconds?: number | null;
}

/** Same-bucket object operations the snapshot writer needs (spec §6). */
export interface RenderGlueSnapshotStorage {
  headObject(
    key: string
  ): Promise<{ contentLength: number | null; eTag: string | null; checksumSha256?: string } | null>;
  copyObject(sourceKey: string, destinationKey: string): Promise<void>;
  deleteObjects(keys: ReadonlyArray<string | null | undefined>): Promise<void>;
}

export const GLUE_SNAPSHOT_METADATA_MISSING_MESSAGE =
  "The selected AI transition audio is no longer available. Choose another version before rendering.";

export const GLUE_SNAPSHOT_COPY_FAILED_MESSAGE =
  "Could not freeze the selected AI transition audio. Please try again.";

export interface GlueRenderItemIdentity {
  id: string;
  position: number;
  title: string | null;
}

export const GLUE_NOT_READY_MESSAGE =
  "Finish or turn off the Generated Transitions before rendering.";

/**
 * Typed admission/write failure shared by `updateSongArrangement` and the
 * render entry points. Analysis failures all carry the canonical
 * repair-or-reset message (spec §2.3/§2.7). `GLUE_NOT_READY` carries the
 * ordered preflight payload so the route and page can render the remedies.
 */
export class SongsetRenderValidationError extends Error {
  constructor(
    readonly code: SongsetRenderValidationCode,
    message: string = ARRANGEMENT_UNAVAILABLE_OR_STALE_MESSAGE,
    readonly glue: GlueRenderPreflight | null = null
  ) {
    super(message);
    this.name = "SongsetRenderValidationError";
  }
}

/** Map a `validateSongArrangement` failure code to the render/route vocabulary. */
function analysisValidationError(code: ArrangementValidationCode): SongsetRenderValidationError {
  if (code === "ANALYSIS_UNAVAILABLE") {
    return new SongsetRenderValidationError("ARRANGEMENT_ANALYSIS_UNAVAILABLE");
  }
  return new SongsetRenderValidationError(code);
}

// --- Glue render preflight + frozen snapshot (spec §5.5) -------------------

function glueRenderReasonCode(junction: ResolvedGlueJunction): string {
  if (junction.unavailableReason === "unsaved-draft") return "GLUE_UNSAVED_DRAFT";
  if (junction.state === "stale") return "GLUE_STALE_SNAPSHOT";
  return "GLUE_NOT_READY";
}

function glueSelectionNeedsAttention(junction: ResolvedGlueJunction): boolean {
  return Boolean(junction.inUseTakeId) &&
    junction.toItemId !== null &&
    junction.selectedTake === null;
}

function gluePreflightEntry(
  junction: ResolvedGlueJunction,
  identities: ReadonlyMap<string, GlueRenderItemIdentity>
): GlueRenderPreflightGlue {
  const from = identities.get(junction.fromItemId);
  const to = junction.toItemId ? identities.get(junction.toItemId) : undefined;
  return {
    ...(junction.target ? { target: junction.target } : {}),
    fromItemId: junction.fromItemId,
    toItemId: junction.toItemId ?? "",
    fromTitle: from?.title ?? "Unknown Song",
    toTitle: to?.title ?? "Unknown Song",
    reasonCode: glueRenderReasonCode(junction),
    staleChange: junction.staleChange,
  };
}

/**
 * Pure preflight payload builder: one entry per enabled Junction without an
 * effective ready take, ordered by the outgoing item's Songset position.
 */
export function buildGlueRenderPreflight(args: {
  junctions: readonly ResolvedGlueJunction[];
  items: readonly GlueRenderItemIdentity[];
}): GlueRenderPreflight | null {
  const identities = new Map(args.items.map((item) => [item.id, item] as const));
  const order = new Map(
    [...args.items]
      .sort((a, b) => a.position - b.position || a.id.localeCompare(b.id))
      .map((item, index) => [item.id, index] as const)
  );
  const glues = args.junctions
    .filter(glueSelectionNeedsAttention)
    .sort(
      (a, b) =>
        (order.get(a.fromItemId) ?? Number.MAX_SAFE_INTEGER) -
          (order.get(b.fromItemId) ?? Number.MAX_SAFE_INTEGER) ||
        a.fromItemId.localeCompare(b.fromItemId)
    )
    .map((junction) => gluePreflightEntry(junction, identities));
  return glues.length > 0 ? { code: "GLUE_NOT_READY", glues } : null;
}

function reportGlueRenderPreflight(
  songsetId: string,
  userId: number,
  preflight: GlueRenderPreflight,
  stage?: "create"
): void {
  logGlueEvent("glue.render.preflight.failed", {
    songsetId,
    userId,
    junctions: preflight.glues.length,
    reasonCodes: [...new Set(preflight.glues.map((glue) => glue.reasonCode))],
    ...(stage ? { stage } : {}),
  });
}

function rejectGlueRenderPreflight(
  songsetId: string,
  userId: number,
  preflight: GlueRenderPreflight,
  stage?: "create"
): never {
  reportGlueRenderPreflight(songsetId, userId, preflight, stage);
  throw new SongsetRenderValidationError(
    "GLUE_NOT_READY",
    GLUE_NOT_READY_MESSAGE,
    preflight
  );
}

/** Visible items with the titles the render preflight panel needs. */
export async function loadGlueRenderItemIdentities(
  songsetId: string
): Promise<GlueRenderItemIdentity[]> {
  const rows = await db
    .select({
      id: songsetItems.id,
      position: songsetItems.position,
      title: songs.title,
    })
    .from(songsetItems)
    .leftJoin(songs, eq(songsetItems.songId, songs.id))
    .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
    .where(and(eq(songsetItems.songsetId, songsetId), isNull(recordings.deletedAt)))
    .orderBy(asc(songsetItems.position));
  return rows.map((row) => ({
    id: row.id,
    position: row.position,
    title: row.title ?? null,
  }));
}

export type GlueRenderTransaction = Parameters<
  Parameters<typeof mutationDb.transaction>[0]
>[0];

/**
 * Transactional render admission + snapshot writer (spec §5.5, §6). Holds the
 * per-user row lock and `FOR SHARE` locks on every selected take while it
 * validates the immutable take metadata, copies each staged WAV to the
 * render-owned `renders/{renderJobId}/glue/` prefix, and writes the frozen
 * entries. Returns the blocking preflight instead of throwing so the caller can
 * log the `stage: "create"` event before rejecting.
 */
export async function createRenderGlueSnapshot(
  tx: GlueRenderTransaction,
  songsetId: string,
  userId: number,
  renderJobId: string,
  storage?: RenderGlueSnapshotStorage
): Promise<RenderGluePlan> {
  // Same per-user lock as Use/Delete/Selection: source deletion and snapshot
  // copying cannot interleave.
  const [owner] = await tx
    .select({ id: users.id })
    .from(users)
    .where(eq(users.id, userId))
    .for("update");
  if (!owner) {
    throw new SongsetRenderValidationError(
      "SONGSET_NOT_FOUND",
      "Songset not found or access denied"
    );
  }

  const rows = await tx
    .select({
      id: songsetItems.id,
      position: songsetItems.position,
      gapBeats: songsetItems.gapBeats,
      crossfadeEnabled: songsetItems.crossfadeEnabled,
      crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
      title: songs.title,
      boundarySettings: songsets.boundarySettings,
      edgeCrossfades: songsets.edgeCrossfades,
      updatedAt: songsetItems.updatedAt,
      updatedAtPrecise: preciseTimestamp(songsetItems.updatedAt),
      glueEnabled: songsetItems.glueEnabled,
      glueBeats: songsetItems.glueBeats,
      glueActiveTakeId: songsetItems.glueActiveTakeId,
      arrangementSteps: songsetItems.arrangementSteps,
      contentHash: recordings.contentHash,
      durationSeconds: recordings.durationSeconds,
      tempoBpm: recordings.tempoBpm,
      sections: recordings.sections,
      beats: recordings.beats,
      recordingDeletedAt: recordings.deletedAt,
    })
    .from(songsetItems)
    .innerJoin(songsets, eq(songsets.id, songsetItems.songsetId))
    .leftJoin(songs, eq(songsetItems.songId, songs.id))
    .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
    .where(and(eq(songsetItems.songsetId, songsetId), eq(songsets.userId, userId)))
    .orderBy(asc(songsetItems.position));

  const visible = rows.filter((row) => !row.recordingDeletedAt);
  const settings = visible[0]?.boundarySettings;
  const enabledBoundaries = hasEnabledBoundary(settings);
  if (!visible.some((row) => row.glueActiveTakeId) && !enabledBoundaries) {
    return { preflight: null, snapshot: [] };
  }

  const selectedTakeIds = new Set<string>();
  for (const row of visible) {
    if (row.glueActiveTakeId) selectedTakeIds.add(row.glueActiveTakeId);
  }
  for (const target of songsetBoundaries) {
    const config = settings?.[target];
    if (!config?.enabled) continue;
    if (config.takeId) selectedTakeIds.add(config.takeId);
    for (const takeId of Object.values(config.selections ?? {})) selectedTakeIds.add(takeId);
  }

  // Lock every selected take row before reading its checksum/length. Take
  // deletion waits on this lock until the snapshot transaction ends.
  const takeRows =
    selectedTakeIds.size > 0
      ? await tx
          .select()
          .from(glueTakes)
          .where(inArray(glueTakes.id, [...selectedTakeIds]))
          .for("share")
      : [];
  const takeBeatsById = new Map(
    takeRows.map((take) => [take.id, glueTakeBeatsAndChecksum(take).beats] as const)
  );

  // Validate each selected take at its own stored beats, not at a mutable
  // display default. A selection whose beats are stale still resolves against
  // the take's own beats for the frozen snapshot.
  const adjustedSettings: SongsetBoundarySettings | null | undefined = settings
    ? (Object.fromEntries(
        songsetBoundaries.map((target) => {
          const config = settings[target];
          if (!config?.takeId) return [target, config] as const;
          const beats = takeBeatsById.get(config.takeId);
          return [target, beats === undefined ? config : { ...config, beats }] as const;
        })
      ) as SongsetBoundarySettings)
    : settings;

  const items: GlueResolverItem[] = visible.map((row) => ({
    itemId: row.id,
    position: row.position,
    userId,
    boundarySettings: adjustedSettings,
    glueEnabled: row.glueEnabled,
    glueBeats:
      (row.glueActiveTakeId ? takeBeatsById.get(row.glueActiveTakeId) : undefined) ??
      normalizeGlueBeats(row.glueBeats),
    glueActiveTakeId: row.glueActiveTakeId,
    updatedAt: row.updatedAt.toISOString(),
    arrangementSteps: row.arrangementSteps,
    recording:
      row.contentHash === null
        ? null
        : {
            contentHash: row.contentHash,
            durationSeconds: row.durationSeconds,
            tempoBpm: row.tempoBpm,
            sections: parseRecordingSections(row.sections ?? null),
            beats: parseRecordingBeats(row.beats ?? null),
          },
  }));

  const takes = takeRows.map(takeRowFromDb);
  const resolverArgs = {
    items,
    takes,
    jobs: [],
    quota: buildGlueQuota({ fast: [], standard: [] }),
    cachedExcerptKeys: new Set<string>(),
    rejectedExcerptKeys: new Set<string>(),
  };
  const junctions = [
    ...resolveGlueJunctions(resolverArgs),
    ...(enabledBoundaries
      ? resolveSongsetBoundaries(resolverArgs, adjustedSettings).filter(
          (boundary) => boundary.eligible
        )
      : []),
  ];

  const identities: GlueRenderItemIdentity[] = visible.map((row) => ({
    id: row.id,
    position: row.position,
    title: row.title ?? null,
  }));
  const preflight = buildGlueRenderPreflight({ junctions, items: identities });
  if (preflight) return { preflight, snapshot: [] };

  const rowById = new Map(visible.map((row) => [row.id, row] as const));
  const resolvedTakeById = new Map(takes.map((take) => [take.id, take] as const));
  const snapshot: RenderGlueSnapshotEntry[] = [];
  const copiedKeys: string[] = [];
  let storageClient = storage;
  const storageClientOrEnv = (): RenderGlueSnapshotStorage =>
    (storageClient ??= createR2ClientFromEnv());

  const metadataMissing = (): SongsetRenderValidationError =>
    new SongsetRenderValidationError(
      "GLUE_SNAPSHOT_METADATA_MISSING",
      GLUE_SNAPSHOT_METADATA_MISSING_MESSAGE
    );

  try {
    for (const junction of junctions) {
      if (junction.toItemId === null) continue;
      const selectedTake = junction.selectedTake;
      if (selectedTake === null) continue;

      const take = resolvedTakeById.get(selectedTake.id);
      const fromRow = rowById.get(junction.fromItemId);
      const toRow = rowById.get(junction.toItemId);
      if (!take || !fromRow || !toRow) throw metadataMissing();

      const takeBeats = takeBeatsById.get(take.id);
      const audioSha256 = take.audioSha256;
      if (
        take.userId !== userId ||
        take.status !== "ready" ||
        (take.purgedAt ?? null) !== null ||
        take.r2Key === null ||
        take.seconds === null ||
        !(take.seconds > 0) ||
        audioSha256 === null ||
        takeBeats === undefined
      ) {
        throw metadataMissing();
      }

      // The resolver derived this selection from the take's own beats above;
      // the stored descriptor is the immutable identity the snapshot freezes.
      if (
        junction.descriptorKey === null ||
        junction.descriptorKey !== take.descriptorKey
      ) {
        throw metadataMissing();
      }

      let audioBytes = take.audioBytes ?? null;
      let sourceETag: string | null = null;
      if (audioBytes !== null) {
        if (!Number.isInteger(audioBytes) || audioBytes <= 0) {
          throw metadataMissing();
        }
      } else {
        // Legacy ready take: backfill the immutable byte length under the same
        // user/take locks before copying.
        let sourceHead: Awaited<ReturnType<RenderGlueSnapshotStorage["headObject"]>>;
        try {
          sourceHead = await storageClientOrEnv().headObject(take.r2Key);
        } catch {
          sourceHead = null;
        }
        const length = sourceHead?.contentLength ?? null;
        if (length === null || !Number.isInteger(length) || length <= 0) {
          throw metadataMissing();
        }
        sourceETag = sourceHead?.eTag ?? null;
        await tx
          .update(glueTakes)
          .set({ audioBytes: length })
          .where(and(eq(glueTakes.id, take.id), eq(glueTakes.userId, userId)));
        audioBytes = length;
      }

      const destinationKey = `renders/${renderJobId}/glue/${take.id}.wav`;
      // Track before the request so a timed-out copy that landed server-side is
      // still cleaned up best-effort.
      copiedKeys.push(destinationKey);
      await storageClientOrEnv().copyObject(take.r2Key, destinationKey);

      let destinationHead: Awaited<ReturnType<RenderGlueSnapshotStorage["headObject"]>>;
      try {
        destinationHead = await storageClientOrEnv().headObject(destinationKey);
      } catch {
        destinationHead = null;
      }
      if (
        destinationHead === null ||
        destinationHead.contentLength !== audioBytes
      ) {
        throw new Error(
          `Glue snapshot byte length mismatch for ${destinationKey}`
        );
      }
      const simpleETag = /^[0-9a-f]{32}$/i;
      const destinationETag = destinationHead.eTag ?? "";
      if (
        (destinationHead.checksumSha256 !== undefined &&
          destinationHead.checksumSha256 !== audioSha256.toLowerCase()) ||
        (sourceETag && simpleETag.test(sourceETag) &&
          simpleETag.test(destinationETag) && sourceETag !== destinationETag)
      ) {
        throw new Error("Glue snapshot checksum mismatch");
      }

      const edges = junctionCrossfades(fromRow.edgeCrossfades, junction.fromItemId);
      const boundary = junction.target && boundaryCrossfade(fromRow.edgeCrossfades, junction.target);
      snapshot.push({
        edge_treatment_version: 1,
        ...(junction.target !== "intro" ? { entrance_crossfade_ms: boundary || edges.entrance } : {}),
        ...(junction.target !== "outro" ? { exit_crossfade_ms: boundary || edges.exit } : {}),
        ...(junction.target ? { target: junction.target } : {}),
        from_item_id: junction.fromItemId,
        from_updated_at: fromRow.updatedAtPrecise,
        to_item_id: junction.toItemId,
        to_updated_at: toRow.updatedAtPrecise,
        take_id: take.id,
        descriptor_key: take.descriptorKey,
        r2_key: destinationKey,
        seconds: take.seconds,
        sha256: audioSha256,
        audio_bytes: audioBytes,
      });
    }
  } catch (error) {
    if (copiedKeys.length > 0) {
      try {
        await storageClientOrEnv().deleteObjects(copiedKeys);
      } catch (cleanupError) {
        console.error(
          `Failed to delete uncommitted Glue snapshot copies for ${renderJobId}:`,
          cleanupError
        );
      }
    }
    if (error instanceof SongsetRenderValidationError) throw error;
    logGlueEvent("glue.render.snapshot.copy.failed", {
      songsetId,
      userId,
      renderJobId,
    });
    throw new SongsetRenderValidationError(
      "GLUE_SNAPSHOT_COPY_FAILED",
      GLUE_SNAPSHOT_COPY_FAILED_MESSAGE
    );
  }

  if (!snapshot.length) return { preflight: null, snapshot };
  const lengths = visible[0]?.edgeCrossfades;
  const selectedJunctions = new Map(junctions.filter((junction) => !junction.target)
    .map((junction) => [junction.fromItemId, junction.selectedTake]));
  const durationSeconds = selectedDuration(
    visible.map((row) => {
      const take = selectedJunctions.get(row.id);
      return toArrangementInput({
        ...row,
        glueTakeId: take?.id ?? null,
        glueSeconds: take?.seconds ?? null,
        glueEdgeMs: junctionCrossfades(lengths, row.id),
      });
    }),
    junctions,
    lengths,
  );
  return { preflight: null, snapshot, durationSeconds };
}

/** Throw the blocking preflight payload (logs the stable event first). */
export function requireGlueRenderReady(
  songsetId: string,
  userId: number,
  preflight: GlueRenderPreflight | null,
  stage?: "create"
): void {
  if (preflight) rejectGlueRenderPreflight(songsetId, userId, preflight, stage);
}

/** Item columns every arrangement/duration computation reads. */
const arrangementItemColumns = {
  id: songsetItems.id,
  arrangementSteps: songsetItems.arrangementSteps,
  gapBeats: songsetItems.gapBeats,
  crossfadeEnabled: songsetItems.crossfadeEnabled,
  crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
  durationSeconds: recordings.durationSeconds,
  tempoBpm: recordings.tempoBpm,
  recordingSections: recordings.sections,
  recordingBeats: recordings.beats,
  recordingDeletedAt: recordings.deletedAt,
  glueEnabled: songsetItems.glueEnabled,
  glueActiveTakeId: songsetItems.glueActiveTakeId,
};

/**
 * Save (`arrangement`) or reset (`null`) one item's arrangement (spec §2.3).
 * NULL is always valid, even without analysis. Non-NULL data must match the
 * item's current analysis and the prospective whole-Songset laid-out timeline
 * total must stay within the duration limit. Both the item and the Songset
 * timestamps bump so `mapRenderStateFromSnapshot` reports "stale" after any
 * change.
 */
export async function updateSongArrangement(
  itemId: string,
  songsetId: string,
  userId: number,
  arrangement: SongArrangement | null
): Promise<SongsetItemDetail | null> {
  const applied = await mutationDb.transaction(async (tx) => {
    // Parent-row lock serializes arrangement saves per Songset: admission reads
    // the siblings' persisted state, so two unlocked saves could each pass the
    // limit against identical snapshots.
    const [ownedSongset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
      .for("update");

    if (!ownedSongset) return false;

    const [item] = await tx
      .select({ id: songsetItems.id })
      .from(songsetItems)
      .where(and(eq(songsetItems.id, itemId), eq(songsetItems.songsetId, songsetId)))
      .limit(1);

    if (!item) return false;

    let serialized: string | null = arrangement === null ? null : JSON.stringify(arrangement);

    const siblingRows = await tx
      .select(arrangementItemColumns)
      .from(songsetItems)
      .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
      .where(eq(songsetItems.songsetId, songsetId))
      .orderBy(asc(songsetItems.position));

    if (serialized !== null) {
      const row = siblingRows.find((sibling) => sibling.id === itemId);
      if (!row || row.recordingDeletedAt || row.durationSeconds == null) {
        throw new SongsetRenderValidationError("ARRANGEMENT_ANALYSIS_UNAVAILABLE");
      }
      const validated = validateSongArrangement(
        serialized,
        parseRecordingSections(row.recordingSections),
        parseRecordingBeats(row.recordingBeats),
        row.durationSeconds
      );
      if (!validated.ok) {
        throw analysisValidationError(validated.code);
      }
      if (validated.arrangement === null) {
        // Unreachable for a non-NULL input; never write the string "null".
        throw new SongsetRenderValidationError("ARRANGEMENT_INVALID");
      }
      // Canonical wire form (exact schema fields only).
      serialized = JSON.stringify(validated.arrangement);

      const prospectiveTotalSeconds = getSongsetDurationSeconds(
        siblingRows
          .filter((sibling) => !sibling.recordingDeletedAt)
          .map((sibling) =>
            toArrangementInput({
              arrangementSteps: sibling.id === itemId ? serialized : sibling.arrangementSteps,
              gapBeats: sibling.gapBeats,
              crossfadeEnabled: sibling.crossfadeEnabled,
              crossfadeDurationSeconds: sibling.crossfadeDurationSeconds,
              tempoBpm: sibling.tempoBpm,
              durationSeconds: sibling.durationSeconds,
            })
          )
      );
      if (
        prospectiveTotalSeconds != null &&
        prospectiveTotalSeconds > SONGSET_MAX_DURATION_SECONDS
      ) {
        throw new SongsetRenderValidationError(
          "SONGSET_TOO_LONG",
          `Songset exceeds maximum duration of ${Math.floor(SONGSET_MAX_DURATION_SECONDS / 60)} minutes`
        );
      }
    }

    const now = new Date();
    await tx
      .update(songsetItems)
      .set({ arrangementSteps: serialized, updatedAt: now })
      .where(eq(songsetItems.id, itemId));
    await tx.update(songsets).set({ updatedAt: now }).where(eq(songsets.id, songsetId));

    return true;
  });

  if (!applied) return null;

  const updated = await db.query.songsetItems.findFirst({
    where: eq(songsetItems.id, itemId),
    with: {
      song: true,
      recording: {
        with: {
          lyricMarks: {
            columns: { id: true },
            where: eq(lyricMarks.userId, userId),
          },
        },
      },
    },
  });

  if (!updated) return null;

  const glue = requireJunction(
    new Map(
      (await loadResolvedGlueJunctions(songsetId, userId)).map(
        (junction) => [junction.fromItemId, junction] as const
      )
    ),
    itemId
  );

  return mapRelationalSongsetItem(updated, glue);
}

export interface SongsetRenderMetrics {
  /** Owned, visible items in play order. */
  items: { id: string }[];
  songCount: number;
  /**
   * Last item's end on the laid-out timeline; unknown durations contribute 0;
   * null when all relevant sources are unknown.
   */
  songsetDurationSeconds: number | null;
  arrangedOpening?: boolean;
  openingSilenceSeconds?: number;
}

function openingTiming(
  first: { arrangementSteps: string | null; tempoBpm: number | null } | undefined,
  boundaries: readonly ResolvedSongsetBoundary[]
): { arrangedOpening?: boolean; openingSilenceSeconds?: number } {
  const hasIntro = boundaries.some((boundary) => boundary.target === "intro" && boundary.selectedTake);
  if (!first?.arrangementSteps || (!hasIntro && process.env.SOW_SONGSET_BOUNDARIES_ENABLED !== "1")) {
    return {};
  }
  return {
    arrangedOpening: true,
    openingSilenceSeconds: hasIntro ? 0 : 240 / (first.tempoBpm && first.tempoBpm > 0 ? first.tempoBpm : 70),
  };
}

/**
 * Shared render admission read (spec §2.7): owner-scoped visible items plus
 * the arranged selected-audio duration, with full analysis validation for
 * every non-NULL arrangement. Throws typed errors the render entry points map
 * to 409 (analysis) / 400 (over-limit is compared by the caller).
 */
export async function getSongsetRenderMetrics(
  songsetId: string,
  userId: number
): Promise<SongsetRenderMetrics> {
  const songset = await db.query.songsets.findFirst({
    where: and(eq(songsets.id, songsetId), eq(songsets.userId, userId)),
  });

  if (!songset) {
    throw new SongsetRenderValidationError(
      "SONGSET_NOT_FOUND",
      "Songset not found or access denied"
    );
  }

  const rows = await db
    .select(arrangementItemColumns)
    .from(songsetItems)
    .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
    .where(eq(songsetItems.songsetId, songsetId))
    .orderBy(asc(songsetItems.position));

  const items = rows.filter((row) => !row.recordingDeletedAt);

  for (const row of items) {
    if (row.arrangementSteps == null) continue;
    if (row.durationSeconds == null) {
      throw new SongsetRenderValidationError("ARRANGEMENT_ANALYSIS_UNAVAILABLE");
    }
    const validated = validateSongArrangement(
      row.arrangementSteps,
      parseRecordingSections(row.recordingSections),
      parseRecordingBeats(row.recordingBeats),
      row.durationSeconds
    );
    if (!validated.ok) {
      throw analysisValidationError(validated.code);
    }
  }

  const glueJunctions = items.some((row) => row.glueActiveTakeId)
    ? await loadResolvedGlueJunctions(songsetId, userId)
    : [];
  const boundaries = hasEnabledBoundary(songset.boundarySettings)
    ? await loadSongsetBoundaries(songsetId, userId, songset.boundarySettings)
    : [];
  const renderTransitions = [...glueJunctions, ...boundaries.filter((boundary) => boundary.eligible)];
  if (renderTransitions.some(glueSelectionNeedsAttention)) {
    requireGlueRenderReady(
      songsetId,
      userId,
      buildGlueRenderPreflight({
        junctions: renderTransitions,
        items: await loadGlueRenderItemIdentities(songsetId),
      })
    );
  }
  const glueByItemId = new Map(
    glueJunctions.map((junction) => [junction.fromItemId, junction] as const)
  );

  return {
    items: items.map((row) => ({ id: row.id })),
    songCount: items.length,
    ...openingTiming(items[0], boundaries),
    songsetDurationSeconds: selectedDuration(
      items.map((row) => {
        const glue = glueByItemId.get(row.id);
        return toArrangementInput({
          ...row,
          glueTakeId: glue?.selectedTake?.id ?? null,
          glueSeconds: glue?.selectedTake?.seconds ?? null,
          glueEdgeMs: junctionCrossfades(songset.edgeCrossfades, row.id),
        });
      }),
      boundaries,
      songset.edgeCrossfades,
    ),
  };
}

export async function duplicateSongset(
  sourceId: string,
  userId: number,
  newName: string,
  newDescription: string | null
): Promise<SongsetDetail | null> {
  const source = await getSongset(sourceId, userId);
  if (!source) return null;

  const newId = nanoid();
  await db
    .insert(songsets)
    .values({
      id: newId, userId, name: newName, description: newDescription,
    })
    .returning();

  if (source.items.length > 0) {
    const itemsToInsert = source.items.map((item) => ({
      id: nanoid(),
      songsetId: newId,
      songId: item.songId,
      recordingHashPrefix: item.recordingHashPrefix,
      position: item.position,
      gapBeats: item.gapBeats,
      crossfadeEnabled: item.crossfadeEnabled,
      crossfadeDurationSeconds: item.crossfadeDurationSeconds,
      keyShiftSemitones: item.keyShiftSemitones,
      tempoRatio: item.tempoRatio,
      // Verbatim, even malformed: duplication must not drop or rewrite it.
      arrangementSteps: item.arrangementSteps,
      glueEnabled: false,
      glueBeats: item.glueBeats,
      glueActiveTakeId: null,
    }));

    await db.insert(songsetItems).values(itemsToInsert);
  }

  const duplicated = await getSongset(newId, userId);
  return duplicated;
}
