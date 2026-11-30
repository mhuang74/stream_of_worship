"""SQL schema definitions for sow-admin database (PostgreSQL).

Defines the database schema for storing song catalog and recording metadata.
Uses PostgreSQL with native timestamptz columns.
"""

# SQL to create the songs table (scraped catalog)
CREATE_SONGS_TABLE = """
CREATE TABLE IF NOT EXISTS songs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    title_pinyin TEXT,
    composer TEXT,
    lyricist TEXT,
    album_name TEXT,
    album_series TEXT,
    musical_key TEXT,
    musical_key_root TEXT,
    musical_key_mode TEXT,
    musical_key_start_root TEXT,
    musical_key_end_root TEXT,
    musical_key_start_pitch_class INTEGER,
    musical_key_end_pitch_class INTEGER,
    musical_key_parse_status TEXT,
    lyrics_raw TEXT,
    lyrics_lines TEXT,
    sections TEXT,
    source_url TEXT NOT NULL,
    table_row_number INTEGER,
    scraped_at TEXT NOT NULL,
    created_at timestamptz DEFAULT NOW(),
    updated_at timestamptz DEFAULT NOW(),
    deleted_at timestamptz
);
"""

# SQL to create the recordings table (hash-indexed audio)
CREATE_RECORDINGS_TABLE = """
CREATE TABLE IF NOT EXISTS recordings (
    content_hash TEXT PRIMARY KEY,
    hash_prefix TEXT NOT NULL UNIQUE,
    song_id TEXT REFERENCES songs(id),
    original_filename TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    imported_at TEXT NOT NULL,

    -- R2 asset URLs
    r2_audio_url TEXT,
    r2_stems_url TEXT,
    r2_lrc_url TEXT,

    -- Analysis metadata (populated by analysis service)
    duration_seconds REAL,
    tempo_bpm REAL,
    musical_key TEXT,
    musical_mode TEXT,
    key_confidence REAL,
    key_algorithm_version TEXT,
    key_score_margin REAL,
    key_window_agreement REAL,
    key_candidates TEXT,
    key_detected_at timestamptz,
    loudness_db REAL,
    beats TEXT,
    downbeats TEXT,
    sections TEXT,
    embeddings_shape TEXT,

    -- Processing status
    analysis_status TEXT DEFAULT 'pending',
    analysis_job_id TEXT,
    lrc_status TEXT DEFAULT 'pending',
    lrc_job_id TEXT,
    lrc_source TEXT,

    created_at timestamptz DEFAULT NOW(),
    updated_at timestamptz DEFAULT NOW(),

    -- YouTube URL (for transcript-based LRC generation)
    youtube_url TEXT,

    -- YouTube structured lyrics (parsed from video description)
    structured_lyrics_raw TEXT,
    structured_lyrics TEXT,

    -- Visibility status for User App (published, review, hold)
    visibility_status TEXT DEFAULT NULL,

    -- Download status (pending|processing|completed|failed)
    download_status TEXT DEFAULT 'pending',

    -- Recording-level theme/posture (aggregated from song_components)
    theme TEXT
        CHECK (theme IN ('讚美','感恩','敬拜','奉獻','認罪','差遣','信心','祈禱','復興','聖靈','十字架','跟隨') OR theme IS NULL),
    vocal_posture TEXT
        CHECK (vocal_posture IN ('To God','About God','To Congregation') OR vocal_posture IS NULL),

    -- Soft delete timestamp (NULL = active)
    deleted_at timestamptz
);
"""

# Indexes for efficient lookups
CREATE_INDEXES = [
    """
    CREATE INDEX IF NOT EXISTS idx_recordings_song_id
    ON recordings(song_id);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_recordings_analysis_status
    ON recordings(analysis_status);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_recordings_hash_prefix
    ON recordings(hash_prefix);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_songs_album
    ON songs(album_name);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_songs_title_pinyin
    ON songs(title_pinyin);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_recordings_visibility_status
    ON recordings(visibility_status);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_songs_deleted_at
    ON songs(deleted_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_recordings_deleted_at
    ON recordings(deleted_at);
    """,
]

# Enable pgvector extension (must precede any vector(...) column DDL)
CREATE_EXTENSION_VECTOR = "CREATE EXTENSION IF NOT EXISTS vector;"

# Song embedding table (pgvector for semantic search)
CREATE_SONG_EMBEDDING_TABLE = """
CREATE TABLE IF NOT EXISTS song_embedding (
    song_id       TEXT PRIMARY KEY REFERENCES songs(id) ON DELETE CASCADE,
    embedding     vector(1536) NOT NULL,
    model_version TEXT NOT NULL DEFAULT 'text-embedding-3-small',
    content_hash  TEXT NOT NULL,
    created_at    TIMESTAMPTZ DEFAULT NOW()
);
"""

# Song line embedding table (pgvector for snippet matching)
CREATE_SONG_LINE_EMBEDDING_TABLE = """
CREATE TABLE IF NOT EXISTS song_line_embedding (
    id           SERIAL PRIMARY KEY,
    song_id      TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    line_index   INTEGER NOT NULL,
    line_text    TEXT NOT NULL,
    embedding    vector(1536) NOT NULL,
    model_version TEXT NOT NULL DEFAULT 'text-embedding-3-small'
);
"""

# Indexes for embedding tables
CREATE_EMBEDDING_INDEXES = [
    """
    CREATE INDEX IF NOT EXISTS idx_song_embedding_cosine
    ON song_embedding USING hnsw (embedding vector_cosine_ops);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_song_line_embedding_song
    ON song_line_embedding(song_id);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_song_line_embedding_cosine
    ON song_line_embedding USING hnsw (embedding vector_cosine_ops);
    """,
]

# Postgres function to auto-update updated_at columns
CREATE_UPDATE_TIMESTAMP_FUNCTION = """
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';
"""

# Trigger to update updated_at on songs
CREATE_SONGS_UPDATE_TRIGGER = """
DROP TRIGGER IF EXISTS trg_songs_updated_at ON songs;
CREATE TRIGGER trg_songs_updated_at
    BEFORE UPDATE ON songs
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();
"""

# Trigger to update updated_at on recordings
CREATE_RECORDINGS_UPDATE_TRIGGER = """
DROP TRIGGER IF EXISTS trg_recordings_updated_at ON recordings;
CREATE TRIGGER trg_recordings_updated_at
    BEFORE UPDATE ON recordings
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();
"""

# Theme anchors table (12 anchor vectors for in-DB theme classification)
CREATE_THEME_ANCHORS_TABLE = """
CREATE TABLE IF NOT EXISTS theme_anchors (
    theme         TEXT PRIMARY KEY,
    embedding     vector(1536) NOT NULL,
    model_version TEXT NOT NULL DEFAULT 'text-embedding-3-small',
    created_at    TIMESTAMPTZ DEFAULT NOW()
);
"""

# HNSW index for theme_anchors cosine similarity queries
CREATE_THEME_ANCHORS_INDEX = """
CREATE INDEX IF NOT EXISTS idx_theme_anchors_embedding_cosine
ON theme_anchors USING hnsw (embedding vector_cosine_ops);
"""

# song_components table (normalized long-format: one row per component instance).
# v3: the unique index now includes `role`, so a single-chorus song can persist
# two rows (component_type='chorus', occurrence_index=1, role='entry' and 'exit').
CREATE_SONG_COMPONENTS_TABLE = """
CREATE TABLE IF NOT EXISTS song_components (
    id SERIAL PRIMARY KEY,
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL REFERENCES recordings(content_hash) ON DELETE CASCADE,
    component_type TEXT NOT NULL CHECK (component_type IN
        ('chorus','verse','prechorus','bridge','intro','outro','instrumental')),
    occurrence_index INTEGER NOT NULL DEFAULT 1,
    role TEXT NOT NULL DEFAULT 'none' CHECK (role IN
        ('entry','exit','loop_target','entry_exit','none')),
    start_time REAL,
    end_time REAL,
    bpm REAL,
    key TEXT,
    groove_density REAL,
    backbeat_strength REAL,
    energy_level REAL,
    confidence REAL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
"""

CREATE_SONG_COMPONENTS_INDEXES = [
    """
    CREATE INDEX IF NOT EXISTS idx_song_components_song_id
    ON song_components(song_id);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_song_components_content_hash
    ON song_components(content_hash);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_song_components_type_role
    ON song_components(component_type, role);
    """,
    # v3: unique constraint now includes `role` so single-chorus songs can store
    # one row as 'entry' and another as 'exit' with the same occurrence_index=1.
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_song_components_unique
    ON song_components(song_id, component_type, occurrence_index, role);
    """,
]

CREATE_SONG_COMPONENTS_UPDATE_TRIGGER = """
DROP TRIGGER IF EXISTS trg_song_components_updated_at ON song_components;
CREATE TRIGGER trg_song_components_updated_at
    BEFORE UPDATE ON song_components
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();
"""

# v5: ALTER TABLE statements for new columns (idempotent, safe for existing tables).
# Canonical enum values for song_components.theme / vocal_posture. These mirror
# the CHECK constraints below and are the single admin-side source of truth for
# what may be persisted; producers (analysis service LLM classifier) and the
# Component Metadata editor must stay within them.
SONG_COMPONENT_THEMES: tuple[str, ...] = (
    "讚美", "感恩", "敬拜", "奉獻", "認罪", "差遣",
    "信心", "祈禱", "復興", "聖靈", "十字架", "跟隨",
)
SONG_COMPONENT_VOCAL_POSTURES: tuple[str, ...] = (
    "To God",
    "About God",
    "To Congregation",
)
ALTER_SONG_COMPONENTS_V5_COLUMNS = """
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS bpm_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS key_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS groove_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS backbeat_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS energy_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS theme TEXT
    CHECK (theme IN ('讚美','感恩','敬拜','奉獻','認罪','差遣','信心','祈禱','復興','聖靈','十字架','跟隨') OR theme IS NULL);
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS vocal_posture TEXT
    CHECK (vocal_posture IN ('To God','About God','To Congregation') OR vocal_posture IS NULL);
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS theme_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS vocal_posture_confidence REAL;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS theme_reasoning TEXT;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS posture_reasoning TEXT;
"""

# v9: LRC line indices (1-based, inclusive into full parse_lrc().lines)
ALTER_SONG_COMPONENTS_V6_COLUMNS = """
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS line_start INTEGER;
ALTER TABLE song_components ADD COLUMN IF NOT EXISTS line_end INTEGER;
"""

# Idempotent ALTER for recordings structured-lyrics columns (safe on existing tables).
ALTER_RECORDINGS_STRUCTURED_LYRICS_COLUMNS = """
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS structured_lyrics_raw TEXT;
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS structured_lyrics TEXT;
"""

# Recording-level theme/posture aggregation (mode across song_components,
# with chorus-preference tie-breaking). Idempotent — safe on existing tables.
ALTER_RECORDINGS_THEME_POSTURE_COLUMNS = """
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS theme TEXT
    CHECK (theme IN ('讚美','感恩','敬拜','奉獻','認罪','差遣','信心','祈禱','復興','聖靈','十字架','跟隨') OR theme IS NULL);
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS vocal_posture TEXT
    CHECK (vocal_posture IN ('To God','About God','To Congregation') OR vocal_posture IS NULL);
"""

# LRC generation provenance: which pipeline produced lyrics.lrc
# (youtube_transcript | qwen3_asr | whisper_asr | forced_alignment |
#  manual_upload | r2_preexisting | llm_edit). NULL = legacy/unknown.
ALTER_RECORDINGS_LRC_SOURCE_COLUMN = """
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS lrc_source TEXT;
"""

# Stem-separation outputs persisted by `audio stems backfill`. NULL = never recorded.
ALTER_RECORDINGS_STEM_URLS_COLUMNS = """
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS r2_vocals_url TEXT;
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS r2_vocals_dry_url TEXT;
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS r2_instrumental_url TEXT;
"""

# Column list for song_components SELECT queries (matches SongComponent.from_row).
# v5: 16 original + 11 new = 27 columns.
SONG_COMPONENT_COLUMNS_SELECT = """
    id, song_id, content_hash, component_type, occurrence_index, role,
    start_time, end_time, bpm, key, groove_density, backbeat_strength,
    energy_level, confidence,
    bpm_confidence, key_confidence, groove_confidence, backbeat_confidence,
    energy_confidence, theme, vocal_posture, theme_confidence,
    vocal_posture_confidence, theme_reasoning, posture_reasoning,
    line_start, line_end,
    created_at, updated_at
"""

# v9: 27 (v5) + 2 (line_start/line_end) = 29 columns.
SONG_COMPONENT_COLUMN_COUNT = 29

# SQL predicate (alias ``c`` = song_components) selecting the component rows
# whose LLM classification decides whether a recording's component analysis is
# complete: essential roles plus the first bridge occurrence. Mirrors
# commands/audio.py::_db_components_have_llm_fields — update both together.
SONG_COMPONENT_ESSENTIAL_SQL = (
    "(c.role IN ('entry', 'exit', 'loop_target', 'entry_exit')"
    " OR (c.component_type = 'bridge' AND c.occurrence_index = 1))"
)


# SQL to get table statistics (Postgres-compatible)
TABLE_STATS_QUERY = """
SELECT table_name, 1 as exists_flag
FROM information_schema.tables
WHERE table_schema = 'public'
AND table_name IN ('songs', 'recordings', 'sync_metadata');
"""

# SQL to count rows in each table (Postgres-compatible)
ROW_COUNT_QUERY = """
SELECT 'songs' as table_name, COUNT(*) as row_count FROM songs
UNION ALL
SELECT 'recordings' as table_name, COUNT(*) as row_count FROM recordings;
"""

# SQL to count active (non-deleted) rows in each table
ACTIVE_ROW_COUNT_QUERY = """
SELECT 'songs' as table_name, COUNT(*) as row_count FROM songs WHERE deleted_at IS NULL
UNION ALL
SELECT 'recordings' as table_name, COUNT(*) as row_count FROM recordings WHERE deleted_at IS NULL;
"""

# Un-aliased column lists in canonical order (matches Song/Recording.from_row).
# Single source of truth — JOIN variants below derive from these.
SONG_COLUMNS_SELECT = """
    id, title, title_pinyin, composer, lyricist,
    album_name, album_series, musical_key, musical_key_root,
    musical_key_mode, musical_key_start_root, musical_key_end_root,
    musical_key_start_pitch_class, musical_key_end_pitch_class,
    musical_key_parse_status, lyrics_raw, lyrics_lines, sections,
    source_url, table_row_number, scraped_at, created_at,
    updated_at, deleted_at
"""

RECORDING_COLUMNS_SELECT = """
    content_hash, hash_prefix, song_id, original_filename,
    file_size_bytes, imported_at, r2_audio_url, r2_stems_url,
    r2_lrc_url, duration_seconds, tempo_bpm, musical_key,
    musical_mode, key_confidence, key_algorithm_version,
    key_score_margin, key_window_agreement, key_candidates,
    key_detected_at, loudness_db, beats, downbeats, sections,
    embeddings_shape, analysis_status, analysis_job_id, lrc_status,
    lrc_job_id, created_at, updated_at, youtube_url,
    structured_lyrics_raw, structured_lyrics, visibility_status,
    download_status, deleted_at, theme, vocal_posture, lrc_source,
    r2_vocals_url, r2_vocals_dry_url, r2_instrumental_url
"""

# Column lists for JOIN queries (used by catalog service and other query builders)
SONG_COLUMNS_FOR_JOIN = ", ".join(f"s.{c.strip()}" for c in SONG_COLUMNS_SELECT.split(","))
RECORDING_COLUMNS_FOR_JOIN = ", ".join(
    f"r.{c.strip()}" for c in RECORDING_COLUMNS_SELECT.split(",")
)

SONG_COLUMN_COUNT = 24
RECORDING_COLUMN_COUNT = 42

# SQL for listing active (non-deleted) songs
ACTIVE_SONGS_QUERY = f"""
SELECT {SONG_COLUMNS_SELECT} FROM songs WHERE deleted_at IS NULL
"""

# SQL for listing active (non-deleted) recordings
ACTIVE_RECORDINGS_QUERY = f"""
SELECT {RECORDING_COLUMNS_SELECT} FROM recordings WHERE deleted_at IS NULL
"""
