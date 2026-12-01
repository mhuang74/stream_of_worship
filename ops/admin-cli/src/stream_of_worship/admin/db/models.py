"""Data models for sow-admin database entities.

Provides dataclasses for Song and Recording entities with serialization
to/from database rows.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from stream_of_worship.db.helpers import to_str

_to_str = to_str  # Alias for backward compatibility with existing code


@dataclass
class Song:
    """Song catalog entry scraped from sop.org.

    Attributes:
        id: Unique song ID (e.g., "song_0001")
        title: Song title in Chinese
        title_pinyin: Pinyin representation of title
        composer: Composer name
        lyricist: Lyricist name
        album_name: Album name
        album_series: Album series (e.g., "敬拜讚美15")
        musical_key: Musical key (e.g., "G", "D")
        lyrics_raw: Raw lyrics text
        lyrics_lines: JSON array of lyric lines
        sections: JSON array of song sections
        source_url: URL where song was scraped
        table_row_number: Row number in source table
        scraped_at: ISO timestamp when scraped
        created_at: ISO timestamp when created
        updated_at: ISO timestamp when last updated
    """

    id: str
    title: str
    source_url: str
    scraped_at: str
    title_pinyin: Optional[str] = None
    composer: Optional[str] = None
    lyricist: Optional[str] = None
    album_name: Optional[str] = None
    album_series: Optional[str] = None
    musical_key: Optional[str] = None
    musical_key_root: Optional[str] = None
    musical_key_mode: Optional[str] = None
    musical_key_start_root: Optional[str] = None
    musical_key_end_root: Optional[str] = None
    musical_key_start_pitch_class: Optional[int] = None
    musical_key_end_pitch_class: Optional[int] = None
    musical_key_parse_status: Optional[str] = None
    lyrics_raw: Optional[str] = None
    lyrics_lines: Optional[str] = None
    sections: Optional[str] = None
    table_row_number: Optional[int] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    deleted_at: Optional[str] = None

    @classmethod
    def from_row(cls, row: tuple) -> "Song":
        """Create a Song from a database row tuple.

        Args:
            row: Database row tuple with columns in schema order.

        Returns:
            Song instance.

        Note:
            Handles schema versions:
            - 16 columns: before deleted_at was added
            - 17 columns: with deleted_at at index 16
        """
        row_len = len(row)
        new_schema = row_len >= 24
        return cls(
            id=row[0],
            title=row[1],
            title_pinyin=row[2],
            composer=row[3],
            lyricist=row[4],
            album_name=row[5],
            album_series=row[6],
            musical_key=row[7],
            musical_key_root=row[8] if new_schema else None,
            musical_key_mode=row[9] if new_schema else None,
            musical_key_start_root=row[10] if new_schema else None,
            musical_key_end_root=row[11] if new_schema else None,
            musical_key_start_pitch_class=row[12] if new_schema else None,
            musical_key_end_pitch_class=row[13] if new_schema else None,
            musical_key_parse_status=row[14] if new_schema else None,
            lyrics_raw=row[15] if new_schema else row[8],
            lyrics_lines=row[16] if new_schema else row[9],
            sections=row[17] if new_schema else row[10],
            source_url=row[18] if new_schema else row[11],
            table_row_number=row[19] if new_schema else row[12],
            scraped_at=_to_str(row[20] if new_schema else row[13]),
            created_at=_to_str(row[21] if new_schema else row[14]),
            updated_at=_to_str(row[22] if new_schema else row[15]),
            deleted_at=_to_str(row[23] if new_schema else row[16] if row_len > 16 else None),
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert Song to dictionary.

        Returns:
            Dictionary representation of the song.
        """
        return {
            "id": self.id,
            "title": self.title,
            "title_pinyin": self.title_pinyin,
            "composer": self.composer,
            "lyricist": self.lyricist,
            "album_name": self.album_name,
            "album_series": self.album_series,
            "musical_key": self.musical_key,
            "musical_key_root": self.musical_key_root,
            "musical_key_mode": self.musical_key_mode,
            "musical_key_start_root": self.musical_key_start_root,
            "musical_key_end_root": self.musical_key_end_root,
            "musical_key_start_pitch_class": self.musical_key_start_pitch_class,
            "musical_key_end_pitch_class": self.musical_key_end_pitch_class,
            "musical_key_parse_status": self.musical_key_parse_status,
            "lyrics_raw": self.lyrics_raw,
            "lyrics_lines": self.lyrics_lines,
            "sections": self.sections,
            "source_url": self.source_url,
            "table_row_number": self.table_row_number,
            "scraped_at": self.scraped_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted_at": self.deleted_at,
        }

    @property
    def lyrics_list(self) -> list[str]:
        """Get lyrics as a list of lines.

        Returns:
            List of lyric lines.
        """
        if self.lyrics_lines:
            try:
                return json.loads(self.lyrics_lines)
            except json.JSONDecodeError:
                pass
        if self.lyrics_raw:
            return self.lyrics_raw.strip().split("\n")
        return []


@dataclass
class Recording:
    """Audio recording with hash-based identification.

    Attributes:
        content_hash: Full SHA-256 hash (64 chars)
        hash_prefix: First 12 chars of hash (R2 directory ID)
        song_id: Reference to songs.id (optional)
        original_filename: Original filename when imported
        file_size_bytes: File size in bytes
        imported_at: ISO timestamp when imported
        r2_audio_url: R2 URL for audio file
        r2_stems_url: R2 URL prefix for stems directory
        r2_vocals_url: R2 URL for Stage 1 vocals
        r2_vocals_dry_url: R2 URL for de-reverbed vocals
        r2_instrumental_url: R2 URL of the instrumental stem file copied from the job result
        r2_lrc_url: R2 URL for LRC file
        duration_seconds: Audio duration
        tempo_bpm: Detected tempo
        musical_key: Detected key
        musical_mode: Detected mode (major/minor)
        key_confidence: Key detection confidence
        loudness_db: Loudness in dB
        beats: JSON array of beat timestamps
        downbeats: JSON array of downbeat timestamps
        sections: JSON array of section objects
        embeddings_shape: JSON array of embedding dimensions
        analysis_status: pending/processing/completed/failed
        analysis_job_id: Analysis service job ID
        lrc_status: pending/processing/completed/failed
        lrc_job_id: LRC service job ID
        created_at: ISO timestamp when created
        updated_at: ISO timestamp when last updated
    """

    content_hash: str
    hash_prefix: str
    original_filename: str
    file_size_bytes: int
    imported_at: str
    song_id: Optional[str] = None
    r2_audio_url: Optional[str] = None
    r2_stems_url: Optional[str] = None
    r2_lrc_url: Optional[str] = None
    youtube_url: Optional[str] = None
    structured_lyrics_raw: Optional[str] = None
    structured_lyrics: Optional[str] = None
    duration_seconds: Optional[float] = None
    tempo_bpm: Optional[float] = None
    musical_key: Optional[str] = None
    musical_mode: Optional[str] = None
    key_confidence: Optional[float] = None
    key_algorithm_version: Optional[str] = None
    key_score_margin: Optional[float] = None
    key_window_agreement: Optional[float] = None
    key_candidates: Optional[str] = None
    key_detected_at: Optional[str] = None
    loudness_db: Optional[float] = None
    beats: Optional[str] = None
    downbeats: Optional[str] = None
    sections: Optional[str] = None
    embeddings_shape: Optional[str] = None
    analysis_status: str = "pending"
    analysis_job_id: Optional[str] = None
    lrc_status: str = "pending"
    lrc_job_id: Optional[str] = None
    visibility_status: Optional[str] = None
    download_status: str = "pending"
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    deleted_at: Optional[str] = None
    theme: Optional[str] = None
    vocal_posture: Optional[str] = None
    lrc_source: Optional[str] = None
    r2_vocals_url: Optional[str] = None
    r2_vocals_dry_url: Optional[str] = None
    r2_instrumental_url: Optional[str] = None

    @classmethod
    def from_row(cls, row: tuple) -> "Recording":
        """Create a Recording from a database row tuple.

        Args:
            row: Database row tuple with columns in schema order.

        Returns:
            Recording instance.

        Note:
            Handles schema versions:
            - 25 columns: before youtube_url was added
            - 26 columns: with youtube_url at the end, no visibility_status
            - 27 columns: with visibility_status at the end (after youtube_url)
            - 28 columns: with deleted_at at the end (after visibility_status)
            - 29 columns: with download_status at index 27 and deleted_at at index 28
            - 36 columns: pre-theme schema (no theme/vocal_posture at end)
            - 38 columns: with theme at index 36 and vocal_posture at index 37
            - 39 columns: with lrc_source at index 38
            - 42 columns: r2_vocals_url at index 39, r2_vocals_dry_url at index 40,
              r2_instrumental_url at index 41
        """
        row_len = len(row)

        theme = None
        vocal_posture = None
        lrc_source = None

        if row_len >= 39:
            key_algorithm_version = row[14]
            key_score_margin = row[15]
            key_window_agreement = row[16]
            key_candidates = row[17]
            key_detected_at = row[18]
            loudness_index = 19
            created_at = row[28]
            updated_at = row[29]
            youtube_url = row[30]
            structured_lyrics_raw = row[31]
            structured_lyrics = row[32]
            visibility_status = row[33]
            download_status = row[34]
            deleted_at = row[35]
            theme = row[36]
            vocal_posture = row[37]
            lrc_source = row[38]
        elif row_len >= 36:
            key_algorithm_version = row[14]
            key_score_margin = row[15]
            key_window_agreement = row[16]
            key_candidates = row[17]
            key_detected_at = row[18]
            loudness_index = 19
            created_at = row[28]
            updated_at = row[29]
            youtube_url = row[30]
            structured_lyrics_raw = row[31]
            structured_lyrics = row[32]
            visibility_status = row[33]
            download_status = row[34]
            deleted_at = row[35]
        elif row_len >= 34:
            key_algorithm_version = row[14]
            key_score_margin = row[15]
            key_window_agreement = row[16]
            key_candidates = row[17]
            key_detected_at = row[18]
            loudness_index = 19
            created_at = row[28]
            updated_at = row[29]
            youtube_url = row[30]
            structured_lyrics_raw = None
            structured_lyrics = None
            visibility_status = row[31]
            download_status = row[32]
            deleted_at = row[33]
        else:
            key_algorithm_version = None
            key_score_margin = None
            key_window_agreement = None
            key_candidates = None
            key_detected_at = None
            loudness_index = 14
            structured_lyrics_raw = None
            structured_lyrics = None

        if row_len >= 34:
            pass
        elif row_len >= 29:
            created_at = row[23]
            updated_at = row[24]
            youtube_url = row[25]
            visibility_status = row[26]
            download_status = row[27]
            deleted_at = row[28]
        elif row_len == 28:
            # Old schema: no download_status, deleted_at at index 27
            created_at = row[23]
            updated_at = row[24]
            youtube_url = row[25]
            visibility_status = row[26]
            download_status = None
            deleted_at = row[27]
        elif row_len == 27:
            # Older schema: no download_status, no deleted_at
            created_at = row[23]
            updated_at = row[24]
            youtube_url = row[25]
            visibility_status = row[26]
            download_status = None
            deleted_at = None
        elif row_len == 26:
            # Even older: no visibility_status, download_status, or deleted_at
            visibility_status = None
            created_at = row[23]
            updated_at = row[24]
            youtube_url = row[25]
            download_status = None
            deleted_at = None
        else:
            visibility_status = None
            created_at = row[23] if row_len > 23 else None
            updated_at = row[24] if row_len > 24 else None
            youtube_url = None
            deleted_at = None
            download_status = None

        if row_len >= 42:
            r2_vocals_url = row[39]
            r2_vocals_dry_url = row[40]
            r2_instrumental_url = row[41]
        else:
            r2_vocals_url = None
            r2_vocals_dry_url = None
            r2_instrumental_url = None

        return cls(
            content_hash=row[0],
            hash_prefix=row[1],
            song_id=row[2],
            original_filename=row[3],
            file_size_bytes=row[4],
            imported_at=_to_str(row[5]),
            r2_audio_url=row[6],
            r2_stems_url=row[7],
            r2_vocals_url=r2_vocals_url,
            r2_vocals_dry_url=r2_vocals_dry_url,
            r2_instrumental_url=r2_instrumental_url,
            r2_lrc_url=row[8],
            youtube_url=youtube_url,
            structured_lyrics_raw=structured_lyrics_raw,
            structured_lyrics=structured_lyrics,
            duration_seconds=row[9],
            tempo_bpm=row[10],
            musical_key=row[11],
            musical_mode=row[12],
            key_confidence=row[13],
            key_algorithm_version=key_algorithm_version,
            key_score_margin=key_score_margin,
            key_window_agreement=key_window_agreement,
            key_candidates=key_candidates,
            key_detected_at=_to_str(key_detected_at),
            loudness_db=row[loudness_index],
            beats=row[loudness_index + 1],
            downbeats=row[loudness_index + 2],
            sections=row[loudness_index + 3],
            embeddings_shape=row[loudness_index + 4],
            analysis_status=row[loudness_index + 5],
            analysis_job_id=row[loudness_index + 6],
            lrc_status=row[loudness_index + 7],
            lrc_job_id=row[loudness_index + 8],
            visibility_status=visibility_status,
            download_status=download_status or "pending",
            created_at=_to_str(created_at),
            updated_at=_to_str(updated_at),
            deleted_at=_to_str(deleted_at),
            theme=theme,
            vocal_posture=vocal_posture,
            lrc_source=lrc_source,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert Recording to dictionary.

        Returns:
            Dictionary representation of the recording.
        """
        return {
            "content_hash": self.content_hash,
            "hash_prefix": self.hash_prefix,
            "song_id": self.song_id,
            "original_filename": self.original_filename,
            "file_size_bytes": self.file_size_bytes,
            "imported_at": self.imported_at,
            "r2_audio_url": self.r2_audio_url,
            "r2_stems_url": self.r2_stems_url,
            "r2_vocals_url": self.r2_vocals_url,
            "r2_vocals_dry_url": self.r2_vocals_dry_url,
            "r2_instrumental_url": self.r2_instrumental_url,
            "r2_lrc_url": self.r2_lrc_url,
            "youtube_url": self.youtube_url,
            "structured_lyrics_raw": self.structured_lyrics_raw,
            "structured_lyrics": self.structured_lyrics,
            "duration_seconds": self.duration_seconds,
            "tempo_bpm": self.tempo_bpm,
            "musical_key": self.musical_key,
            "musical_mode": self.musical_mode,
            "key_confidence": self.key_confidence,
            "key_algorithm_version": self.key_algorithm_version,
            "key_score_margin": self.key_score_margin,
            "key_window_agreement": self.key_window_agreement,
            "key_candidates": self.key_candidates,
            "key_detected_at": self.key_detected_at,
            "loudness_db": self.loudness_db,
            "beats": self.beats,
            "downbeats": self.downbeats,
            "sections": self.sections,
            "embeddings_shape": self.embeddings_shape,
            "analysis_status": self.analysis_status,
            "analysis_job_id": self.analysis_job_id,
            "lrc_status": self.lrc_status,
            "lrc_job_id": self.lrc_job_id,
            "visibility_status": self.visibility_status,
            "download_status": self.download_status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted_at": self.deleted_at,
            "theme": self.theme,
            "vocal_posture": self.vocal_posture,
            "lrc_source": self.lrc_source,
        }

    @property
    def has_analysis(self) -> bool:
        """Check if analysis is complete (fast or full).

        Returns:
            True if analysis_status is 'partial' or 'completed'.
        """
        return self.analysis_status in ("partial", "completed")

    @property
    def has_full_analysis(self) -> bool:
        """Check if full analysis is complete.

        Returns:
            True if analysis_status is 'completed'.
        """
        return self.analysis_status == "completed"

    @property
    def has_fast_analysis(self) -> bool:
        """Check if at least fast analysis is complete.

        Returns:
            True if analysis_status is 'partial' or 'completed'.
        """
        return self.analysis_status in ("partial", "completed")

    @property
    def has_lrc(self) -> bool:
        """Check if LRC generation is complete.

        Returns:
            True if lrc_status is 'completed'.
        """
        return self.lrc_status == "completed"

    @property
    def is_published(self) -> bool:
        """Check if the recording is published for user visibility.

        Returns:
            True if visibility_status is 'published'.
        """
        return self.visibility_status == "published"

    @property
    def beats_list(self) -> list[float]:
        """Get beats as a list of floats.

        Returns:
            List of beat timestamps.
        """
        if self.beats:
            try:
                return json.loads(self.beats)
            except json.JSONDecodeError:
                pass
        return []

    @property
    def formatted_duration(self) -> str:
        """Get duration formatted as MM:SS.

        Returns:
            Formatted duration string.
        """
        if self.duration_seconds is None:
            return "--:--"
        minutes = int(self.duration_seconds // 60)
        seconds = int(self.duration_seconds % 60)
        return f"{minutes}:{seconds:02d}"


@dataclass
class FeedbackSummary:
    """Aggregated open poor (sad) lyrics feedback for one recording.

    Used by the ``lyrics edit`` poor-feedback banner (issue #260).

    Attributes:
        open_sad_count: Number of open (``resolved_at IS NULL``) sad rows.
        reason_counts: Open sad counts keyed by reason
            (``missing``/``timing``/``wrong_text``/``other``).
        latest_open_sad_at: ``updated_at`` of the most recent open sad row.
        sample_reason: Reason string of the most recent open sad row.
    """

    open_sad_count: int
    reason_counts: dict[str, int] = field(default_factory=dict)
    latest_open_sad_at: Optional[str] = None
    sample_reason: Optional[str] = None


@dataclass
class FeedbackRow:
    """One lyrics_feedback row for a recording (admin display / TUI bar).

    Attributes:
        email: Reviewer email (joined from the ``user`` table).
        rating: ``happy`` or ``sad``.
        reason: Sad reason (``missing``/``timing``/``wrong_text``/``other``).
        note: Optional free-text note.
        created_at: Row creation timestamp.
        resolved_at: Resolution timestamp (NULL while open).
    """

    email: str
    rating: str
    reason: Optional[str]
    note: Optional[str]
    created_at: Optional[str]
    resolved_at: Optional[str]


@dataclass
class ReviewQueueCandidate:
    """One ranked candidate from the LRC review queue (issue #260).

    One row per song (the review recording with the most recent open poor
    feedback wins; tie: newest recording), ranked by the issue #260
    cascade: latest open sad feedback, songset appearances, favorites,
    newest album, song id.
    """

    song_id: str
    song_title: str
    content_hash: str
    hash_prefix: str
    visibility_status: Optional[str] = None
    latest_open_sad_at: Optional[str] = None
    open_sad_count: int = 0
    reason_counts: dict[str, int] = field(default_factory=dict)
    sample_reason: Optional[str] = None
    songset_appearances: int = 0
    favorite_count: int = 0
    album_created_at: Optional[str] = None


@dataclass
class DatabaseStats:
    """Statistics about the database state.

    Attributes:
        table_counts: Dictionary of table names to row counts.
        is_healthy: Runtime health from ``pg_is_in_recovery()``.
        last_sync_at: Unused, kept for API compatibility.
        sync_version: Schema version ("3" indicates Postgres).
    """

    table_counts: dict[str, int] = field(default_factory=dict)
    is_healthy: bool = True
    last_sync_at: Optional[str] = None
    sync_version: str = "3"

    @property
    def total_songs(self) -> int:
        """Get total number of songs.

        Returns:
            Number of songs in the database.
        """
        return self.table_counts.get("songs", 0)

    @property
    def total_recordings(self) -> int:
        """Get total number of recordings.

        Returns:
            Number of recordings in the database.
        """
        return self.table_counts.get("recordings", 0)


@dataclass
class SongEmbedding:
    """Embedding vector for a song.

    Attributes:
        song_id: Song ID (primary key).
        embedding: Embedding vector as list of floats.
        model_version: Model version string.
        content_hash: Content hash for staleness detection.
        created_at: Timestamp when embedding was created.
    """

    song_id: str
    embedding: list[float] = field(default_factory=list)
    model_version: str = "text-embedding-3-small"
    content_hash: str = ""
    created_at: Optional[str] = None


@dataclass
class SongLineEmbedding:
    """Embedding vector for a single lyric line.

    Attributes:
        id: Row ID (auto-generated).
        song_id: Song ID.
        line_index: Index of the line in the lyrics.
        line_text: Text of the lyric line.
        embedding: Embedding vector as list of floats.
        model_version: Model version string.
    """

    id: Optional[int] = None
    song_id: str = ""
    line_index: int = 0
    line_text: str = ""
    embedding: list[float] = field(default_factory=list)
    model_version: str = "text-embedding-3-small"


@dataclass
class SongComponent:
    """One row per detected/tagged component instance.

    Attributes:
        id: Auto-increment PK (None for not-yet-persisted).
        song_id: FK to songs.id.
        content_hash: FK to recordings.content_hash.
        component_type: 'chorus' | 'verse' | 'prechorus' | 'bridge' | ...
        occurrence_index: 1st chorus, 2nd chorus, etc.
        role: 'entry' | 'exit' | 'loop_target' | 'entry_exit' | 'none'.
            v3: 'entry_exit' is reserved for persistence-time convenience if a
            single row is preferred over two rows for single-chorus songs. The
            default persistence path emits two rows ('entry' + 'exit') for
            single-chorus songs, enabled by the v3 unique index that includes
            role.
        start_time: Start time in seconds.
        end_time: End time in seconds.
        bpm: Per-component tempo (may differ from global).
        key: Per-component detected key (e.g., "G").
        groove_density: Onset/note density metric for this segment.
        backbeat_strength: Backbeat (beats 2&4) accent strength.
        energy_level: RMS/energy for this segment.
        confidence: Detection confidence (0.0–1.0).
        created_at: Row creation timestamp.
        updated_at: Row update timestamp.
    """

    id: Optional[int] = None
    song_id: str = ""
    content_hash: str = ""
    component_type: str = ""
    occurrence_index: int = 1
    role: str = "none"
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    bpm: Optional[float] = None
    key: Optional[str] = None
    groove_density: Optional[float] = None
    backbeat_strength: Optional[float] = None
    energy_level: Optional[float] = None
    confidence: Optional[float] = None
    # v5: per-field confidence scores
    bpm_confidence: Optional[float] = None
    key_confidence: Optional[float] = None
    groove_confidence: Optional[float] = None
    backbeat_confidence: Optional[float] = None
    energy_confidence: Optional[float] = None
    # v5: LLM-derived theme and vocal posture
    theme: Optional[str] = None
    vocal_posture: Optional[str] = None
    theme_confidence: Optional[float] = None
    vocal_posture_confidence: Optional[float] = None
    # v5: LLM reasoning fields (for debugging/audit)
    theme_reasoning: Optional[str] = None
    posture_reasoning: Optional[str] = None
    # v9: LRC line indices (1-based, inclusive)
    line_start: Optional[int] = None
    line_end: Optional[int] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    @classmethod
    def from_row(cls, row: tuple) -> "SongComponent":
        return cls(
            id=row[0],
            song_id=row[1],
            content_hash=row[2],
            component_type=row[3],
            occurrence_index=row[4],
            role=row[5],
            start_time=row[6],
            end_time=row[7],
            bpm=row[8],
            key=row[9],
            groove_density=row[10],
            backbeat_strength=row[11],
            energy_level=row[12],
            confidence=row[13],
            bpm_confidence=row[14],
            key_confidence=row[15],
            groove_confidence=row[16],
            backbeat_confidence=row[17],
            energy_confidence=row[18],
            theme=row[19],
            vocal_posture=row[20],
            theme_confidence=row[21],
            vocal_posture_confidence=row[22],
            theme_reasoning=row[23],
            posture_reasoning=row[24],
            line_start=row[25],
            line_end=row[26],
            created_at=_to_str(row[27]),
            updated_at=_to_str(row[28]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "song_id": self.song_id,
            "content_hash": self.content_hash,
            "component_type": self.component_type,
            "occurrence_index": self.occurrence_index,
            "role": self.role,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "bpm": self.bpm,
            "key": self.key,
            "groove_density": self.groove_density,
            "backbeat_strength": self.backbeat_strength,
            "energy_level": self.energy_level,
            "confidence": self.confidence,
            "bpm_confidence": self.bpm_confidence,
            "key_confidence": self.key_confidence,
            "groove_confidence": self.groove_confidence,
            "backbeat_confidence": self.backbeat_confidence,
            "energy_confidence": self.energy_confidence,
            "theme": self.theme,
            "vocal_posture": self.vocal_posture,
            "theme_confidence": self.theme_confidence,
            "vocal_posture_confidence": self.vocal_posture_confidence,
            "theme_reasoning": self.theme_reasoning,
            "posture_reasoning": self.posture_reasoning,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
