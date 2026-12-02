import type { EdgeCrossfades } from "@/lib/glue/edge-crossfade";
import {
  pgTable,
  text,
  integer,
  serial,
  real,
  boolean,
  bigint,
  doublePrecision,
  timestamp,
  uuid,
  index,
  unique,
  uniqueIndex,
  primaryKey,
  vector,
  customType,
  jsonb,
  check,
} from "drizzle-orm/pg-core";
import { relations } from "drizzle-orm";
import { sql } from "drizzle-orm";
import type { GlueTarget, SongsetBoundarySettings } from "@/lib/glue/boundary-types";

const tsvector = customType<{ data: string; driverData: string }>({
  dataType() {
    return "tsvector";
  },
  toDriver(value: string) {
    return value;
  },
  fromDriver(value: string) {
    return value;
  },
});

// ---------------------------------------------------------------------------
// Catalog tables (managed by admin CLI, read-only from delivery/webapp)
// ---------------------------------------------------------------------------

export const songs = pgTable(
  "songs",
  {
    id: text("id").primaryKey(),
    title: text("title").notNull(),
    titlePinyin: text("title_pinyin"),
    composer: text("composer"),
    lyricist: text("lyricist"),
    albumName: text("album_name"),
    albumSeries: text("album_series"),
    musicalKey: text("musical_key"),
    musicalKeyRoot: text("musical_key_root"),
    musicalKeyMode: text("musical_key_mode"),
    musicalKeyStartRoot: text("musical_key_start_root"),
    musicalKeyEndRoot: text("musical_key_end_root"),
    musicalKeyStartPitchClass: integer("musical_key_start_pitch_class"),
    musicalKeyEndPitchClass: integer("musical_key_end_pitch_class"),
    musicalKeyParseStatus: text("musical_key_parse_status"),
    lyricsRaw: text("lyrics_raw"),
    lyricsLines: text("lyrics_lines"),
    sections: text("sections"),
    sourceUrl: text("source_url").notNull(),
    tableRowNumber: integer("table_row_number"),
    scrapedAt: text("scraped_at").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow(),
    deletedAt: timestamp("deleted_at", { withTimezone: true }),
    searchVector: tsvector("search_vector").generatedAlwaysAs(
      sql`setweight(to_tsvector('simple', coalesce("title", '')), 'A') ||
          setweight(to_tsvector('simple', coalesce("title_pinyin", '')), 'A') ||
          setweight(to_tsvector('simple', coalesce("composer", '')), 'B') ||
          setweight(to_tsvector('simple', coalesce("lyricist", '')), 'B') ||
          setweight(to_tsvector('simple', coalesce("album_name", '')), 'B')`
    ),
  },
  (t) => [index("idx_songs_search_vector").using("gin", t.searchVector)]
);

export const recordings = pgTable("recordings", {
  contentHash: text("content_hash").primaryKey(),
  hashPrefix: text("hash_prefix").notNull().unique(),
  songId: text("song_id").references(() => songs.id),
  originalFilename: text("original_filename").notNull(),
  fileSizeBytes: integer("file_size_bytes").notNull(),
  importedAt: text("imported_at").notNull(),

  r2AudioUrl: text("r2_audio_url"),
  r2StemsUrl: text("r2_stems_url"),
  r2LrcUrl: text("r2_lrc_url"),

  durationSeconds: real("duration_seconds"),
  tempoBpm: real("tempo_bpm"),
  musicalKey: text("musical_key"),
  musicalMode: text("musical_mode"),
  keyConfidence: real("key_confidence"),
  keyAlgorithmVersion: text("key_algorithm_version"),
  keyScoreMargin: real("key_score_margin"),
  keyWindowAgreement: real("key_window_agreement"),
  keyCandidates: text("key_candidates"),
  keyDetectedAt: timestamp("key_detected_at", { withTimezone: true }),
  loudnessDb: real("loudness_db"),
  beats: text("beats"),
  downbeats: text("downbeats"),
  sections: text("sections"),
  embeddingsShape: text("embeddings_shape"),

  analysisStatus: text("analysis_status").default("pending"),
  analysisJobId: text("analysis_job_id"),
  lrcStatus: text("lrc_status").default("pending"),
  lrcJobId: text("lrc_job_id"),

  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow(),

  youtubeUrl: text("youtube_url"),
  visibilityStatus: text("visibility_status"),
  downloadStatus: text("download_status").default("pending"),
  deletedAt: timestamp("deleted_at", { withTimezone: true }),
  theme: text("theme"),
  vocalPosture: text("vocal_posture"),
}, (t) => [
  index("idx_recordings_song_visibility_deleted").on(t.songId, t.visibilityStatus, t.deletedAt),
]);

// ---------------------------------------------------------------------------
// Better Auth tables (camelCase SQL column names to match Better Auth schema)
// useNumberId: true → BIGINT GENERATED ALWAYS AS IDENTITY
// ---------------------------------------------------------------------------

export const users = pgTable("user", {
  id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  name: text("name").notNull(),
  email: text("email").notNull().unique(),
  emailVerified: boolean("emailVerified").notNull().default(false),
  image: text("image"),
  createdAt: timestamp("createdAt", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updatedAt", { withTimezone: true }).notNull().defaultNow(),
});

export const accounts = pgTable(
  "account",
  {
    id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
    userId: bigint("userId", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    accountId: text("accountId").notNull(),
    providerId: text("providerId").notNull(),
    accessToken: text("accessToken"),
    refreshToken: text("refreshToken"),
    idToken: text("idToken"),
    accessTokenExpiresAt: timestamp("accessTokenExpiresAt", { withTimezone: true }),
    refreshTokenExpiresAt: timestamp("refreshTokenExpiresAt", { withTimezone: true }),
    scope: text("scope"),
    password: text("password"),
    createdAt: timestamp("createdAt", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updatedAt", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.providerId, t.accountId)]
);

export const sessions = pgTable("session", {
  id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  userId: bigint("userId", { mode: "number" })
    .notNull()
    .references(() => users.id, { onDelete: "cascade" }),
  token: text("token").notNull().unique(),
  expiresAt: timestamp("expiresAt", { withTimezone: true }).notNull(),
  ipAddress: text("ipAddress"),
  userAgent: text("userAgent"),
  createdAt: timestamp("createdAt", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updatedAt", { withTimezone: true }).notNull().defaultNow(),
});

export const verifications = pgTable("verification", {
  id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  identifier: text("identifier").notNull(),
  value: text("value").notNull(),
  expiresAt: timestamp("expiresAt", { withTimezone: true }).notNull(),
  createdAt: timestamp("createdAt", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updatedAt", { withTimezone: true }).notNull().defaultNow(),
});

// ---------------------------------------------------------------------------
// App tables: songsets and songset_items
// ---------------------------------------------------------------------------

export const songsets = pgTable("songsets", {
  id: text("id").primaryKey(),
  userId: bigint("user_id", { mode: "number" })
    .notNull()
    .references(() => users.id, { onDelete: "cascade" }),
  name: text("name").notNull(),
  description: text("description"),
  boundarySettings: jsonb("boundary_settings").$type<SongsetBoundarySettings>().default({}).notNull(),
  edgeCrossfades: jsonb("edge_crossfades").$type<EdgeCrossfades>().default({}).notNull(),
  boundaryUpdatedAt: timestamp("boundary_updated_at", { withTimezone: true }),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),

  // Render tracking
  latestRenderJobId: text("latest_render_job_id"),
  lastFailedRenderJobId: text("last_failed_render_job_id"),
  lastCompletedRenderJobId: text("last_completed_render_job_id"),
}, (t) => [
  index("idx_songsets_user_updated").on(t.userId, t.updatedAt),
]);

export const songsetItems = pgTable("songset_items", {
  id: text("id").primaryKey(),
  songsetId: text("songset_id")
    .notNull()
    .references(() => songsets.id, { onDelete: "cascade" }),
  songId: text("song_id").notNull(),
  recordingHashPrefix: text("recording_hash_prefix"),
  position: integer("position").notNull(),

  // Transition parameters (null values apply to first song)
  gapBeats: real("gap_beats").default(2.0),
  crossfadeEnabled: integer("crossfade_enabled").default(0),
  crossfadeDurationSeconds: real("crossfade_duration_seconds"),
  keyShiftSemitones: integer("key_shift_semitones").default(0),
  tempoRatio: real("tempo_ratio").default(1.0),

  // Persisted SongArrangement JSON (spec §2.2); NULL means the original full
  // Recording. #282's parseSongArrangement distinguishes NULL from malformed
  // JSON, which is kept verbatim for diagnostics and duplication.
  arrangementSteps: text("arrangement_steps"),

  // Glue (AI transition) settings for this item's outgoing Junction.
  // glueActiveTakeId alone never proves readiness: the take must still be a
  // ready, owner-matching take whose stored descriptor equals the freshly
  // derived one (see resolve.ts).
  glueEnabled: boolean("glue_enabled").notNull().default(false),
  glueBeats: integer("glue_beats").notNull().default(4),
  glueActiveTakeId: uuid("glue_active_take_id").references(() => glueTakes.id, {
    onDelete: "set null",
  }),

  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),
}, (t) => [
  index("idx_songset_items_songset_position").on(t.songsetId, t.position),
  index("idx_songset_items_songset_updated").on(t.songsetId, t.updatedAt),
  index("idx_songset_items_recording_hash_prefix").on(t.recordingHashPrefix),
  index("idx_songset_items_song_id").on(t.songId),
]);

// ---------------------------------------------------------------------------
// New delivery/webapp table: render_jobs
// ---------------------------------------------------------------------------

export const renderJobs = pgTable("render_jobs", {
  id: text("id").primaryKey(),
  songsetId: text("songset_id")
    .notNull()
    .references(() => songsets.id, { onDelete: "cascade" }),
  userId: bigint("user_id", { mode: "number" })
    .notNull()
    .references(() => users.id, { onDelete: "cascade" }),

  // Status tracking
  status: text("status").notNull().default("queued"),
  phase: text("phase"),
  phaseIndex: integer("phase_index"),
  totalPhases: integer("total_phases"),
  /** @deprecated No longer written by pipeline. Retained for historical data only. */
  percentComplete: real("percent_complete").default(0),
  /** @deprecated No longer written by pipeline. Retained for historical data only. */
  estimatedSecondsLeft: real("estimated_seconds_left"),
  elapsedSeconds: real("elapsed_seconds"),
  errorMessage: text("error_message"),
  estimatedTotalSeconds: real("estimated_total_seconds"),
  totalDurationSeconds: real("total_duration_seconds"),
  startedAt: timestamp("started_at", { withTimezone: true }),

  // Render options
  template: text("template").notNull().default("midnight"),
  resolution: text("resolution").notNull().default("720p"),
  audioEnabled: boolean("audio_enabled").notNull().default(true),
  videoEnabled: boolean("video_enabled").notNull().default(true),

  // Font and title card options (plan-specified columns)
  fontSizePreset: text("font_size_preset").notNull().default("M"),
  fontFamily: text("font_family").notNull().default("noto_serif_tc"),
  includeTitleCard: boolean("include_title_card").notNull().default(false),
  firstLyricsHold: boolean("first_lyrics_hold").notNull().default(false),
  titleCardDurationSeconds: real("title_card_duration_seconds").default(10),
  titleCardLines: text("title_card_lines"),

  // Snapshot columns (populated at render creation time)
  songCount: integer("song_count"),
  songsetDurationSeconds: integer("songset_duration_seconds"),

  // Immutable Glue snapshot pinned at render creation (JSON array). Later take
  // selection must not change an in-progress render's bytes.
  glueTransitions: text("glue_transitions"),

  // Output R2 keys (set when render completes)
  mp3R2Key: text("mp3_r2_key"),
  mp4R2Key: text("mp4_r2_key"),
  chaptersR2Key: text("chapters_r2_key"),

  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow(),
  completedAt: timestamp("completed_at", { withTimezone: true }),
}, (t) => [
  index("idx_render_jobs_songset_created").on(t.songsetId, t.createdAt),
  index("idx_render_jobs_status_updated").on(t.status, t.updatedAt),
]);

// ---------------------------------------------------------------------------
// Glue (AI transition) tables — ADR-0014 / spec §2.1
//
// Primary keys are app-supplied UUIDs (crypto.randomUUID()); there is no
// gen_random_uuid() default. Reads use explicit db.select() joins, so these
// tables deliberately have no Drizzle relations() entries.
// ---------------------------------------------------------------------------

export const glueTakes = pgTable(
  "glue_takes",
  {
    id: uuid("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    descriptorKey: text("descriptor_key").notNull(),
    descriptorJson: text("descriptor_json").notNull(),
    ordinal: integer("ordinal").notNull(),
    seed: bigint("seed", { mode: "number" }).notNull(),
    status: text("status").notNull(),
    r2Key: text("r2_key"),
    seconds: doublePrecision("seconds"),
    rawResponseR2Key: text("raw_response_r2_key"),
    rawResponseSha256: text("raw_response_sha256"),
    rawResponseBytes: bigint("raw_response_bytes", { mode: "number" }),
    metricsJson: text("metrics_json").notNull().default("{}"),
    reasonsJson: text("reasons_json").notNull().default("[]"),
    errorCode: text("error_code"),
    /** Tombstone marker: ready take audio was permanently deleted. */
    purgedAt: timestamp("purged_at", { withTimezone: true }),
    /** Staged WAV byte length persisted when the take becomes ready. */
    audioBytes: bigint("audio_bytes", { mode: "number" }),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (t) => [
    unique().on(t.userId, t.descriptorKey, t.ordinal),
    index("idx_glue_takes_user_descriptor_status_created").on(
      t.userId,
      t.descriptorKey,
      t.status,
      t.createdAt.desc()
    ),
  ]
);

export const glueStandardAdmission = pgTable("glue_standard_admission", {
  id: integer("id").primaryKey().default(1),
  closed: boolean("closed").notNull().default(false),
  verified: jsonb("verified"),
  pendingReleaseId: bigint("pending_release_id", { mode: "number" }),
}, (t) => [check("glue_standard_admission_singleton", sql`${t.id} = 1`)]);

export const glueStandardReleases = pgTable("glue_standard_releases", {
  id: bigint("id", { mode: "number" }).primaryKey().generatedAlwaysAsIdentity(),
  fingerprint: text("fingerprint").notNull(),
  candidate: jsonb("candidate").notNull(),
  previous: jsonb("previous").notNull(),
  status: text("status").notNull(),
  intents: jsonb("intents").notNull().default(sql`'[]'::jsonb`),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  finishedAt: timestamp("finished_at", { withTimezone: true }),
}, (t) => [
  index("idx_glue_standard_releases_fingerprint").on(t.fingerprint, t.status),
  check("glue_standard_releases_status_check",
    sql`${t.status} IN ('staging', 'draining', 'promoting', 'recovering', 'verified', 'failed', 'deferred')`),
]);

export const glueJobs = pgTable(
  "glue_jobs",
  {
    id: uuid("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    songsetId: text("songset_id")
      .notNull()
      .references(() => songsets.id, { onDelete: "cascade" }),
    fromItemId: text("from_item_id")
      .references(() => songsetItems.id, { onDelete: "cascade" }),
    toItemId: text("to_item_id")
      .references(() => songsetItems.id, { onDelete: "cascade" }),
    target: text("target").$type<GlueTarget>().notNull().default("junction"),
    boundaryItemId: text("boundary_item_id").references(() => songsetItems.id, {
      onDelete: "set null",
    }),
    boundaryRevision: text("boundary_revision"),
    clientRequestId: uuid("client_request_id").notNull(),
    mode: text("mode").notNull().default("standard"),
    versionNumber: integer("version_number").notNull(),
    descriptorKey: text("descriptor_key").notNull(),
    descriptorJson: text("descriptor_json").notNull(),
    expectedFromUpdatedAt: timestamp("expected_from_updated_at", {
      withTimezone: true,
    }).notNull(),
    expectedToUpdatedAt: timestamp("expected_to_updated_at", {
      withTimezone: true,
    }).notNull(),
    phase: text("phase").notNull(),
    active: boolean("active").notNull(),
    dispatchState: text("dispatch_state").notNull(),
    dispatchAttempt: integer("dispatch_attempt").notNull().default(0),
    attemptId: uuid("attempt_id").notNull(),
    pendingTakeId: uuid("pending_take_id").unique(),
    takeOrdinal: integer("take_ordinal").notNull(),
    seed: bigint("seed", { mode: "number" }).notNull(),
    paidReservationId: uuid("paid_reservation_id"),
    paidReservationState: text("paid_reservation_state"),
    providerContacted: boolean("provider_contacted").notNull().default(false),
    providerPhase: text("provider_phase"),
    providerStatus: integer("provider_status"),
    providerContextJson: jsonb("provider_context_json"),
    retryKind: text("retry_kind"),
    resultingTakeId: uuid("resulting_take_id").references(() => glueTakes.id, {
      onDelete: "set null",
    }),
    activeTakeId: uuid("active_take_id").references(() => glueTakes.id, {
      onDelete: "set null",
    }),
    rawResponseR2Key: text("raw_response_r2_key"),
    rawResponseSha256: text("raw_response_sha256"),
    rawResponseBytes: bigint("raw_response_bytes", { mode: "number" }),
    errorCode: text("error_code"),
    errorDetail: text("error_detail"),
    heartbeatAt: timestamp("heartbeat_at", { withTimezone: true }),
    nextPollAt: timestamp("next_poll_at", { withTimezone: true }),
    dismissedAt: timestamp("dismissed_at", { withTimezone: true }),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
    startedAt: timestamp("started_at", { withTimezone: true }),
    updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),
    finishedAt: timestamp("finished_at", { withTimezone: true }),
  },
  (t) => [
    check("glue_jobs_target_items_check", sql`
      (${t.target} = 'junction' AND ${t.fromItemId} IS NOT NULL AND ${t.toItemId} IS NOT NULL AND ${t.boundaryItemId} IS NULL)
      OR (${t.target} IN ('intro', 'outro') AND ${t.fromItemId} IS NULL AND ${t.toItemId} IS NULL)
    `),
    check("glue_jobs_mode_check", sql`${t.mode} IN ('fast', 'standard')`),
    check("glue_jobs_version_number_check", sql`${t.versionNumber} >= 1`),
    check("glue_jobs_dismissed_check", sql`${t.dismissedAt} IS NULL OR ${t.active} = false`),
    unique().on(t.userId, t.clientRequestId),
    uniqueIndex("uq_glue_jobs_version").on(
      t.songsetId,
      t.target,
      sql`coalesce(${t.fromItemId}, '')`,
      t.versionNumber
    ),
    index("idx_glue_jobs_user_active_created").on(t.userId, t.active, t.createdAt.desc()),
    index("idx_glue_jobs_phase_heartbeat").on(t.phase, t.heartbeatAt),
    index("idx_glue_jobs_poll_due")
      .on(t.nextPollAt)
      .where(sql`${t.active}`),
    index("idx_glue_jobs_songset_from_created").on(
      t.songsetId,
      t.fromItemId,
      t.createdAt.desc()
    ),
  ]
);

export const gluePaidAttempts = pgTable(
  "glue_paid_attempts",
  {
    id: uuid("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    // The rolling quota still counts consumed attempts after their job is deleted.
    glueJobId: uuid("glue_job_id")
      .unique()
      .references(() => glueJobs.id, { onDelete: "set null" }),
    mode: text("mode").notNull().default("standard"),
    state: text("state").notNull(),
    consumedAt: timestamp("consumed_at", { withTimezone: true }),
    releasedAt: timestamp("released_at", { withTimezone: true }),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (t) => [
    check("glue_paid_attempts_mode_check", sql`${t.mode} IN ('fast', 'standard')`),
    index("idx_glue_paid_attempts_user_created").on(t.userId, t.createdAt.desc()),
    index("idx_glue_paid_attempts_user_mode_window").on(
      t.userId,
      t.mode,
      t.state,
      t.createdAt.desc(),
      t.consumedAt.desc()
    ),
  ]
);

export const glueExcerpts = pgTable(
  "glue_excerpts",
  {
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    logicalKey: text("logical_key").notNull(),
    version: integer("version").notNull().default(2),
    side: text("side").notNull(),
    seconds: doublePrecision("seconds").notNull(),
    contentHash: text("content_hash").notNull(),
    canonicalStepsJson: text("canonical_steps_json"),
    audioSha256: text("audio_sha256"),
    elevenlabsSongId: text("elevenlabs_song_id"),
    phase: text("phase").notNull(),
    rejectionCode: text("rejection_code"),
    safeFailureDetail: text("safe_failure_detail"),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (t) => [primaryKey({ columns: [t.userId, t.logicalKey] })]
);


export const glueNotifications = pgTable(
  "glue_notifications",
  {
    id: uuid("id").primaryKey(),
    jobId: uuid("job_id")
      .notNull()
      .unique()
      .references(() => glueJobs.id, { onDelete: "cascade" }),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    songsetId: text("songset_id")
      .notNull()
      .references(() => songsets.id, { onDelete: "cascade" }),
    kind: text("kind").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (t) => [
    check("glue_notifications_kind_check", sql`${t.kind} IN ('ready', 'failed')`),
    index("idx_glue_notifications_user_created").on(t.userId, t.createdAt.desc()),
  ]
);


// ---------------------------------------------------------------------------
// New delivery/webapp table: song_embedding (pgvector for semantic search)
// Keyed by song_id per spec v4; embedding content is title+composer+lyrics_raw
// ---------------------------------------------------------------------------

export const songEmbeddings = pgTable(
  "song_embedding",
  {
    songId: text("song_id")
      .primaryKey()
      .references(() => songs.id, { onDelete: "cascade" }),
    embedding: vector("embedding", { dimensions: 1536 }).notNull(),
    modelVersion: text("model_version")
      .notNull()
      .default("text-embedding-3-small"),
    contentHash: text("content_hash").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow(),
  },
  (t) => [
    index("idx_song_embedding_cosine").on(
      sql`${t.embedding} vector_cosine_ops`
    ),
  ]
);

// ---------------------------------------------------------------------------
// New delivery/webapp table: song_line_embedding (pgvector for snippet matching)
// Pre-computed during batch pipeline; eliminates query-time OpenAI call
// ---------------------------------------------------------------------------

export const songLineEmbeddings = pgTable(
  "song_line_embedding",
  {
    id: serial("id").primaryKey(),
    songId: text("song_id")
      .notNull()
      .references(() => songs.id, { onDelete: "cascade" }),
    lineIndex: integer("line_index").notNull(),
    lineText: text("line_text").notNull(),
    embedding: vector("embedding", { dimensions: 1536 }).notNull(),
    modelVersion: text("model_version")
      .notNull()
      .default("text-embedding-3-small"),
  },
  (t) => [
    index("idx_song_line_embedding_song").on(t.songId),
    index("idx_song_line_embedding_cosine").on(
      sql`${t.embedding} vector_cosine_ops`
    ),
  ]
);

// ---------------------------------------------------------------------------
// theme_anchors table (managed by admin CLI's `sow-admin theme-anchors sync`)
// Declared here so drizzle-kit push does not propose dropping it.
// The HNSW cosine index is created by hand-written SQL migration
// (0018_theme_anchors.sql). Drizzle-kit cannot express vector similarity
// indexes (HNSW/IVFFlat) — do not add `index().on()` here; it will be
// mis-generated as `USING btree (... vector_cosine_ops)` which is invalid.
// ---------------------------------------------------------------------------

export const themeAnchors = pgTable(
  "theme_anchors",
  {
    theme: text("theme").primaryKey(),
    embedding: vector("embedding", { dimensions: 1536 }).notNull(),
    modelVersion: text("model_version")
      .notNull()
      .default("text-embedding-3-small"),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow(),
  }
  // no indexes — managed by 0018_theme_anchors.sql
);

// ---------------------------------------------------------------------------
// Per-user data tables (matching existing Python schema table names)
// ---------------------------------------------------------------------------

export const userSettings = pgTable("user_settings", {
  userId: bigint("user_id", { mode: "number" })
    .primaryKey()
    .references(() => users.id, { onDelete: "cascade" }),
  offlineAutoCache: boolean("offline_auto_cache").notNull().default(true),
  defaultGapBeats: real("default_gap_beats").notNull().default(2.0),
  defaultVideoTemplate: text("default_video_template").notNull().default("midnight"),
  defaultResolution: text("default_resolution").notNull().default("720p"),
  lyricsLoopWindowSeconds: real("lyrics_loop_window_seconds").notNull().default(3.0),
  defaultFontSizePreset: text("default_font_size_preset").notNull().default("M"),
  defaultFontFamily: text("default_font_family").notNull().default("noto_serif_tc"),
  defaultKeyShiftSemitones: integer("default_key_shift_semitones").notNull().default(0),
  timingReviewFont: text("timing_review_font").notNull().default("sans"),
  // Per-user UI display language (ADR 0004): "en" or "zh-Hant".
  locale: text("locale").notNull().default("en"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

// user_favorites: per-user favorite songs (table: user_favorite_songs)
// Favorites are durable account data (cross-device). The Completion gate (heard
// ≥90% (COMPLETION_THRESHOLD)) is client-side soft per ADR-0002, so only the favorite flag lives here.
export const userFavorites = pgTable(
  "user_favorite_songs",
  {
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    songId: text("song_id")
      .notNull()
      .references(() => songs.id, { onDelete: "cascade" }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique("uq_user_favorite_songs_user_song").on(t.userId, t.songId)]
);

// user_lrc_overrides: per-user LRC text overrides (table: user_lrc_override)
export const userLrcOverrides = pgTable(
  "user_lrc_override",
  {
    id: text("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    recordingContentHash: text("recording_content_hash")
      .notNull()
      .references(() => recordings.contentHash, { onDelete: "cascade" }),
    lrcContent: text("lrc_content").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.userId, t.recordingContentHash)]
);

// lyric_marks: per-user problem line markers (table: lyric_mark)
export const lyricMarks = pgTable(
  "lyric_mark",
  {
    id: text("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    recordingContentHash: text("recording_content_hash")
      .notNull()
      .references(() => recordings.contentHash, { onDelete: "cascade" }),
    timestampSeconds: doublePrecision("timestamp_seconds").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique().on(t.userId, t.recordingContentHash, t.timestampSeconds)]
);

// lyrics_feedback: per-user Lyrics Feedback on a Recording (issue #194).
// Advisory signal for admins curating canonical Lyrics (ADR 0007). An admin
// action sets resolved_at; a resolved row is hidden from the reporting user's
// GET, and a fresh user submission clears it (reopening the row for triage).
// One row per user per Recording; re-submitting the same rating retracts,
// switching overwrites. `note` is optional free-text detail, only meaningful
// for sad rows.
export const lyricsFeedback = pgTable(
  "lyrics_feedback",
  {
    id: text("id").primaryKey(),
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    recordingContentHash: text("recording_content_hash")
      .notNull()
      .references(() => recordings.contentHash, { onDelete: "cascade" }),
    rating: text("rating").notNull(),
    reason: text("reason"),
    note: text("note"),
    resolvedAt: timestamp("resolved_at", { withTimezone: true }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [
    unique().on(t.userId, t.recordingContentHash),
    index("idx_lyrics_feedback_recording_resolved").on(
      t.recordingContentHash,
      t.resolvedAt
    ),
  ]
);

// lyrics_review_sets: named, curated batches of Songs for the admin Lyrics
// Review queue (distinct from the user-facing worship `songsets`). Membership
// is curated by the admin CLI; the webapp only reads sets to offer an explicit
// picker in front of the fixed review cascade.
export const lyricsReviewSets = pgTable("lyrics_review_sets", {
  id: text("id").primaryKey(),
  name: text("name").notNull().unique(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const lyricsReviewSetSongs = pgTable(
  "lyrics_review_set_songs",
  {
    setId: text("set_id")
      .notNull()
      .references(() => lyricsReviewSets.id, { onDelete: "cascade" }),
    songId: text("song_id")
      .notNull()
      .references(() => songs.id, { onDelete: "cascade" }),
    addedAt: timestamp("added_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [
    primaryKey({ columns: [t.setId, t.songId] }),
    index("idx_lyrics_review_set_songs_song").on(t.songId),
  ]
);

// songset_shares: share tokens for songsets (table: songset_share)
export const songsetShares = pgTable("songset_share", {
  token: text("token").primaryKey(),
  songsetId: text("songset_id")
    .notNull()
    .references(() => songsets.id, { onDelete: "cascade" }),
  renderJobId: text("render_job_id"),
  createdByUserId: bigint("created_by_user_id", { mode: "number" })
    .notNull()
    .references(() => users.id, { onDelete: "cascade" }),
  allowDownload: boolean("allow_download").notNull().default(false),
  expiresAt: timestamp("expires_at", { withTimezone: true }),
  revokedAt: timestamp("revoked_at", { withTimezone: true }),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

// ---------------------------------------------------------------------------
// Client error telemetry (best-effort, anonymized). Rows are appended by the
// /api/log-client-error endpoint from Cast/Presentation transport failures.
// PII is redacted before persistence (hashed IP, no user IDs, signed URLs
// reduced to host+path+expiry age).
// ---------------------------------------------------------------------------

export const clientErrorLog = pgTable(
  "client_error_log",
  {
    id: serial("id").primaryKey(),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
    // Salted SHA-256 hash of the client IP; never the raw IP. The salt rotates
    // daily so the same IP hashes differently across days (limits linkage).
    ipHash: text("ip_hash").notNull(),
    message: text("message").notNull(),
    // Discriminator for routing/queries: which transport stage failed.
    kind: text("kind").notNull(),
    // Redacted, structured metadata as a JSON blob (browser, platform,
    // castAppIdMode, transportKind, mediaSourceKind, url host+path+expiry).
    metaJson: text("meta_json"),
  },
  (t) => [index("idx_client_error_log_created").on(t.createdAt)]
);

// ---------------------------------------------------------------------------
// Relations
// ---------------------------------------------------------------------------

export const songsRelations = relations(songs, ({ many }) => ({
  recordings: many(recordings),
  songEmbeddings: many(songEmbeddings),
  songLineEmbeddings: many(songLineEmbeddings),
}));

export const recordingsRelations = relations(recordings, ({ one, many }) => ({
  song: one(songs, { fields: [recordings.songId], references: [songs.id] }),
  userLrcOverrides: many(userLrcOverrides),
  lyricMarks: many(lyricMarks),
}));

export const usersRelations = relations(users, ({ one, many }) => ({
  accounts: many(accounts),
  sessions: many(sessions),
  songsets: many(songsets),
  renderJobs: many(renderJobs),
  userSettings: one(userSettings, { fields: [users.id], references: [userSettings.userId] }),
  userLrcOverrides: many(userLrcOverrides),
  lyricMarks: many(lyricMarks),
  songsetShares: many(songsetShares),
}));

export const accountsRelations = relations(accounts, ({ one }) => ({
  user: one(users, { fields: [accounts.userId], references: [users.id] }),
}));

export const sessionsRelations = relations(sessions, ({ one }) => ({
  user: one(users, { fields: [sessions.userId], references: [users.id] }),
}));

export const songsetsRelations = relations(songsets, ({ one, many }) => ({
  user: one(users, { fields: [songsets.userId], references: [users.id] }),
  items: many(songsetItems),
  renderJobs: many(renderJobs),
  shares: many(songsetShares),
}));

export const songsetItemsRelations = relations(songsetItems, ({ one }) => ({
  songset: one(songsets, { fields: [songsetItems.songsetId], references: [songsets.id] }),
  song: one(songs, { fields: [songsetItems.songId], references: [songs.id] }),
  recording: one(recordings, {
    fields: [songsetItems.recordingHashPrefix],
    references: [recordings.hashPrefix],
  }),
}));

export const renderJobsRelations = relations(renderJobs, ({ one }) => ({
  songset: one(songsets, { fields: [renderJobs.songsetId], references: [songsets.id] }),
  user: one(users, { fields: [renderJobs.userId], references: [users.id] }),
}));

export const songEmbeddingsRelations = relations(songEmbeddings, ({ one }) => ({
  song: one(songs, {
    fields: [songEmbeddings.songId],
    references: [songs.id],
  }),
}));

export const songLineEmbeddingsRelations = relations(
  songLineEmbeddings,
  ({ one }) => ({
    song: one(songs, {
      fields: [songLineEmbeddings.songId],
      references: [songs.id],
    }),
  })
);

export const userSettingsRelations = relations(userSettings, ({ one }) => ({
  user: one(users, { fields: [userSettings.userId], references: [users.id] }),
}));

export const userFavoritesRelations = relations(userFavorites, ({ one }) => ({
  user: one(users, { fields: [userFavorites.userId], references: [users.id] }),
  song: one(songs, { fields: [userFavorites.songId], references: [songs.id] }),
}));

export const userLrcOverridesRelations = relations(userLrcOverrides, ({ one }) => ({
  user: one(users, { fields: [userLrcOverrides.userId], references: [users.id] }),
  recording: one(recordings, {
    fields: [userLrcOverrides.recordingContentHash],
    references: [recordings.contentHash],
  }),
}));

export const lyricMarksRelations = relations(lyricMarks, ({ one }) => ({
  user: one(users, { fields: [lyricMarks.userId], references: [users.id] }),
  recording: one(recordings, {
    fields: [lyricMarks.recordingContentHash],
    references: [recordings.contentHash],
  }),
}));

export const lyricsFeedbackRelations = relations(lyricsFeedback, ({ one }) => ({
  user: one(users, { fields: [lyricsFeedback.userId], references: [users.id] }),
  recording: one(recordings, {
    fields: [lyricsFeedback.recordingContentHash],
    references: [recordings.contentHash],
  }),
}));

export const songsetSharesRelations = relations(songsetShares, ({ one }) => ({
  songset: one(songsets, { fields: [songsetShares.songsetId], references: [songsets.id] }),
  createdByUser: one(users, {
    fields: [songsetShares.createdByUserId],
    references: [users.id],
  }),
}));
