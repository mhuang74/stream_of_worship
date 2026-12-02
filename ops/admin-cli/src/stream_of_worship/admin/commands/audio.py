"""Audio commands for sow-admin.

Provides CLI commands for downloading audio from YouTube, listing
recordings, and viewing recording details. LRC-file lifecycle commands
live under ``sow-admin lyrics``; this module keeps download, backfill,
and batch orchestration plus LRC job submission via services.lrc_jobs.
"""

import json
import logging
import os
import select
import sys
import tempfile
import termios
import threading
import time
import tty
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import typer
from botocore.exceptions import ClientError
from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.rule import Rule
from rich.table import Table

from stream_of_worship.admin.audit import log_change
from stream_of_worship.admin.commands.catalog import _extract_series_sort_key, get_db_client
from stream_of_worship.admin.config import AdminConfig, get_cache_dir
from stream_of_worship.admin.constants import (
    ANALYZE_JOB_WAIT_TIMEOUT_SECONDS,
    COMPONENT_JOB_WAIT_TIMEOUT_SECONDS,
    JOB_WAIT_TIMEOUT_SECONDS,
    STEM_JOB_WAIT_TIMEOUT_SECONDS,
)
from stream_of_worship.admin.db.client import DatabaseClient
from stream_of_worship.admin.db.models import Recording, Song, SongComponent
from stream_of_worship.admin.db.schema import (
    RECORDING_COLUMNS_FOR_JOIN,
    RECORDING_COLUMNS_SELECT,
    SONG_COMPONENT_THEMES,
)
from stream_of_worship.db.connection import ConnectionProvider
from stream_of_worship.admin.services.analysis import (
    AnalysisClient,
    AnalysisResult,
    AnalysisServiceError,
    JobInfo,
    _cached_components_have_llm_fields,
)
from stream_of_worship.admin.services.arrangement_structure import (
    MAX_ARRANGEMENT_STEPS,
    StructureEvaluation,
    evaluate_recording_structure,
    normalize_beats,
    round_seconds,
    snap_to_beat,
)
from stream_of_worship.admin.services.ffprobe import is_ffprobe_available, probe_duration
from stream_of_worship.admin.services.hasher import compute_file_hash, get_hash_prefix
from stream_of_worship.admin.services.lrc_parser import (
    build_draft_from_catalog,
    format_duration,
    parse_lrc,
    parse_lrc_full,
    serialize_lrc,
)
from stream_of_worship.admin.services.r2 import R2Client, R2ObjectIdentity
from stream_of_worship.admin.services.lyrics_sections import (
    DerivedSection,
    derive_sections_from_lyrics,
)
from stream_of_worship.admin.services.structured_lyrics import flatten_structured_lyrics
from stream_of_worship.admin.services.visibility import (
    PUBLISHED_OVERRIDE_FLAG,
    ensure_reprocessable,
    format_visibility,
    is_published,
)
from stream_of_worship.admin.services.lrc_jobs import (
    display_lrc,
    fetch_structured_lyrics,
    resolve_lyrics_text,
    submit_lrc_job,
)
from stream_of_worship.admin.services.prompts import (
    prompt_choice,
    prompt_confirmation,
    read_song_ids_from_stdin,
)
from stream_of_worship.admin.services.youtube import (
    DURATION_WARNING_THRESHOLD,
    OFFICIAL_LYRICS_SUFFIX,
    YouTubeDownloader,
    _extract_bracket_content,
    _titles_match,
    extract_video_metadata,
)
from stream_of_worship.music.key import parse_musical_key

console = Console()
progress_console = Console(stderr=True)
logger = logging.getLogger("sow_admin.audio")
app = typer.Typer(help="Audio recording operations")
key_review_app = typer.Typer(help="Detected/catalog key disagreement review")
app.add_typer(key_review_app, name="key-review")
stems_app = typer.Typer(help="Stem audit and backfill")
app.add_typer(stems_app, name="stems")

KEY_REVIEW_CAVEAT = (
    "Detected-key rows accepted through accept-catalog / accept-detected are non-durable. "
    "A detector version change + forced analysis re-run will clobber this state. "
    "v3 will introduce an overrides table preserving manual decisions."
)

COMPONENTS_FORMAT_VALUES = {"table", "json"}
COMPONENTS_FILTER_VALUES = {"missing", "unclassified", "complete"}
STRUCTURE_FILTER_VALUES = {"missing", "present", "unusable"}
AUDIT_FORMAT_VALUES = {"table", "json", "ids"}
# "none" matches recordings with NULL visibility_status.
VISIBILITY_FILTER_VALUES = {"published", "review", "hold", "none"}
SEGMENTATION_MODE_VALUES = {"llm", "repetition", "allin1", "structured_lyrics"}


def _validate_choice(value: str, choices: set[str], name: str) -> None:
    if value not in choices:
        console.print(f"[red]{name} must be one of: {', '.join(sorted(choices))}[/red]")
        raise typer.Exit(1)


# Helper functions for download flow


def _format_duration_mmss(seconds: Optional[float]) -> str:
    """Format seconds as MM:SS.

    Args:
        seconds: Duration in seconds

    Returns:
        Formatted string like "7:42"
    """
    if seconds is None:
        return "Unknown"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"


def _display_video_preview(
    video_info: dict, console: Console, threshold: int = DURATION_WARNING_THRESHOLD
) -> None:
    """Display video preview in Rich Panel with duration warning.

    Args:
        video_info: Dict with video metadata (title, duration, webpage_url)
        console: Rich console instance
        threshold: Duration threshold in seconds for warning
    """
    title = video_info.get("title", "Unknown")
    duration = video_info.get("duration")
    url = video_info.get("webpage_url", "Unknown")

    duration_str = _format_duration_mmss(duration)
    is_long = duration is not None and duration > threshold

    # Build panel content
    lines = [
        f"[cyan]Title:[/cyan] {title}",
        f"[cyan]Duration:[/cyan] {duration_str}",
        f"[cyan]URL:[/cyan] {url}",
    ]

    if is_long:
        lines.append("")
        lines.append(
            f"[yellow bold]⚠ Warning: Video exceeds {threshold // 60} minutes[/yellow bold]"
        )

    border_style = "yellow" if is_long else "green"

    console.print(
        Panel.fit(
            "\n".join(lines),
            title="Video Preview",
            border_style=border_style,
        )
    )


def _prompt_manual_url(max_attempts: int = 3) -> Optional[str]:
    """Prompt for manual URL, validate format, return URL or None.

    Args:
        max_attempts: Maximum number of validation attempts

    Returns:
        Valid YouTube URL or None if cancelled
    """
    for attempt in range(max_attempts):
        try:
            url = input("Enter YouTube URL (or press Enter to cancel): ").strip()
        except (EOFError, KeyboardInterrupt):
            return None

        if not url:
            return None

        # Validate URL format (contains youtube.com or youtu.be)
        if "youtube.com" in url or "youtu.be" in url:
            return url

        console.print("[yellow]Invalid YouTube URL. Please enter a valid YouTube URL.[/yellow]")

    console.print("[red]Too many invalid attempts. Cancelling.[/red]")
    return None


def _delete_r2_object_safe(
    r2_client: R2Client,
    url: Optional[str],
    description: str,
    console: Console,
) -> None:
    """Safely delete R2 object, showing status and handling errors.

    Args:
        r2_client: R2 client instance
        url: S3 URL of object to delete
        description: Human-readable description for console output
        console: Rich console instance
    """
    if not url:
        return
    try:
        _, key = R2Client.parse_s3_url(url)
        r2_client.delete_file(key)
        console.print(f"[green]✓ Deleted {description}[/green]")
    except Exception as e:
        console.print(f"[yellow]⚠ Could not delete {description}: {e}[/yellow]")


def _delete_recording_and_files(
    db_client: DatabaseClient,
    r2_client: R2Client,
    recording: Recording,
    console: Console,
) -> None:
    """Delete recording from DB and R2. Shared by delete command and --force flag.

    Args:
        db_client: Database client instance
        r2_client: R2 client instance
        recording: Recording to delete
        console: Rich console instance
    """
    # Delete R2 files
    _delete_r2_object_safe(r2_client, recording.r2_audio_url, "audio file", console)
    _delete_r2_object_safe(r2_client, recording.r2_stems_url, "stems file", console)
    _delete_r2_object_safe(r2_client, recording.r2_lrc_url, "LRC file", console)

    # Delete DB record
    db_client.delete_recording(recording.hash_prefix)


def _soft_delete_recording_only(
    db_client: DatabaseClient,
    recording: Recording,
    console: Console,
) -> None:
    """Soft-delete a recording row while preserving R2 assets."""
    db_client.delete_recording(recording.hash_prefix)
    console.print(
        f"[green]✓ Soft-deleted {recording.hash_prefix}; R2 assets were preserved for maintenance review.[/green]"
    )


def _get_single_active_recording_for_song(
    db_client: DatabaseClient,
    song_id: str,
    console: Console,
) -> Optional[Recording]:
    """Return the only active recording for a song or refuse ambiguous matches."""
    recordings = db_client.list_active_recordings_by_song(song_id)
    if len(recordings) > 1:
        hashes = ", ".join(recording.hash_prefix for recording in recordings)
        console.print(
            f"[red]Multiple active recordings found for {song_id}: {hashes}. "
            "Use a hash-prefix targeted command where available.[/red]"
        )
        raise typer.Exit(1)
    return recordings[0] if recordings else None


def _format_size_mb(bytes: Optional[int]) -> str:
    """Format bytes as MB with 2 decimal places.

    Args:
        bytes: Size in bytes

    Returns:
        Formatted string like "6.97 MB"
    """
    if bytes is None:
        return "-- MB"
    mb = bytes / (1024 * 1024)
    return f"{mb:.2f} MB"


def _format_duration(seconds: Optional[float]) -> str:
    """Format duration as MM:SS.

    Args:
        seconds: Duration in seconds

    Returns:
        Formatted string like "3:45"
    """
    if seconds is None:
        return "--:--"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"


def _colorize_status(status: str) -> str:
    """Get Rich markup for status.

    Args:
        status: Status string

    Returns:
        Rich markup string
    """
    if status == "completed":
        return f"[green]{status}[/green]"
    elif status == "processing":
        return f"[yellow]{status}[/yellow]"
    elif status == "failed":
        return f"[red]{status}[/red]"
    else:
        return f"[dim]{status}[/dim]"


def _format_lrc_source(lrc_source: Optional[str]) -> str:
    """Map recordings.lrc_source provenance to a human-friendly label."""
    mapping = {
        "youtube_transcript": "YouTube transcript",
        "youtube_transcript_asr_tail": "YouTube transcript + ASR tail",
        "qwen3_asr": "Qwen3 ASR",
        "whisper_asr": "Whisper ASR",
        "forced_alignment": "Forced alignment",
        "manual_upload": "Manual upload",
        "llm_edit": "LLM edit",
        "r2_preexisting": "R2 pre-existing",
    }
    if lrc_source is None:
        return "- unknown (legacy) -"
    return mapping.get(lrc_source, lrc_source)


# Compact labels for narrow table columns (e.g. the feedback queue).
_LRC_SOURCE_ABBREVIATIONS = {
    "youtube_transcript": "YT",
    "youtube_transcript_asr_tail": "YT+tail",
    "qwen3_asr": "Qwen3",
    "whisper_asr": "Whisper",
    "forced_alignment": "Align",
    "manual_upload": "Manual",
    "llm_edit": "LLM",
    "r2_preexisting": "R2",
}


def _format_lrc_source_short(lrc_source: Optional[str]) -> str:
    """Abbreviated provenance label; blank for NULL (legacy) rows.

    Unknown values pass through verbatim so a new provenance string is still
    visible (the column ellipsizes) rather than silently dropped.
    """
    if lrc_source is None:
        return ""
    return _LRC_SOURCE_ABBREVIATIONS.get(lrc_source, lrc_source)


def _read_albums_from_file(path: Path) -> list[str]:
    """Read album name filters from a file, one per line.

    Blank lines and lines starting with ``#`` are ignored. Exits with an error
    if the file cannot be read or yields no album names (an empty selection
    would silently mean "no filter" and select the whole library).

    Args:
        path: Path to the album file

    Returns:
        List of stripped album name filters
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        console.print(f"[red]Could not read album file: {path}: {e}[/red]")
        raise typer.Exit(1)
    albums = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            albums.append(line)
    if not albums:
        console.print(f"[red]Album file contains no album names: {path}[/red]")
        raise typer.Exit(1)
    return albums


def _list_column_caps(
    width: int, extra_col: bool = False, components_col: bool = False
) -> tuple[int, int, Optional[int], int]:
    """Compute column caps for the audio list table so no column collapses or wraps.

    All list-table columns render ``no_wrap=True`` and every column is capped,
    so the total width stays bounded; Rich's layout gives no_wrap columns their
    max content width first, so without caps the 54-char Song ID starves Album
    and Song Title into empty bordered columns.

    The ladder below is the measured envelope (probed against live data, 41
    published rows, at W=95..200): each tuple is the best (text_cap, id_cap,
    filename_cap) that renders with all headers intact, no empty columns, and
    single-line rows. Song ID shrinks before text; Filename appears only once
    text and ID both max out (width >= ~147).

    Returns ``(text_cap, song_id_cap, updated_cap, filename_cap_or_None)``.
    ``updated_cap`` is the Updated column max width (only used when
    ``extra_col``); the caller passes it to the Updated column's max_width.
    When ``components_col`` is True the fixed Comp-column reserve is subtracted
    from ``width`` before the ladder is applied, so the returned caps stay
    within the real table width.
    """
    # A Comp column costs a fixed 8 cells (max_width 4 + Rich padding + slack);
    # reserve them by running the measured ladder against the reduced width.
    if components_col:
        width = max(width - 8, 60)
    TEXT_MAX = 18  # fits CJK title 主啊，我要跟隨祢 (16) + ellipsis headroom
    ID_MAX, ID_MIN = 36, 12
    # Updated column max width (sort=updated only): 12 cells below 120 cols,
    # else 16. Verified: 111 needs upd 12; 120+ renders full 16.
    updated_cap = 16 if width >= 120 else 12
    if extra_col:
        # Verified: 111 → (11, 11, upd12); 120 → (13, 12, upd16);
        # 130 → (18, 14); 140 → (18, 24); 160+ → (18, 36). Below 111
        # the Updated column forces header clipping regardless — degrade
        # gracefully (rich ellipsizes instead of leaving empty columns).
        if width >= 160:
            return TEXT_MAX, ID_MAX, updated_cap, None
        if width >= 130:
            return TEXT_MAX, max(12, min(ID_MAX, width - 116)), updated_cap, None
        if width >= 120:
            return 13, ID_MIN, updated_cap, None
        if width >= 111:
            return 11, 11, 12, None
        return 11, 11, 9, None
    # No Updated column. Song ID shrinks first; Filename only appears once
    # text_cap and id_cap are both maxed. Verified: 111 → (18, 12);
    # 120 → (18, 21); 130 → (18, 31); 140 → (18, 36); 150 → fn 14;
    # 160 → fn 24; 200 → fn 64. Below 111: 105 → (14, 12); 100 → (12, 11).
    if width >= 111:
        id_cap = max(ID_MIN, min(ID_MAX, width - 99))
        fn_cap = width - 136 if width >= 147 else None
        return TEXT_MAX, id_cap, updated_cap, fn_cap
    if width >= 105:
        return 14, ID_MIN, updated_cap, None
    if width >= 100:
        return 12, 11, updated_cap, None
    # Below 100 nothing fits without clipping headers; degrade gracefully.
    return 12, 11, 9, None


def _unusable_rows(
    enriched: Sequence[tuple[Recording, Optional[str], Optional[str], Optional[str]]],
    limit: Optional[int],
) -> list[tuple[Recording, Optional[str], Optional[str], Optional[str]]]:
    """Keep only rows whose Arrange gate fails, then apply ``limit``.

    ``audio list --structure present`` is a SQL presence test (both columns
    non-empty), which over-reports: a Recording can store ``sections`` +
    ``beats`` and still fail ``buildSnappedSteps`` (one collapsed section
    disables Arrange for the whole Recording). This is the snap-aware
    complement, so ``--limit`` must slice AFTER evaluation -- a SQL ``LIMIT``
    would drop rows that look present but are unusable.
    """
    kept = [
        row for row in enriched if evaluate_recording_structure(row[0]).verdict != "arrangeable"
    ]
    return kept[:limit] if limit else kept


def _display_truncate(value: str, cap: int) -> str:
    """Truncate ``value`` to at most ``cap`` display cells, CJK-aware.

    Unlike the char-count-based ``_truncate`` in users.py, this measures via
    ``rich.cells.cell_len`` so CJK double-width characters don't overflow the
    panel line.
    """
    if cell_len(value) <= cap:
        return value
    if cap <= 1:
        return "…"[: max(cap, 0)]
    # Drop characters from the tail until the ellipsis fits within cap.
    out = value
    while cell_len(out) > cap - 1:
        out = out[:-1]
    return out + "…"


def _submit_analysis_job(
    recording: Recording,
    analysis_url: str,
    db_client: DatabaseClient,
    console: Console,
    force: bool = False,
    no_stems: bool = False,
) -> Optional[str]:
    """Submit analysis job for a recording.

    Args:
        recording: Recording to analyze
        analysis_url: Analysis service URL
        db_client: Database client for storing results
        console: Rich console for output
        force: Force re-analysis if already completed
        no_stems: Skip stem separation

    Returns:
        Job ID if submission succeeded, None otherwise
    """
    try:
        client = AnalysisClient(analysis_url)
        job = client.submit_analysis(
            audio_url=recording.r2_audio_url,
            content_hash=recording.content_hash,
            generate_stems=not no_stems,
            force=force,
        )

        # Update DB
        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            analysis_status="processing",
            analysis_job_id=job.job_id,
        )

        console.print(f"[green]Analysis submitted (job: {job.job_id})[/green]")
        return job.job_id
    except AnalysisServiceError as e:
        if e.status_code == 401:
            console.print(f"[yellow]⚠ Authentication failed for analysis: {e}[/yellow]")
        else:
            console.print(f"[yellow]⚠ Failed to submit analysis: {e}[/yellow]")
        return None
    except ValueError as e:
        console.print(f"[yellow]⚠ Analysis service not configured: {e}[/yellow]")
        return None


def _structured_lyrics_has_sections(raw: Optional[str]) -> bool:
    """True when ``raw`` is JSON holding a dict with a non-empty ``sections`` list."""
    if not raw:
        return False
    try:
        existing = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(existing, dict) and bool(existing.get("sections"))


def _backfill_lyrics_for_song(
    *,
    song_id: str,
    db_client: DatabaseClient,
    console: Console,
    url: Optional[str] = None,
    use_llm: bool = True,
    structured_lyrics_source: str = "auto",
) -> str:
    """Backfill structured lyrics for an existing recording.

    Fetches structured lyrics per ``structured_lyrics_source`` (youtube /
    zanmei / auto) and persists the result via
    ``update_recording_structured_lyrics()``. Does NOT download audio or
    touch R2.

    Args:
        song_id: Song ID whose recording to backfill.
        db_client: Database client.
        console: Rich console for output.
        url: Optional YouTube URL override. Falls back to
            ``recording.youtube_url`` (only used for the youtube source).
        structured_lyrics_source: 'youtube' | 'zanmei' | 'auto'.

    Returns:
        ``"written"`` when the fetched structured lyrics were persisted;
        ``"kept"`` when the fetch produced no sections and the recording
        already had parsed sections, so the existing row was left untouched.
    """
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(
            f"[red]No recording found for {song_id}. "
            f"Run 'sow-admin audio download {song_id}' first.[/red]"
        )
        raise typer.Exit(1)
    ensure_reprocessable(
        recording, song_id=song_id, action="backfill structured lyrics", console=console
    )

    yt_url = url or recording.youtube_url
    if structured_lyrics_source != "zanmei" and not yt_url:
        console.print(
            f"[red]No YouTube URL available for {song_id}. "
            f"Use --url to specify one or --structured-lyrics-source zanmei.[/red]"
        )
        raise typer.Exit(1)

    song = db_client.get_song(song_id)
    song_title = song.title if song else song_id
    band = song.composer if song else None
    console.print(f"[cyan]Song:[/cyan] {song_title}")
    console.print(f"[cyan]Hash Prefix:[/cyan] {recording.hash_prefix}")
    console.print(f"[cyan]Lyrics source:[/cyan] {structured_lyrics_source}")
    if yt_url:
        console.print(f"[cyan]YouTube URL:[/cyan] {yt_url}")

    structured_raw, structured_json_str, source_used = fetch_structured_lyrics(
        youtube_url=yt_url,
        song_title=song_title,
        band=band,
        source=structured_lyrics_source,
        use_llm=use_llm,
        console=console,
    )

    if not structured_json_str and _structured_lyrics_has_sections(recording.structured_lyrics):
        console.print(
            f"[yellow]Kept existing structured lyrics — no sections found from "
            f"{source_used}.[/yellow]"
        )
        log_change(
            "structured_lyrics_keep",
            song_id=song_id,
            hash_prefix=recording.hash_prefix,
            via="audio_fetch",
            source=source_used,
        )
        return "kept"

    db_client.update_recording_structured_lyrics(
        hash_prefix=recording.hash_prefix,
        structured_lyrics_raw=structured_raw,
        structured_lyrics=structured_json_str,
    )

    if structured_json_str:
        structured_json = json.loads(structured_json_str)
    else:
        structured_json = None
    log_change(
        "structured_lyrics_save",
        song_id=song_id,
        hash_prefix=recording.hash_prefix,
        via="audio_fetch",
        sections=(
            len(structured_json["sections"])
            if structured_json and structured_json.get("sections")
            else 0
        ),
    )
    if structured_json and structured_json.get("sections"):
        num_sections = len(structured_json["sections"])
        console.print(
            f"[green]Backfilled structured lyrics ({source_used}): "
            f"{num_sections} section(s).[/green]"
        )
    else:
        console.print(
            f"[yellow]No section tags found from {source_used} — stored raw only.[/yellow]"
        )

    console.print(
        f"[dim]Run 'sow-admin audio show {song_id}' to verify or "
        f"'sow-admin lyrics generate {song_id}' to re-generate LRC.[/dim]"
    )
    return "written"


def import_youtube_audio_for_song(
    *,
    song_id: str,
    youtube_url: str | None,
    config: AdminConfig,
    db_client: DatabaseClient,
    console: Console,
    force: bool = False,
    skip_video_confirm: bool = False,
    analyze: bool = False,
    generate_lyrics: bool = False,
    components: bool = False,
    use_llm: bool = True,
    structured_lyrics_source: str = "auto",
) -> Recording | None:
    """Import a YouTube-backed recording for an existing song."""
    song = db_client.get_song(song_id)
    if not song:
        console.print(f"[red]Song not found: {song_id}[/red]")
        raise typer.Exit(1)

    console.print(f"[cyan]Song:[/cyan] {song.title}")
    if song.composer:
        console.print(f"[cyan]Composer:[/cyan] {song.composer}")
    if song.album_name:
        console.print(f"[cyan]Album:[/cyan] {song.album_name}")

    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    existing = _get_single_active_recording_for_song(db_client, song_id, console)
    ensure_reprocessable(
        existing, song_id=song_id, action="replace the recording audio", console=console
    )
    if existing:
        if not force:
            console.print(
                f"[yellow]Recording already exists for this song "
                f"(hash: {existing.hash_prefix}). Use --force to replace.[/yellow]"
            )
            raise typer.Exit(0)
        console.print(
            f"[cyan]Replacement mode: existing recording {existing.hash_prefix} will stay active "
            "until the new recording is safely persisted.[/cyan]"
        )

    downloader = YouTubeDownloader()
    is_direct_url = bool(youtube_url)
    if youtube_url:
        search_or_url = youtube_url
        console.print(f"[dim]Using provided URL: {youtube_url}[/dim]")
    else:
        album_for_query = song.album_name
        if song.title == song.album_name:
            album_for_query = None
        query = downloader.build_search_query(
            title=song.title,
            composer=song.composer,
            album=album_for_query,
            suffix=OFFICIAL_LYRICS_SUFFIX,
        )
        console.print(f"[dim]Search query: {query}[/dim]")
        search_or_url = query

    console.print("[cyan]Previewing video...[/cyan]")
    try:
        if is_direct_url:
            video_info = downloader.preview_video(search_or_url)
        else:
            video_info = downloader.preview_video(
                search_or_url, max_results=5, song_title=song.title
            )
    except RuntimeError as e:
        console.print(f"[red]Failed to preview video: {e}[/red]")
        raise typer.Exit(1)

    if video_info is None:
        if is_direct_url:
            console.print("[red]No results found.[/red]")
            console.print("[dim]Try using --url to provide a direct YouTube URL.[/dim]")
            raise typer.Exit(1)
        console.print("[yellow]No matching title found in top 5 results.[/yellow]")
        video_info = None

    if video_info is not None:
        _display_video_preview(video_info, console)

        video_title = video_info.get("title") if video_info else None
        if is_direct_url:
            bracket_content = _extract_bracket_content(video_title) or video_title
            if bracket_content and not _titles_match(song.title, video_title):
                console.print(
                    f"[yellow]⚠ Title mismatch: expected '{song.title}', got '{bracket_content}' from video '{video_title}'[/yellow]"
                )
                console.print(
                    "[yellow]  This may be the wrong video. Consider using --url to specify the correct video.[/yellow]"
                )

    download_confirmed = skip_video_confirm
    if not skip_video_confirm and video_info is not None:
        download_confirmed = prompt_confirmation("Download this video?")

    if not download_confirmed:
        if video_info is not None:
            console.print("[yellow]Auto-selected video rejected.[/yellow]")
        manual_url = _prompt_manual_url()
        if not manual_url:
            console.print("[yellow]Download cancelled.[/yellow]")
            raise typer.Exit(0)

        console.print("[cyan]Previewing manual URL...[/cyan]")
        try:
            video_info = downloader.preview_video(manual_url)
        except RuntimeError as e:
            console.print(f"[red]Failed to preview video: {e}[/red]")
            raise typer.Exit(1)

        if video_info is None:
            console.print("[red]No results found for manual URL.[/red]")
            raise typer.Exit(1)

        _display_video_preview(video_info, console)
        video_title = video_info.get("title") if video_info else None
        bracket_content = _extract_bracket_content(video_title) or video_title
        if bracket_content and not _titles_match(song.title, video_title):
            console.print(
                f"[yellow]⚠ Title mismatch: expected '{song.title}', got '{bracket_content}' from video '{video_title}'[/yellow]"
            )
            console.print("[yellow]  This may be the wrong video.[/yellow]")

        if not prompt_confirmation("Download this video?"):
            console.print("[yellow]Download cancelled.[/yellow]")
            raise typer.Exit(0)

        search_or_url = manual_url
        is_direct_url = True

    # Fetch structured lyrics per source (D4, D5). Non-fatal: failures here
    # must not block the download. Use the URL resolved by video preview; a
    # bare search query is not a URL (yt-dlp generic extractor rejects it),
    # so skip the metadata call when no URL is available.
    youtube_for_lyrics: Optional[str] = None
    if structured_lyrics_source != "zanmei":
        if video_info and video_info.get("webpage_url"):
            youtube_for_lyrics = video_info["webpage_url"]
        elif search_or_url.startswith(("http://", "https://", "www.", "youtube.com", "youtu.be")):
            youtube_for_lyrics = search_or_url
    structured_raw, structured_json_str, lyrics_source_used = fetch_structured_lyrics(
        youtube_url=youtube_for_lyrics,
        song_title=song.title,
        band=song.composer,
        source=structured_lyrics_source,
        use_llm=use_llm,
        console=console,
    )

    # Mirror _backfill_lyrics_for_song's outcome reporting. This fetch is
    # non-fatal and was silent, so a transient metadata failure or an
    # empty-sections LLM result saved NULL structured lyrics invisibly
    # (2026-09-05 ibelieve_wo_xiang_xin incident).
    if structured_json_str:
        structured_json = json.loads(structured_json_str)
    else:
        structured_json = None
    if structured_json and structured_json.get("sections"):
        num_sections = len(structured_json["sections"])
        console.print(
            f"[green]Structured lyrics ({lyrics_source_used}): {num_sections} section(s).[/green]"
        )
    else:
        console.print(
            f"[yellow]No section tags found from {lyrics_source_used} — stored raw only.[/yellow]"
        )
        console.print(
            f"[dim]If this is unexpected, retry with "
            f"'sow-admin audio download {song_id} --backfill-lyrics'.[/dim]"
        )

    console.print("[cyan]Downloading audio from YouTube...[/cyan]")
    try:
        if search_or_url.startswith(("http://", "https://", "www.", "youtube.com", "youtu.be")):
            audio_path = downloader.download_by_url(search_or_url)
        else:
            audio_path = downloader.download(search_or_url, max_results=5, song_title=song.title)
    except RuntimeError as e:
        console.print(f"[red]Download failed: {e}[/red]")
        raise typer.Exit(1)

    file_size = audio_path.stat().st_size
    console.print(f"[green]Downloaded: {audio_path.name}[/green]")
    console.print(f"[dim]File size: {_format_size_mb(file_size)}[/dim]")

    content_hash = compute_file_hash(audio_path)
    prefix = get_hash_prefix(content_hash)
    console.print(f"[dim]Hash prefix: {prefix}[/dim]")

    duration = probe_duration(audio_path)
    if duration:
        console.print(f"[dim]Duration: {duration:.1f}s[/dim]")
    else:
        console.print("[yellow]Could not probe audio duration[/yellow]")

    console.print("[cyan]Uploading to R2...[/cyan]")
    try:
        r2_url = r2_client.upload_audio(audio_path, prefix)
        console.print(f"[green]Uploaded: {r2_url}[/green]")
    except Exception as e:
        console.print(f"[red]Upload failed: {e}[/red]")
        raise typer.Exit(1)
    finally:
        audio_path.unlink(missing_ok=True)

    recording = Recording(
        content_hash=content_hash,
        hash_prefix=prefix,
        song_id=song_id,
        original_filename=audio_path.name,
        file_size_bytes=file_size,
        imported_at=datetime.now().isoformat(),
        r2_audio_url=r2_url,
        download_status="completed",
        youtube_url=video_info.get("webpage_url"),
        structured_lyrics_raw=structured_raw,
        structured_lyrics=structured_json_str,
        duration_seconds=duration,
    )
    if existing and force:
        updated_items = db_client.replace_recording_after_import(existing.hash_prefix, recording)
        if existing.hash_prefix == recording.hash_prefix:
            console.print(
                f"[green]Recording refreshed; same hash {recording.hash_prefix}, "
                "no songset references changed.[/green]"
            )
        else:
            console.print(
                f"[green]Replacement saved; updated {updated_items} songset item reference(s) and "
                f"soft-deleted old recording {existing.hash_prefix}.[/green]"
            )
    else:
        db_client.insert_recording(recording)
    console.print(f"[green]Recording saved (hash_prefix: {prefix})[/green]")

    if analyze:
        console.print("[cyan]Submitting for analysis...[/cyan]")
        _submit_analysis_job(
            recording=recording,
            analysis_url=config.analysis_url,
            db_client=db_client,
            console=console,
            force=False,
            no_stems=False,
        )

    if generate_lyrics:
        console.print("[cyan]Submitting for lyrics generation...[/cyan]")
        submit_lrc_job(
            song_id=song_id,
            recording=recording,
            analysis_url=config.analysis_url,
            db_client=db_client,
            console=console,
            force=False,
            whisper_model="large-v3",
            language="auto",
            no_vocals=False,
        )

    if components:
        console.print("[cyan]Submitting for component analysis...[/cyan]")
        _submit_component_analysis_job(
            recording=recording,
            song_id=song_id,
            analysis_url=config.analysis_url,
            db_client=db_client,
            console=console,
            config=config,
            force=False,
            wait=False,
            snap_to_downbeat=False,
            energy_aware_roles=False,
            use_stems=False,
            classify_theme=False,
            classify_vocal_posture=False,
        )

    return recording


def _backfill_lyrics_batch(
    *,
    db_client: DatabaseClient,
    console: Console,
    url: Optional[str] = None,
    skip_confirm: bool = False,
    use_llm: bool = True,
    structured_lyrics_source: str = "auto",
    force: bool = False,
) -> None:
    """Backfill structured lyrics for multiple songs from stdin.

    Reads song IDs from stdin (one per line). For each song, looks up the
    existing recording and fetches structured lyrics per
    ``structured_lyrics_source``. Per-song failures are reported but do not
    abort the batch.

    Records that already have parsed sections are skipped unless ``force``
    is set; ``force`` refetches every ID. A forced refetch that finds no
    sections keeps the existing structured JSON instead of wiping it.
    """
    song_ids = read_song_ids_from_stdin()

    if not song_ids:
        console.print("[yellow]No song IDs provided via stdin[/yellow]")
        raise typer.Exit(0)

    console.print(f"[cyan]Batch backfill structured lyrics for {len(song_ids)} song(s)...[/cyan]")

    # Batch-level confirmation so each per-song call doesn't prompt.
    if not skip_confirm:
        confirmed = prompt_confirmation(f"Backfill lyrics for {len(song_ids)} song(s)?")
        if not confirmed:
            console.print("[yellow]Batch backfill cancelled.[/yellow]")
            raise typer.Exit(0)

    success = 0
    kept = 0
    skipped = 0
    failed = 0
    for idx, sid in enumerate(song_ids, 1):
        console.rule(f"[bold cyan][{idx}/{len(song_ids)}] {sid}")
        try:
            recording = db_client.get_recording_by_song_id(sid)
            if recording and is_published(recording):
                console.print(
                    f"[yellow]~ Skipped (published): {sid} — demote with "
                    f"'sow-admin audio set-visibility {sid} --status review'[/yellow]"
                )
                skipped += 1
                continue
            # Skip-if-present unless --force; --force refetches every ID.
            if not force and recording and _structured_lyrics_has_sections(
                recording.structured_lyrics
            ):
                console.print(
                    f"[yellow]~ Skipped (already has structured lyrics): {sid}[/yellow]"
                )
                skipped += 1
                continue
            outcome = _backfill_lyrics_for_song(
                song_id=sid,
                db_client=db_client,
                console=console,
                url=url,
                use_llm=use_llm,
                structured_lyrics_source=structured_lyrics_source,
            )
            if outcome == "kept":
                kept += 1
            else:
                success += 1
        except typer.Exit as e:
            if e.exit_code == 0:
                console.print(f"[yellow]~ Skipped: {sid}[/yellow]")
            else:
                failed += 1
        except Exception as e:
            failed += 1
            console.print(f"[red]✗ Failed: {sid}: {e}[/red]")

    console.print()
    console.print(
        f"[bold]Summary:[/bold] {success} backfilled, {kept} kept (no sections found), "
        f"{skipped} skipped, {failed} failed"
    )


def _download_audio_batch(
    *,
    config: AdminConfig,
    db_client: DatabaseClient,
    console: Console,
    dry_run: bool,
    force: bool,
    skip_confirm: bool,
    analyze: bool,
    generate_lyrics: bool,
    components: bool,
    use_llm: bool = True,
    structured_lyrics_source: str = "auto",
) -> None:
    """Download audio from YouTube for multiple songs read from stdin.

    Resolves songs and existing recordings up-front so the dry-run preview
    and batch confirmation can summarize the work before any network calls.
    Per-song video preview confirmations are bypassed; the batch-level
    confirmation (gated by --yes) is authoritative.
    """
    song_ids = read_song_ids_from_stdin()

    if not song_ids:
        console.print("[yellow]No song IDs provided via stdin[/yellow]")
        raise typer.Exit(0)

    console.print(f"[cyan]Batch download for {len(song_ids)} song(s)...[/cyan]")

    eligible: list[tuple[str, Song, Optional[Recording]]] = []
    not_found: list[str] = []
    for sid in song_ids:
        song = db_client.get_song(sid)
        if not song:
            not_found.append(sid)
            continue
        try:
            existing = _get_single_active_recording_for_song(db_client, sid, console)
        except typer.Exit:
            # Ambiguous active recordings — treat as not eligible for batch.
            not_found.append(sid)
            continue
        eligible.append((sid, song, existing))

    if not_found:
        preview = ", ".join(not_found[:5])
        suffix = "..." if len(not_found) > 5 else ""
        console.print(
            f"[yellow]Song not found (or ambiguous recording) for {len(not_found)} id(s): "
            f"{preview}{suffix}[/yellow]"
        )

    if not eligible:
        console.print("[yellow]No valid songs to download.[/yellow]")
        raise typer.Exit(0)

    already_present: list[tuple[str, Song]] = []
    protected: list[tuple[str, Song]] = []
    to_download: list[tuple[str, Song]] = []
    for sid, song, existing in eligible:
        if existing and is_published(existing):
            protected.append((sid, song))
        elif existing and not force:
            already_present.append((sid, song))
        else:
            to_download.append((sid, song))

    if already_present:
        console.print(
            f"[yellow]Recording already exists for {len(already_present)} song(s); "
            "use --force to replace. Skipping:[/yellow]"
        )
        for sid, song in already_present[:10]:
            console.print(f"  • {sid}: {song.title}")
        if len(already_present) > 10:
            console.print(f"  ... and {len(already_present) - 10} more")

    if protected:
        console.print(
            f"[yellow]Protected {len(protected)} published recording(s); demote first:[/yellow]"
        )
        for sid, song in protected:
            console.print(
                f"  • {sid}: {song.title} — sow-admin audio set-visibility {sid} --status review"
            )

    if dry_run:
        if to_download:
            console.print()
            console.print(f"[cyan]Dry-run preview ({len(to_download)} to download):[/cyan]")
            for sid, song in to_download[:10]:
                console.print(f"  • {sid}: {song.title}")
            if len(to_download) > 10:
                console.print(f"  ... and {len(to_download) - 10} more")
        else:
            console.print(
                "[yellow]No songs would be downloaded (recordings already present).[/yellow]"
            )
        console.print(
            f"\n[bold]Summary:[/bold] {len(to_download)} to download, "
            f"{len(already_present)} skipped (already present), "
            f"{len(protected)} protected (published), "
            f"{len(not_found)} not found"
        )
        return

    if not to_download:
        console.print("[yellow]No songs to download (recordings already present).[/yellow]")
        raise typer.Exit(0)

    info_lines = [
        f"[cyan]Count:[/cyan] {len(to_download)} song(s) to download",
        f"[cyan]Already present (skipped):[/cyan] {len(already_present)}",
        f"[cyan]Not found:[/cyan] {len(not_found)}",
    ]
    if force:
        info_lines.append("[yellow]--force: existing recordings will be replaced.[/yellow]")
    post_flags = []
    if analyze:
        post_flags.append("analyze")
    if generate_lyrics:
        post_flags.append("generate-lyrics")
    if components:
        post_flags.append("components")
    if post_flags:
        info_lines.append(f"[cyan]Post-download submit:[/cyan] {', '.join(post_flags)}")

    console.print(Panel.fit("\n".join(info_lines), title="Batch Download", border_style="cyan"))

    if not skip_confirm:
        confirmed = prompt_confirmation(f"Download {len(to_download)} song(s)?")
        if not confirmed:
            console.print("[yellow]Batch download cancelled.[/yellow]")
            raise typer.Exit(0)

    success = 0
    failed = 0
    for idx, (sid, song) in enumerate(to_download, 1):
        console.rule(f"[bold cyan][{idx}/{len(to_download)}] {sid}: {song.title}")
        try:
            import_youtube_audio_for_song(
                song_id=sid,
                youtube_url=None,
                config=config,
                db_client=db_client,
                console=console,
                force=force,
                # Bypass per-song video confirmation; the batch-level
                # confirmation above is authoritative.
                skip_video_confirm=True,
                analyze=analyze,
                generate_lyrics=generate_lyrics,
                components=components,
                use_llm=use_llm,
                structured_lyrics_source=structured_lyrics_source,
            )
            success += 1
            console.print(f"[green]✓ Downloaded: {sid} ({song.title})[/green]")
        except typer.Exit as e:
            if e.exit_code == 0:
                console.print(f"[yellow]~ Skipped: {sid} ({song.title})[/yellow]")
            else:
                failed += 1
                console.print(f"[red]✗ Failed: {sid} ({song.title})[/red]")
        except Exception as e:
            failed += 1
            console.print(f"[red]✗ Failed: {sid} ({song.title}): {e}[/red]")

    console.print()
    summary_parts = [
        f"[bold]Summary:[/bold] {success} downloaded",
        f"{failed} failed",
    ]
    if already_present:
        summary_parts.append(f"{len(already_present)} skipped (already present)")
    if protected:
        summary_parts.append(f"{len(protected)} protected (published)")
    if not_found:
        summary_parts.append(f"{len(not_found)} not found")
    console.print(", ".join(summary_parts))


@app.command("download")
def download_audio(
    song_id: Optional[str] = typer.Argument(None, help="Song ID to download audio for"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without downloading"),
    url: Optional[str] = typer.Option(None, "--url", "-u", help="Direct YouTube URL (skip search)"),
    skip_confirm: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help=(
            "Replace existing recording if it exists; with --backfill-lyrics, "
            "refetch and overwrite existing structured lyrics"
        ),
    ),
    analyze: bool = typer.Option(
        False, "--analyze", "-a", help="Submit for analysis after download"
    ),
    generate_lyrics: bool = typer.Option(
        False, "--generate-lyrics", "-l", help="Submit for lyrics generation after download"
    ),
    components: bool = typer.Option(
        False, "--components", help="Submit for component analysis after download"
    ),
    all: bool = typer.Option(
        False, "--all", "-A", help="Submit for analysis, LRC, and components after download"
    ),
    backfill_lyrics: bool = typer.Option(
        False,
        "--backfill-lyrics",
        help="Only fetch structured lyrics from YouTube for an existing recording (no audio download)",
    ),
    use_llm: bool = typer.Option(
        True,
        "--llm/--no-llm",
        help=(
            "Use LLM to extract/cleanup structured lyrics (default: on). "
            "--no-llm falls back to the regex heuristic only. When LLM is "
            "enabled but SOW_LLM_API_KEY/SOW_LLM_MODEL are unset, the command "
            "exits non-zero."
        ),
    ),
    structured_lyrics_source: str = typer.Option(
        "auto",
        "--structured-lyrics-source",
        help=(
            "Source for structured lyrics: 'youtube' (YouTube description), "
            "'zanmei' (zanmei.ai), or 'auto' (default: YouTube first, then "
            "zanmei.ai fallback when YouTube has no structured lyrics)."
        ),
    ),
    stdin: bool = typer.Option(
        False, "--stdin", help="Read song IDs from stdin (one per line) for batch download"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Download audio from YouTube for a song.

    Searches YouTube using the song's title, composer and album, downloads
    the top result as MP3, hashes it, uploads to R2, and persists a
    recording entry in the local database.

    Use --analyze, --generate-lyrics, --components, or --all to automatically submit for
    processing after successful download.

    Use --backfill-lyrics to fetch structured lyrics from the YouTube
    description (or --structured-lyrics-source to choose zanmei.ai / auto)
    for an existing recording without re-downloading audio.

    For batch downloads, pipe song IDs via stdin:

        sow-admin audio list --album album1 --format ids | sow-admin audio download --stdin

    For batch structured-lyrics backfill, combine --stdin with --backfill-lyrics:

        sow-admin audio list --format ids | sow-admin audio download --stdin --backfill-lyrics --yes
    """
    if not song_id and not stdin:
        console.print("[red]Error: Either provide a song_id argument or use --stdin flag[/red]")
        raise typer.Exit(1)

    if song_id and stdin:
        console.print("[red]Error: Cannot use both song_id argument and --stdin flag[/red]")
        raise typer.Exit(1)

    if stdin and url:
        console.print("[red]Error: --url is not supported with --stdin (batch mode).[/red]")
        raise typer.Exit(1)

    valid_sources = {"auto", "youtube", "zanmei"}
    if structured_lyrics_source not in valid_sources:
        console.print(
            f"[red]Error: --structured-lyrics-source must be one of: "
            f"{', '.join(sorted(valid_sources))}[/red]"
        )
        raise typer.Exit(1)

    # --backfill-lyrics short-circuit
    if backfill_lyrics:
        if analyze or generate_lyrics or components or all:
            console.print(
                "[red]--backfill-lyrics is mutually exclusive with "
                "--analyze, --generate-lyrics, --components, --all.[/red]"
            )
            raise typer.Exit(1)
        if dry_run:
            console.print("[red]--backfill-lyrics is mutually exclusive with --dry-run.[/red]")
            raise typer.Exit(1)

        try:
            config = AdminConfig.load(config_path)
        except FileNotFoundError:
            console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
            raise typer.Exit(1)

        db_client = get_db_client(config)

        if stdin:
            if url:
                console.print("[red]--url is not supported with --stdin (batch mode).[/red]")
                raise typer.Exit(1)
            _backfill_lyrics_batch(
                db_client=db_client,
                console=console,
                skip_confirm=skip_confirm,
                use_llm=use_llm,
                structured_lyrics_source=structured_lyrics_source,
                force=force,
            )
            return

        _backfill_lyrics_for_song(
            song_id=song_id,
            db_client=db_client,
            console=console,
            url=url,
            use_llm=use_llm,
            structured_lyrics_source=structured_lyrics_source,
        )
        return

    # If --all is set, enable analyze, generate-lyrics, and components
    if all:
        analyze = True
        generate_lyrics = True
        components = True

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    if stdin:
        _download_audio_batch(
            config=config,
            db_client=db_client,
            console=console,
            dry_run=dry_run,
            force=force,
            skip_confirm=skip_confirm,
            analyze=analyze,
            generate_lyrics=generate_lyrics,
            components=components,
            use_llm=use_llm,
            structured_lyrics_source=structured_lyrics_source,
        )
        return

    if dry_run:
        song = db_client.get_song(song_id)
        if not song:
            console.print(f"[red]Song not found: {song_id}[/red]")
            raise typer.Exit(1)
        console.print(f"[cyan]Song:[/cyan] {song.title}")
        if song.composer:
            console.print(f"[cyan]Composer:[/cyan] {song.composer}")
        if song.album_name:
            console.print(f"[cyan]Album:[/cyan] {song.album_name}")
        console.print("[yellow]Dry run - no download will occur[/yellow]")
        return

    import_youtube_audio_for_song(
        song_id=song_id,
        youtube_url=url,
        config=config,
        db_client=db_client,
        console=console,
        force=force,
        skip_video_confirm=skip_confirm,
        analyze=analyze,
        generate_lyrics=generate_lyrics,
        components=components,
        use_llm=use_llm,
        structured_lyrics_source=structured_lyrics_source,
    )


@app.command("delete")
def delete_recording(
    song_id: Optional[str] = typer.Argument(None, help="Song ID to delete recording for"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    stdin: bool = typer.Option(False, "--stdin", help="Read song IDs from stdin (one per line)"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Soft-delete a recording while preserving associated R2 files.

    Marks the recording as deleted in the database. R2 assets are preserved
    so they can be reviewed, restored, or purged by maintenance commands.

    For batch deletion, pipe song IDs via stdin:

        sow-admin audio list --album album1 --format ids | sow-admin audio delete --stdin
    """
    if not song_id and not stdin:
        console.print("[red]Error: Either provide a song_id argument or use --stdin flag[/red]")
        raise typer.Exit(1)

    if song_id and stdin:
        console.print("[red]Error: Cannot use both song_id argument and --stdin flag[/red]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    if stdin:
        _delete_recordings_batch(db_client, yes, console)
    else:
        _delete_recording_single(song_id, db_client, yes, console)


def _delete_recording_single(
    song_id: str,
    db_client: DatabaseClient,
    yes: bool,
    console: Console,
) -> None:
    """Delete a single recording by song_id."""
    recording = _get_single_active_recording_for_song(db_client, song_id, console)
    if not recording:
        console.print(f"[red]No recording found for song: {song_id}[/red]")
        raise typer.Exit(1)
    ensure_reprocessable(recording, song_id=song_id, action="delete the recording", console=console)

    song = db_client.get_song(song_id)
    song_title = song.title if song else "Unknown"

    info_lines = [
        f"[cyan]Song ID:[/cyan] {song_id}",
        f"[cyan]Song Title:[/cyan] {song_title}",
        f"[cyan]Hash Prefix:[/cyan] {recording.hash_prefix}",
        f"[cyan]Filename:[/cyan] {recording.original_filename}",
        (
            f"[cyan]Size:[/cyan] {_format_size_mb(recording.file_size_bytes)}"
            if recording.file_size_bytes
            else "[cyan]Size:[/cyan] -- MB"
        ),
    ]

    info_lines.append("")
    info_lines.append("[bold]R2 Resources preserved after soft-delete:[/bold]")

    if recording.r2_audio_url:
        info_lines.append(f"  [green]✓[/green] Audio file: {recording.r2_audio_url}")
    else:
        info_lines.append("  [dim]✗ No audio file[/dim]")

    if recording.r2_stems_url:
        info_lines.append(f"  [green]✓[/green] Stems file: {recording.r2_stems_url}")
    else:
        info_lines.append("  [dim]✗ No stems file[/dim]")

    if recording.r2_lrc_url:
        info_lines.append(f"  [green]✓[/green] LRC file: {recording.r2_lrc_url}")
    else:
        info_lines.append("  [dim]✗ No LRC file[/dim]")

    console.print(
        Panel.fit(
            "\n".join(info_lines),
            title="Recording to Delete",
            border_style="yellow",
        )
    )

    if not yes:
        console.print(
            "[yellow]This soft-deletes the DB row only; R2 assets remain for maintenance review.[/yellow]"
        )
        confirmed = prompt_confirmation("Soft-delete this recording?")
        if not confirmed:
            console.print("[yellow]Deletion cancelled.[/yellow]")
            raise typer.Exit(0)

    console.print("[cyan]Soft-deleting recording...[/cyan]")
    _soft_delete_recording_only(db_client, recording, console)
    console.print(f"[green]Recording {recording.hash_prefix} soft-deleted successfully.[/green]")


def _delete_recordings_batch(
    db_client: DatabaseClient,
    yes: bool,
    console: Console,
) -> None:
    """Delete multiple recordings from stdin."""
    song_ids = read_song_ids_from_stdin()

    if not song_ids:
        console.print("[yellow]No song IDs provided via stdin[/yellow]")
        raise typer.Exit(0)

    console.print(f"[cyan]Looking up {len(song_ids)} recording(s)...[/cyan]")

    recordings_to_delete: list[tuple[str, Recording, str]] = []
    protected: list[tuple[str, Recording, str]] = []
    not_found: list[str] = []

    for sid in song_ids:
        recording = _get_single_active_recording_for_song(db_client, sid, console)
        if recording:
            song = db_client.get_song(sid)
            title = song.title if song else "Unknown"
            if is_published(recording):
                protected.append((sid, recording, title))
            else:
                recordings_to_delete.append((sid, recording, title))
        else:
            not_found.append(sid)

    if not_found:
        console.print(
            f"[yellow]No recording found for {len(not_found)} song(s): {', '.join(not_found[:5])}{'...' if len(not_found) > 5 else ''}[/yellow]"
        )

    if protected:
        console.print(
            f"[yellow]{len(protected)} published recording(s) protected — demote first:[/yellow]"
        )
        for sid, _recording, title in protected:
            console.print(
                f"  • {sid}: {title} — sow-admin audio set-visibility {sid} --status review"
            )

    if not recordings_to_delete:
        console.print("[yellow]No valid recordings to delete.[/yellow]")
        raise typer.Exit(0)

    total_size = sum(r.file_size_bytes or 0 for _, r, _ in recordings_to_delete)
    info_lines = [
        f"[cyan]Count:[/cyan] {len(recordings_to_delete)} recording(s)",
        f"[cyan]Total Size:[/cyan] {_format_size_mb(total_size)}",
        "",
        "[bold]Recordings to delete:[/bold]",
    ]
    for sid, recording, title in recordings_to_delete[:10]:
        info_lines.append(f"  • {sid}: {title}")
    if len(recordings_to_delete) > 10:
        info_lines.append(f"  ... and {len(recordings_to_delete) - 10} more")

    console.print(
        Panel.fit(
            "\n".join(info_lines),
            title="Batch Delete Recordings",
            border_style="yellow",
        )
    )

    if not yes:
        console.print(
            "[yellow]This soft-deletes DB rows only; R2 assets remain for maintenance review.[/yellow]"
        )
        confirmed = prompt_confirmation(f"Soft-delete {len(recordings_to_delete)} recording(s)?")
        if not confirmed:
            console.print("[yellow]Deletion cancelled.[/yellow]")
            raise typer.Exit(0)

    deleted_count = 0
    failed_count = 0

    for sid, recording, title in recordings_to_delete:
        try:
            _soft_delete_recording_only(db_client, recording, console)
            deleted_count += 1
            console.print(f"[green]✓ Deleted: {sid} ({title})[/green]")
        except Exception as e:
            failed_count += 1
            console.print(f"[red]✗ Failed to delete {sid}: {e}[/red]")

    console.print()
    summary = f"[bold]Summary:[/bold] {deleted_count} deleted, {failed_count} failed"
    if protected:
        summary += f", {len(protected)} protected (published)"
    console.print(summary)


@app.command("list")
def list_recordings(
    status: Optional[str] = typer.Option(
        None,
        "--status",
        help="Filter by analysis status (pending|processing|completed|failed)",
    ),
    visibility: Optional[str] = typer.Option(
        None,
        "--visibility",
        "-v",
        help="Filter by visibility status (published|review|hold|none where none = no status set)",
    ),
    album: Optional[str] = typer.Option(
        None,
        "--album",
        "-a",
        help="Filter by album name (substring, case-insensitive; matches album_name or album_series)",
    ),
    theme: Optional[str] = typer.Option(
        None,
        "--theme",
        "-t",
        help="Filter by recording-level theme (讚美|感恩|敬拜|奉獻|認罪|差遣|信心|祈禱|復興|聖靈|十字架|跟隨|none where none = no theme set)",
    ),
    lrc: Optional[str] = typer.Option(
        None,
        "--lrc",
        help="Filter by LRC status (pending|processing|completed|failed|incomplete)",
    ),
    lrc_source: Optional[str] = typer.Option(
        None,
        "--lrc-source",
        help=(
            "Filter by LRC generation source "
            "(youtube_transcript|qwen3_asr|whisper_asr|forced_alignment|manual_upload|"
            "r2_preexisting|none where none = unknown/legacy)"
        ),
    ),
    components: Optional[str] = typer.Option(
        None,
        "--components",
        help=(
            "Filter by component-analysis state: missing (no song_components rows "
            "for this recording's audio), unclassified (rows exist but essential "
            "rows lack theme/vocal_posture), complete (essential rows classified)"
        ),
    ),
    sort: str = typer.Option(
        "album",
        "--sort",
        "-s",
        help="Sort order (album|series|title|imported|updated)",
    ),
    structure: Optional[str] = typer.Option(
        None,
        "--structure",
        help=(
            "Filter by arrangement structure: missing (sections or beats absent/empty), "
            "present (both non-empty, may still fail the webapp gate), or unusable "
            "(both non-empty but the webapp Arrange gate fails)"
        ),
    ),
    format: str = typer.Option("table", "--format", "-f", help="Output format (table|ids)"),
    limit: Optional[int] = typer.Option(None, "--limit", "-l", help="Maximum number of results"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """List audio recordings.

    Display recordings from the database with optional status filtering.
    Use ``--sort`` to change sort order (default: album). Use ``--sort series``
    to sort by album series number (e.g. 敬拜讚美15 → 15). Use ``--album`` to
    filter by album name. Use ``--format ids`` for one song ID per line (pipeable).
    Use ``--components`` to filter by component-analysis state
    (missing|unclassified|complete); combine with ``--format ids`` to feed
    ``sow-admin audio components --stdin``.
    Use ``--structure`` to filter by arrangement structure
    (missing|present|unusable). ``missing`` = ``sections`` or ``beats``
    absent/empty; ``present`` = both non-empty (a SQL presence test, so it may
    still fail the webapp gate); ``unusable`` = both non-empty but
    ``buildSnappedSteps`` fails, so the Arrange button cannot open.
    ``missing`` + ``unusable`` is exactly the set of unarrangeable recordings.
    For ``unusable``, ``--limit`` applies after the gate is evaluated. The
    beat-grid backfill recipe is in ops/admin-cli/README.md.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    # Validate visibility filter
    if visibility:
        _validate_choice(visibility, VISIBILITY_FILTER_VALUES, "Invalid visibility")

    # Validate LRC status filter
    if lrc:
        valid_lrc_statuses = {"pending", "processing", "completed", "failed", "incomplete"}
        if lrc not in valid_lrc_statuses:
            console.print(
                f"[red]Invalid LRC status: {lrc}. Must be one of: {', '.join(valid_lrc_statuses)}[/red]"
            )
            raise typer.Exit(1)

    # Validate LRC source filter
    if lrc_source:
        valid_lrc_sources = {
            "youtube_transcript",
            "youtube_transcript_asr_tail",
            "qwen3_asr",
            "whisper_asr",
            "forced_alignment",
            "manual_upload",
            "r2_preexisting",
            "none",
        }
        if lrc_source not in valid_lrc_sources:
            console.print(
                f"[red]Invalid LRC source: {lrc_source}. "
                f"Must be one of: {', '.join(sorted(valid_lrc_sources))}[/red]"
            )
            raise typer.Exit(1)

    # Validate components filter
    if components:
        if components not in COMPONENTS_FILTER_VALUES:
            console.print(
                f"[red]Invalid components state: {components}. "
                f"Must be one of: {', '.join(sorted(COMPONENTS_FILTER_VALUES))}[/red]"
            )
            raise typer.Exit(1)

    # Validate structure filter
    if structure:
        if structure not in STRUCTURE_FILTER_VALUES:
            console.print(
                f"[red]Invalid structure state: {structure}. "
                f"Must be one of: {', '.join(sorted(STRUCTURE_FILTER_VALUES))}[/red]"
            )
            raise typer.Exit(1)

    # Validate theme filter
    if theme:
        valid_themes = set(SONG_COMPONENT_THEMES) | {"none"}
        if theme not in valid_themes:
            console.print(
                f"[red]Invalid theme: {theme}. Must be one of: {', '.join(sorted(valid_themes))}[/red]"
            )
            raise typer.Exit(1)

    # Validate sort option
    valid_sorts = {"album", "series", "title", "imported", "updated"}
    if sort not in valid_sorts:
        console.print(
            f"[red]Invalid sort option: {sort}. Choose from: {', '.join(sorted(valid_sorts))}[/red]"
        )
        raise typer.Exit(1)

    db_client = get_db_client(config)
    # Use the efficient method with JOIN to avoid N+1 queries
    # Album filtering and sorting are now handled at the database layer
    #
    # structure="unusable" has no SQL predicate: it is the snap-aware
    # complement of the presence test, so the SQL prefilter narrows to
    # "present" and the Arrange gate is evaluated in Python afterwards
    # (limit applied after that filter, see _unusable_rows).
    enriched = db_client.list_recordings_with_songs(
        status=status,
        visibility=visibility,
        lrc_status=lrc,
        album=album,
        theme=theme,
        lrc_source=lrc_source,
        components=components,
        structure="present" if structure == "unusable" else structure,
        sort_by=sort,
        limit=None if structure == "unusable" else limit,
    )
    if structure == "unusable":
        enriched = _unusable_rows(enriched, limit)

    if not enriched:
        console.print("[yellow]No recordings found.[/yellow]")
        return

    # Re-sort in Python because SQL ORDER BY is lexicographic; we need natural
    # sort on the embedded series number (e.g. 敬拜讚美2 before 敬拜讚美15).
    # For "album" and "title", DB sort is sufficient but we do Python sort as fallback
    if sort == "series":
        enriched.sort(key=lambda t: (_extract_series_sort_key(t[3]), t[2] or "", t[1] or ""))
    elif sort == "album":
        # DB already sorted by album, title - but re-sort for consistency with null handling
        enriched.sort(key=lambda t: (t[2] or "", t[1] or ""))
    elif sort == "title":
        enriched.sort(key=lambda t: t[1] or "")
    # "imported" — already sorted by imported_at DESC from DB

    component_counts: dict[tuple[str, str], int] = {}
    if components and format != "ids":
        component_counts = db_client.count_song_components_by_content_hash(
            [(rec.song_id, rec.content_hash) for rec, _t, _a, _s in enriched if rec.song_id]
        )

    if format == "ids":
        for rec, _title, _album, _series in enriched:
            console.print(rec.song_id if rec.song_id else rec.hash_prefix)
    else:
        # Build title with filters
        filter_parts = []
        if status:
            filter_parts.append(f"status={status}")
        if visibility:
            filter_parts.append(f"visibility={visibility}")
        if album:
            filter_parts.append(f"album={album}")
        if lrc:
            filter_parts.append(f"lrc={lrc}")
        if lrc_source:
            filter_parts.append(f"lrc_source={lrc_source}")
        if theme:
            filter_parts.append(f"theme={theme}")
        if components:
            filter_parts.append(f"components={components}")
        if structure:
            filter_parts.append(f"structure={structure}")
        filter_str = f" ({', '.join(filter_parts)})" if filter_parts else ""
        # Caps keep the flexible text columns from collapsing: Rich gives
        # no_wrap columns their max content width first, starving Album/Title.
        text_cap, id_cap, updated_cap, filename_cap = _list_column_caps(
            console.width, sort == "updated", bool(components)
        )
        table = Table(title=f"Recordings ({len(enriched)} total){filter_str}")
        table.add_column(
            "Album", style="yellow", no_wrap=True, max_width=text_cap, overflow="ellipsis"
        )
        table.add_column(
            "Song Title",
            style="green",
            no_wrap=True,
            max_width=text_cap,
            overflow="ellipsis",
        )
        table.add_column("Vis", justify="center", no_wrap=True)
        table.add_column("Duration", style="cyan", no_wrap=True)
        table.add_column("Key", style="cyan", no_wrap=True)
        table.add_column("BPM", style="magenta", justify="right", no_wrap=True)
        table.add_column(
            "Song ID", style="dim", no_wrap=True, max_width=id_cap, overflow="ellipsis"
        )
        if filename_cap is not None:
            table.add_column(
                "Filename",
                style="yellow",
                no_wrap=True,
                max_width=filename_cap,
                overflow="ellipsis",
            )
        # Comp follows Filename: rows are built append-only in this same order,
        # so column order and value order cannot drift.
        if components:
            table.add_column("Comp", style="cyan", justify="right", no_wrap=True, max_width=4)
        table.add_column("Hash Prefix", style="dim", no_wrap=True)
        if sort == "updated":
            table.add_column(
                "Updated",
                style="dim",
                no_wrap=True,
                max_width=updated_cap,
                overflow="ellipsis",
            )

        for rec, song_title, album_name, _album_series in enriched:
            song_id = rec.song_id or "-"

            # Visibility status with visual indicator
            visibility_text = format_visibility(rec.visibility_status)

            # Format duration if available (from analysis results)
            duration_str = (
                _format_duration(rec.duration_seconds) if rec.duration_seconds else "--:--"
            )

            # Musical key (combine key + mode, e.g. "C Major")
            key_parts = [p for p in (rec.musical_key, rec.musical_mode) if p]
            key_str = " ".join(key_parts) if key_parts else "--"

            # BPM rounded to nearest integer
            bpm_str = str(round(rec.tempo_bpm)) if rec.tempo_bpm is not None else "--"

            comp_str = (
                str(component_counts.get((rec.song_id, rec.content_hash), 0))
                if component_counts.get((rec.song_id, rec.content_hash))
                else "-"
            )

            row_vals = [
                album_name or "-",
                song_title or "-",
                visibility_text,
                duration_str,
                key_str,
                bpm_str,
                song_id,
            ]
            if filename_cap is not None:
                row_vals.append(rec.original_filename or "-")
            if components:
                row_vals.append(comp_str)
            row_vals.append(rec.hash_prefix)
            if sort == "updated":
                row_vals.append(rec.updated_at[:16] if rec.updated_at else "")
            table.add_row(*row_vals)

        console.print(table)
        if components in ("missing", "unclassified"):
            console.print(
                f"[dim]Pipe to components analysis: "
                f"sow-admin audio list --components {components} --format ids "
                f"| sow-admin audio components --stdin[/dim]"
            )
        console.print("[dim]● published   ◐ review   ○ hold   · none[/dim]")


def _audit_layout(width: int) -> tuple[bool, int]:
    """Pick the ``structure-audit`` table shape for a console of ``width`` cells.

    Returns ``(show_album_title, song_id_cap)``. The table has seven columns
    and Detail carries the actionable text, so the fixed-width ones are sized
    to leave it room; below 130 cells the Album/Title pair is dropped rather
    than squeezing Detail (measured: the generic ``_list_column_caps`` ladder
    gives Detail zero width at 80-120 cells, hiding the only column that says
    what to fix). Measured Detail width: 21 at 80, 53 at 120, 25 at 130, 35 at
    160.
    """
    if width >= 150:
        return True, 36
    if width >= 130:
        return True, 20
    if width >= 100:
        return False, 20
    return False, 12


@app.command("structure-audit")
def structure_audit(
    status: Optional[str] = typer.Option(
        None, "--status", help="Filter by analysis status (as audio list)"
    ),
    visibility: Optional[str] = typer.Option(
        None, "--visibility", "-v", help="Filter by visibility status (as audio list)"
    ),
    album: Optional[str] = typer.Option(
        None, "--album", "-a", help="Filter by album name (as audio list)"
    ),
    limit: Optional[int] = typer.Option(
        None, "--limit", "-l", help="Maximum non-arrangeable rows to print (after evaluation)"
    ),
    format_: str = typer.Option("table", "--format", "-f", help="Output format (table|json|ids)"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Audit which recordings can open the webapp Arrange editor (read-only).

    The webapp gate needs a duration, parsed ``sections``, parsed ``beats``,
    and a successful ``buildSnappedSteps`` -- which bails out for the WHOLE
    recording if any single section collapses to zero length when snapped to
    the nearest beat. ``audio list --structure missing`` only tests presence,
    so it cannot see that case; this command evaluates the real rule and
    reports a verdict per recording.

    Only non-arrangeable recordings are emitted (the arrangeable count appears
    in the summary), so ``--format ids`` is a ready pipeline input for the
    repair path. ``--limit`` slices that set after evaluation.

    Repair, in order, for anything that is not ``arrangeable``:
    ``sow-admin audio structure-audit --format ids | sow-admin audio
    beat-grid --stdin --include-published`` (materialise the madmom beat grids)
    then the same ids piped into ``sow-admin audio write-structure --stdin
    --include-published`` (local, free rewrite of sections+beats). Published
    recordings are written in place because arrangement data is a secondary
    feature; the flag is explicit because rewriting ``sections``/``beats``
    under an already-saved arrangement makes that arrangement stale.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    if format_ not in AUDIT_FORMAT_VALUES:
        console.print(
            f"[red]Invalid format: {format_}. "
            f"Must be one of: {', '.join(sorted(AUDIT_FORMAT_VALUES))}[/red]"
        )
        raise typer.Exit(1)

    if visibility:
        _validate_choice(visibility, VISIBILITY_FILTER_VALUES, "Invalid visibility")

    db_client = get_db_client(config)
    # limit=None: the audit must see every row so the summary counts are the
    # real split; --limit only trims the rows it prints (applied below).
    enriched = db_client.list_recordings_with_songs(
        status=status,
        visibility=visibility,
        album=album,
        sort_by="album",
        limit=None,
    )
    # SQL ORDER BY is lexicographic; mirror `audio list --sort album`.
    enriched.sort(key=lambda t: (t[2] or "", t[1] or ""))

    verdict_counts: dict[str, int] = {}
    non_arrangeable: list[
        tuple[Recording, Optional[str], Optional[str], StructureEvaluation]
    ] = []
    arrangeable = 0
    for rec, song_title, album_name, _series in enriched:
        evaluation = evaluate_recording_structure(rec)
        if evaluation.verdict == "arrangeable":
            arrangeable += 1
            continue
        verdict_counts[evaluation.verdict] = verdict_counts.get(evaluation.verdict, 0) + 1
        non_arrangeable.append((rec, song_title, album_name, evaluation))

    total = len(enriched)
    published = sum(1 for rec, _t, _a, _e in non_arrangeable if is_published(rec))
    shown = non_arrangeable[:limit] if limit else non_arrangeable

    def _summary(target: Console) -> None:
        target.print(
            f"[bold]Summary:[/bold] {arrangeable} arrangeable, "
            f"{len(non_arrangeable)} non-arrangeable ({total} recordings)"
        )
        if verdict_counts:
            target.print(
                "[dim]"
                + ", ".join(
                    f"{verdict}={verdict_counts[verdict]}" for verdict in sorted(verdict_counts)
                )
                + "[/dim]"
            )
        if limit and len(shown) < len(non_arrangeable):
            target.print(f"[dim]Showing first {len(shown)} of {len(non_arrangeable)}.[/dim]")
        target.print(
            f"[dim]Among non-arrangeable: {published} published — pass "
            f"{PUBLISHED_OVERRIDE_FLAG} to the repair commands to backfill them in place "
            f"(no demotion; rewriting sections/beats can make a saved arrangement "
            f"stale)[/dim]"
        )
        target.print(
            "[dim]Repair: sow-admin audio structure-audit --format ids "
            f"| sow-admin audio beat-grid {PUBLISHED_OVERRIDE_FLAG} --stdin  then  "
            "sow-admin audio structure-audit --format ids "
            f"| sow-admin audio write-structure {PUBLISHED_OVERRIDE_FLAG} --stdin[/dim]"
        )

    if format_ == "ids":
        for rec, _title, _album, _evaluation in shown:
            console.print(rec.song_id if rec.song_id else rec.hash_prefix)
        # stdout carries ids only; the counts are diagnostics.
        _summary(progress_console)
        return

    if format_ == "json":
        payload = [
            {
                "song_id": rec.song_id,
                "hash_prefix": rec.hash_prefix,
                "title": song_title,
                "album": album_name,
                "visibility": rec.visibility_status,
                "published": is_published(rec),
                "verdict": evaluation.verdict,
                "detail": evaluation.detail,
                "steps": len(evaluation.steps),
                "section": (
                    {
                        "label": evaluation.section.label,
                        "start": evaluation.section.start,
                        "end": evaluation.section.end,
                    }
                    if evaluation.section is not None
                    else None
                ),
            }
            for rec, song_title, album_name, evaluation in shown
        ]
        # Plain print, not Rich: Rich wraps to the console width, which would
        # corrupt the JSON for long titles/details.
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        _summary(progress_console)
        return

    if not shown:
        console.print("[green]Every recording in scope is arrangeable.[/green]")
        _summary(console)
        return

    # Seven columns do not fit a narrow terminal, and reaching for
    # _list_column_caps here would starve Detail to zero width at <=120 cells
    # (measured). Detail is the actionable column, so Album/Title -- the least
    # actionable pair -- appear only when there is room for them.
    show_identity, song_id_cap = _audit_layout(console.width)
    table = Table(title=f"Non-arrangeable recordings ({len(shown)})")
    if show_identity:
        text_cap = 18 if console.width >= 150 else 16
        table.add_column(
            "Album", style="yellow", no_wrap=True, max_width=text_cap, overflow="ellipsis"
        )
        table.add_column(
            "Title", style="green", no_wrap=True, max_width=text_cap, overflow="ellipsis"
        )
    table.add_column("Vis", justify="center", no_wrap=True)
    table.add_column("Verdict", style="red", no_wrap=True)
    # Detail is the actionable part: fold it rather than ellipsize it away.
    table.add_column("Detail", overflow="fold")
    table.add_column(
        "Song ID", style="dim", no_wrap=True, max_width=song_id_cap, overflow="ellipsis"
    )
    table.add_column("Hash Prefix", style="dim", no_wrap=True, max_width=12)
    for rec, song_title, album_name, evaluation in shown:
        row_vals = []
        if show_identity:
            row_vals.extend([album_name or "-", song_title or "-"])
        row_vals.extend(
            [
                format_visibility(rec.visibility_status),
                evaluation.verdict,
                evaluation.detail,
                rec.song_id or "-",
                rec.hash_prefix,
            ]
        )
        table.add_row(*row_vals)
    console.print(table)
    if not show_identity:
        console.print("[dim]Widen the terminal for Album/Title columns.[/dim]")
    console.print("[dim]● published   ◐ review   ○ hold   · none[/dim]")
    _summary(console)


@app.command("show")
def show_recording(
    song_id: str = typer.Argument(..., help="Song ID to show recording for"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Show detailed info for a recording.

    Displays all metadata for a recording, including analysis results
    when available.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Look up recording by song_id
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(
            f"[red]No recording found for {song_id}. Run 'sow-admin audio download {song_id}'[/red]"
        )
        raise typer.Exit(1)

    # Get song info
    song = db_client.get_song(song_id)

    info_lines = [
        f"[cyan]Song ID:[/cyan] {song_id}",
    ]

    if song:
        info_lines.append(f"[cyan]Song Title:[/cyan] {song.title}")
        if song.musical_key:
            parsed_catalog = parse_musical_key(song.musical_key)
            catalog_display = parsed_catalog.display or song.musical_key
            info_lines.append(f"[cyan]Scraped Key:[/cyan] {catalog_display}")
            if song.musical_key_mode:
                info_lines.append(f"[cyan]Scraped Mode:[/cyan] {song.musical_key_mode}")

    info_lines.extend(
        [
            f"[cyan]Hash Prefix:[/cyan] {recording.hash_prefix}",
            f"[cyan]Full Hash:[/cyan] {recording.content_hash}",
        ]
    )

    info_lines.extend(
        [
            f"[cyan]Filename:[/cyan] {_display_truncate(recording.original_filename or '', max(40, console.width - 26))}",
            f"[cyan]Size:[/cyan] {_format_size_mb(recording.file_size_bytes)}",
            f"[cyan]Duration:[/cyan] {_format_duration(recording.duration_seconds)}",
            f"[cyan]Imported:[/cyan] {recording.imported_at}",
        ]
    )

    if recording.r2_audio_url:
        info_lines.append(f"[cyan]Audio URL:[/cyan] {recording.r2_audio_url}")
    if recording.r2_stems_url:
        info_lines.append(f"[cyan]Stems URL:[/cyan] {recording.r2_stems_url}")
    if recording.r2_instrumental_url:
        info_lines.append(f"[cyan]Instrumental URL:[/cyan] {recording.r2_instrumental_url}")
    if recording.r2_vocals_url:
        info_lines.append(f"[cyan]Vocals URL:[/cyan] {recording.r2_vocals_url}")
    if recording.r2_vocals_dry_url:
        info_lines.append(f"[cyan]Vocals (dry) URL:[/cyan] {recording.r2_vocals_dry_url}")
    if recording.r2_lrc_url:
        info_lines.append(f"[cyan]LRC URL:[/cyan] {recording.r2_lrc_url}")

    info_lines.append(f"[cyan]YouTube URL:[/cyan] {recording.youtube_url or '- none -'}")

    # Status
    info_lines.append("")
    info_lines.append(f"[cyan]Download Status:[/cyan] {recording.download_status}")
    info_lines.append(f"[cyan]Analysis Status:[/cyan] {recording.analysis_status}")
    if recording.analysis_job_id:
        info_lines.append(f"[cyan]Analysis Job:[/cyan] {recording.analysis_job_id}")
    info_lines.append(f"[cyan]LRC Status:[/cyan] {recording.lrc_status}")
    if recording.lrc_job_id:
        info_lines.append(f"[cyan]LRC Job:[/cyan] {recording.lrc_job_id}")
    info_lines.append(f"[cyan]LRC Source:[/cyan] {_format_lrc_source(recording.lrc_source)}")
    info_lines.append(
        f"[cyan]Visibility:[/cyan] {format_visibility(recording.visibility_status)}"
    )
    info_lines.append(f"[cyan]Theme:[/cyan] {recording.theme or '- none -'}")
    info_lines.append(f"[cyan]Posture:[/cyan] {recording.vocal_posture or '- none -'}")

    # Analysis results (only shown when analysis is complete)
    if recording.has_analysis:
        info_lines.append("")
        info_lines.append("[bold]Analysis Results:[/bold]")
        if recording.duration_seconds is not None:
            info_lines.append(f"[cyan]Duration:[/cyan] {recording.formatted_duration}")
        if recording.tempo_bpm is not None:
            info_lines.append(f"[cyan]BPM:[/cyan] {round(recording.tempo_bpm)}")
        if recording.musical_key:
            info_lines.append(f"[cyan]Analyzed Key:[/cyan] {recording.musical_key}")
        if recording.musical_mode:
            info_lines.append(f"[cyan]Mode:[/cyan] {recording.musical_mode}")
        if recording.key_confidence is not None:
            info_lines.append(f"[cyan]Key Confidence:[/cyan] {recording.key_confidence:.2f}")
        if recording.loudness_db is not None:
            info_lines.append(f"[cyan]Loudness:[/cyan] {recording.loudness_db:.1f} dB")
        if recording.embeddings_shape:
            info_lines.append(f"[cyan]Embeddings:[/cyan] {recording.embeddings_shape}")

    if recording.updated_at:
        info_lines.append("")
        info_lines.append(f"[cyan]Last Updated:[/cyan] {recording.updated_at}")

    console.print(
        Panel.fit(
            "\n".join(info_lines),
            title=f"Recording: {song_id}",
            border_style="green",
        )
    )

    # Structured Lyrics panel (from YouTube description)
    if recording.structured_lyrics:
        try:
            structured = json.loads(recording.structured_lyrics)
            if structured and structured.get("sections"):
                flattened = flatten_structured_lyrics(structured)
                console.print(
                    Panel(
                        flattened,
                        title="Structured Lyrics (YouTube)",
                        border_style="cyan",
                    )
                )
        except json.JSONDecodeError:
            if recording.structured_lyrics_raw:
                raw_lines = recording.structured_lyrics_raw.split("\n")
                truncated = "\n".join(raw_lines[:40])
                if len(raw_lines) > 40:
                    truncated += (
                        "\n[dim](… truncated, run 'sow-admin lyrics view "
                        f"{song_id}' for full)[/dim]"
                    )
                console.print(
                    Panel(
                        truncated,
                        title="Structured Lyrics (YouTube, raw)",
                        border_style="cyan",
                    )
                )
    elif recording.structured_lyrics_raw:
        raw_lines = recording.structured_lyrics_raw.split("\n")
        truncated = "\n".join(raw_lines[:40])
        if len(raw_lines) > 40:
            truncated += (
                "\n[dim](… truncated, run 'sow-admin lyrics view " f"{song_id}' for full)[/dim]"
            )
        console.print(
            Panel(
                truncated,
                title="Structured Lyrics (YouTube, raw)",
                border_style="cyan",
            )
        )

    # Synchronized LRC contents
    if recording.has_lrc:
        console.print("")
        display_lrc(
            console=console,
            song=song,
            recording=recording,
            song_id=song_id,
            raw=False,
            no_timestamps=False,
        )
    else:
        console.print(
            f"\n[dim]LRC not yet generated (run 'sow-admin lyrics generate {song_id}')[/dim]"
        )

    # Display component metadata if available.
    components = db_client.get_song_components(song_id)
    if components:
        console.print("")
        _render_components_table(components, console, title="Components")
    elif recording.has_full_analysis or recording.has_lrc:
        console.print(
            f"\n[yellow]Components: not yet extracted "
            f"(run 'sow-admin audio components {song_id}')[/yellow]"
        )


@app.command("set-visibility")
def set_visibility(
    song_id: Optional[str] = typer.Argument(
        None, help="Song ID to update visibility for (omit when using --stdin)"
    ),
    status: str = typer.Option(
        ..., "--status", "-s", help="Visibility status (published|review|hold)"
    ),
    stdin: bool = typer.Option(
        False,
        "--stdin",
        help="Read song IDs from stdin (one per line). "
        "Use for batch: cat songids.txt | sow-admin audio set-visibility --status published --stdin",
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Set the visibility status for one or more recordings.

    Controls whether a recording appears in the User App browse list.
    - published: Visible to users
    - review: Hidden, needs manual review; default when LRC completes on a recording with no visibility set
    - hold: Hidden, on hold

    Batch mode: pass --stdin to read song IDs from stdin (one per line).
    Blank lines and lines starting with '#' are ignored.
    """
    # Validate status early
    valid_statuses = {"published", "review", "hold"}
    if status not in valid_statuses:
        console.print(
            f"[red]Invalid status: {status}. Must be one of: {', '.join(valid_statuses)}[/red]"
        )
        raise typer.Exit(1)

    # Resolve the list of song IDs
    if stdin:
        raw = sys.stdin.read().splitlines()
        song_ids = [
            line.strip() for line in raw if line.strip() and not line.strip().startswith("#")
        ]
        if not song_ids:
            console.print("[red]No song IDs read from stdin (expected one per line)[/red]")
            raise typer.Exit(1)
    elif song_id is None:
        console.print("[red]A song ID is required, or use --stdin to read IDs from stdin[/red]")
        raise typer.Exit(1)
    else:
        song_ids = [song_id]

    # Standard config/db boilerplate
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Process each song ID
    succeeded: list[str] = []
    failed: list[tuple[str, str]] = []

    for sid in song_ids:
        recording = db_client.get_recording_by_song_id(sid)
        if not recording:
            msg = f"No recording found (run 'sow-admin audio download {sid}' first)"
            console.print(f"[red]{sid}: {msg}[/red]")
            failed.append((sid, msg))
            continue

        try:
            db_client.update_recording_visibility(recording.hash_prefix, status)
            log_change(
                "visibility_change",
                song_id=sid,
                hash_prefix=recording.hash_prefix,
                previous=recording.visibility_status,
                new=status,
            )
            console.print(
                f"[green]{sid}: Updated visibility to {format_visibility(status)}[/green]"
            )
            succeeded.append(sid)
        except ValueError as e:
            console.print(f"[red]{sid}: {e}[/red]")
            failed.append((sid, str(e)))

    # Summary for batch mode
    if len(song_ids) > 1:
        console.print(f"\n[bold]Summary:[/bold] {len(succeeded)} succeeded, {len(failed)} failed")
        if failed:
            console.print("[red]Failed:[/red]")
            for sid, msg in failed:
                console.print(f"  - {sid}: {msg}")
            raise typer.Exit(1)
    elif failed:
        raise typer.Exit(1)


@app.command("analyze")
def analyze_recording(
    song_id: str = typer.Argument(..., help="Song ID to analyze"),
    analysis_tier: str = typer.Option(
        "fast", "--analysis-tier", help="Analysis tier: fast (default) or full"
    ),
    force: bool = typer.Option(False, "--force", "-f", help="Force re-analysis"),
    include_published: bool = typer.Option(
        False,
        "--include-published",
        help=(
            "Re-analyze a 'published' recording instead of refusing "
            "(publish guard override; visibility is never changed)."
        ),
    ),
    no_stems: bool = typer.Option(
        False, "--no-stems", help="Skip stem separation (full tier only)"
    ),
    no_wait: bool = typer.Option(
        False, "--no-wait", help="Submit and exit without waiting for completion"
    ),
    components: bool = typer.Option(
        False, "--components", help="Submit component analysis after full analysis completes"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Submit a recording for analysis.

    By default, submits fast analysis (librosa-only: tempo, key, loudness).
    Use --analysis-tier full for structural analysis (beats, sections,
    embeddings) via allin1, with optional stem separation.

    Looks up the recording by song_id and submits it to the analysis service.

    By default the command waits for completion (30-minute timeout) and writes
    results back. Use --no-wait to submit and exit immediately; write back later
    with 'sow-admin audio status --sync' (or --reconcile).

    A published recording is refused unless --include-published is passed.
    """
    wait = not no_wait

    # Standard config/db boilerplate
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Validate analysis_tier value
    if analysis_tier not in ("fast", "full"):
        console.print(
            f"[red]Invalid analysis tier: {analysis_tier}. Must be 'fast' or 'full'[/red]"
        )
        raise typer.Exit(1)

    # Warn on --no-stems with fast tier
    if no_stems and analysis_tier == "fast":
        console.print(
            "[yellow]--no-stems is ignored with --analysis-tier fast "
            "(stems are never generated for fast analysis)[/yellow]"
        )
        no_stems = False

    # Look up recording by song_id
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(
            f"[red]No recording found for {song_id}. "
            f"Run 'sow-admin audio download {song_id}' first.[/red]"
        )
        raise typer.Exit(1)

    # Validate r2_audio_url exists
    if not recording.r2_audio_url:
        console.print(f"[red]Recording {recording.hash_prefix} has no audio URL.[/red]")
        raise typer.Exit(1)

    ensure_reprocessable(
        recording,
        song_id=song_id,
        action="re-analyze",
        console=console,
        allow_published=include_published,
        offer_override=True,
    )
    if include_published and is_published(recording):
        console.print(
            f"[yellow]Proceeding on published recording {recording.hash_prefix} "
            f"({song_id}): {PUBLISHED_OVERRIDE_FLAG}[/yellow]"
        )

    # Check if already analyzed (tier-aware)
    if not force:
        if analysis_tier == "fast" and recording.analysis_status in ("partial", "completed"):
            console.print(
                f"[yellow]Recording {recording.hash_prefix} already analyzed "
                f"(status: {recording.analysis_status}). Use --force to re-analyze.[/yellow]"
            )
            raise typer.Exit(0)
        if analysis_tier == "full" and recording.analysis_status == "completed":
            console.print(
                f"[yellow]Recording {recording.hash_prefix} already fully analyzed. "
                f"Use --force to re-analyze.[/yellow]"
            )
            raise typer.Exit(0)

    # Create analysis client (needed for in-flight job reuse check)
    try:
        client = AnalysisClient(config.analysis_url)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    # Check if already processing (tier-aware in-flight job reuse)
    skip_submission = False
    if recording.analysis_status == "processing" and recording.analysis_job_id and not force:
        # Verify the existing job's tier matches the requested tier
        try:
            existing_job = client.get_job(recording.analysis_job_id)
            job_is_fast = existing_job.job_type == "fast_analyze"
            tier_is_fast = analysis_tier == "fast"
            if job_is_fast != tier_is_fast:
                # Tier mismatch — submit a new job instead of reusing
                console.print(
                    f"[yellow]Existing job {recording.analysis_job_id} is "
                    f"{'fast' if job_is_fast else 'full'} tier; "
                    f"requested {'fast' if tier_is_fast else 'full'}. "
                    f"Submitting new job.[/yellow]"
                )
                skip_submission = False
            elif not wait:
                console.print(
                    f"[yellow]Analysis already in progress for "
                    f"{recording.hash_prefix} (job: {recording.analysis_job_id})[/yellow]"
                )
                raise typer.Exit(0)
            else:
                job_id = recording.analysis_job_id
                skip_submission = True
        except typer.Exit:
            # The --no-wait short-circuit above raises typer.Exit; it must
            # propagate, not be mistaken for an unreachable analysis service.
            raise
        except Exception:
            # Can't reach service or job not found — submit new
            skip_submission = False

    # Submit analysis (unless we're polling an existing job)
    if not skip_submission:
        try:
            if analysis_tier == "fast":
                job = client.submit_fast_analysis(
                    audio_url=recording.r2_audio_url,
                    content_hash=recording.content_hash,
                    force=force,
                )
            else:
                job = client.submit_analysis(
                    audio_url=recording.r2_audio_url,
                    content_hash=recording.content_hash,
                    generate_stems=not no_stems,
                    force=force,
                )
        except AnalysisServiceError as e:
            if e.status_code == 401:
                console.print(f"[red]Authentication failed: {e}[/red]")
            else:
                console.print(f"[red]Failed to submit analysis: {e}[/red]")
            raise typer.Exit(1)

        job_id = job.job_id

        # Update DB
        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            analysis_status="processing",
            analysis_job_id=job_id,
        )

        console.print(f"[green]Analysis submitted (job: {job_id})[/green]")
    else:
        console.print(f"[cyan]Polling existing job: {job_id}[/cyan]")

    # Wait mode with progress
    if wait:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TextColumn("{task.fields[stage]}"),
            console=console,
        ) as progress:
            task = progress.add_task("Analyzing...", total=100, stage="", completed=0)

            def update_progress(job_info: JobInfo) -> None:
                pct = int(job_info.progress * 100)
                progress.update(task, completed=pct, stage=f"[{job_info.stage}]")

            try:
                try:
                    final_job = client.wait_for_completion(
                        job_id,
                        poll_interval=30.0,
                        timeout=ANALYZE_JOB_WAIT_TIMEOUT_SECONDS,
                        callback=update_progress,
                    )
                except AnalysisServiceError as e:
                    msg = str(e)
                    if msg.startswith("Timed out waiting for job"):
                        console.print(
                            f"[yellow]Timed out after "
                            f"{ANALYZE_JOB_WAIT_TIMEOUT_SECONDS / 60:.0f} min. "
                            f"The job is still running server-side.[/yellow]\n"
                            f"[dim]Poll with: sow-admin audio status {job_id}[/dim]"
                        )
                        raise typer.Exit(0)
                    console.print(f"[red]{e}[/red]")
                    db_client.update_recording_status(
                        hash_prefix=recording.hash_prefix,
                        analysis_status="failed",
                    )
                    raise typer.Exit(1)
            except KeyboardInterrupt:
                console.print(
                    f"\n[yellow]Interrupted — job {job_id} is still running "
                    f"server-side.[/yellow]\n"
                    f"[dim]Poll with: sow-admin audio status {job_id}[/dim]"
                )
                raise typer.Exit(130)

        if final_job.status == "failed":
            error_msg = final_job.error_message or "Unknown error"
            console.print(f"[red]Analysis failed: {error_msg}[/red]")
            db_client.update_recording_status(
                hash_prefix=recording.hash_prefix,
                analysis_status="failed",
            )
            raise typer.Exit(1)

        # Store results
        if final_job.result:
            result = final_job.result
            # Determine effective tier from job type (in case of job reuse)
            effective_tier = "fast" if final_job.job_type == "fast_analyze" else "full"
            if effective_tier != analysis_tier:
                console.print(
                    f"[yellow]Job type '{effective_tier}' differs from requested "
                    f"'{analysis_tier}', treating as '{effective_tier}'[/yellow]"
                )

            # Status: partial for fast, completed for full
            status_to_set = "partial" if effective_tier == "fast" else "completed"
            # Don't downgrade an already-completed recording
            if effective_tier == "fast" and recording.analysis_status == "completed":
                status_to_set = "completed"

            db_client.update_recording_analysis(
                hash_prefix=recording.hash_prefix,
                duration_seconds=result.duration_seconds,
                tempo_bpm=result.tempo_bpm,
                musical_key=result.musical_key,
                musical_mode=result.musical_mode,
                key_confidence=result.key_confidence,
                key_algorithm_version=result.key_algorithm_version,
                key_score_margin=result.key_score_margin,
                key_window_agreement=result.key_window_agreement,
                key_candidates=(
                    json.dumps(result.key_candidates)
                    if isinstance(result.key_candidates, list)
                    else result.key_candidates
                ),
                key_detected_at=result.key_detected_at,
                loudness_db=result.loudness_db,
                # Full-tier-only fields: only write for full tier
                beats=(
                    json.dumps(result.beats) if effective_tier == "full" and result.beats else None
                ),
                downbeats=(
                    json.dumps(result.downbeats)
                    if effective_tier == "full" and result.downbeats
                    else None
                ),
                sections=(
                    json.dumps(result.sections)
                    if effective_tier == "full" and result.sections
                    else None
                ),
                embeddings_shape=(
                    json.dumps(result.embeddings_shape)
                    if effective_tier == "full" and result.embeddings_shape
                    else None
                ),
                r2_stems_url=result.stems_url,
                analysis_status=status_to_set,
            )

        console.print(f"[green]Analysis completed for {song_id}[/green]")
        if final_job.result:
            if final_job.result.tempo_bpm:
                console.print(f"  Tempo: {final_job.result.tempo_bpm:.1f} BPM")
            if final_job.result.musical_key:
                console.print(f"  Key: {final_job.result.musical_key}")
            if final_job.result.duration_seconds:
                console.print(f"  Duration: {_format_duration(final_job.result.duration_seconds)}")

        # Optional chaining: submit component analysis after full analysis.
        if components and effective_tier == "full":
            console.print("[cyan]Submitting for component analysis...[/cyan]")
            # Re-fetch the recording to get updated sections/beats.
            updated_recording = db_client.get_recording_by_song_id(song_id)
            if updated_recording:
                _submit_component_analysis_job(
                    recording=updated_recording,
                    song_id=song_id,
                    analysis_url=config.analysis_url,
                    db_client=db_client,
                    console=console,
                    config=config,
                    force=False,
                    wait=True,
                )


def _render_components_table(
    components: list[SongComponent],
    console: Console,
    title: str = "Components",
) -> None:
    """Render a Rich table of song components.

    Args:
        components: List of SongComponent instances.
        console: Console to render to.
        title: Table title.
    """
    table = Table(title=title)
    table.add_column("Type", style="cyan")
    table.add_column("Occ.", justify="right")
    table.add_column("Role")
    table.add_column("LRC", justify="right")
    table.add_column("Start-End")
    table.add_column("BPM", justify="right")
    table.add_column("Key")
    table.add_column("Groove", justify="right")
    table.add_column("Backbeat", justify="right")
    table.add_column("Energy", justify="right")
    table.add_column("Conf.", justify="right")
    table.add_column("Theme")
    table.add_column("Posture")

    for c in components:
        start_str = f"{c.start_time:.1f}" if c.start_time is not None else "-"
        end_str = f"{c.end_time:.1f}" if c.end_time is not None else "-"
        bpm_str = f"{c.bpm:.1f}" if c.bpm is not None else "-"
        key_str = c.key or "-"
        groove_str = f"{c.groove_density:.2f}" if c.groove_density is not None else "-"
        backbeat_str = f"{c.backbeat_strength:.2f}" if c.backbeat_strength is not None else "-"
        energy_str = f"{c.energy_level:.1f}" if c.energy_level is not None else "-"
        conf_str = f"{c.confidence:.2f}" if c.confidence is not None else "-"
        theme_str = c.theme or "-"
        posture_str = c.vocal_posture or "-"
        table.add_row(
            c.component_type,
            str(c.occurrence_index),
            c.role,
            (
                f"{c.line_start}-{c.line_end}"
                if c.line_start is not None and c.line_end is not None
                else "-"
            ),
            f"{start_str}-{end_str}",
            bpm_str,
            key_str,
            groove_str,
            backbeat_str,
            energy_str,
            conf_str,
            theme_str,
            posture_str,
        )

    console.print(table)


def _aggregate_recording_theme(
    components: list[SongComponent],
) -> tuple[Optional[str], Optional[str]]:
    """Aggregate recording-level theme and posture from component classifications.

    Most frequent (mode) theme across components. Ties broken by:
    1. First chorus (component_type='chorus', occurrence_index=1)
    2. Highest average theme_confidence among tied themes
    3. First occurrence (by start_time)

    Same rule for vocal_posture. All-NULL components → (None, None).

    Args:
        components: List of SongComponent instances.

    Returns:
        (theme, vocal_posture) tuple.
    """
    from collections import defaultdict

    from stream_of_worship.admin.db.schema import (
        SONG_COMPONENT_THEMES,
        SONG_COMPONENT_VOCAL_POSTURES,
    )

    theme_set = frozenset(SONG_COMPONENT_THEMES)
    posture_set = frozenset(SONG_COMPONENT_VOCAL_POSTURES)

    # Filter to valid, non-null classifications.
    themed = [c for c in components if c.theme and c.theme in theme_set]
    postured = [c for c in components if c.vocal_posture and c.vocal_posture in posture_set]

    def _aggregate(
        items: list[SongComponent],
        attr: str,
    ) -> Optional[str]:
        if not items:
            return None

        # Count frequencies.
        counts: dict[str, int] = defaultdict(int)
        for c in items:
            counts[getattr(c, attr)] += 1

        max_count = max(counts.values())
        tied = [v for v, cnt in counts.items() if cnt == max_count]
        if len(tied) == 1:
            return tied[0]

        # Tie-break 1: first chorus preference.
        chorus = next(
            (
                c
                for c in items
                if c.component_type == "chorus"
                and c.occurrence_index == 1
                and getattr(c, attr) in tied
            ),
            None,
        )
        if chorus is not None:
            return getattr(chorus, attr)

        # Tie-break 2: highest average confidence among tied values.
        avg_conf: dict[str, float] = {}
        for v in tied:
            confs = [
                getattr(c, f"{attr}_confidence") or 0.0 for c in items if getattr(c, attr) == v
            ]
            avg_conf[v] = sum(confs) / len(confs) if confs else 0.0
        best_conf = max(avg_conf.values())
        conf_tied = [v for v, sc in avg_conf.items() if abs(sc - best_conf) < 1e-9]
        if len(conf_tied) == 1:
            return conf_tied[0]

        # Tie-break 3: first occurrence by start_time.
        first = min(
            (c for c in items if getattr(c, attr) in conf_tied),
            key=lambda c: c.start_time if c.start_time is not None else float("inf"),
        )
        return getattr(first, attr)

    return _aggregate(themed, "theme"), _aggregate(postured, "vocal_posture")


def _persist_recording_theme(
    recording: Recording,
    components: list[SongComponent],
    db_client: DatabaseClient,
) -> None:
    """Aggregate theme/posture from components and persist to recordings row.

    A DB error here should not fail the component analysis pipeline — the
    recording-level theme is a convenience aggregate, not a hard requirement.
    """
    try:
        theme, posture = _aggregate_recording_theme(components)
        if theme is not None or posture is not None:
            db_client.update_recording_theme(recording.hash_prefix, theme, posture)
    except Exception as e:
        logger.warning(f"Failed to persist recording theme for {recording.hash_prefix}: {e}")


def _finalize_arrangement_structure(
    derived_sections: Sequence[DerivedSection],
    beats: list,
    duration_seconds: float,
) -> tuple[list[dict], list[float]]:
    """Snap derived sections onto the beat grid and drop unusable ones.

    The webapp's Arrange gate (``SongsetEditorClient.hasRecordingAnalysis``)
    requires non-empty ``sections``, non-empty ``beats``, a duration, and a
    successful ``buildSnappedSteps``. That last step returns null if ANY
    section collapses to zero length after snapping, which would disable
    Arrange for the whole recording. So every section is snapped here first
    and any section that collapses (or is otherwise unusable) is dropped
    before persisting — the rows written are exactly the ones the gate keeps.

    Args:
        derived_sections: Sections recovered from the lyric timeline.
        beats: Raw beat timestamps (seconds), or madmom ``[time, position]``
            pairs; both shapes are accepted by ``normalize_beats``.
        duration_seconds: Recording duration used for clamping and filtering.

    Returns:
        ``(sections, beats)`` where ``sections`` is a list of
        ``{"label", "start", "end"}`` dicts and ``beats`` is the normalized
        flat grid. Both are empty when no usable structure could be derived.
    """
    if not duration_seconds or duration_seconds <= 0:
        return [], []

    normalized_beats = normalize_beats(beats, duration_seconds)
    if not normalized_beats:
        return [], []

    candidates: list[tuple[float, float, str]] = []
    for section in derived_sections:
        if section.start < 0 or section.end > duration_seconds or section.start >= section.end:
            continue
        label = (section.label or "").strip()
        if not 1 <= len(label) <= 100:
            continue
        snapped_start = min(max(snap_to_beat(section.start, normalized_beats), 0.0), duration_seconds)
        snapped_end = min(max(snap_to_beat(section.end, normalized_beats), 0.0), duration_seconds)
        snapped_start = round_seconds(snapped_start)
        snapped_end = round_seconds(snapped_end)
        if not snapped_start < snapped_end:
            continue
        candidates.append((snapped_start, snapped_end, label))

    candidates.sort(key=lambda item: (item[0], item[1]))

    sections: list[dict] = []
    for start, end, label in candidates:
        if len(sections) >= MAX_ARRANGEMENT_STEPS:
            break
        if sections:
            previous = sections[-1]
            if start < previous["end"]:
                # Overlap: keep the longer-reaching section rather than
                # emitting crossing bounds the editor cannot render.
                if end <= previous["end"]:
                    continue
                start = previous["end"]
                if not start < end:
                    continue
        sections.append({"label": label, "start": start, "end": end})

    if not sections:
        return [], []
    return sections, normalized_beats


def _persist_derived_recording_structure(
    recording: Recording,
    config: AdminConfig,
    db_client: DatabaseClient,
    console: Console,
) -> Optional[dict]:
    """Persist derived sections/beats onto the recording row.

    Sections come from the lyric timeline (``lyrics_sections``): every
    structured-lyrics section matched into the timed LRC. The component-analysis
    payload is deliberately NOT used here — with an LLM key configured the
    aligner emits only chorus occurrences plus at most one verse, so it loses
    sections (measured: a 6-section recording yielded 3 components).

    Beat grid resolution order mirrors the analysis service's
    ``get_or_detect_beat_grid``: R2 artifact first (it is a pure function of the
    audio bytes and is keyed by content hash). The grid is only written by the
    downbeat-snap path, so a miss here means the caller ran without
    ``snap_to_downbeat``.

    Returns the persisted ``{"sections": [...], "beats": [...]}`` payload, or
    None when nothing was written (no duration, no beat grid, an incomplete LRC
    that matches no section, or the row could not be updated).
    """
    if recording.duration_seconds is None:
        console.print(
            f"[yellow]Cannot derive structure for {recording.hash_prefix}: "
            f"recording has no duration_seconds.[/yellow]"
        )
        return None

    try:
        r2_client = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
        beat_grid = r2_client.download_beat_grid(recording.hash_prefix)
        lrc_content = r2_client.download_lrc_content(recording.hash_prefix)
    except Exception as e:
        console.print(f"[red]Could not read analysis artifacts from R2: {e}[/red]")
        return None

    beats = (beat_grid or {}).get("beats") or []
    if not beats:
        console.print(
            f"[yellow]Cannot derive structure for {recording.hash_prefix}: no beat "
            f"grid at {recording.hash_prefix}/beat_grid.json (run "
            f"'sow-admin audio beat-grid' first).[/yellow]"
        )
        return None

    if not lrc_content:
        console.print(
            f"[yellow]Cannot derive structure for {recording.hash_prefix}: no LRC at "
            f"{recording.hash_prefix}/lyrics.lrc, which is the section source.[/yellow]"
        )
        return None

    derived_sections = derive_sections_from_lyrics(
        recording.structured_lyrics, lrc_content, recording.duration_seconds
    )
    sections, normalized_beats = _finalize_arrangement_structure(
        derived_sections, beats, recording.duration_seconds
    )
    if not sections:
        console.print(
            f"[yellow]Cannot derive structure for {recording.hash_prefix}: no "
            f"structured-lyrics section matched the LRC (an LRC that stops before "
            f"the lyrics do leaves sections unplaceable).[/yellow]"
        )
        return None

    updated = db_client.update_recording_structure(
        hash_prefix=recording.hash_prefix,
        sections=json.dumps(sections, ensure_ascii=False),
        beats=json.dumps(normalized_beats),
    )
    if not updated:
        console.print(f"[red]No recording row updated for {recording.hash_prefix}.[/red]")
        return None

    console.print(
        f"[green]Persisted {len(sections)} section(s) and "
        f"{len(normalized_beats)} beat(s) to recording "
        f"{recording.hash_prefix}.[/green]"
    )
    return {"sections": sections, "beats": normalized_beats}


def _prepare_component_job_inputs(
    recording: Recording,
    song_id: str,
    analysis_url: str,
    config: AdminConfig,
    console: Console,
    force: bool,
    classify_theme: bool,
    classify_vocal_posture: bool,
    segmentation_mode: Optional[str] = None,
    all_components: bool = False,
) -> Optional[dict]:
    """Gather inputs for a component-analysis job and validate any cached result.

    Extracted from ``_submit_component_analysis_job`` so batch flows (unified
    loop submit, interrupt reconciliation) can reuse the gather/preflight/
    cache-check without submitting.

    Returns a dict with keys ``sections``, ``beats``, ``downbeats``,
    ``lrc_content``, ``structured_lyrics`` and ``cached_result`` — the last is
    the validated cached components.json dict (R2 hit whose components carry
    the requested LLM fields for essential roles) or None. Returns None only
    when the segmentation-mode preflight fails (message already printed).

    Note: the LRC fetch deliberately re-loads default config into a separate
    ``lrc_config`` local — assigning to ``config`` here would shadow the
    parameter and silently redirect the R2 cache check below to the reloaded
    default config instead of the caller's.
    """
    # Gather cached data from the recording row.
    sections: Optional[list[dict]] = None
    if recording.has_full_analysis and recording.sections:
        try:
            sections = json.loads(recording.sections)
        except (json.JSONDecodeError, TypeError):
            sections = None

    beats: Optional[list[float]] = None
    if recording.beats:
        try:
            beats = json.loads(recording.beats)
        except (json.JSONDecodeError, TypeError):
            beats = None

    downbeats: Optional[list[float]] = None
    if recording.downbeats:
        try:
            downbeats = json.loads(recording.downbeats)
        except (json.JSONDecodeError, TypeError):
            downbeats = None

    # Fetch LRC content from R2 if available.
    lrc_content: Optional[str] = None
    if recording.has_lrc:
        try:
            lrc_config = AdminConfig.load(None)
            r2 = R2Client(lrc_config.r2_bucket, lrc_config.r2_endpoint_url)
            lrc_content = r2.download_lrc_content(recording.hash_prefix)
        except Exception as e:
            console.print(f"[yellow]Could not fetch LRC from R2: {e}[/yellow]")

    # Fetch structured lyrics from the recording row.
    structured_lyrics: Optional[str] = None
    if recording.structured_lyrics:
        structured_lyrics = recording.structured_lyrics

    # Preflight: segmentation_mode requires its data source to be present.
    if segmentation_mode == "structured_lyrics":
        if not structured_lyrics:
            console.print(
                f"[red]Cannot use --segmentation-mode structured_lyrics: recording "
                f"{song_id} has no structured_lyrics. Run "
                f"`sow-admin audio download --youtube ...` or "
                f"`sow-admin catalog insert --youtube ...` first.[/red]"
            )
            return None
        if not lrc_content:
            console.print(
                f"[red]Cannot use --segmentation-mode structured_lyrics: recording "
                f"{song_id} has no LRC (lrc_status != 'completed'). Run "
                f"`sow-admin audio analyze lrc {song_id}` first.[/red]"
            )
            return None
    if segmentation_mode == "llm" and not lrc_content:
        console.print(
            f"[red]Cannot use --segmentation-mode llm: recording {song_id} has no LRC "
            f"(lrc_status != 'completed'). Run "
            f"`sow-admin audio analyze lrc {song_id}` first.[/red]"
        )
        return None
    if segmentation_mode == "repetition" and not lrc_content:
        console.print(
            f"[red]Cannot use --segmentation-mode repetition: recording {song_id} "
            f"has no LRC.[/red]"
        )
        return None
    if segmentation_mode == "allin1" and not sections:
        console.print(
            f"[red]Cannot use --segmentation-mode allin1: recording {song_id} has no "
            f"cached allin1 sections. Run "
            f"`sow-admin audio analyze --analysis-tier full {song_id}` first.[/red]"
        )
        return None

    # Check R2 for cached components.json (unless force). Batch passes
    # all_components=False (essential-roles-only); single-song passes its own
    # --all-components flag through.
    cached_result: Optional[dict] = None
    if not force:
        cached = None
        try:
            r2_client = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
            client = AnalysisClient(analysis_url, timeout=300)
            cached = client.get_cached_component_result(recording.hash_prefix, r2_client=r2_client)
        except ValueError as e:
            # Misconfigured R2 creds — surface loudly. Do NOT fall through to a
            # job submission that nobody asked to gate on cache.
            console.print(f"[red]R2 cache check skipped: {e}[/red]")
        except Exception:  # noqa: S110 - network error: fall through to submit.
            pass

        if cached is not None:
            cached_components = cached.get("components", [])
            cache_valid = _cached_components_have_llm_fields(
                cached_components,
                classify_theme=classify_theme,
                classify_vocal_posture=classify_vocal_posture,
                all_components=all_components,
            )
            if cache_valid:
                console.print(
                    f"[green]Cached component result found in R2 "
                    f"(schema_version={cached.get('schema_version')})[/green]"
                )
                cached_result = cached
            else:
                console.print(
                    "[yellow]Cached components.json lacks requested LLM fields; "
                    "submitting new job to compute them.[/yellow]"
                )

    return {
        "sections": sections,
        "beats": beats,
        "downbeats": downbeats,
        "lrc_content": lrc_content,
        "structured_lyrics": structured_lyrics,
        "cached_result": cached_result,
    }


def _submit_component_analysis_job(
    recording: Recording,
    song_id: str,
    analysis_url: str,
    db_client: DatabaseClient,
    console: Console,
    config: AdminConfig,
    force: bool = False,
    wait: bool = True,
    # v5 options
    snap_to_downbeat: bool = False,
    energy_aware_roles: bool = False,
    use_stems: bool = False,
    classify_theme: bool = False,
    classify_vocal_posture: bool = False,
    # v6 options
    skip_beat_cache: bool = False,
    all_components: bool = False,
    segmentation_mode: Optional[str] = None,
    write_recording_analysis: bool = False,
    writeback_out: Optional[dict] = None,
) -> Optional[list[SongComponent]]:
    """Submit component analysis, wait for completion, persist results.

    Gathers cached sections/beats/downbeats from the recording row,
    fetches LRC content from R2 (if lrc_status='completed'),
    submits the job, polls, and persists component rows via
    db_client.upsert_song_components().

    Before submitting, checks R2 for cached {hash_prefix}/components.json.
    If found and not force, returns the cached result directly.

    Args:
        recording: Recording instance.
        song_id: Song ID.
        analysis_url: Analysis service base URL.
        db_client: Database client.
        console: Console for output.
        force: Force re-extraction.
        wait: Wait for job completion.
        snap_to_downbeat: Snap component boundaries to downbeats (madmom if needed).
        energy_aware_roles: Use energy-based entry/exit role assignment.
        use_stems: Use Demucs stems for feature extraction.
        classify_theme: LLM theme classification (12 Chinese themes).
        classify_vocal_posture: LLM vocal posture classification.
        skip_beat_cache: Bypass cached beat grid; re-run madmom detection.
        all_components: Populate audio + LLM metadata for ALL detected
            components (default: only essential roles).
        segmentation_mode: mutually-exclusive identification source; one of
            "structured_lyrics", "llm", "repetition", "allin1". The caller MUST
            also pass force=True (validated in the typer command). When set,
            the worker runs ONLY that source and returns [] if unavailable —
            no fallback chain.
        write_recording_analysis: Persist timed ``sections``/``beats`` onto the
            recording row so the webapp's Arrange editor becomes available.
            Sections are derived from the lyric timeline (structured lyrics
            matched into the timed LRC), not from the component payload, which
            omits most section occurrences. Beats come from the R2 beat grid
            (``{hash_prefix}/beat_grid.json``) and are detected via madmom on a
            miss. Implies downbeat snapping so the grid exists.
        writeback_out: Optional dict populated with ``{"persisted": bool}`` so
            callers can report a write-back that produced no structure instead
            of counting the recording as fully successful.

    Returns:
        Persisted SongComponent list, or None on failure.
    """
    if write_recording_analysis and not snap_to_downbeat:
        # The beat grid artifact is only produced by the downbeat-snap path;
        # without it there are no beats to persist and the Arrange gate stays
        # closed. Turning it on here keeps the flag self-sufficient.
        snap_to_downbeat = True

    skip_cached_shortcut = False
    if write_recording_analysis and not force:
        # The cached fast path returns R2 components without submitting a job,
        # so no beat grid would ever be detected for recordings that were
        # originally extracted without downbeat snapping. The write-back needs
        # that grid. Rather than escalating to --force (which re-runs the LLM
        # aligner and bills for results already cached), drop the CLI-side cache
        # shortcut and submit the job with force=False: the worker resolves the
        # beat grid before extract_components (queue.py), and extract_components
        # then returns the cached components without any LLM call.
        try:
            _r2 = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
            if _r2.download_beat_grid(recording.hash_prefix) is None:
                console.print(
                    f"[cyan]No beat grid cached for {recording.hash_prefix}; "
                    f"submitting a job to detect one (components stay cached).[/cyan]"
                )
                skip_cached_shortcut = True
        except Exception as e:
            console.print(f"[yellow]Beat grid pre-check failed ({e}); continuing.[/yellow]")

    inputs = _prepare_component_job_inputs(
        recording,
        song_id,
        analysis_url,
        config,
        console,
        force,
        classify_theme,
        classify_vocal_posture,
        segmentation_mode,
        all_components=all_components,
    )
    if inputs is None:
        return None
    if skip_cached_shortcut:
        inputs["cached_result"] = None

    sections = inputs["sections"]
    beats = inputs["beats"]
    downbeats = inputs["downbeats"]
    lrc_content = inputs["lrc_content"]
    structured_lyrics = inputs["structured_lyrics"]

    # Cached fast path: persist the validated cached result directly.
    cached_result = inputs["cached_result"]
    if cached_result is not None:
        cached_components = cached_result.get("components", [])
        components = _parse_component_results(cached_components, song_id, recording.content_hash)
        if components:  # guard against empty = no-op upsert wipe
            db_client.upsert_song_components(song_id, recording.content_hash, components)
            _persist_recording_theme(recording, components, db_client)
        if write_recording_analysis:
            persisted = _persist_derived_recording_structure(
                recording, config, db_client, console
            )
            if writeback_out is not None:
                writeback_out["persisted"] = persisted is not None
        return components

    # Submit the job.
    try:
        client = AnalysisClient(analysis_url, timeout=300)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        return None

    try:
        job = client.submit_component_analysis(
            audio_url=recording.r2_audio_url,
            content_hash=recording.content_hash,
            song_id=song_id,
            sections=sections,
            beats=beats,
            downbeats=downbeats,
            lrc_content=lrc_content,
            structured_lyrics=structured_lyrics,
            force=force,
            snap_to_downbeat=snap_to_downbeat,
            energy_aware_roles=energy_aware_roles,
            use_stems=use_stems,
            classify_theme=classify_theme,
            classify_vocal_posture=classify_vocal_posture,
            skip_beat_cache=skip_beat_cache,
            all_components=all_components,
            segmentation_mode=segmentation_mode,
        )
    except AnalysisServiceError as e:
        console.print(f"[red]Failed to submit component analysis: {e}[/red]")
        return None

    console.print(f"[green]Component analysis submitted (job: {job.job_id})[/green]")

    if not wait:
        recovery_hint = (
            f"  sow-admin audio sync-components {song_id}"
            if song_id
            else "  sow-admin audio sync-components --stdin < song_ids.txt"
        )
        console.print(
            "[yellow]Job submitted in fire-and-forget mode. "
            "song_components DB table will NOT be updated until you run:[/yellow]\n" + recovery_hint
        )
        return None

    # Poll for completion.
    try:
        final_job = client.wait_for_completion(
            job.job_id, poll_interval=5.0, timeout=COMPONENT_JOB_WAIT_TIMEOUT_SECONDS
        )
    except AnalysisServiceError as e:
        console.print(f"[red]{e}[/red]")
        return None
    except KeyboardInterrupt:
        console.print(
            f"\n[yellow]Interrupted — job {job.job_id} is still running server-side.[/yellow]"
        )
        return None

    if final_job.status == "failed":
        error_msg = final_job.error_message or "Unknown error"
        console.print(f"[red]Component analysis failed: {error_msg}[/red]")
        return None

    # Echo verification: detect backend version-skew. If the backend is OLD
    # and silently dropped the segmentation_mode field, the echoed value will
    # be None (or differ from the request). Refuse to persist in that case.
    resolved = final_job.result.segmentation_mode_resolved if final_job.result else None
    if segmentation_mode is not None and resolved != segmentation_mode:
        console.print(
            f"[red]WARNING: requested segmentation_mode={segmentation_mode!r} "
            f"but backend echoed {resolved!r}. The analysis-service backend may "
            f"be outdated (does not support segmentation_mode). Result will "
            f"NOT be persisted.[/red]"
        )
        return None

    if not final_job.result or not final_job.result.components:
        console.print(
            f"[yellow]No components extracted (source: "
            f"{final_job.result.component_source if final_job.result else 'none'}).[/yellow]"
        )
        return []

    # Persist to DB.
    components = _parse_component_results(
        final_job.result.components, song_id, recording.content_hash
    )
    db_client.upsert_song_components(song_id, recording.content_hash, components)
    _persist_recording_theme(recording, components, db_client)
    if write_recording_analysis:
        persisted = _persist_derived_recording_structure(
            recording, config, db_client, console
        )
        if writeback_out is not None:
            writeback_out["persisted"] = persisted is not None

    console.print(
        f"[green]Extracted {len(components)} component(s) "
        f"(source: {final_job.result.component_source})[/green]"
    )
    return components


def _parse_component_results(
    raw_components: list[dict],
    song_id: str,
    content_hash: str,
) -> list[SongComponent]:
    """Parse component result dicts into SongComponent instances.

    Args:
        raw_components: List of component dicts from the analysis service.
        song_id: Song ID.
        content_hash: Recording content hash.

    Returns:
        List of SongComponent instances.
    """
    return [
        SongComponent(
            song_id=song_id,
            content_hash=content_hash,
            component_type=c.get("component_type", ""),
            occurrence_index=c.get("occurrence_index", 1),
            role=c.get("role", "none"),
            start_time=c.get("start_time"),
            end_time=c.get("end_time"),
            bpm=c.get("bpm"),
            key=c.get("key"),
            groove_density=c.get("groove_density"),
            backbeat_strength=c.get("backbeat_strength"),
            energy_level=c.get("energy_level"),
            confidence=c.get("confidence"),
            # v5: per-field confidence
            bpm_confidence=c.get("bpm_confidence"),
            key_confidence=c.get("key_confidence"),
            groove_confidence=c.get("groove_confidence"),
            backbeat_confidence=c.get("backbeat_confidence"),
            energy_confidence=c.get("energy_confidence"),
            # v5: LLM theme/posture
            theme=c.get("theme"),
            vocal_posture=c.get("vocal_posture"),
            theme_confidence=c.get("theme_confidence"),
            vocal_posture_confidence=c.get("vocal_posture_confidence"),
            # v5: reasoning
            theme_reasoning=c.get("theme_reasoning"),
            posture_reasoning=c.get("posture_reasoning"),
            line_start=c.get("line_start"),
            line_end=c.get("line_end"),
        )
        for c in raw_components
    ]


@app.command("components")
def components_recording(
    song_id: Optional[str] = typer.Argument(None, help="Song ID to analyze components for"),
    force: bool = typer.Option(False, "--force", "-f", help="Force re-extraction"),
    no_wait: bool = typer.Option(False, "--no-wait", help="Submit without waiting"),
    stdin: bool = typer.Option(
        False, "--stdin", help="Read song IDs from stdin (one per line) for batch backfill"
    ),
    include_published: bool = typer.Option(
        False,
        "--include-published",
        help=(
            "Operate on a 'published' recording instead of skipping/refusing it "
            "(publish guard override; visibility is never changed)."
        ),
    ),
    # v5 options
    snap_to_downbeat: bool = typer.Option(
        False,
        "--snap-to-downbeat",
        help="Snap component boundaries to downbeats (madmom if needed)",
    ),
    energy_roles: bool = typer.Option(
        False, "--energy-roles", help="Use energy-based entry/exit role assignment"
    ),
    use_stems: bool = typer.Option(
        False, "--use-stems", help="Use Demucs stems for feature extraction"
    ),
    classify_theme: bool = typer.Option(
        False, "--classify-theme", help="LLM theme classification (12 Chinese themes)"
    ),
    classify_posture: bool = typer.Option(
        False, "--classify-posture", help="LLM vocal posture classification"
    ),
    compute_all_fields: bool = typer.Option(
        False,
        "--compute-all-fields",
        help="Shortcut: enable snap-to-downbeat, energy-roles, classify-theme, "
        "and classify-posture. Does NOT imply --all-components.",
    ),
    skip_beat_cache: bool = typer.Option(
        False,
        "--skip-beat-cache",
        help=(
            "Bypass cached beat grid; re-run madmom detection (still writes the "
            "fresh result to cache). Orthogonal to --force."
        ),
    ),
    all_components: bool = typer.Option(
        False,
        "--all-components",
        help=(
            "Populate audio + LLM metadata for ALL detected components "
            "(default: only essential roles entry/exit/loop_target/entry_exit)."
        ),
    ),
    segmentation_mode: Optional[str] = typer.Option(
        None,
        "--segmentation-mode",
        help=(
            "Force a mutually-exclusive component identification source: "
            "structured_lyrics | llm | repetition | allin1. Default (omitted) "
            "uses current best-available priority (structured_lyrics > allin1 "
            "> llm > repetition). REQUIRES --force (validated). "
            "structured_lyrics/llm/repetition require LRC; structured_lyrics "
            "also requires structured_lyrics on the recording; allin1 requires "
            "cached sections from a prior `audio analyze --analysis-tier full` "
            "run."
        ),
    ),
    format_: str = typer.Option("table", "--format", help="Output format (table|json)"),
    write_recording_analysis: bool = typer.Option(
        False,
        "--write-recording-analysis",
        help=(
            "After extraction, derive timed sections + beats from the components and "
            "persist them to the recording row so the webapp Arrange editor becomes "
            "available. Implies --snap-to-downbeat (the beat grid is required). "
            "Leave analysis_status untouched."
        ),
    ),
    backfill_song_classification: bool = typer.Option(
        False,
        "--backfill-song-classification",
        help=(
            "Skip analysis; read existing song_components rows, aggregate "
            "theme/posture, and write recordings.theme / recordings.vocal_posture. "
            "Works with --stdin for batch backfill."
        ),
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Extract and display chorus/verse component metadata for a song.

    Submits a component analysis job to the analysis service (using cached
    allin1 sections or LRC lyrics repetition with multi-cue disambiguation),
    then displays the results in a Rich table: component type, occurrence,
    role, start-end time, BPM, key, groove, backbeat, energy, confidence.

    If a cached components.json already exists in R2 with current
    schema_version, returns it directly (unless --force is specified).

    Use --compute-all-fields as a shortcut to enable snap-to-downbeat,
    energy-roles, classify-theme, and classify-posture at once.
    --use-stems is not included in the shortcut but can be combined with it.
    --compute-all-fields does NOT imply --all-components; essential-only
    filtering (entry/exit/loop_target/entry_exit) still applies. Pass
    --all-components explicitly to populate all components (backfill/debug).

    --skip-beat-cache bypasses the cached beat grid and re-runs madmom detection
    (the fresh result is still written to cache). Unlike --force (which re-runs
    component extraction), this affects only beat detection. Combine both to
    re-run everything from scratch. Neither flag is implied by
    --compute-all-fields.

    --all-components populates audio-metadata + LLM fields for ALL detected
    components (default: only essential roles entry/exit/loop_target/entry_exit
    get audio + LLM; non-essential rows are kept but with NULL fields). Use
    this for backfill / debugging.

    Use --format json for machine-readable output (JSON arrays to stdout;
    progress messages go to stderr).

    Batch mode: pass --stdin to read song IDs from stdin (one per line).

    --backfill-song-classification: skip analysis; read existing song_components
    rows, aggregate theme/posture, and write recordings.theme / recordings.vocal_posture.
    Works with --stdin for batch backfill.

    --write-recording-analysis: after extraction, derive timed sections + beats
    from the components and persist them to the recording row, which is what the
    webapp Arrange editor requires (it gates on recordings.sections + beats +
    duration_seconds). Implies --snap-to-downbeat because the derived beats come
    from the {hash_prefix}/beat_grid.json artifact, which only the downbeat-snap
    path produces. analysis_status is intentionally NOT changed: it still means
    "ran the full allin1 tier", and flipping it would make a later run treat
    these approximate, LRC-derived sections as authoritative allin1 sections.
    Cannot be combined with --no-wait.

    Published recordings are refused in single-song mode and skipped in --stdin
    mode unless --include-published is passed.
    """
    # Flag override: --compute-all-fields enables advanced feature flags.
    # NOTE: does NOT set all_components — essential-only filtering still
    # applies by default. Pass --all-components explicitly to backfill all.
    if compute_all_fields:
        snap_to_downbeat = True
        energy_roles = True
        classify_theme = True
        classify_posture = True

    # Validate --format option.
    _validate_choice(format_, COMPONENTS_FORMAT_VALUES, "--format")

    # Validate --segmentation-mode option.
    if segmentation_mode is not None:
        _validate_choice(segmentation_mode, SEGMENTATION_MODE_VALUES, "--segmentation-mode")

    # In JSON mode, route all progress/error messages to stderr.
    out_console = progress_console if format_ == "json" else console

    # --segmentation-mode requires --force.
    if segmentation_mode is not None and not force:
        out_console.print(
            "[red]--segmentation-mode requires --force. Without --force, "
            "cached components.json is returned without consulting the mode "
            "(silent no-op). Re-run with --force.[/red]"
        )
        raise typer.Exit(code=2)

    # --write-recording-analysis persists inline, so it needs the run to stay
    # synchronous; the cheap two-phase form is submit first, then write back.
    if write_recording_analysis and no_wait:
        out_console.print(
            "[red]--write-recording-analysis cannot be combined with --no-wait "
            "(the write-back happens inline). Two-phase it instead: run once with "
            "--no-wait --snap-to-downbeat to materialise the beat grids, then re-run "
            "with --write-recording-analysis and no --force -- every recording then "
            "takes the cached path and writes back in about a second.[/red]"
        )
        raise typer.Exit(code=2)

    if not song_id and not stdin:
        out_console.print("[red]Error: Either provide a song_id argument or use --stdin flag[/red]")
        raise typer.Exit(1)

    if song_id and stdin:
        out_console.print("[red]Error: Cannot use both song_id argument and --stdin flag[/red]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        out_console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # --backfill-song-classification: skip analysis, aggregate from existing
    # song_components rows and write recordings.theme / recordings.vocal_posture.
    if backfill_song_classification:
        if stdin:
            raw = sys.stdin.read().splitlines()
            song_ids = [
                line.strip() for line in raw if line.strip() and not line.strip().startswith("#")
            ]
            if not song_ids:
                out_console.print("[red]No song IDs read from stdin (expected one per line)[/red]")
                raise typer.Exit(1)
        else:
            song_ids = [song_id]

        results: list[dict] = []
        for sid in song_ids:
            recording = db_client.get_recording_by_song_id(sid)
            if not recording:
                results.append({"song_id": sid, "status": "failed", "error": "No recording found"})
                continue
            components = db_client.get_song_components(sid)
            if not components:
                results.append(
                    {"song_id": sid, "status": "no_data", "error": "No theme data to backfill"}
                )
                continue
            theme, posture = _aggregate_recording_theme(components)
            db_client.update_recording_theme(recording.hash_prefix, theme, posture)
            results.append(
                {
                    "song_id": sid,
                    "status": "succeeded",
                    "theme": theme,
                    "vocal_posture": posture,
                }
            )

        if format_ == "json":
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            succeeded = sum(1 for r in results if r["status"] == "succeeded")
            failed = sum(1 for r in results if r["status"] == "failed")
            out_console.print(
                f"[green]Backfilled {succeeded} song(s)[/green]"
                + (f", [red]{failed} failed[/red]" if failed else "")
            )
            for r in results:
                if r["status"] == "succeeded":
                    out_console.print(
                        f"  [green]{r['song_id']}[/green]: "
                        f"theme={r['theme']}, posture={r['vocal_posture']}"
                    )
                elif r["status"] == "no_data":
                    out_console.print(
                        f"  [yellow]No theme data to backfill for {r['song_id']}[/yellow]"
                    )
                else:
                    out_console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")
        if any(r["status"] == "failed" for r in results):
            raise typer.Exit(1)
        return
    # Batch mode via stdin.
    if stdin:
        if segmentation_mode is not None:
            out_console.print(
                f"[yellow]╔══════════════════════════════════════════════════════════════════╗\n"
                f"║ --segmentation-mode={segmentation_mode} ACTIVE — NO-FALLBACK CONTRACT{' ' * (28 - len(segmentation_mode))}║\n"
                f"║ Each song runs ONLY the '{segmentation_mode}' source. Empty [] results are{' ' * (3 if len(segmentation_mode) == 3 else 2)}║\n"
                f"║ EXPECTED when the source is unavailable (no LRC, unset API key,{' ' * 1}║\n"
                f"║ LLM error, invalid JSON). There is NO fallback to allin1 or{' ' * 3}║\n"
                f'║ lyrics-repetition. Do NOT interpret [] as "song has no components."║\n'
                f"╚══════════════════════════════════════════════════════════════════╝[/yellow]"
            )
        raw = sys.stdin.read().splitlines()
        song_ids = [
            line.strip() for line in raw if line.strip() and not line.strip().startswith("#")
        ]
        if not song_ids:
            out_console.print("[red]No song IDs read from stdin (expected one per line)[/red]")
            raise typer.Exit(1)

        results: list[dict] = []
        for sid in song_ids:
            recording = db_client.get_recording_by_song_id(sid)
            if not recording:
                results.append({"song_id": sid, "status": "failed", "error": "No recording found"})
                continue
            if is_published(recording):
                if not include_published:
                    out_console.print(
                        f"  [yellow]→ {sid} (skipped: published recording — demote first "
                        f"or pass {PUBLISHED_OVERRIDE_FLAG})[/yellow]"
                    )
                    results.append(
                        {"song_id": sid, "status": "skipped_published", "error": "published"}
                    )
                    continue
                out_console.print(
                    f"  [yellow]→ {sid}: published recording — proceeding "
                    f"({PUBLISHED_OVERRIDE_FLAG})[/yellow]"
                )
            if not recording.r2_audio_url:
                results.append({"song_id": sid, "status": "failed", "error": "No audio URL"})
                continue
            if not recording.has_full_analysis and not recording.has_lrc:
                results.append(
                    {"song_id": sid, "status": "failed", "error": "No sections or LRC available"}
                )
                continue

            if no_wait:
                try:
                    _submit_component_analysis_job(
                        recording,
                        sid,
                        config.analysis_url,
                        db_client,
                        out_console,
                        config=config,
                        force=force,
                        wait=False,
                        snap_to_downbeat=snap_to_downbeat,
                        energy_aware_roles=energy_roles,
                        use_stems=use_stems,
                        classify_theme=classify_theme,
                        classify_vocal_posture=classify_posture,
                        skip_beat_cache=skip_beat_cache,
                        all_components=all_components,
                        segmentation_mode=segmentation_mode,
                    )
                    results.append({"song_id": sid, "status": "submitted"})
                except Exception as e:
                    results.append({"song_id": sid, "status": "failed", "error": str(e)})
            else:
                writeback: dict = {}
                result = _submit_component_analysis_job(
                    recording,
                    sid,
                    config.analysis_url,
                    db_client,
                    out_console,
                    config=config,
                    force=force,
                    wait=True,
                    snap_to_downbeat=snap_to_downbeat,
                    energy_aware_roles=energy_roles,
                    use_stems=use_stems,
                    classify_theme=classify_theme,
                    classify_vocal_posture=classify_posture,
                    skip_beat_cache=skip_beat_cache,
                    all_components=all_components,
                    segmentation_mode=segmentation_mode,
                    write_recording_analysis=write_recording_analysis,
                    writeback_out=writeback,
                )
                if result is None:
                    results.append(
                        {"song_id": sid, "status": "failed", "error": "Job failed or no components"}
                    )
                elif write_recording_analysis and not writeback.get("persisted", False):
                    # The job succeeded but no structure could be derived (no
                    # beat grid, or an LRC that stops short of the lyrics), so
                    # Arrange stays disabled for this recording. Report it
                    # distinctly instead of inflating the success count.
                    results.append(
                        {
                            "song_id": sid,
                            "status": "no_structure",
                            "components": [c.to_dict() for c in result],
                        }
                    )
                else:
                    results.append(
                        {
                            "song_id": sid,
                            "status": "succeeded",
                            "components": [c.to_dict() for c in result],
                        }
                    )

        if format_ == "json":
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            succeeded_count = sum(
                1
                for r in results
                if r["status"] not in ("failed", "skipped_published", "no_structure")
            )
            failed_count = sum(1 for r in results if r["status"] == "failed")
            protected_count = sum(1 for r in results if r["status"] == "skipped_published")
            no_structure_count = sum(1 for r in results if r["status"] == "no_structure")
            console.print(
                f"\n[bold]Summary:[/bold] {succeeded_count} succeeded, {failed_count} failed"
            )
            if no_structure_count:
                console.print(
                    f"  [yellow]Components OK but no structure persisted: "
                    f"{no_structure_count} (Arrange stays disabled for these; "
                    f"no beat grid or an LRC that stops short of the lyrics)[/yellow]"
                )
            if protected_count:
                console.print(
                    f"  Protected (published): {protected_count} — pass "
                    f"{PUBLISHED_OVERRIDE_FLAG} to include them"
                )
            for r in results:
                if r["status"] == "failed":
                    console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")

        if any(r["status"] == "failed" for r in results):
            raise typer.Exit(1)
        return

    # Single song mode.
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        out_console.print(
            f"[red]No recording found for {song_id}. "
            f"Run 'sow-admin audio download {song_id}' first.[/red]"
        )
        raise typer.Exit(1)
    ensure_reprocessable(
        recording,
        song_id=song_id,
        action="re-extract components",
        console=out_console,
        allow_published=include_published,
        offer_override=True,
    )
    if include_published and is_published(recording):
        out_console.print(
            f"[yellow]Proceeding on published recording {recording.hash_prefix} "
            f"({song_id}): {PUBLISHED_OVERRIDE_FLAG}[/yellow]"
        )

    if not recording.r2_audio_url:
        out_console.print(f"[red]Recording {recording.hash_prefix} has no audio URL.[/red]")
        raise typer.Exit(1)

    if not recording.has_full_analysis and not recording.has_lrc:
        out_console.print(
            f"[yellow]Song {song_id} has neither full analysis nor LRC. "
            f"Run 'sow-admin audio analyze {song_id} --analysis-tier full' or "
            f"'sow-admin lyrics generate {song_id}' first.[/yellow]"
        )
        raise typer.Exit(0)

    result = _submit_component_analysis_job(
        recording,
        song_id,
        config.analysis_url,
        db_client,
        out_console,
        config=config,
        force=force,
        wait=not no_wait,
        snap_to_downbeat=snap_to_downbeat,
        energy_aware_roles=energy_roles,
        use_stems=use_stems,
        classify_theme=classify_theme,
        classify_vocal_posture=classify_posture,
        skip_beat_cache=skip_beat_cache,
        all_components=all_components,
        segmentation_mode=segmentation_mode,
        write_recording_analysis=write_recording_analysis,
    )

    if no_wait:
        if format_ == "json":
            print(json.dumps({"status": "submitted", "song_id": song_id}, ensure_ascii=False))
        else:
            out_console.print(
                "[cyan]Job submitted. Poll with 'sow-admin audio status <job_id>'[/cyan]"
            )
        return

    if result is None:
        raise typer.Exit(1)

    if format_ == "json":
        print(json.dumps([c.to_dict() for c in result], ensure_ascii=False, indent=2))
    else:
        if result:
            _render_components_table(result, console, title=f"Components: {song_id}")
        else:
            console.print(f"[yellow]No components extracted for {song_id}.[/yellow]")


def _resolve_cli_song_ids(song_id: Optional[str], stdin: bool, out_console: Console) -> list[str]:
    """Resolve the song-ID list for a batch-capable audio command.

    Args:
        song_id: Single song ID from the positional argument.
        stdin: Read IDs from stdin instead (one per line, blank/# skipped).
        out_console: Console for error output.

    Returns:
        Non-empty list of song IDs.

    Raises:
        typer.Exit: On invalid argument combination or empty stdin.
    """
    if not song_id and not stdin:
        out_console.print("[red]Error: Either provide a song_id argument or use --stdin flag[/red]")
        raise typer.Exit(1)

    if song_id and stdin:
        out_console.print("[red]Error: Cannot use both song_id argument and --stdin flag[/red]")
        raise typer.Exit(1)

    if not stdin:
        return [song_id]

    raw = sys.stdin.read().splitlines()
    song_ids = [
        line.strip() for line in raw if line.strip() and not line.strip().startswith("#")
    ]
    if not song_ids:
        out_console.print("[red]No song IDs read from stdin (expected one per line)[/red]")
        raise typer.Exit(1)
    return song_ids


@app.command("beat-grid")
def beat_grid_command(
    song_id: Optional[str] = typer.Argument(None, help="Song ID (omit with --stdin)"),
    stdin: bool = typer.Option(False, "--stdin", help="Read song IDs from stdin, one per line"),
    no_wait: bool = typer.Option(False, "--no-wait", help="Submit and exit without polling"),
    skip_cache: bool = typer.Option(
        False, "--skip-cache", help="Re-run madmom even if a grid is cached"
    ),
    include_published: bool = typer.Option(
        False,
        "--include-published",
        help=(
            "Backfill a 'published' recording in place instead of skipping it "
            "(publish guard override; visibility is never changed)."
        ),
    ),
    format_: str = typer.Option("table", "--format", "-f", help="Output format (table|json)"),
    timeout_seconds: int = typer.Option(
        21600, "--timeout", help="Overall poll deadline in seconds"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Detect and cache beat grids without component extraction or LLM calls.

    Submits ``beat_grid`` jobs to the analysis service, which downloads the
    audio, resolves the grid through the shared beat-grid cache (madmom on the
    ``sow-downbeats`` Modal app) and uploads ``{hash_prefix}/beat_grid.json``.
    No components are extracted and no LLM is called, so this is the cheap way
    to give a recording the beat grid that the webapp Arrange editor needs.

    Recordings that already have a cached grid are skipped (``already_present``)
    unless ``--skip-cache`` is passed. Published recordings are reported as
    ``skipped_published`` unless ``--include-published`` is passed.

    Batch mode: pass ``--stdin`` to read song IDs from stdin (one per line).
    Combine with ``sow-admin audio structure-audit --format ids`` to backfill
    every recording the webapp Arrange gate rejects (its ``missing`` plus
    ``unusable`` classes); ``audio list --structure missing --format ids`` is a
    narrower presence-only source that skips rows whose stored structure fails
    snapping.
    """
    _validate_choice(format_, COMPONENTS_FORMAT_VALUES, "--format")
    # In JSON mode, route all progress/error messages to stderr.
    out_console = progress_console if format_ == "json" else console

    song_ids = _resolve_cli_song_ids(song_id, stdin, out_console)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        out_console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)
    r2 = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)

    # Construction raises ValueError when SOW_ANALYSIS_API_KEY is unset.
    try:
        client = AnalysisClient(config.analysis_url, timeout=300)
    except ValueError as e:
        out_console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    results: list[dict] = []
    pending: list[dict] = []
    published_included: list[str] = []

    for sid in song_ids:
        recording = db_client.get_recording_by_song_id(sid)
        if not recording:
            results.append({"song_id": sid, "status": "failed", "error": "No recording found"})
            continue
        if is_published(recording):
            if not include_published:
                out_console.print(
                    f"  [yellow]→ {sid} (skipped: published recording — demote first or "
                    f"pass {PUBLISHED_OVERRIDE_FLAG})[/yellow]"
                )
                results.append(
                    {"song_id": sid, "status": "skipped_published", "error": "published"}
                )
                continue
            published_included.append(sid)
            out_console.print(
                f"  [yellow]→ {sid}: published recording — proceeding "
                f"({PUBLISHED_OVERRIDE_FLAG})[/yellow]"
            )
        if not recording.r2_audio_url:
            results.append({"song_id": sid, "status": "failed", "error": "No r2_audio_url"})
            continue

        if not skip_cache:
            try:
                cached = r2.download_beat_grid(recording.hash_prefix)
            except Exception as e:
                results.append({"song_id": sid, "status": "failed", "error": str(e)})
                continue
            if cached and cached.get("beats"):
                results.append({"song_id": sid, "status": "already_present"})
                continue

        try:
            job = client.submit_beat_grid(
                audio_url=recording.r2_audio_url,
                content_hash=recording.content_hash,
                skip_beat_cache=skip_cache,
            )
        except AnalysisServiceError as e:
            results.append({"song_id": sid, "status": "failed", "error": str(e)})
            continue

        entry = {"song_id": sid, "status": "submitted", "job_id": job.job_id}
        results.append(entry)
        pending.append(entry)
        out_console.print(f"  [cyan]→ {sid}: beat-grid job {job.job_id} submitted[/cyan]")

    if not no_wait:
        start = time.time()
        while pending:
            still_pending: list[dict] = []
            for entry in pending:
                try:
                    job = client.get_job(entry["job_id"])
                except AnalysisServiceError as e:
                    entry["status"] = "failed"
                    entry["error"] = str(e)
                    continue
                if job.status == "completed":
                    entry["status"] = "detected"
                elif job.status == "failed":
                    entry["status"] = "failed"
                    entry["error"] = job.error_message or "job failed"
                elif job.status == "cancelled":
                    # A cancelled job is terminal; without this branch the entry
                    # stays pending and the command spins until --timeout.
                    entry["status"] = "failed"
                    entry["error"] = "cancelled"
                else:
                    still_pending.append(entry)
            pending = still_pending
            if not pending or time.time() - start > timeout_seconds:
                break
            time.sleep(15)

        for entry in pending:
            entry["status"] = "failed"
            entry["error"] = "timed out"

    detected = sum(1 for r in results if r["status"] == "detected")
    already = sum(1 for r in results if r["status"] == "already_present")
    skipped = sum(1 for r in results if r["status"] == "skipped_published")
    failed = sum(1 for r in results if r["status"] == "failed")

    if format_ == "json":
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        published_suffix = f", {len(published_included)} published" if published_included else ""
        if no_wait:
            submitted = sum(1 for r in results if r["status"] == "submitted")
            out_console.print(
                f"\n[bold]Summary:[/bold] {submitted} submitted, {already} already present, "
                f"{skipped} skipped (published), {failed} failed{published_suffix}"
            )
            for r in results:
                if r["status"] == "submitted":
                    out_console.print(f"  {r['song_id']}: job {r['job_id']}")
                elif r["status"] == "failed":
                    out_console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")
        else:
            out_console.print(
                f"\n[bold]Summary:[/bold] {detected} detected, {already} already present, "
                f"{skipped} skipped (published), {failed} failed{published_suffix}"
            )
            for r in results:
                if r["status"] == "failed":
                    out_console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")

    if failed:
        raise typer.Exit(1)


@app.command("write-structure")
def write_structure_command(
    song_id: Optional[str] = typer.Argument(None, help="Song ID (omit with --stdin)"),
    stdin: bool = typer.Option(False, "--stdin", help="Read song IDs from stdin, one per line"),
    include_published: bool = typer.Option(
        False,
        "--include-published",
        help=(
            "Backfill sections+beats on a 'published' recording in place instead of "
            "skipping it (publish guard override; visibility is never changed)."
        ),
    ),
    format_: str = typer.Option("table", "--format", "-f", help="Output format (table|json)"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Derive and persist arrangement sections+beats from cached artifacts.

    Local and free: reads ``{hash_prefix}/beat_grid.json`` and
    ``{hash_prefix}/lyrics.lrc`` from R2, derives sections from the lyric
    timeline, snaps them to the beat grid, and writes ``recordings.sections`` +
    ``recordings.beats`` so the webapp Arrange editor becomes available. No job
    is submitted and ``analysis_status`` is left untouched.

    A recording with no beat grid reports ``no_structure``; materialise grids
    first with ``sow-admin audio beat-grid --stdin``.

    Batch mode: pass ``--stdin`` to read song IDs from stdin (one per line).
    Published recordings are skipped unless ``--include-published`` is passed;
    rewriting them in place can make an already-saved arrangement stale.
    """
    _validate_choice(format_, COMPONENTS_FORMAT_VALUES, "--format")
    # In JSON mode, route all progress/error messages to stderr.
    out_console = progress_console if format_ == "json" else console

    song_ids = _resolve_cli_song_ids(song_id, stdin, out_console)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        out_console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    results: list[dict] = []
    published_included: list[str] = []
    for sid in song_ids:
        recording = db_client.get_recording_by_song_id(sid)
        if not recording:
            results.append({"song_id": sid, "status": "failed", "error": "No recording found"})
            continue
        if is_published(recording):
            if not include_published:
                out_console.print(
                    f"  [yellow]→ {sid} (skipped: published recording — demote first or "
                    f"pass {PUBLISHED_OVERRIDE_FLAG})[/yellow]"
                )
                results.append(
                    {"song_id": sid, "status": "skipped_published", "error": "published"}
                )
                continue
            published_included.append(sid)
            out_console.print(
                f"  [yellow]→ {sid}: published recording — proceeding "
                f"({PUBLISHED_OVERRIDE_FLAG})[/yellow]"
            )

        try:
            payload = _persist_derived_recording_structure(
                recording, config, db_client, out_console
            )
        except Exception as e:
            results.append({"song_id": sid, "status": "failed", "error": str(e)})
            continue

        if payload is None:
            results.append({"song_id": sid, "status": "no_structure"})
        else:
            results.append(
                {
                    "song_id": sid,
                    "status": "persisted",
                    "sections": len(payload["sections"]),
                    "beats": len(payload["beats"]),
                }
            )

    persisted = sum(1 for r in results if r["status"] == "persisted")
    no_structure = sum(1 for r in results if r["status"] == "no_structure")
    skipped = sum(1 for r in results if r["status"] == "skipped_published")
    failed = sum(1 for r in results if r["status"] == "failed")

    if format_ == "json":
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        published_suffix = f", {len(published_included)} published" if published_included else ""
        out_console.print(
            f"\n[bold]Summary:[/bold] {persisted} persisted, {no_structure} no structure, "
            f"{skipped} skipped (published), {failed} failed{published_suffix}"
        )
        for r in results:
            if r["status"] == "failed":
                out_console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")

    if failed:
        raise typer.Exit(1)


def _sync_components_from_r2(
    recording: Recording,
    song_id: str,
    config: AdminConfig,
    db_client: DatabaseClient,
    console: Console,
    dry_run: bool = False,
    yes: bool = False,
) -> Optional[list[SongComponent]]:
    """Fetch components.json from R2 and upsert into song_components.

    Returns:
      - list[SongComponent]: the (intended or persisted) component rows.
      - None: no R2 cache, schema_version stale, or shrink refused.

    In dry_run mode, returns the would-be components list but writes nothing.
    An empty components list is returned as [] (not None) so callers can
    distinguish "no cache" from "cache exists but is empty"; the upsert is
    never invoked with an empty list (would wipe existing rows).
    """
    r2_client = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
    analysis_client = AnalysisClient(config.analysis_url, timeout=300)

    cached = analysis_client.get_cached_component_result(recording.hash_prefix, r2_client=r2_client)
    if cached is None:
        console.print(
            f"[red]No schema_version=2 components.json in R2 for "
            f"{recording.hash_prefix}.[/red]\n"
            f"Run: sow-admin audio components {song_id} --compute-all-fields --force"
        )
        return None

    cached_components = cached.get("components", [])
    has_llm = _cached_components_have_llm_fields(
        cached_components, classify_theme=True, classify_vocal_posture=True
    )
    components = _parse_component_results(cached_components, song_id, recording.content_hash)

    existing = db_client.get_song_components(song_id)
    console.print(
        f"[green]R2 cache found[/green] "
        f"({len(cached_components)} components, schema_version="
        f"{cached.get('schema_version')}, LLM={'present' if has_llm else 'absent'}); "
        f"DB now has {len(existing)} rows."
    )

    if dry_run:
        if components and len(components) < len(existing):
            console.print(
                f"[yellow]DRY-RUN: would shrink {song_id} "
                f"{len(existing)} -> {len(components)} rows; "
                f"supply --yes when running for real.[/yellow]"
            )
        else:
            console.print(f"[cyan]DRY-RUN: would upsert {len(components)} rows.[/cyan]")
        return components

    if components and len(components) < len(existing) and not yes:
        console.print(
            f"[red]Refusing to shrink {song_id} "
            f"{len(existing)} -> {len(components)} rows. "
            f"Pass --yes to override (upsert is DELETE+INSERT).[/red]"
        )
        return None

    if components:  # never call upsert with [] - would wipe existing rows
        db_client.upsert_song_components(song_id, recording.content_hash, components)
        _persist_recording_theme(recording, components, db_client)
    console.print(f"[green]Synced {len(components)} component(s) R2 -> DB.[/green]")
    return components


@app.command("sync-components")
def sync_components(
    song_id: Optional[str] = typer.Argument(None, help="Song ID to sync components for"),
    stdin: bool = typer.Option(False, "--stdin", help="Batch: read song IDs from stdin"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would change without writing to DB"
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="Confirm destructive sync when new row count < existing (applies globally, including --stdin batch)",
    ),
    format_: str = typer.Option("table", "--format", help="Output format (table|json)"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """Sync component results from R2 cache to the song_components DB table.

    Fetches {hash_prefix}/components.json from R2 (must be schema_version=2)
    and upserts the component rows (including LLM theme/posture) into the DB.

    This command is read-from-R2 + write-to-DB only. It does NOT submit any
    analysis-service jobs. If no schema_version=2 cache exists for a song,
    run `sow-admin audio components <song> --compute-all-fields --force` first.

    Safety:
      - --dry-run: report delta vs existing rows, write nothing.
      - If new row count < existing row count, the sync is refused unless
        --yes is passed. (Upsert is DELETE-then-INSERT; shrinkage would drop
        rows.)  In --stdin batch mode, --yes applies globally — review with
        --dry-run first.

    Exit codes:
      0 — synced (or dry-run reported)
      1 — error: no recording, no R2 cache, schema_version stale,
          or shrink refused (use --yes to override).
    """
    _validate_choice(format_, COMPONENTS_FORMAT_VALUES, "--format")

    if not song_id and not stdin:
        console.print("[red]Error: Either provide a song_id argument or use --stdin flag[/red]")
        raise typer.Exit(1)

    if song_id and stdin:
        console.print("[red]Error: Cannot use both song_id argument and --stdin flag[/red]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    if stdin:
        raw = sys.stdin.read().splitlines()
        song_ids = [
            line.strip() for line in raw if line.strip() and not line.strip().startswith("#")
        ]
        if not song_ids:
            console.print("[red]No song IDs read from stdin (expected one per line)[/red]")
            raise typer.Exit(1)

        results: list[dict] = []
        for sid in song_ids:
            recording = db_client.get_recording_by_song_id(sid)
            if not recording:
                results.append({"song_id": sid, "status": "failed", "error": "No recording found"})
                continue
            try:
                result = _sync_components_from_r2(
                    recording,
                    sid,
                    config,
                    db_client,
                    console,
                    dry_run=dry_run,
                    yes=yes,
                )
                if result is None:
                    results.append(
                        {
                            "song_id": sid,
                            "status": "failed",
                            "error": "No cache / stale / shrink refused",
                        }
                    )
                else:
                    results.append({"song_id": sid, "status": "synced", "components": len(result)})
            except Exception as e:
                results.append({"song_id": sid, "status": "failed", "error": str(e)})

        if format_ == "json":
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            succeeded_count = sum(1 for r in results if r["status"] != "failed")
            failed_count = sum(1 for r in results if r["status"] == "failed")
            console.print(
                f"\n[bold]Summary:[/bold] {succeeded_count} synced, {failed_count} failed"
            )
            for r in results:
                if r["status"] == "failed":
                    console.print(f"  [red]{r['song_id']}: {r['error']}[/red]")

        if any(r["status"] == "failed" for r in results):
            raise typer.Exit(1)
        return

    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(
            f"[red]No recording found for {song_id}. "
            f"Run 'sow-admin audio download {song_id}' first.[/red]"
        )
        raise typer.Exit(1)

    try:
        result = _sync_components_from_r2(
            recording,
            song_id,
            config,
            db_client,
            console,
            dry_run=dry_run,
            yes=yes,
        )
    except Exception as e:
        console.print(f"[red]Sync failed: {e}[/red]")
        raise typer.Exit(1)

    if result is None:
        raise typer.Exit(1)

    if format_ == "json":
        print(json.dumps([c.to_dict() for c in result], ensure_ascii=False, indent=2))
    else:
        console.print(f"[green]Synced {len(result)} component(s) for {song_id}.[/green]")


def _compute_content_hash(
    title: str, composer: str, lyrics_raw: str, lyrics_lines: list[str]
) -> str:
    import hashlib

    content = f"{title}\0{composer}\0{lyrics_raw}\0{'|'.join(lyrics_lines)}"
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def _submit_embedding_single(
    song: "Song",
    analysis_client: "AnalysisClient",
    db_client: "DatabaseClient",
    console: "Console",
    force: bool = False,
) -> Optional[str]:
    from stream_of_worship.admin.db.models import Song

    lyrics_list = song.lyrics_list
    current_hash = _compute_content_hash(
        song.title, song.composer or "", song.lyrics_raw or "", lyrics_list
    )

    if not force:
        existing_hash = db_client.get_embedding_content_hash(song.id)
        if existing_hash == current_hash:
            console.print(f"  [dim]Skipping {song.id}: embedding up-to-date[/dim]")
            return None

    try:
        job_info = analysis_client.submit_embedding(
            song_id=song.id,
            title=song.title,
            composer=song.composer or "",
            lyrics_raw=song.lyrics_raw or "",
            lyrics_lines=lyrics_list,
        )
        console.print(f"  [green]Submitted[/green] embedding job {job_info.job_id} for {song.id}")
        return job_info.job_id
    except Exception as e:
        console.print(f"  [red]Failed[/red] to submit embedding for {song.id}: {e}")
        return None


def _write_embedding_result(
    job_info: "JobInfo",
    db_client: "DatabaseClient",
    console: "Console",
) -> bool:
    if not job_info.result or not hasattr(job_info.result, "embedding"):
        console.print(f"  [red]No embedding result[/red] for job {job_info.job_id}")
        return False

    result = job_info.result
    try:
        db_client.upsert_song_embedding(
            song_id=result.song_id,
            embedding=result.embedding,
            model_version=result.model_version,
            content_hash=result.content_hash,
        )
        db_client.upsert_song_line_embeddings(
            song_id=result.song_id,
            model_version=result.model_version,
            line_embeddings=[
                {
                    "line_index": le.line_index,
                    "line_text": le.line_text,
                    "embedding": le.embedding,
                }
                for le in result.line_embeddings
            ],
        )
        console.print(
            f"  [green]Wrote[/green] embedding for {result.song_id} "
            f"({len(result.line_embeddings)} lines)"
        )
        return True
    except Exception as e:
        console.print(f"  [red]Failed[/red] to write embedding for {result.song_id}: {e}")
        return False


@app.command("embed")
def embed_songs(
    song_id: Optional[str] = typer.Argument(None, help="Song ID to embed"),
    all_songs: bool = typer.Option(False, "--all", help="Embed all songs without embeddings"),
    force: bool = typer.Option(False, "--force", help="Re-embed even if content hash matches"),
    no_wait: bool = typer.Option(
        False, "--no-wait", help="Submit and exit without polling job completion"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Generate text embeddings for songs using OpenAI text-embedding-3-small.

    Embeddings power semantic search in the webapp. Run this after scraping
    new songs or when lyrics are corrected.

    By default the command polls until all jobs finish (20 minutes per job) and
    writes the embeddings.

    Examples:
        sow-admin audio embed song_0001
        sow-admin audio embed --all
        sow-admin audio embed --all --force
        sow-admin audio embed --all --no-wait
    """
    from rich.console import Console

    from stream_of_worship.admin.db.models import Song
    from stream_of_worship.admin.services.analysis import AnalysisClient, AnalysisServiceError

    console = Console()
    wait = not no_wait

    if not song_id and not all_songs:
        console.print("[red]Error:[/red] Provide a song_id or use --all")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)
    try:
        analysis_client = AnalysisClient(config.analysis_url)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    if song_id:
        song = db_client.get_song(song_id)
        if not song:
            console.print(f"[red]Error:[/red] Song {song_id} not found")
            raise typer.Exit(1)
        songs_to_embed = [song]
    elif all_songs:
        if force:
            songs_to_embed = db_client.get_all_songs_with_lyrics()
            console.print(
                f"Found {len(songs_to_embed)} songs with published recordings (force mode)"
            )
        else:
            songs_to_embed = db_client.get_songs_without_embeddings()
            console.print(
                f"Found {len(songs_to_embed)} songs without embeddings (with published recordings)"
            )
    else:
        songs_to_embed = []

    if not songs_to_embed:
        console.print("[dim]No songs to embed[/dim]")
        return

    job_ids: list[str] = []
    for song in songs_to_embed:
        jid = _submit_embedding_single(song, analysis_client, db_client, console, force=force)
        if jid:
            job_ids.append(jid)

    if not job_ids:
        console.print("[dim]No embedding jobs submitted[/dim]")
        return

    console.print(f"\nSubmitted {len(job_ids)} embedding jobs")

    if not wait:
        console.print(f"Job IDs: {', '.join(job_ids)}")
        console.print("Not waiting (--no-wait). Poll with 'sow-admin audio status <job_id>'.")
        return

    console.print("Waiting for jobs to complete...")
    failed = 0
    for jid in job_ids:
        try:
            result = analysis_client.wait_for_completion(
                jid, poll_interval=2.0, timeout=JOB_WAIT_TIMEOUT_SECONDS
            )
            if result.status == "completed":
                _write_embedding_result(result, db_client, console)
            else:
                console.print(f"  [red]Job {jid} failed:[/red] {result.error_message}")
                failed += 1
        except AnalysisServiceError as e:
            console.print(f"  [red]Job {jid} error:[/red] {e}")
            failed += 1

    console.print(f"\nDone: {len(job_ids) - failed} succeeded, {failed} failed")
    db_client.close()


def _record_sync_error(
    error_groups: dict[tuple[str, str], list[str]],
    kind: str,
    job_id: str,
    error: AnalysisServiceError,
) -> None:
    """Accumulate one ``--sync`` failure for grouped reporting.

    ``AnalysisServiceError`` messages embed the job ID (``Job not found:
    job_abc``), so grouping raw messages would produce one group per job.
    Replace that ID with ``<job>`` before counting.
    """
    message = str(error).replace(job_id, "<job>")
    error_groups.setdefault((kind, message), []).append(job_id)


@app.command("status")
def check_status(
    job_id: Optional[str] = typer.Argument(None, help="Job ID to check"),
    sync: bool = typer.Option(
        False, "--sync", "-s", help="Sync pending statuses from analysis service"
    ),
    force_status: Optional[str] = typer.Option(
        None,
        "--force-status",
        help="Force update status (completed, failed, pending). Use when Analysis Service has lost state.",
    ),
    force_url: Optional[str] = typer.Option(
        None,
        "--force-url",
        help="URL to set when using --force-status (stems_url for analysis, lrc_url for lrc)",
    ),
    reconcile: bool = typer.Option(
        False,
        "--reconcile",
        "-r",
        help="Reconcile LRC and analysis status by scanning R2 (robust against service restarts)",
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Check analysis status.

    With JOB_ID: query the service for that job's status.
    Without flags: list all recordings with pending/processing/failed status.
    Use --reconcile to update LRC and analysis status by scanning R2 (robust against service restarts).
    Use --sync to poll the analysis service (unreliable if service restarted).
    --reconcile and --sync print a summary and exit without listing pending recordings.
    Use --force-status when you need to manually override status.
    """
    # Standard config/db boilerplate
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Validate force_status if provided
    if force_status and force_status not in ("completed", "failed", "pending"):
        console.print("[red]--force-status must be one of: completed, failed, pending[/red]")
        raise typer.Exit(1)

    # Handle --force-status mode
    if force_status:
        if job_id:
            # Force update specific recording by job_id
            # Try analysis job first, then lrc job
            rec = db_client.get_recording_by_job_id(job_id, job_type="analysis")
            if not rec:
                rec = db_client.get_recording_by_job_id(job_id, job_type="lrc")
            if not rec:
                console.print(f"[red]No recording found with job_id: {job_id}[/red]")
                raise typer.Exit(1)

            _update_recording_status_force(db_client, rec, force_status, force_url, console)
            return
        elif sync:
            # Force update all pending recordings
            _force_sync_all_pending(db_client, force_status, force_url, console)
            return
        else:
            console.print("[red]--force-status requires either a JOB_ID or --sync flag[/red]")
            raise typer.Exit(1)

    # Handle --reconcile mode
    if reconcile:
        try:
            r2_client = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
        except ValueError as e:
            console.print(f"[red]R2 not configured: {e}[/red]")
            raise typer.Exit(1)

        incomplete_lrc = db_client.list_recordings(lrc_status="incomplete")
        incomplete_analysis = db_client.list_recordings(status="incomplete")
        incomplete_download = db_client.list_recordings(download_status="incomplete")

        # Deduplicate: a recording may be incomplete on multiple statuses
        all_hashes = set()
        reconcile_queue = []
        for rec in incomplete_lrc:
            if rec.hash_prefix not in all_hashes:
                all_hashes.add(rec.hash_prefix)
                reconcile_queue.append(rec)
        for rec in incomplete_analysis:
            if rec.hash_prefix not in all_hashes:
                all_hashes.add(rec.hash_prefix)
                reconcile_queue.append(rec)
        for rec in incomplete_download:
            if rec.hash_prefix not in all_hashes:
                all_hashes.add(rec.hash_prefix)
                reconcile_queue.append(rec)

        if not reconcile_queue:
            console.print(
                "[green]No recordings with incomplete LRC, analysis, or download status.[/green]"
            )
        else:
            console.print(f"[cyan]Scanning R2 across {len(reconcile_queue)} recording(s)...[/cyan]")
            reconciled_lrc = 0
            reconciled_analysis = 0
            reconciled_download = 0
            error_count = 0

            for rec in reconcile_queue:
                # LRC reconciliation
                if rec.lrc_status in ("pending", "processing", "failed"):
                    try:
                        lrc_url = r2_client.lrc_exists(rec.hash_prefix)
                        if lrc_url:
                            db_client.update_recording_lrc(
                                hash_prefix=rec.hash_prefix,
                                r2_lrc_url=lrc_url,
                                visibility_status=None,
                                lrc_source=rec.lrc_source or "r2_preexisting",
                            )
                            reconciled_lrc += 1
                            console.print(
                                f"  [green]✓[/green] {rec.song_id or rec.hash_prefix}: "
                                f"LRC {rec.lrc_status} → completed"
                            )
                    except ClientError as e:
                        error_count += 1
                        console.print(
                            f"  [red]✗[/red] {rec.hash_prefix}: R2 error checking LRC: {e}"
                        )

                # Analysis reconciliation
                if rec.analysis_status in ("pending", "processing", "failed"):
                    try:
                        analysis_url = r2_client.analysis_exists(rec.hash_prefix)
                        if analysis_url:
                            analysis_data = r2_client.download_analysis_json(rec.hash_prefix)
                            db_client.update_recording_analysis(
                                hash_prefix=rec.hash_prefix,
                                duration_seconds=analysis_data.get("duration_seconds"),
                                tempo_bpm=analysis_data.get("tempo_bpm"),
                                musical_key=analysis_data.get("musical_key"),
                                musical_mode=analysis_data.get("musical_mode"),
                                key_confidence=analysis_data.get("key_confidence"),
                                key_algorithm_version=analysis_data.get("key_algorithm_version"),
                                key_score_margin=analysis_data.get("key_score_margin"),
                                key_window_agreement=analysis_data.get("key_window_agreement"),
                                key_candidates=(
                                    json.dumps(analysis_data.get("key_candidates"))
                                    if isinstance(analysis_data.get("key_candidates"), list)
                                    else analysis_data.get("key_candidates")
                                ),
                                key_detected_at=analysis_data.get("key_detected_at"),
                                loudness_db=analysis_data.get("loudness_db"),
                                beats=(
                                    json.dumps(analysis_data["beats"])
                                    if "beats" in analysis_data
                                    else None
                                ),
                                downbeats=(
                                    json.dumps(analysis_data["downbeats"])
                                    if "downbeats" in analysis_data
                                    else None
                                ),
                                sections=(
                                    json.dumps(analysis_data["sections"])
                                    if "sections" in analysis_data
                                    else None
                                ),
                                embeddings_shape=(
                                    json.dumps(analysis_data["embeddings_shape"])
                                    if "embeddings_shape" in analysis_data
                                    else None
                                ),
                                r2_stems_url=analysis_data.get("stems_url"),
                            )
                            reconciled_analysis += 1
                            console.print(
                                f"  [green]✓[/green] {rec.song_id or rec.hash_prefix}: "
                                f"analysis {rec.analysis_status} → completed"
                            )
                    except ClientError as e:
                        error_count += 1
                        console.print(
                            f"  [red]✗[/red] {rec.hash_prefix}: R2 error checking analysis: {e}"
                        )
                    except (json.JSONDecodeError, KeyError) as e:
                        error_count += 1
                        console.print(
                            f"  [red]✗[/red] {rec.hash_prefix}: error parsing analysis.json: {e}"
                        )

                # Download status reconciliation
                if rec.download_status in ("pending", "processing", "failed"):
                    try:
                        audio_url = r2_client.audio_url(rec.hash_prefix)
                        if audio_url:
                            # Persist the URL before flipping the status: if the URL write
                            # fails the recording stays incomplete and the next reconcile
                            # retries, whereas the reverse order would strand a completed
                            # recording that no longer matches the reconcile queue.
                            if not rec.r2_audio_url:
                                db_client.update_recording_r2_url(
                                    hash_prefix=rec.hash_prefix,
                                    r2_audio_url=audio_url,
                                )
                            db_client.update_recording_download(
                                hash_prefix=rec.hash_prefix,
                                download_status="completed",
                            )
                            reconciled_download += 1
                            console.print(
                                f"  [green]✓[/green] {rec.song_id or rec.hash_prefix}: "
                                f"download {rec.download_status} → completed"
                            )
                    except ClientError as e:
                        error_count += 1
                        console.print(
                            f"  [red]✗[/red] {rec.hash_prefix}: R2 error checking audio: {e}"
                        )

            parts = []
            if reconciled_lrc > 0:
                parts.append(f"{reconciled_lrc} LRC")
            if reconciled_analysis > 0:
                parts.append(f"{reconciled_analysis} analysis")
            if reconciled_download > 0:
                parts.append(f"{reconciled_download} download")
            if parts:
                console.print(
                    f"[green]Reconciled {' and '.join(parts)} status(es) from R2.[/green]"
                )
            else:
                console.print("[dim]No completed files found in R2 for pending recordings.[/dim]")
            if error_count > 0:
                console.print(
                    f"[yellow]{error_count} R2 error(s) encountered (see above).[/yellow]"
                )
            console.print("")
        return

    # Mode A: Query specific job
    if job_id:
        try:
            client = AnalysisClient(config.analysis_url)
        except ValueError as e:
            console.print(f"[red]Analysis service not configured: {e}[/red]")
            raise typer.Exit(1)

        try:
            job = client.get_job(job_id)
        except AnalysisServiceError as e:
            if e.status_code == 404:
                console.print(f"[red]Job not found: {job_id}[/red]")
            elif e.status_code == 401:
                console.print(f"[red]Authentication failed: {e}[/red]")
            else:
                console.print(f"[red]Failed to get job status: {e}[/red]")
            raise typer.Exit(1)

        # Display job info in a panel
        lines = [
            f"[cyan]Job ID:[/cyan] {job.job_id}",
            f"[cyan]Type:[/cyan] {job.job_type}",
            f"[cyan]Status:[/cyan] {_colorize_status(job.status)}",
        ]

        if job.stage:
            lines.append(f"[cyan]Stage:[/cyan] {job.stage}")

        lines.append(f"[cyan]Progress:[/cyan] {int(job.progress * 100)}%")

        if job.created_at:
            lines.append(f"[cyan]Created:[/cyan] {job.created_at}")
        if job.updated_at:
            lines.append(f"[cyan]Updated:[/cyan] {job.updated_at}")

        if job.status == "failed" and job.error_message:
            lines.append("")
            lines.append(f"[red]Error: {job.error_message}[/red]")

        if job.result and job.status == "completed":
            lines.append("")
            lines.append("[bold]Results:[/bold]")
            if job.job_type == "analysis":
                if job.result.duration_seconds:
                    lines.append(f"  Duration: {_format_duration(job.result.duration_seconds)}")
                if job.result.tempo_bpm:
                    lines.append(f"  Tempo: {job.result.tempo_bpm:.1f} BPM")
                if job.result.musical_key:
                    lines.append(f"  Key: {job.result.musical_key}")
                if job.result.musical_mode:
                    lines.append(f"  Mode: {job.result.musical_mode}")
                if job.result.stems_url:
                    lines.append(f"  Stems: {job.result.stems_url}")
            elif job.job_type == "lrc":
                if job.result.lrc_url:
                    lines.append(f"  LRC URL: {job.result.lrc_url}")

        console.print(
            Panel.fit(
                "\n".join(lines),
                title=f"Job: {job.job_id}",
                border_style="green" if job.status == "completed" else "yellow",
            )
        )
        return

    # Mode B: Sync and list pending recordings
    # If --sync, query analysis service for all pending jobs and update local DB
    if sync:
        console.print(
            "[yellow]Warning: --sync is unreliable if the Analysis Service has restarted. "
            "For LRC and analysis status, consider using --reconcile instead, "
            "which scans R2 directly.[/yellow]"
        )
        try:
            client = AnalysisClient(config.analysis_url)
        except ValueError as e:
            console.print(f"[red]Analysis service not configured: {e}[/red]")
            raise typer.Exit(1)

        # Get all recordings with pending/processing analysis or LRC status
        pending_recordings = db_client.list_recordings(status="processing")
        pending_recordings.extend(db_client.list_recordings(status="pending"))

        # Also check for pending LRC jobs (exclude soft-deleted recordings and songs)
        cursor = db_client.connection.cursor()
        cursor.execute(
            "SELECT r.hash_prefix FROM recordings r "
            "LEFT JOIN songs s ON r.song_id = s.id "
            "WHERE r.lrc_status IN ('pending', 'processing') "
            "AND r.deleted_at IS NULL "
            "AND (s.deleted_at IS NULL OR s.id IS NULL)"
        )
        lrc_pending_hashes = [row[0] for row in cursor.fetchall()]

        # Merge hashes to sync
        hashes_to_sync = set(rec.hash_prefix for rec in pending_recordings) | set(
            lrc_pending_hashes
        )

        if hashes_to_sync:
            console.print(f"[cyan]Syncing {len(hashes_to_sync)} pending recording(s)...[/cyan]")
            synced_count = 0
            error_groups: dict[tuple[str, str], list[str]] = {}

            for h_prefix in hashes_to_sync:
                rec = db_client.get_recording_by_hash(h_prefix)
                if not rec:
                    continue

                # Sync analysis job
                if rec.analysis_job_id and rec.analysis_status in ("pending", "processing"):
                    try:
                        job = client.get_job(rec.analysis_job_id)
                        if job.status == "completed":
                            db_client.update_recording_analysis(
                                hash_prefix=rec.hash_prefix,
                                duration_seconds=(
                                    job.result.duration_seconds if job.result else None
                                ),
                                tempo_bpm=job.result.tempo_bpm if job.result else None,
                                musical_key=job.result.musical_key if job.result else None,
                                musical_mode=job.result.musical_mode if job.result else None,
                                key_confidence=job.result.key_confidence if job.result else None,
                                key_algorithm_version=(
                                    job.result.key_algorithm_version if job.result else None
                                ),
                                key_score_margin=(
                                    job.result.key_score_margin if job.result else None
                                ),
                                key_window_agreement=(
                                    job.result.key_window_agreement if job.result else None
                                ),
                                key_candidates=(
                                    json.dumps(job.result.key_candidates)
                                    if job.result and isinstance(job.result.key_candidates, list)
                                    else job.result.key_candidates if job.result else None
                                ),
                                key_detected_at=job.result.key_detected_at if job.result else None,
                                loudness_db=job.result.loudness_db if job.result else None,
                                beats=(
                                    json.dumps(job.result.beats)
                                    if job.result and job.result.beats
                                    else None
                                ),
                                downbeats=(
                                    json.dumps(job.result.downbeats)
                                    if job.result and job.result.downbeats
                                    else None
                                ),
                                sections=(
                                    json.dumps(job.result.sections)
                                    if job.result and job.result.sections
                                    else None
                                ),
                                embeddings_shape=(
                                    json.dumps(job.result.embeddings_shape)
                                    if job.result and job.result.embeddings_shape
                                    else None
                                ),
                                r2_stems_url=job.result.stems_url if job.result else None,
                            )
                            synced_count += 1
                        elif job.status == "failed":
                            db_client.update_recording_status(
                                hash_prefix=rec.hash_prefix,
                                analysis_status="failed",
                            )
                            synced_count += 1
                    except AnalysisServiceError as e:
                        _record_sync_error(error_groups, "analysis", rec.analysis_job_id, e)

                # Sync LRC job
                if rec.lrc_job_id and rec.lrc_status in ("pending", "processing"):
                    try:
                        job = client.get_job(rec.lrc_job_id)
                        if job.status == "completed":
                            if job.result and job.result.lrc_url:
                                db_client.update_recording_lrc(
                                    hash_prefix=rec.hash_prefix,
                                    r2_lrc_url=job.result.lrc_url,
                                    visibility_status="review",
                                    lrc_source=job.result.lrc_source,
                                )
                                synced_count += 1
                        elif job.status == "failed":
                            db_client.update_recording_status(
                                hash_prefix=rec.hash_prefix,
                                lrc_status="failed",
                            )
                            synced_count += 1
                    except AnalysisServiceError as e:
                        _record_sync_error(error_groups, "LRC", rec.lrc_job_id, e)

            if synced_count > 0:
                console.print(f"[green]Synced {synced_count} job(s)[/green]")
            failed_total = sum(len(job_ids) for job_ids in error_groups.values())
            if failed_total > 0:
                console.print(f"[yellow]Failed to sync {failed_total} job(s):[/yellow]")
                for (kind, message), job_ids in sorted(
                    error_groups.items(), key=lambda item: (-len(item[1]), item[0])
                ):
                    console.print(
                        f"  [yellow]•[/yellow] {len(job_ids)} × {kind}: {message} "
                        f"[dim](e.g. {job_ids[0]})[/dim]"
                    )
            console.print("")
        else:
            console.print("[green]No pending jobs to sync.[/green]")
        return

    # List pending recordings (exclude soft-deleted)
    cursor = db_client.connection.cursor()
    cursor.execute(
        f"""
        SELECT {RECORDING_COLUMNS_FOR_JOIN}, s.title as song_title
        FROM recordings r
        LEFT JOIN songs s ON r.song_id = s.id
        WHERE (r.analysis_status != 'completed' OR r.lrc_status != 'completed')
          AND r.deleted_at IS NULL
          AND (s.deleted_at IS NULL OR s.id IS NULL)
        ORDER BY r.imported_at DESC
        """
    )

    rows = cursor.fetchall()
    if not rows:
        console.print("[green]All recordings are fully processed.[/green]")
        return

    table = Table(title=f"Pending Recordings ({len(rows)} total)")
    table.add_column("Song Title", style="green")
    table.add_column("Analysis", style="magenta")
    table.add_column("Analysis Job", style="dim", no_wrap=True)
    table.add_column("LRC", style="blue")
    table.add_column("LRC Job", style="dim", no_wrap=True)
    table.add_column("Song ID", style="dim", no_wrap=True)
    table.add_column("Hash", style="dim", no_wrap=True)

    for row in rows:
        song_id = row[2] if row[2] else "-"
        hash_prefix = row[1]
        song_title = row[25] if row[25] else "-"
        analysis_status = row[19]
        analysis_job_id = row[20] if row[20] else "-"
        lrc_status = row[21]
        lrc_job_id = row[22] if row[22] else "-"

        table.add_row(
            song_title,
            _colorize_status(analysis_status),
            analysis_job_id,
            _colorize_status(lrc_status),
            lrc_job_id,
            song_id,
            hash_prefix,
        )

    console.print(table)


@app.command("cancel")
def cancel_jobs(
    job_id: Optional[str] = typer.Argument(None, help="Job ID to cancel"),
    all: bool = typer.Option(False, "--all", "-a", help="Cancel all queued and processing jobs"),
    dry_run: bool = typer.Option(
        False, "--dry-run", "-n", help="Show what would be cancelled without cancelling"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Cancel jobs on the Analysis Service.

    Cancel a specific job by ID, or cancel all queued/processing jobs with --all.

    Examples:
        sow-admin audio cancel job_abc123           # Cancel a specific job
        sow-admin audio cancel --all                # Cancel all jobs (with confirmation)
        sow-admin audio cancel --all --yes          # Cancel all jobs (skip confirmation)
        sow-admin audio cancel --all --dry-run      # Preview what would be cancelled

    Requires SOW_ADMIN_API_KEY environment variable to be set.
    """
    if not job_id and not all:
        console.print(
            "[red]Error: Provide a JOB_ID argument or use --all to cancel all jobs.[/red]"
        )
        raise typer.Exit(1)

    if job_id and all:
        console.print("[red]Error: Cannot use both JOB_ID and --all together.[/red]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    try:
        client = AnalysisClient(config.analysis_url)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    if all:
        _cancel_all_jobs(client, dry_run, yes, console)
    else:
        _cancel_single_job(client, job_id, dry_run, yes, console)


def _cancel_single_job(
    client: AnalysisClient,
    job_id: str,
    dry_run: bool,
    yes: bool,
    console: Console,
) -> None:
    """Cancel a single job by ID."""
    if dry_run:
        try:
            job = client.get_job(job_id)
        except AnalysisServiceError as e:
            if e.status_code == 404:
                console.print(f"[red]Job not found: {job_id}[/red]")
                raise typer.Exit(1)
            console.print(f"[red]Failed to get job status: {e}[/red]")
            raise typer.Exit(1)

        if job.status in ("completed", "failed", "cancelled"):
            console.print(
                f"[yellow]Job {job_id} is already {job.status} (nothing to cancel)[/yellow]"
            )
            return

        console.print(
            Panel.fit(
                f"[cyan]Job ID:[/cyan] {job_id}\n"
                f"[cyan]Type:[/cyan] {job.job_type}\n"
                f"[cyan]Status:[/cyan] {_colorize_status(job.status)}\n"
                f"[cyan]Progress:[/cyan] {int(job.progress * 100)}%\n"
                f"[cyan]Stage:[/cyan] {job.stage or '-'}",
                title="Dry Run - Would Cancel Job",
                border_style="yellow",
            )
        )
        return

    try:
        job = client.cancel_job(job_id)
    except AnalysisServiceError as e:
        if e.status_code == 404:
            console.print(f"[red]Job not found: {job_id}[/red]")
        elif e.status_code == 401:
            console.print(f"[red]Authentication failed: Invalid admin API key[/red]")
        elif e.status_code == 503:
            console.print(f"[red]Admin API key not configured on server[/red]")
        else:
            console.print(f"[red]Failed to cancel job: {e}[/red]")
        raise typer.Exit(1)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)

    console.print(
        Panel.fit(
            f"[green]Job cancelled successfully![/green]\n\n"
            f"[cyan]Job ID:[/cyan] {job.job_id}\n"
            f"[cyan]Type:[/cyan] {job.job_type}\n"
            f"[cyan]Status:[/cyan] {_colorize_status(job.status)}",
            title="Job Cancelled",
            border_style="green",
        )
    )


def _cancel_all_jobs(
    client: AnalysisClient,
    dry_run: bool,
    yes: bool,
    console: Console,
) -> None:
    """Cancel all queued and processing jobs."""
    try:
        jobs = client.list_jobs()
    except AnalysisServiceError as e:
        console.print(f"[red]Failed to list jobs: {e}[/red]")
        raise typer.Exit(1)

    cancellable_jobs = [j for j in jobs if j.status in ("queued", "processing")]

    if not cancellable_jobs:
        console.print("[green]No queued or processing jobs to cancel.[/green]")
        return

    if dry_run:
        table = Table(title=f"Dry Run - Would Cancel {len(cancellable_jobs)} Job(s)")
        table.add_column("Job ID", style="dim", no_wrap=True)
        table.add_column("Type", style="cyan")
        table.add_column("Status", style="yellow")
        table.add_column("Progress", justify="right")
        table.add_column("Stage")

        for job in cancellable_jobs:
            table.add_row(
                job.job_id,
                job.job_type,
                _colorize_status(job.status),
                f"{int(job.progress * 100)}%",
                job.stage or "-",
            )

        console.print(table)
        return

    console.print(f"[cyan]Found {len(cancellable_jobs)} job(s) to cancel:[/cyan]")
    for job in cancellable_jobs[:10]:
        console.print(f"  • {job.job_id} ({job.job_type}, {job.status})")
    if len(cancellable_jobs) > 10:
        console.print(f"  ... and {len(cancellable_jobs) - 10} more")

    if not yes:
        if not prompt_confirmation(f"Cancel {len(cancellable_jobs)} job(s)?"):
            console.print("[yellow]Cancelled.[/yellow]")
            raise typer.Exit(0)

    try:
        result = client.cancel_all_jobs()
    except AnalysisServiceError as e:
        if e.status_code == 401:
            console.print(f"[red]Authentication failed: Invalid admin API key[/red]")
        elif e.status_code == 503:
            console.print(f"[red]Admin API key not configured on server[/red]")
        else:
            console.print(f"[red]Failed to cancel jobs: {e}[/red]")
        raise typer.Exit(1)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)

    cancelled_count = result.get("cancelled_count", 0)
    cancelled_ids = result.get("cancelled_job_ids", [])

    console.print(
        Panel.fit(
            f"[green]Successfully cancelled {cancelled_count} job(s)![/green]\n\n"
            f"[dim]Cancelled job IDs:[/dim]\n"
            + "\n".join(f"  • {jid}" for jid in cancelled_ids[:20])
            + (f"\n  ... and {len(cancelled_ids) - 20} more" if len(cancelled_ids) > 20 else ""),
            title="Jobs Cancelled",
            border_style="green",
        )
    )


def _update_recording_status_force(
    db_client: DatabaseClient,
    rec: Any,
    status: str,
    force_url: Optional[str],
    console: Console,
) -> None:
    """Force update a recording's status."""
    from stream_of_worship.admin.db.models import Recording

    if not isinstance(rec, Recording):
        console.print("[red]Invalid recording object[/red]")
        raise typer.Exit(1)

    # Determine if this is an analysis or LRC job based on which job_id exists
    job_type = "unknown"
    if rec.analysis_job_id and not rec.lrc_job_id:
        job_type = "analysis"
    elif rec.lrc_job_id and not rec.analysis_job_id:
        job_type = "lrc"
    elif rec.analysis_job_id and rec.lrc_job_id:
        # Both exist - need to ask user or infer from context
        # For now, update both if status is the same
        job_type = "both"

    if job_type in ("analysis", "both"):
        if status == "completed":
            if force_url:
                db_client.update_recording_analysis(
                    hash_prefix=rec.hash_prefix,
                    r2_stems_url=force_url,
                )
            else:
                # Just update status without URL
                db_client.update_recording_status(
                    hash_prefix=rec.hash_prefix,
                    analysis_status=status,
                )
        else:
            db_client.update_recording_status(
                hash_prefix=rec.hash_prefix,
                analysis_status=status,
            )
        console.print(f"[green]Updated analysis status to '{status}' for {rec.hash_prefix}[/green]")

    if job_type in ("lrc", "both"):
        if status == "completed" and force_url:
            db_client.update_recording_lrc(
                hash_prefix=rec.hash_prefix,
                r2_lrc_url=force_url,
                lrc_source="manual_upload",
            )
        else:
            db_client.update_recording_status(
                hash_prefix=rec.hash_prefix,
                lrc_status=status,
            )
        console.print(f"[green]Updated LRC status to '{status}' for {rec.hash_prefix}[/green]")


def _force_sync_all_pending(
    db_client: DatabaseClient,
    status: str,
    force_url: Optional[str],
    console: Console,
) -> None:
    """Force update all pending recordings."""
    # Get all non-completed recordings (exclude soft-deleted)
    cursor = db_client.connection.cursor()
    cursor.execute(
        f"""
        SELECT {RECORDING_COLUMNS_SELECT} FROM recordings
        WHERE (analysis_status IN ('pending', 'processing', 'failed')
           OR lrc_status IN ('pending', 'processing', 'failed'))
          AND deleted_at IS NULL
        """
    )
    rows = cursor.fetchall()

    if not rows:
        console.print("[green]No pending recordings to update.[/green]")
        return

    from stream_of_worship.admin.db.models import Recording

    updated = 0
    for row in rows:
        rec = Recording.from_row(row)

        # Update analysis if pending/processing/failed
        if rec.analysis_status in ("pending", "processing", "failed"):
            if status == "completed" and force_url:
                db_client.update_recording_analysis(
                    hash_prefix=rec.hash_prefix,
                    r2_stems_url=force_url,
                )
            else:
                db_client.update_recording_status(
                    hash_prefix=rec.hash_prefix,
                    analysis_status=status,
                )
            updated += 1

        # Update LRC if pending/processing/failed
        if rec.lrc_status in ("pending", "processing", "failed"):
            if status == "completed" and force_url:
                db_client.update_recording_lrc(
                    hash_prefix=rec.hash_prefix,
                    r2_lrc_url=force_url,
                    lrc_source="manual_upload",
                )
            else:
                db_client.update_recording_status(
                    hash_prefix=rec.hash_prefix,
                    lrc_status=status,
                )
            updated += 1

    console.print(f"[green]Force updated {updated} recording(s) to status '{status}'[/green]")
    if force_url:
        console.print(f"[dim]URL set: {force_url}[/dim]")


@app.command("cache")
def cache_assets(
    song_id: str = typer.Argument(..., help="Song ID to cache assets for"),
    audio: bool = typer.Option(True, "--audio/--no-audio", help="Download main audio file"),
    stems: bool = typer.Option(
        True, "--stems/--no-stems", help="Download stem files (vocals, drums, bass, other)"
    ),
    lrc: bool = typer.Option(True, "--lrc/--no-lrc", help="Download LRC lyrics file"),
    force: bool = typer.Option(False, "--force", "-f", help="Re-download even if files exist"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Download song assets from R2 to local cache.

    Downloads audio, stems, and LRC files from R2 to the local cache directory
    for offline use. This is useful for tools like the Whisper test driver
    that need local access to audio files.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Look up recording by song_id
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(f"[red]No recording found for song: {song_id}[/red]")
        raise typer.Exit(1)

    # Get song info for display
    song = db_client.get_song(song_id)
    song_title = song.title if song else "Unknown"
    hash_prefix = recording.hash_prefix

    # Initialize R2 client
    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    # Import AssetCache here to avoid circular imports
    from stream_of_worship.admin.services.asset_cache import AssetCache

    # Use the admin cache directory
    cache_dir = get_cache_dir()
    cache = AssetCache(cache_dir=cache_dir, r2_client=r2_client)

    console.print(f"[cyan]Caching assets for: {song_title}[/cyan]")
    console.print(f"[dim]Hash prefix: {hash_prefix}[/dim]")
    console.print()

    downloaded = []
    skipped = []
    failed = []

    # Download audio
    if audio:
        audio_path = cache.get_audio_path(hash_prefix)
        if audio_path.exists() and not force:
            skipped.append(f"Audio: {audio_path}")
        else:
            console.print("[cyan]Downloading audio...[/cyan]")
            path = cache.download_audio(hash_prefix, force=force)
            if path:
                size_mb = path.stat().st_size / (1024 * 1024)
                downloaded.append(f"Audio: {path.name} ({size_mb:.2f} MB)")
                console.print(f"[green]  ✓ {path.name} ({size_mb:.2f} MB)[/green]")
            else:
                failed.append("Audio")
                console.print("[red]  ✗ Failed to download audio[/red]")

    # Download stems
    if stems:
        console.print("[cyan]Downloading stems...[/cyan]")
        stem_names = ["vocals", "drums", "bass", "other"]
        for stem_name in stem_names:
            stem_path = cache.get_stem_path(hash_prefix, stem_name)
            if stem_path.exists() and not force:
                skipped.append(f"Stem '{stem_name}': {stem_path}")
            else:
                path = cache.download_stem(hash_prefix, stem_name, force=force)
                if path:
                    size_mb = path.stat().st_size / (1024 * 1024)
                    downloaded.append(f"Stem '{stem_name}': {path.name} ({size_mb:.2f} MB)")
                    console.print(f"[green]  ✓ {stem_name}.wav ({size_mb:.2f} MB)[/green]")
                else:
                    # Stems might not exist for all recordings
                    console.print(f"[dim]  - {stem_name}.wav (not available)[/dim]")

    # Download LRC
    if lrc:
        lrc_path = cache.get_lrc_path(hash_prefix)
        if lrc_path.exists() and not force:
            skipped.append(f"LRC: {lrc_path}")
        else:
            console.print("[cyan]Downloading LRC...[/cyan]")
            # Always attempt download - download_lrc checks R2 existence internally
            path = cache.download_lrc(hash_prefix, force=force)
            if path:
                downloaded.append(f"LRC: {path.name}")
                console.print(f"[green]  ✓ {path.name}[/green]")
            else:
                console.print(
                    "[yellow]  ! No LRC available (run 'sow-admin lyrics generate' first)[/yellow]"
                )

    # Summary
    console.print()
    console.print("[bold]Cache Summary:[/bold]")
    if downloaded:
        console.print(f"[green]Downloaded: {len(downloaded)} file(s)[/green]")
        for item in downloaded:
            console.print(f"  [green]✓[/green] {item}")
    if skipped:
        console.print(f"[dim]Skipped (already cached): {len(skipped)} file(s)[/dim]")
    if failed:
        console.print(f"[red]Failed: {len(failed)} file(s)[/red]")
        for item in failed:
            console.print(f"  [red]✗[/red] {item}")

    # Show cache location
    cache_dir = cache.cache_dir / hash_prefix
    console.print()
    console.print(f"[dim]Cache location: {cache_dir}[/dim]")


@app.command("review-components")
def review_components(
    song_ids: List[str] = typer.Argument(
        ..., help="One or more song IDs whose entry/exit Chorus metadata to review"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Launch a Textual TUI to view / review / compare / edit component metadata.

    Loads the entry and exit Chorus component rows for each song (as produced by
    the Component Analysis job), downloads the song's audio for playback, and
    opens an interactive editor mirroring ``lyrics edit`` hotkeys.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)
    cache_dir = get_cache_dir()

    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    from stream_of_worship.admin.component_editor.state import SongSession

    sessions: list[SongSession] = []
    for song_id in song_ids:
        song = db_client.get_song(song_id)
        if not song:
            console.print(f"[yellow]No song found for id: {song_id}; skipping.[/yellow]")
            continue
        recording = db_client.get_recording_by_song_id(song_id)
        if not recording:
            console.print(f"[yellow]No recording found for song: {song_id}; skipping.[/yellow]")
            continue
        entry, exit_comp = db_client.get_song_components_entry_exit(song_id)
        if entry is None and exit_comp is None:
            console.print(
                f"[yellow]No component analysis run for {song_id}; "
                f"run `sow-admin audio components {song_id}` first. Skipping.[/yellow]"
            )
            continue

        # v7: Load all essential components (entry, exit, verse1, bridge)
        from stream_of_worship.admin.component_editor.constants import identify_editor_role

        all_components = db_client.get_song_components(song_id)
        components: dict[str, SongComponent | None] = {}
        for comp in all_components:
            editor_role = identify_editor_role(comp)
            if editor_role and editor_role not in components:
                components[editor_role] = comp

        if not components:
            console.print(f"[yellow]No essential components for {song_id}; skipping.[/yellow]")
            continue

        # Ensure audio cached under {cache_dir}/{hash_prefix}/audio/audio.mp3
        audio_cache_dir = cache_dir / recording.hash_prefix / "audio"
        audio_cache_dir.mkdir(parents=True, exist_ok=True)
        audio_path = audio_cache_dir / "audio.mp3"
        if not audio_path.exists():
            try:
                r2_client.download_audio(recording.hash_prefix, audio_path)
            except Exception as e:
                console.print(
                    f"[yellow]Failed to download audio for {song_id}: {e}; skipping.[/yellow]"
                )
                continue

        structured_lyrics_dict: dict | None = None
        if recording.structured_lyrics:
            try:
                structured_lyrics_dict = json.loads(recording.structured_lyrics)
            except (json.JSONDecodeError, TypeError):
                structured_lyrics_dict = None

        sessions.append(
            SongSession(
                song_id=song_id,
                song_title=song.title,
                hash_prefix=recording.hash_prefix,
                audio_path=str(audio_path),
                audio_duration=recording.duration_seconds,
                components=components,
                entry_component=entry,
                exit_component=exit_comp,
                song=song,
                structured_lyrics=structured_lyrics_dict,
            )
        )

    if not sessions:
        console.print("[red]No valid songs with component analysis to review.[/red]")
        raise typer.Exit(1)

    console.print(
        f"[cyan]Launching Component Metadata editor for {len(sessions)} song(s)...[/cyan]"
    )

    from stream_of_worship.admin.component_editor.app import ComponentEditorApp
    from stream_of_worship.admin.component_editor.state import ComponentEditorState
    from stream_of_worship.admin.services.playback import PlaybackService

    editor_state = ComponentEditorState(sessions=sessions)
    playback = PlaybackService()
    app = ComponentEditorApp(
        editor_state=editor_state,
        playback_service=playback,
        cache_dir=cache_dir,
        r2_client=r2_client,
        db_client=db_client,
    )
    app.run()

    playback.stop()


def _read_key_nonblocking() -> Optional[str]:
    """Read a key press without blocking.

    Returns:
        Key name ('left', 'right', 'q', etc.) or None if no key pressed.
    """
    # Check if input is available
    if not select.select([sys.stdin], [], [], 0)[0]:
        return None

    # Read the key
    ch = sys.stdin.read(1)

    # Handle escape sequences (arrow keys)
    if ch == "\x1b":
        # Check for more characters in the sequence
        if select.select([sys.stdin], [], [], 0.05)[0]:
            ch2 = sys.stdin.read(1)
            if ch2 == "[":
                if select.select([sys.stdin], [], [], 0.05)[0]:
                    ch3 = sys.stdin.read(1)
                    if ch3 == "C":
                        return "right"
                    elif ch3 == "D":
                        return "left"
                    elif ch3 == "A":
                        return "up"
                    elif ch3 == "B":
                        return "down"
        return "escape"

    return ch


def _drain_input_buffer() -> None:
    """Drain any buffered input to prevent key lag."""
    while select.select([sys.stdin], [], [], 0)[0]:
        sys.stdin.read(1)


@app.command("playback")
def playback_audio(
    song_id: str = typer.Argument(..., help="Song ID to play"),
    start: float = typer.Option(0.0, "--start", "-s", help="Start position in seconds"),
    volume: float = typer.Option(0.8, "--volume", "-v", help="Volume (0.0-1.0)"),
    force_download: bool = typer.Option(False, "--force", "-f", help="Re-download audio"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """Play audio for a song directly from the terminal.

    Downloads audio from R2 if not cached locally, then plays it using
    miniaudio. Shows a progress bar during playback.

    Controls: Left/Right arrows to skip -/+5s, Ctrl+C to stop.
    """
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # Look up recording by song_id
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(f"[red]No recording found for song: {song_id}[/red]")
        console.print(f"[dim]Run 'sow-admin audio download {song_id}' first.[/dim]")
        raise typer.Exit(1)

    # Get song info for display
    song = db_client.get_song(song_id)
    song_title = song.title if song else "Unknown"
    artist = song.composer if song else "Unknown"

    # Initialize R2 client
    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    # Initialize asset cache
    from stream_of_worship.admin.services.asset_cache import AssetCache

    cache_dir = get_cache_dir()
    cache = AssetCache(cache_dir=cache_dir, r2_client=r2_client)

    hash_prefix = recording.hash_prefix

    # Check local cache and download if needed
    audio_path = cache.get_audio_path(hash_prefix)
    if not audio_path.exists() or force_download:
        console.print("[cyan]Downloading audio from R2...[/cyan]")
        downloaded_path = cache.download_audio(hash_prefix, force=force_download)
        if not downloaded_path:
            console.print("[red]Failed to download audio from R2.[/red]")
            raise typer.Exit(1)
        audio_path = downloaded_path
        size_mb = audio_path.stat().st_size / (1024 * 1024)
        console.print(f"[green]Downloaded: {audio_path.name} ({size_mb:.2f} MB)[/green]")

    # Initialize playback service
    from stream_of_worship.admin.services.playback import PlaybackService

    playback = PlaybackService(volume=volume)

    # Load the audio file
    if not playback.load(audio_path):
        console.print(f"[red]Failed to load audio file: {audio_path}[/red]")
        raise typer.Exit(1)

    # Validate start position
    if start >= playback.duration_seconds:
        console.print(
            f"[red]Start position ({start:.1f}s) exceeds duration ({playback.duration_seconds:.1f}s)[/red]"
        )
        raise typer.Exit(1)

    # Start playback
    if not playback.play(start_seconds=start):
        console.print("[red]Failed to start playback.[/red]")
        raise typer.Exit(1)

    # Display progress using Rich Live
    def format_time(seconds: float) -> str:
        """Format seconds as MM:SS."""
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}:{secs:02d}"

    def create_display(current: float, total: float) -> Panel:
        """Create the playback display panel."""
        # Calculate progress
        progress_pct = (current / total * 100) if total > 0 else 0
        bar_width = 40
        filled = int(bar_width * progress_pct / 100)
        empty = bar_width - filled

        # Build progress bar
        progress_bar = f"[green]{'█' * filled}[/green][dim]{'░' * empty}[/dim]"

        # Build display text
        lines = [
            f"[bold cyan]Playing:[/bold cyan] {song_title} - {artist}",
            f"{progress_bar} {format_time(current)} / {format_time(total)}",
            "",
            "[dim]← -5s | → +5s | Ctrl+C stop[/dim]",
        ]

        return Panel(
            "\n".join(lines),
            border_style="cyan",
            padding=(0, 1),
        )

    stopped_by_user = False
    total_duration = playback.duration_seconds

    # Save terminal settings and switch to raw mode for key input
    old_settings = termios.tcgetattr(sys.stdin)
    try:
        tty.setcbreak(sys.stdin.fileno())

        with Live(
            create_display(start, total_duration),
            console=console,
            refresh_per_second=4,
            transient=True,
        ) as live:
            while playback.is_playing:
                # Check for key input
                key = _read_key_nonblocking()
                if key == "right":
                    playback.skip_forward(5.0)
                    _drain_input_buffer()  # Clear buffered keys after skip
                elif key == "left":
                    playback.skip_backward(5.0)
                    _drain_input_buffer()  # Clear buffered keys after skip

                # Update display
                current = playback.position_seconds
                live.update(create_display(current, total_duration))
                time.sleep(0.05)

    except KeyboardInterrupt:
        stopped_by_user = True
    finally:
        # Restore terminal settings
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
        playback.stop()

    if stopped_by_user:
        console.print("[yellow]Playback stopped.[/yellow]")
    else:
        console.print("[green]Playback finished.[/green]")


@app.command("batch")
def batch(
    album: List[str] = typer.Option(
        [],
        "--album",
        help=(
            "Filter by album name (substring, case-insensitive; matches album_name or "
            "album_series). Repeatable: songs matching any occurrence are selected."
        ),
    ),
    album_file: Optional[Path] = typer.Option(
        None,
        "--album-file",
        help=(
            "File listing album names, one per line (# comments and blank lines ignored). "
            "Union with repeated --album."
        ),
    ),
    song: Optional[str] = typer.Option(None, "--song", help="Filter by song name (partial match)"),
    lrc_status: Optional[str] = typer.Option(None, "--lrc-status", help="Filter by LRC status"),
    download_status: Optional[str] = typer.Option(
        None, "--download-status", help="Filter by download status"
    ),
    analysis_status: Optional[str] = typer.Option(
        None, "--analysis-status", help="Filter by analysis status"
    ),
    song_id: Optional[str] = typer.Option(
        None,
        "--song-id",
        help=(
            "Target one song by ID (exclusive with --album/--song/status "
            "filters/--stdin/--limit); for remediating a failed song"
        ),
    ),
    stdin: bool = typer.Option(False, "--stdin", help="Read song IDs from stdin (pipe-friendly)"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Maximum number of songs to process"),
    download: bool = typer.Option(False, "--download", help="Run the download step"),
    generate_lyrics: bool = typer.Option(
        False, "--generate-lyrics", help="Run the LRC generation step"
    ),
    analyze: bool = typer.Option(False, "--analyze", help="Run the analysis step"),
    embedding: bool = typer.Option(False, "--embedding", help="Run the embedding step"),
    components: bool = typer.Option(
        False,
        "--components",
        help="Run the component analysis step (snap-to-downbeat, energy roles, "
        "LLM theme + vocal posture classification)",
    ),
    backfill_lyrics: bool = typer.Option(
        False,
        "--backfill-lyrics",
        help="Backfill structured lyrics from YouTube for existing recordings",
    ),
    use_llm: bool = typer.Option(
        True,
        "--llm/--no-llm",
        help=(
            "Use LLM to extract/cleanup structured lyrics (default: on). "
            "--no-llm falls back to the regex heuristic only."
        ),
    ),
    all_steps: bool = typer.Option(False, "--all-steps", help="Run all steps in order"),
    analysis_tier: str = typer.Option(
        "fast", "--analysis-tier", help="Analysis tier: fast (default) or full"
    ),
    force: bool = typer.Option(
        False, "--force", help="Force re-run of a single step (requires exactly one step flag)"
    ),
    resume: Optional[Path] = typer.Option(
        None, "--resume", help="Resume from a manifest file (skip submission, only re-poll)"
    ),
    stale_after: int = typer.Option(
        120,
        "--stale-after",
        help="Minutes after which a 'processing' song is treated as lost (default: 120)",
    ),
    download_concurrency: int = typer.Option(
        3, "--download-concurrency", help="Max concurrent downloads (default: 3)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be processed without executing"
    ),
    format: str = typer.Option("rich", "--format", help="Output format (rich, json)"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Batch process songs: download audio, generate LRC, analyze, and embed.

    Each phase is gated strictly by its step flag: --download, --generate-lyrics,
    --analyze, --embedding, --components, or --all-steps. No phase runs as a
    side effect of another.

    --all-steps is the one command that fills everything missing and
    re-identifies components whose structured-lyrics input changed (this run
    only). It includes --backfill-lyrics + --components and fetches structured
    lyrics during download for new songs. Components auto-skips songs already
    classified with recording-level theme/posture — use `--force --components`
    to force reclassify everything, or `--backfill-lyrics --force --components`
    to re-identify after backfilling structured lyrics for all songs (note:
    --force does not refetch already-present structured lyrics).
    --song-id targets exactly one song by ID (exclusive with the selection filters); use it
    to remediate a song that failed a prior batch run.

    Examples:
        sow-admin audio batch --album 深愛耶穌 --all-steps
        sow-admin audio batch --album 敬拜讚美15 --album 深愛耶穌 --all-steps
        sow-admin audio batch --album-file albums.txt --all-steps
        sow-admin audio batch --song-id <song_id> --all-steps
        sow-admin audio batch --album 深愛耶穌 --backfill-lyrics --generate-lyrics --components
        sow-admin audio batch --album 深愛耶穌 --backfill-lyrics --force --components
        sow-admin audio batch --analysis-status incomplete --analyze \\
            --analysis-tier fast --limit 500
        sow-admin audio batch --resume ~/.local/share/sow-admin/batch/2026-06-30T0215_manifest.json
    """
    # Validate format
    if format not in ("rich", "json"):
        console.print(f"[red]Invalid format: {format}. Must be 'rich' or 'json'[/red]")
        raise typer.Exit(1)

    # Validate status filters
    valid_lrc_statuses = {"pending", "processing", "completed", "failed", "incomplete"}
    if lrc_status and lrc_status not in valid_lrc_statuses:
        console.print(
            f"[red]Invalid LRC status: {lrc_status}. Must be one of: {', '.join(valid_lrc_statuses)}[/red]"
        )
        raise typer.Exit(1)

    valid_download_statuses = {"pending", "processing", "completed", "failed"}
    if download_status and download_status not in valid_download_statuses:
        console.print(
            f"[red]Invalid download status: {download_status}. Must be one of: {', '.join(valid_download_statuses)}[/red]"
        )
        raise typer.Exit(1)

    valid_analysis_statuses = {
        "pending",
        "processing",
        "partial",
        "completed",
        "failed",
        "incomplete",
    }
    if analysis_status and analysis_status not in valid_analysis_statuses:
        console.print(
            f"[red]Invalid analysis status: {analysis_status}. Must be one of: "
            f"{', '.join(sorted(valid_analysis_statuses))}[/red]"
        )
        raise typer.Exit(1)

    # Validate analysis tier
    if analysis_tier not in ("fast", "full"):
        console.print(
            f"[red]Invalid analysis tier: {analysis_tier}. Must be 'fast' or 'full'[/red]"
        )
        raise typer.Exit(1)

    # --resume mutual exclusivity
    if resume is not None:
        resume_conflicts = [
            ("--album", album),
            ("--album-file", album_file),
            ("--song", song),
            ("--lrc-status", lrc_status),
            ("--download-status", download_status),
            ("--analysis-status", analysis_status),
            ("--stdin", stdin),
            ("--limit", limit),
            ("--song-id", song_id),
            ("--download", download),
            ("--generate-lyrics", generate_lyrics),
            ("--analyze", analyze),
            ("--embedding", embedding),
            ("--components", components),
            ("--all-steps", all_steps),
            ("--force", force),
        ]
        for flag_name, flag_val in resume_conflicts:
            if flag_val:
                console.print(f"[red]--resume is mutually exclusive with {flag_name}.[/red]")
                raise typer.Exit(1)

    # --song-id mutual exclusivity: it is a selection method like --stdin;
    # filter flags compose with each other but not with a direct ID.
    if song_id is not None:
        selection_conflicts = [
            ("--album", album),
            ("--album-file", album_file),
            ("--song", song),
            ("--lrc-status", lrc_status),
            ("--download-status", download_status),
            ("--analysis-status", analysis_status),
            ("--stdin", stdin),
            ("--limit", limit),
        ]
        for flag_name, flag_val in selection_conflicts:
            if flag_val:
                console.print(f"[red]--song-id is mutually exclusive with {flag_name}.[/red]")
                raise typer.Exit(1)

    # Merge repeated --album occurrences with --album-file contents (union, deduped)
    albums: List[str] = []
    for a in list(album) + (_read_albums_from_file(album_file) if album_file else []):
        if a not in albums:
            albums.append(a)

    # Resolve selected steps
    step_flags = {
        "download": download,
        "generate_lyrics": generate_lyrics,
        "analyze": analyze,
        "embedding": embedding,
        "components": components,
        "backfill_lyrics": backfill_lyrics,
    }
    selected_steps: List[str] = [s for s, v in step_flags.items() if v]

    if all_steps:
        selected_steps = [
            "download",
            "backfill_lyrics",
            "generate_lyrics",
            "analyze",
            "embedding",
            "components",
        ]
    elif not selected_steps and resume is None:
        console.print(
            "[red]No step flags selected. Specify at least one of "
            "--download, --generate-lyrics, --analyze, --embedding, --components, "
            "--backfill-lyrics, or --all-steps.[/red]"
        )
        raise typer.Exit(1)

    # --backfill-lyrics mutual exclusivity: only allowed with --generate-lyrics (and
    # --components, a fill-missing pair). --all-steps bypasses this check.
    if "backfill_lyrics" in selected_steps and not all_steps:
        conflicting = {"download", "analyze", "embedding"} & set(selected_steps)
        if conflicting:
            console.print(
                f"[red]--backfill-lyrics cannot be combined with "
                f"{', '.join(sorted(conflicting))}. "
                f"Only --generate-lyrics and --components are allowed alongside "
                f"--backfill-lyrics.[/red]"
            )
            raise typer.Exit(1)

    # Force scoping
    if force:
        if all_steps:
            console.print(
                "[red]--force with --all-steps is not supported. Cascading overrides "
                "across download/LRC/analysis/embedding are unsafe; specify exactly "
                "one step flag alongside --force.[/red]"
            )
            raise typer.Exit(1)
        # --backfill-lyrics always skips already-present structured lyrics
        # (fill-missing); --force is scoped to the non-backfill step only.
        non_backfill_steps = [s for s in selected_steps if s != "backfill_lyrics"]
        if non_backfill_steps and len(non_backfill_steps) != 1:
            console.print(
                "[red]--force requires exactly one step flag "
                "(--download, --generate-lyrics, --analyze, --embedding, or --components).[/red]"
            )
            raise typer.Exit(1)
        if len(non_backfill_steps) == 1 and "download" in non_backfill_steps:
            console.print(
                "[red]--force --download is not supported. Re-download changes "
                "content_hash/hash_prefix and orphans downstream R2 artifacts. "
                "Use the two-step soft-delete + purge workflow:[/red]\n"
                "  sow-admin audio delete --recording --hash-prefix <old>\n"
                "  sow-admin maintenance purge-soft-deletes --entity recordings "
                "--hash-prefix <old> --confirm\n"
                "  sow-admin audio batch --song-id <song_id> --download"
            )
            raise typer.Exit(1)

    # Warn if analysis tier given without analyze step
    if analysis_tier and "analyze" not in selected_steps and resume is None:
        console.print(
            f"[yellow]--analysis-tier {analysis_tier} ignored (no --analyze step selected).[/yellow]"
        )

    # Load config
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    # --resume path: skip selection, re-poll manifest
    if resume is not None:
        manifest_data = _load_manifest(resume)
        if manifest_data is None:
            console.print(f"[red]Could not read manifest: {resume}[/red]")
            raise typer.Exit(1)

        try:
            r2_client = R2Client(
                bucket=config.r2_bucket,
                endpoint_url=config.r2_endpoint_url,
                region=config.r2_region,
            )
        except ValueError as e:
            console.print(f"[red]R2 configuration error: {e}[/red]")
            raise typer.Exit(1)

        try:
            analysis_client = AnalysisClient(config.analysis_url)
        except ValueError as e:
            console.print(f"[red]Analysis service not configured: {e}[/red]")
            raise typer.Exit(1)

        results = _resume_from_manifest(
            manifest_data=manifest_data,
            manifest_path=resume,
            db_client=db_client,
            r2_client=r2_client,
            analysis_client=analysis_client,
            stale_after_minutes=stale_after,
            console=console,
            database_url=config.get_connection_url(),
            download_concurrency=download_concurrency,
            config=config,
        )
        _print_stats(
            results,
            db_client,
            console,
            format,
            selected_steps=manifest_data.get("selected_steps", []),
        )

        # Exit nonzero if any step has a failure
        failed_any = any(v == "failed" for r in results.values() for v in r.values())
        if failed_any:
            raise typer.Exit(1)
        return

    # Normal path: resolve song IDs
    if song_id is not None:
        target_song = db_client.get_song(song_id)
        if not target_song:
            console.print(f"[red]Song not found: {song_id}[/red]")
            raise typer.Exit(1)
        song_ids = [song_id]
    else:
        song_ids = _resolve_song_ids(
            db_client, albums, song, lrc_status, download_status, analysis_status, stdin, limit
        )
    if not song_ids:
        console.print("[yellow]No songs found matching the criteria.[/yellow]")
        raise typer.Exit(0)

    if dry_run:
        _print_dry_run_v4(
            db_client,
            song_ids,
            selected_steps,
            force,
            analysis_tier,
            stale_after,
        )
        return

    # --backfill-lyrics step: fetch structured lyrics for existing recordings.
    # Runs before any LRC step so the freshly-backfilled structured lyrics
    # are available to resolve_lyrics_text.
    if "backfill_lyrics" in selected_steps:
        console.print(f"[cyan]Backfilling structured lyrics for {len(song_ids)} song(s)...[/cyan]")
        backfill_results: Dict[str, dict] = {sid: {} for sid in song_ids}
        for i, sid in enumerate(song_ids, 1):
            console.print(f"[{i}/{len(song_ids)}] Backfilling {sid}...")
            recording = db_client.get_recording_by_song_id(sid)
            if not recording:
                console.print(f"  [yellow]→ {sid} (skipped: no recording)[/yellow]")
                backfill_results[sid]["backfill_lyrics"] = "skipped"
                continue
            if is_published(recording):
                console.print(
                    f"  [yellow]→ {sid} (skipped: published recording — demote first)[/yellow]"
                )
                backfill_results[sid]["backfill_lyrics"] = "skipped_published"
                continue
            if not recording.youtube_url:
                console.print(f"  [yellow]→ {sid} (skipped: no YouTube URL)[/yellow]")
                backfill_results[sid]["backfill_lyrics"] = "skipped"
                continue
            # Skip-if-present is UNCONDITIONAL — --force does NOT override it.
            # --force is scoped to the components step only (resolved Q2).
            if _structured_lyrics_has_sections(recording.structured_lyrics):
                console.print(
                    f"  [yellow]→ {sid} (skipped: structured lyrics already present)[/yellow]"
                )
                backfill_results[sid]["backfill_lyrics"] = "skipped"
                continue
            try:
                _backfill_lyrics_for_song(
                    song_id=sid,
                    db_client=db_client,
                    console=console,
                    url=recording.youtube_url,
                    use_llm=use_llm,
                )
                backfill_results[sid]["backfill_lyrics"] = "completed"
            except typer.Exit:
                backfill_results[sid]["backfill_lyrics"] = "failed"
            except Exception as e:
                console.print(f"  [red]✗ {sid} failed: {e}[/red]")
                backfill_results[sid]["backfill_lyrics"] = "failed"

        # If backfill_lyrics is the only step, print stats and return
        if selected_steps == ["backfill_lyrics"]:
            backfill_completed = sum(
                1 for r in backfill_results.values() if r.get("backfill_lyrics") == "completed"
            )
            backfill_skipped = sum(
                1 for r in backfill_results.values() if r.get("backfill_lyrics") == "skipped"
            )
            backfill_failed = sum(
                1 for r in backfill_results.values() if r.get("backfill_lyrics") == "failed"
            )
            backfill_protected = sum(
                1
                for r in backfill_results.values()
                if r.get("backfill_lyrics") == "skipped_published"
            )
            console.print()
            console.print("[cyan]Backfill Summary:[/cyan]")
            console.print(f"  Completed: {backfill_completed}")
            console.print(f"  Skipped:   {backfill_skipped}")
            console.print(f"  Failed:    {backfill_failed}")
            console.print(f"  Protected (published): {backfill_protected}")
            console.print(f"  Total:     {len(song_ids)}")
            if backfill_failed:
                raise typer.Exit(1)
            return

        # If combined with other steps, merge results and fall through
        results = backfill_results
    else:
        results = {}

    # Songs whose structured lyrics were backfilled THIS run: their component
    # input data changed, so components are re-identified even when existing
    # component rows already carry theme/posture (surgical, no --force needed).
    newly_backfilled: set[str] = {
        sid for sid, r in results.items() if r.get("backfill_lyrics") == "completed"
    }

    # Initialize R2 and Analysis clients
    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    try:
        analysis_client = AnalysisClient(config.analysis_url)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    results = _process_batch(
        db_client=db_client,
        r2_client=r2_client,
        analysis_client=analysis_client,
        song_ids=song_ids,
        selected_steps=selected_steps,
        force=force,
        analysis_tier=analysis_tier,
        stale_after_minutes=stale_after,
        console=console,
        database_url=config.get_connection_url(),
        download_concurrency=download_concurrency,
        initial_results=results if results else None,
        config=config,
        use_llm=use_llm,
        newly_backfilled=newly_backfilled,
    )

    # Print final stats
    _print_stats(results, db_client, console, format, selected_steps=selected_steps)

    # Exit nonzero if any selected step has a failure
    failed_any = any(
        results.get(sid, {}).get(step) == "failed" for sid in song_ids for step in selected_steps
    )
    if failed_any:
        raise typer.Exit(1)


def _resolve_song_ids(
    db_client: DatabaseClient,
    albums: List[str],
    song: Optional[str],
    lrc_status: Optional[str],
    download_status: Optional[str],
    analysis_status: Optional[str],
    stdin: bool,
    limit: Optional[int],
) -> list[str]:
    """Resolve song IDs based on filters.

    Args:
        db_client: Database client
        albums: List of album substring filters, OR-ed together; empty list
            means no album filter (substring, case-insensitive; matches
            album_name or album_series)
        song: Filter by song name (partial match, case-insensitive)
        lrc_status: Filter by LRC status
        download_status: Filter by download status
        analysis_status: Filter by analysis status
        stdin: Read song IDs from stdin
        limit: Maximum number of songs to return

    Returns:
        List of song IDs to process
    """
    if stdin:
        song_ids = read_song_ids_from_stdin()
        if limit:
            song_ids = song_ids[:limit]
        return song_ids

    song_ids: list[str] = []
    albums_or_none: List[Optional[str]] = list(albums) if albums else [None]

    for album in albums_or_none:
        rows = db_client.list_recordings_with_songs(
            status=analysis_status,
            lrc_status=lrc_status,
            album=album,
            limit=None,
            sort_by="created",
        )

        for recording, song_title, album_name, album_series in rows:
            if not recording.song_id:
                continue

            if download_status and recording.download_status != download_status:
                continue

            if song and (not song_title or song.lower() not in song_title.lower()):
                continue

            if recording.song_id not in song_ids:
                song_ids.append(recording.song_id)

    has_status_filters = download_status or lrc_status or analysis_status
    if not has_status_filters:
        for album in albums_or_none:
            songs = db_client.list_songs(album=album, limit=None)
            for s in songs:
                if s.id in song_ids:
                    continue
                if song and (not s.title or song.lower() not in s.title.lower()):
                    continue
                existing_recording = db_client.get_recording_by_song_id(s.id)
                if not existing_recording:
                    song_ids.append(s.id)

    if limit:
        song_ids = song_ids[:limit]
    return song_ids


def _print_dry_run(db_client: DatabaseClient, song_ids: list[str]) -> None:
    """Print dry run information showing what would be processed.

    Args:
        db_client: Database client
        song_ids: List of song IDs to show
    """
    console.print("[cyan]Dry run mode - would process the following songs:[/cyan]")
    console.print()

    for song_id in song_ids:
        song = db_client.get_song(song_id)
        recording = db_client.get_recording_by_song_id(song_id)

        if song and recording:
            console.print(f"  [cyan]•[/cyan] {song.title} ({recording.hash_prefix})")
            console.print(f"    [dim]Album:[/dim] {song.album_name or '-'}")
            console.print(f"    [dim]Download:[/dim] {recording.download_status}")
            console.print(f"    [dim]LRC:[/dim] {recording.lrc_status}")
        elif song:
            console.print(f"  [yellow]•[/yellow] {song.title} (no recording - will download)")
            console.print(f"    [dim]Album:[/dim] {song.album_name or '-'}")
        else:
            console.print(f"  [red]•[/red] {song_id} (song not found)")

    console.print(f"\n[dim]Total: {len(song_ids)} song(s)[/dim]")


def _print_dry_run_v4(
    db_client: DatabaseClient,
    song_ids: list[str],
    selected_steps: List[str],
    force: bool,
    analysis_tier: str,
    stale_after: int,
) -> None:
    """Print dry run information for the v4 batch command.

    Args:
        db_client: Database client
        song_ids: List of song IDs to show
        selected_steps: Steps that will run
        force: Whether force is set
        analysis_tier: fast or full
        stale_after: Staleness threshold in minutes
    """
    batch_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%S") + "_batch"
    console.print("[cyan]Dry run mode[/cyan]")
    console.print()
    console.print(f"[dim]Batch ID:[/dim] {batch_id}")
    console.print(f"[dim]Selected steps:[/dim] {', '.join(selected_steps)}")
    console.print(f"[dim]Force:[/dim] {force}")
    if "analyze" in selected_steps:
        console.print(f"[dim]Analysis tier:[/dim] {analysis_tier}")
    console.print(f"[dim]Stale after:[/dim] {stale_after} minutes")
    console.print(
        "[dim]Ordering:[/dim] recordings.created_at ASC, hash_prefix ASC; "
        "unrecorded by album, title"
    )

    with_recording: list[tuple] = []
    missing: list[tuple] = []
    not_found: list[str] = []

    for song_id in song_ids:
        song = db_client.get_song(song_id)
        recording = db_client.get_recording_by_song_id(song_id)

        if song and recording:
            with_recording.append((song, recording))
        elif song:
            missing.append((song,))
        else:
            not_found.append(song_id)

    total = len(song_ids)
    console.print(
        f"[dim]Count:[/dim] {total} song(s)  "
        f"({len(with_recording)} with recording, {len(missing)} missing)"
    )
    console.print()

    if with_recording:
        console.print(f"[cyan]With recording ({len(with_recording)}):[/cyan]")
        for song, recording in with_recording:
            console.print(f"  [cyan]•[/cyan] {song.title} ({song.id}, {recording.hash_prefix})")
            console.print(f"    [dim]Album:[/dim] {song.album_name or '-'}")
            console.print(f"    [dim]Download:[/dim] {recording.download_status}")
            console.print(f"    [dim]LRC:[/dim] {recording.lrc_status}")
            console.print(f"    [dim]Analysis:[/dim] {recording.analysis_status}")
            if "backfill_lyrics" in selected_steps:
                has_structured = False
                if recording.structured_lyrics:
                    try:
                        parsed = json.loads(recording.structured_lyrics)
                        has_structured = bool(parsed and parsed.get("sections"))
                    except (json.JSONDecodeError, TypeError):
                        has_structured = False
                console.print(
                    f"    [dim]Structured lyrics:[/dim] {'yes' if has_structured else 'no'}"
                )
            if "components" in selected_steps:
                console.print(
                    f"    [dim]Components:[/dim] {len(db_client.get_song_components(song.id))} row(s)"
                )
        console.print()

    if missing:
        console.print(f"[yellow]Missing recording — will download ({len(missing)}):[/yellow]")
        for (song,) in missing:
            console.print(f"  [yellow]•[/yellow] {song.title} ({song.id})")
            console.print(f"    [dim]Album:[/dim] {song.album_name or '-'}")
        console.print()

    if not_found:
        console.print(f"[red]Song not found ({len(not_found)}):[/red]")
        for song_id in not_found:
            console.print(f"  [red]•[/red] {song_id}")


def _download_and_create_recording(
    song_id: str,
    song: Song,
    db_client: DatabaseClient,
    r2_client: R2Client,
    console: Console,
    use_llm: bool = True,
) -> tuple[Optional[Recording], Optional[str]]:
    """Download audio from YouTube, upload to R2, and create a Recording entry.

    Mirrors the single-song import path: after the R2 upload succeeds (the
    only non-refundable cost), fetches structured lyrics from the video
    description so --all-steps yields structured-lyrics-backed component
    identification. Non-fatal on failure — the download still succeeds.

    Args:
        song_id: Song ID
        song: Song object with metadata
        db_client: Database client
        r2_client: R2 client
        console: Rich console
        use_llm: Use LLM to extract/cleanup structured lyrics

    Returns:
        Tuple of (Recording or None, error message or None)
    """
    try:
        downloader = YouTubeDownloader()

        album_for_query = song.album_name
        if song.title == song.album_name:
            album_for_query = None

        query = downloader.build_search_query(
            title=song.title,
            composer=song.composer,
            album=album_for_query,
            suffix=OFFICIAL_LYRICS_SUFFIX,
        )

        console.print(f"  Downloading from YouTube...")
        try:
            audio_path, youtube_url, video_title = downloader.download_with_info(
                query, max_results=5, song_title=song.title
            )
        except RuntimeError as e:
            if "No matching title found" in str(e):
                console.print(
                    f"  [yellow]⚠ No matching title in top 5 search results for '{song.title}'[/yellow]"
                )
                console.print(
                    f"  [yellow]  Use 'sow_admin audio download {song_id} --youtube-url <url>' to manually specify the correct video.[/yellow]"
                )
                return None, "no matching title in top 5 search results"
            raise

        file_size = audio_path.stat().st_size
        console.print(f"  [dim]Downloaded: {audio_path.name} ({_format_size_mb(file_size)})[/dim]")

        content_hash = compute_file_hash(audio_path)
        prefix = get_hash_prefix(content_hash)

        duration = probe_duration(audio_path)
        if duration:
            console.print(f"  [dim]Duration: {duration:.1f}s[/dim]")

        existing_recording = db_client.get_recording_by_hash(prefix)
        if existing_recording:
            existing_song = (
                db_client.get_song(existing_recording.song_id)
                if existing_recording.song_id
                else None
            )
            existing_song_title = (
                existing_song.title if existing_song else existing_recording.song_id
            )
            console.print(
                f"  [yellow]⚠ Duplicate hash: audio matches existing recording for song '{existing_song_title}'[/yellow]"
            )
            console.print(
                f"  [yellow]  This song likely downloaded the wrong video. Use 'sow_admin audio download {song_id} --youtube-url <url>' to manually specify the correct video.[/yellow]"
            )
            audio_path.unlink(missing_ok=True)
            return None, f"duplicate hash: shares audio with song '{existing_song_title}'"

        console.print(f"  Uploading to R2...")
        r2_url = r2_client.upload_audio(audio_path, prefix)
        console.print(f"  [green]→ Uploaded: {r2_url}[/green]")

        # Fetch structured lyrics AFTER the duplicate-hash early return and
        # the R2 upload: a discarded duplicate download must not burn an LLM
        # lyrics extraction, and the upload is the only pre-fetch cost paid.
        structured_raw: Optional[str] = None
        structured_json_str: Optional[str] = None
        if youtube_url:
            try:
                structured_raw, structured_json_str, src = fetch_structured_lyrics(
                    youtube_url=youtube_url,
                    song_title=song.title,
                    band=song.composer,
                    source="auto",
                    use_llm=use_llm,
                    console=console,
                )
            except Exception as e:
                # Non-fatal: download still succeeds; components will use
                # fallback segmentation. User can --backfill-lyrics later.
                # Catches typer.Exit(1) (subclass of Exception via
                # click.exceptions.Exit) which services.lrc_jobs.fetch_structured_lyrics raises
                # on LLM parse failure with use_llm=True — critical in the
                # thread context where typer.Exit would otherwise propagate to
                # _download_worker's except Exception and mark the download
                # failed.
                console.print(f"  [yellow]Structured lyrics fetch failed (non-fatal): {e}[/yellow]")
            else:
                structured_json = json.loads(structured_json_str)
                if structured_json and structured_json.get("sections"):
                    num_sections = len(structured_json["sections"])
                    console.print(
                        f"  [green]✓ Structured lyrics ({src}): {num_sections} section(s)[/green]"
                    )
                else:
                    console.print(
                        f"  [yellow]~ No section tags from {src} — stored raw only; "
                        f"re-run with --backfill-lyrics later[/yellow]"
                    )
        recording = Recording(
            content_hash=content_hash,
            hash_prefix=prefix,
            song_id=song_id,
            original_filename=audio_path.name,
            file_size_bytes=file_size,
            imported_at=datetime.now().isoformat(),
            r2_audio_url=r2_url,
            download_status="completed",
            youtube_url=youtube_url,
            duration_seconds=duration,
            structured_lyrics_raw=structured_raw,
            structured_lyrics=structured_json_str,
        )
        db_client.insert_recording(recording)
        console.print(f"  [green]✓ Recording created (hash_prefix: {prefix})[/green]")

        audio_path.unlink(missing_ok=True)

        return recording, None

    except Exception as e:
        console.print(f"  [red]✗ Download failed: {e}[/red]")
        return None, str(e)


def _download_if_needed(
    song_id: str,
    recording: Recording,
    db_client: DatabaseClient,
    r2_client: R2Client,
    console: Console,
) -> dict:
    """Download audio if not on R2. Sets download_status in DB.

    Args:
        song_id: Song ID
        recording: Recording object
        db_client: Database client
        r2_client: R2 client
        console: Rich console

    Returns:
        Dict with download result:
            {'download': 'completed'|'skipped_r2'|'skipped_published'|'failed',
             'error': str}
    """
    hash_prefix = recording.hash_prefix

    if is_published(recording):
        console.print(
            f"  [yellow]→ {song_id} (skipped: published recording — demote first)[/yellow]"
        )
        return {
            "download": "skipped_published",
            "skip_reason": "published recording; demote first",
        }

    if recording.download_status == "completed" and recording.r2_audio_url:
        return {"download": "skipped_r2", "skip_reason": "download completed, audio on R2"}

    if r2_client.audio_exists(hash_prefix):
        db_client.update_recording_download(hash_prefix, "completed")
        return {"download": "skipped_r2", "skip_reason": "audio found on R2"}

    db_client.update_recording_download(hash_prefix, "processing")

    try:
        song = db_client.get_song(song_id)
        if not song:
            raise ValueError(f"Song not found: {song_id}")

        downloader = YouTubeDownloader()

        album_for_query = song.album_name
        if song.title == song.album_name:
            album_for_query = None

        query = downloader.build_search_query(
            title=song.title,
            composer=song.composer,
            album=album_for_query,
            suffix=OFFICIAL_LYRICS_SUFFIX,
        )

        console.print(f"[{song_id}] Downloading audio from YouTube...")
        try:
            audio_path, youtube_url, video_title = downloader.download_with_info(
                query, max_results=5, song_title=song.title
            )
        except RuntimeError as e:
            if "No matching title found" in str(e):
                console.print(
                    f"[{song_id}] [yellow]⚠ No matching title in top 5 search results for '{song.title}'[/yellow]"
                )
                console.print(
                    f"[{song_id}] [yellow]  Use 'sow_admin audio download {song_id} --youtube-url <url>' to manually specify the correct video.[/yellow]"
                )
                db_client.update_recording_download(hash_prefix, "failed")
                return {
                    "download": "failed",
                    "error": "no matching title in top 5 search results",
                }
            raise

        content_hash = compute_file_hash(audio_path)
        prefix = get_hash_prefix(content_hash)

        r2_url = r2_client.upload_audio(audio_path, prefix)
        console.print(f"[{song_id}] [green]→[/green] Uploaded to R2")

        duration = probe_duration(audio_path)

        db_client.update_recording_r2_url(hash_prefix, r2_url)
        if youtube_url:
            db_client.update_recording_youtube_url(hash_prefix, youtube_url)
        db_client.update_recording_download(hash_prefix, "completed")
        if duration is not None:
            db_client.update_recording_duration(hash_prefix, duration)

        audio_path.unlink(missing_ok=True)

        return {"download": "completed"}

    except Exception as e:
        db_client.update_recording_download(hash_prefix, "failed")
        console.print(f"[{song_id}] [red]✗[/red] Download failed: {e}")
        return {"download": "failed", "error": str(e)}


def _get_manifest_dir() -> Path:
    """Get the manifest directory (XDG-aware, overridable via env)."""
    env_dir = os.environ.get("SOW_BATCH_MANIFEST_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".local" / "share" / "sow-admin" / "batch"


def _write_manifest(
    batch_id: str,
    results: dict,
    manifest_dir: Path,
    selected_steps: List[str],
    analysis_tier: str,
    stale_after_minutes: int,
    started_at: str,
    manifest_entries: List[dict],
) -> Optional[Path]:
    """Write (or rewrite) the batch manifest to disk.

    Args:
        batch_id: Batch identifier
        results: In-memory results dict
        manifest_dir: Directory for manifest files
        selected_steps: Steps selected for this batch
        analysis_tier: fast or full
        stale_after_minutes: Staleness threshold
        started_at: ISO timestamp of batch start
        manifest_entries: Per-(song_id, step, tier) manifest rows

    Returns:
        Path to the manifest file, or None on failure
    """
    try:
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = manifest_dir / f"{batch_id}_manifest.json"
        manifest = {
            "batch_id": batch_id,
            "started_at": started_at,
            "selected_steps": selected_steps,
            "analysis_tier": analysis_tier,
            "stale_after_minutes": stale_after_minutes,
            "songs": manifest_entries,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
        return manifest_path
    except OSError as e:
        logger.warning(f"Failed to write manifest: {e}")
        return None


def _load_manifest(manifest_path: Path) -> Optional[dict]:
    """Load a manifest from disk.

    Args:
        manifest_path: Path to the manifest file

    Returns:
        Parsed manifest dict, or None on failure
    """
    try:
        return json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        logger.error(f"Failed to load manifest {manifest_path}: {e}")
        return None


def _submit_lrc_for_song(
    song_id: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    active_lrc_jobs: Dict[str, str],
    lrc_attempted: set,
    _add_manifest_entry: Any,
) -> str:
    """Submit (or reuse) the LRC job for a single song.

    Encapsulates the per-song LRC submission logic shared by the Phase 2
    submit loop and the eager download→LRC handoff. The caller is
    responsible for skipping songs whose download failed or whose LRC is
    already marked completed in ``results``.

    Args:
        song_id: Song ID
        db_client: Database client
        analysis_client: Analysis service client
        r2_client: R2 client
        force: Force re-generate LRC
        stale_after_minutes: Staleness threshold for reusing processing jobs
        console: Rich console
        results: Results dict to update
        active_lrc_jobs: Dict of song_id -> job_id to populate
        lrc_attempted: Set of song_ids that have had a submit attempt
        _add_manifest_entry: Callback to record a manifest entry

    Returns:
        Status string: 'submitted', 'reused', 'skipped_r2',
        'skipped_no_recording', 'skipped_no_lyrics', 'skipped_published', or 'failed'.
    """
    lrc_attempted.add(song_id)

    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        console.print(f"  [yellow]→ {song_id} (skipped: generate_lyrics no recording)[/yellow]")
        results[song_id]["generate_lyrics"] = "skipped_no_recording"
        return "skipped_no_recording"

    if is_published(recording):
        console.print(
            f"  [yellow]→ {song_id} (skipped: published recording — demote first)[/yellow]"
        )
        results[song_id]["generate_lyrics"] = "skipped_published"
        return "skipped_published"

    song = db_client.get_song(song_id)
    lyrics_text = resolve_lyrics_text(song, recording) if song else None
    if not song or not lyrics_text:
        console.print(f"  [yellow]→ {song_id} (skipped: generate_lyrics no lyrics)[/yellow]")
        results[song_id]["generate_lyrics"] = "skipped_no_lyrics"
        return "skipped_no_lyrics"

    # Check R2 (skip when force)
    if not force:
        lrc_url = r2_client.lrc_exists(recording.hash_prefix)
        if lrc_url:
            db_client.update_recording_lrc(
                recording.hash_prefix,
                lrc_url,
                visibility_status=None,
                lrc_source=recording.lrc_source or "r2_preexisting",
            )
            results[song_id]["generate_lyrics"] = "completed"
            results[song_id]["generate_lyrics_source"] = "r2_preexisting"
            console.print(f"  [yellow]→ {song_id} (skipped: LRC on R2)[/yellow]")
            return "skipped_r2"

    # Reuse non-stale processing job (skip when force)
    if not force and recording.lrc_status == "processing" and recording.lrc_job_id:
        updated_at = datetime.fromisoformat(recording.updated_at) if recording.updated_at else None
        if updated_at:
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            staleness = datetime.now(timezone.utc) - updated_at
            if staleness < timedelta(minutes=stale_after_minutes):
                active_lrc_jobs[song_id] = recording.lrc_job_id
                _add_manifest_entry(
                    song_id,
                    recording.hash_prefix,
                    "generate_lyrics",
                    "lrc",
                    recording.lrc_job_id,
                    "processing",
                    submitted_at=datetime.now(timezone.utc).isoformat(),
                )
                console.print(
                    f"  [yellow]→ {song_id} (reusing LRC job: {recording.lrc_job_id})[/yellow]"
                )
                return "reused"

    # Submit new job
    try:
        youtube_url = recording.youtube_url or ""
        job = analysis_client.submit_lrc(
            audio_url=recording.r2_audio_url,
            content_hash=recording.content_hash,
            lyrics_text=lyrics_text,
            song_title=song.title,
            whisper_model="large-v3",
            language="auto",
            use_vocals_stem=True,
            force=force,
            force_whisper=False,
            youtube_url=youtube_url,
            use_qwen3_asr=True,
            force_qwen3_asr=False,
            lrc_generator="auto",
            tempo_bpm=recording.tempo_bpm,
            duration_seconds=recording.duration_seconds,
        )

        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            lrc_status="processing",
            lrc_job_id=job.job_id,
        )

        active_lrc_jobs[song_id] = job.job_id
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "generate_lyrics",
            "lrc",
            job.job_id,
            "submitted",
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        console.print(f"  [green]→ {song_id} (submitted: LRC job {job.job_id})[/green]")
        return "submitted"

    except AnalysisServiceError as e:
        console.print(f"  [red]✗ {song_id} generate_lyrics submit failed: {e}[/red]")
        results[song_id]["generate_lyrics"] = "failed"
        results[song_id]["generate_lyrics_error"] = str(e)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "generate_lyrics",
            "lrc",
            None,
            "failed",
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return "failed"


# ---------------------------------------------------------------------------
# Unified poll loop helpers (v2)
#
# The functions below implement the interleaved main-loop design from
# specs/batch-unified-poll-loop-v2.md.  They replace the three separate
# phase-barrier poll functions (_poll_all_jobs / _poll_analysis_jobs /
# _poll_embedding_jobs) with a single loop that advances each song
# independently through the step chain: download → lrc → analyze → embedding.
# ---------------------------------------------------------------------------

_STEP_CHAIN = ["download", "generate_lyrics", "analyze", "embedding", "components"]

_FAST_INTERVAL = 5.0
_SLOW_INTERVAL = 30.0
_STALENESS_THRESHOLD = 180.0  # 3 minutes without a completion → slow mode

# Thread-local storage for per-thread DatabaseClient in download workers.
_worker_state = threading.local()


def adaptive_interval(
    last_completion_time: float,
    active_jobs: dict,
) -> float:
    """Return the poll interval based on recent completion activity.

    Returns the fast interval (5 s) when jobs are completing frequently or
    when there are no active jobs, and the slow interval (30 s) after
    ``_STALENESS_THRESHOLD`` seconds without a completion.
    """
    if not active_jobs:
        return _FAST_INTERVAL
    elapsed = time.time() - last_completion_time
    if elapsed > _STALENESS_THRESHOLD:
        return _SLOW_INTERVAL
    return _FAST_INTERVAL


def _submit_analysis_for_song(
    song_id: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
) -> Tuple[Optional[str], str]:
    """Submit (or reuse) an analysis job for a single song.

    Returns ``(job_id, status)`` where *status* is one of:
    ``submitted``, ``reused``, ``skipped_completed``, ``skipped_no_recording``,
    or ``failed``.
    """
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording or not recording.r2_audio_url:
        console.print(f"  [yellow]→ {song_id} (skipped: analysis no recording/audio)[/yellow]")
        results[song_id]["analyze"] = "failed"
        results[song_id]["analyze_error"] = "No recording or audio URL"
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "analyze",
            analysis_tier,
            None,
            "failed",
            error_message="No recording or audio URL",
        )
        return (None, "skipped_no_recording")

    if is_published(recording):
        console.print(
            f"  [yellow]→ {song_id} (skipped: published recording — demote first)[/yellow]"
        )
        results[song_id]["analyze"] = "skipped_published"
        return (None, "skipped_published")

    # Non-force skip logic
    if not force:
        if analysis_tier == "fast" and recording.analysis_status in (
            "partial",
            "completed",
        ):
            console.print(
                f"  [yellow]→ {song_id} (skipped: analysis {recording.analysis_status})[/yellow]"
            )
            results[song_id]["analyze"] = "completed"
            return (None, "skipped_completed")
        if analysis_tier == "full" and recording.analysis_status == "completed":
            console.print(f"  [yellow]→ {song_id} (skipped: analysis completed)[/yellow]")
            results[song_id]["analyze"] = "completed"
            return (None, "skipped_completed")

    # Reuse non-stale processing job (skip when force)
    if not force and recording.analysis_status == "processing" and recording.analysis_job_id:
        updated_at = datetime.fromisoformat(recording.updated_at) if recording.updated_at else None
        if updated_at:
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            staleness = datetime.now(timezone.utc) - updated_at
            if staleness < timedelta(minutes=stale_after_minutes):
                # Check job type matches requested tier to avoid cross-tier reuse
                try:
                    existing_job = analysis_client.get_job(recording.analysis_job_id)
                    job_is_fast = existing_job.job_type == "fast_analyze"
                    tier_is_fast = analysis_tier == "fast"
                    if job_is_fast != tier_is_fast:
                        console.print(
                            f"  [yellow]→ {song_id} (skipped: analysis reuse — job tier "
                            f"{'fast' if job_is_fast else 'full'} != "
                            f"requested {analysis_tier})[/yellow]"
                        )
                    else:
                        _add_manifest_entry(
                            song_id,
                            recording.hash_prefix,
                            "analyze",
                            analysis_tier,
                            recording.analysis_job_id,
                            "processing",
                            submitted_at=datetime.now(timezone.utc).isoformat(),
                        )
                        console.print(
                            f"  [yellow]→ {song_id} (reusing analysis job: "
                            f"{recording.analysis_job_id})[/yellow]"
                        )
                        return (recording.analysis_job_id, "reused")
                except Exception:
                    pass

    # Submit new job
    try:
        if analysis_tier == "fast":
            lrc_content = (
                r2_client.download_lrc_content(recording.hash_prefix) if r2_client else None
            )
            job = analysis_client.submit_fast_analysis(
                audio_url=recording.r2_audio_url,
                content_hash=recording.content_hash,
                force=force,
                lrc_content=lrc_content,
            )
        else:
            job = analysis_client.submit_analysis(
                audio_url=recording.r2_audio_url,
                content_hash=recording.content_hash,
                generate_stems=False,
                force=force,
            )

        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            analysis_status="processing",
            analysis_job_id=job.job_id,
        )

        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "analyze",
            analysis_tier,
            job.job_id,
            "submitted",
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        console.print(f"  [green]→ {song_id} (submitted: analysis {job.job_id})[/green]")
        return (job.job_id, "submitted")

    except AnalysisServiceError as e:
        console.print(f"  [red]✗ {song_id} analysis submit failed: {e}[/red]")
        results[song_id]["analyze"] = "failed"
        results[song_id]["analyze_error"] = str(e)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "analyze",
            analysis_tier,
            None,
            "failed",
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return (None, "failed")


def _submit_embedding_for_song(
    song_id: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
) -> Tuple[Optional[str], str]:
    """Submit an embedding job for a single song.

    Returns ``(job_id, status)`` where *status* is one of:
    ``submitted``, ``skipped_up_to_date``, ``skipped_no_lyrics``,
    ``skipped_no_recording``, or ``failed``.
    """
    song = db_client.get_song(song_id)
    if not song or not song.lyrics_raw:
        console.print(f"  [yellow]→ {song_id} (skipped: embedding no lyrics)[/yellow]")
        results[song_id]["embedding"] = "failed"
        results[song_id]["embedding_error"] = "No lyrics"
        recording = db_client.get_recording_by_song_id(song_id)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "embedding",
            "embedding",
            None,
            "failed",
            error_message="No lyrics",
        )
        return (None, "skipped_no_lyrics")

    recording = db_client.get_recording_by_song_id(song_id)
    hash_prefix = recording.hash_prefix if recording else ""

    # Non-force: skip if content hash matches
    if not force:
        existing_hash = db_client.get_embedding_content_hash(song_id)
        lyrics_list = song.lyrics_list
        current_hash = _compute_content_hash(
            song.title, song.composer or "", song.lyrics_raw or "", lyrics_list
        )
        if existing_hash == current_hash:
            console.print(f"  [dim]→ {song_id} (skipped: embedding up-to-date)[/dim]")
            results[song_id]["embedding"] = "completed"
            return (None, "skipped_up_to_date")

    try:
        job_info = analysis_client.submit_embedding(
            song_id=song.id,
            title=song.title,
            composer=song.composer or "",
            lyrics_raw=song.lyrics_raw or "",
            lyrics_lines=song.lyrics_list,
        )
        _add_manifest_entry(
            song_id,
            hash_prefix,
            "embedding",
            "embedding",
            job_info.job_id,
            "submitted",
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        console.print(f"  [green]→ {song_id} (submitted: embedding {job_info.job_id})[/green]")
        return (job_info.job_id, "submitted")
    except Exception as e:
        console.print(f"  [red]✗ {song_id} embedding submit failed: {e}[/red]")
        results[song_id]["embedding"] = "failed"
        results[song_id]["embedding_error"] = str(e)
        _add_manifest_entry(
            song_id,
            hash_prefix,
            "embedding",
            "embedding",
            None,
            "failed",
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return (None, "failed")


def _db_components_have_llm_fields(comps: list[SongComponent]) -> bool:
    """Whether DB component rows carry theme + posture for all essential roles.

    Mirrors services.analysis._cached_components_have_llm_fields for
    SongComponent rows: essential candidates are rows with role in
    {entry, exit, loop_target, entry_exit} or the first bridge occurrence.
    """
    essential_roles = {"entry", "exit", "loop_target", "entry_exit"}
    candidates = [
        c
        for c in comps
        if c.role in essential_roles or (c.component_type == "bridge" and c.occurrence_index == 1)
    ]
    return bool(candidates) and all(c.theme and c.vocal_posture for c in candidates)


def _submit_components_for_song(
    song_id: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    config: AdminConfig,
    force: bool,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
    newly_backfilled: bool = False,
) -> Tuple[Optional[str], str]:
    """Submit (or skip) the components step for a single song.

    Submit-only — the unified loop polls the returned job id. No DB status
    field exists for components; the job id lives in ``active_jobs`` and the
    manifest only (db_client.update_recording_status has no components_status
    kwarg — calling it with one raises TypeError).

    Returns ``(job_id, status)`` where *status* is one of ``submitted``,
    ``skipped_no_recording``, ``skipped_no_sections``, ``skipped_completed``,
    or ``failed``.
    """
    recording = db_client.get_recording_by_song_id(song_id)
    if not recording or not recording.r2_audio_url:
        console.print(f"  [yellow]→ {song_id} (skipped: components no recording/audio)[/yellow]")
        results[song_id]["components"] = "skipped_no_recording"
        results[song_id]["components_error"] = "No recording or audio URL"
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "components",
            "components",
            None,
            "failed",
            error_message="No recording or audio URL",
        )
        return (None, "skipped_no_recording")

    if is_published(recording):
        console.print(
            f"  [yellow]→ {song_id} (skipped: published recording — demote first)[/yellow]"
        )
        results[song_id]["components"] = "skipped_published"
        return (None, "skipped_published")

    # Eligibility mirror of the components stdin-batch check: components
    # identification needs sections (analysis) or LRC to segment on.
    if not recording.has_full_analysis and not recording.has_lrc:
        console.print(
            f"  [yellow]→ {song_id} (skipped: components no sections or LRC — run lyrics generate first)[/yellow]"
        )
        results[song_id]["components"] = "skipped_no_sections"
        return (None, "skipped_no_sections")

    # DB-first fill-missing skip (unless force or newly-backfilled this run).
    if not force and not newly_backfilled:
        comps = db_client.get_song_components(song_id)
        if _db_components_have_llm_fields(comps):
            # Always re-aggregate: self-guarding, idempotent, and refreshes a
            # stale recordings.theme even when non-None.
            _persist_recording_theme(recording, comps, db_client)
            console.print(f"  [dim]→ {song_id} (skipped: components already classified)[/dim]")
            results[song_id]["components"] = "completed"
            results[song_id]["components_source"] = "db_existing"
            _add_manifest_entry(
                song_id,
                recording.hash_prefix,
                "components",
                "components",
                None,
                "completed",
            )
            return (None, "skipped_completed")

    # Gather inputs (also validates the R2 cache unless force/newly_backfilled).
    try:
        inputs = _prepare_component_job_inputs(
            recording,
            song_id,
            config.analysis_url,
            config,
            console,
            force or newly_backfilled,
            True,
            True,
        )
    except Exception as e:
        results[song_id]["components"] = "failed"
        results[song_id]["components_error"] = str(e)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "components",
            "components",
            None,
            "failed",
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return (None, "failed")

    if inputs is None:  # segmentation preflight failure (message printed)
        results[song_id]["components"] = "failed"
        results[song_id]["components_error"] = "Segmentation preflight failed"
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "components",
            "components",
            None,
            "failed",
            error_message="Segmentation preflight failed",
        )
        return (None, "failed")

    # Cached fast path (only reachable when not force and not newly_backfilled).
    if inputs["cached_result"]:
        cached_components = inputs["cached_result"].get("components", [])
        components = _parse_component_results(cached_components, song_id, recording.content_hash)
        if components:  # guard against empty = no-op upsert wipe
            db_client.upsert_song_components(song_id, recording.content_hash, components)
            _persist_recording_theme(recording, components, db_client)
        console.print(f"  [green]→ {song_id} (cached components restored from R2)[/green]")
        results[song_id]["components"] = "completed"
        results[song_id]["components_source"] = "r2_cache"
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "components",
            "components",
            None,
            "completed",
        )
        return (None, "skipped_completed")

    # Submit with the --compute-all-fields flag set: snap-to-downbeat,
    # energy-aware roles, LLM theme + vocal posture, essential roles only.
    try:
        job = analysis_client.submit_component_analysis(
            audio_url=recording.r2_audio_url,
            content_hash=recording.content_hash,
            song_id=song_id,
            sections=inputs["sections"],
            beats=inputs["beats"],
            downbeats=inputs["downbeats"],
            lrc_content=inputs["lrc_content"],
            structured_lyrics=inputs["structured_lyrics"],
            force=force or newly_backfilled,
            snap_to_downbeat=True,
            energy_aware_roles=True,
            use_stems=False,
            classify_theme=True,
            classify_vocal_posture=True,
            skip_beat_cache=False,
            all_components=False,
            segmentation_mode=None,
        )
    except Exception as e:
        # Broad catch: _advance_song sits OUTSIDE the poll loop's try/except —
        # an uncaught TypeError/network error here would kill the whole batch.
        console.print(f"  [red]✗ {song_id} components submit failed: {e}[/red]")
        results[song_id]["components"] = "failed"
        results[song_id]["components_error"] = str(e)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "components",
            "components",
            None,
            "failed",
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return (None, "failed")

    _add_manifest_entry(
        song_id,
        recording.hash_prefix,
        "components",
        "components",
        job.job_id,
        "submitted",
        submitted_at=datetime.now(timezone.utc).isoformat(),
    )
    console.print(f"  [green]→ {song_id} (submitted: components {job.job_id})[/green]")
    return (job.job_id, "submitted")


def _handle_components_completion(
    song_id: str,
    job_id: str,
    job: JobInfo,
    db_client: DatabaseClient,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
) -> Tuple[bool, Optional[str]]:
    """Process a completed/failed components job.

    Returns ``(is_terminal, new_job_id)``.
    """
    if job.status == "completed":
        recording = db_client.get_recording_by_song_id(song_id)
        if not recording:
            console.print(f"  [red]✗ {song_id}: recording vanished[/red]")
            results[song_id]["components"] = "failed"
            results[song_id]["components_error"] = "Recording vanished"
            _add_manifest_entry(
                song_id,
                "",
                "components",
                "components",
                job_id,
                "failed",
                error_message="Recording vanished",
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return (True, None)

        raw = getattr(job.result, "components", None) if job.result else None
        if not raw:
            console.print(f"  [yellow]→ {song_id} — no components extracted[/yellow]")
            results[song_id]["components"] = "completed"
            results[song_id]["components_count"] = 0
            _add_manifest_entry(
                song_id,
                recording.hash_prefix,
                "components",
                "components",
                job_id,
                "completed",
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return (True, None)

        try:
            components = _parse_component_results(raw, song_id, recording.content_hash)
            db_client.upsert_song_components(song_id, recording.content_hash, components)
            _persist_recording_theme(recording, components, db_client)
        except Exception as e:
            # Permanent DB failure — do NOT let the poll loop's generic
            # except retry a doomed write forever.
            console.print(f"  [red]✗ {song_id} components persist failed: {e}[/red]")
            results[song_id]["components"] = "failed"
            results[song_id]["components_error"] = str(e)
            _add_manifest_entry(
                song_id,
                recording.hash_prefix,
                "components",
                "components",
                job_id,
                "failed",
                error_class=type(e).__name__,
                error_message=str(e),
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return (True, None)

        results[song_id]["components"] = "completed"
        results[song_id]["components_count"] = len(components)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "components",
            "components",
            job_id,
            "completed",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [green]✓[/green] {song_name} [{song_id}] — components completed ({len(components)})"
        )
        return (True, None)

    elif job.status in ("failed", "cancelled"):
        results[song_id]["components"] = "failed"
        results[song_id]["components_error"] = job.error_message or "Unknown error"
        _add_manifest_entry(
            song_id,
            "",
            "components",
            "components",
            job_id,
            "failed",
            error_message=job.error_message or "Unknown error",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [red]✗[/red] {song_name} [{song_id}] — components failed: "
            f"{results[song_id]['components_error']}"
        )
        return (True, None)

    # Still processing
    return (False, None)


def _submit_step(
    song_id: str,
    step: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    lrc_attempted: set,
    _add_manifest_entry: Any,
    config: AdminConfig,
    newly_backfilled: Optional[set[str]] = None,
) -> Tuple[Optional[str], str]:
    """Dispatch to the appropriate submit helper for *step*.

    Returns ``(job_id, status)``.
    """
    if step == "generate_lyrics":
        # _submit_lrc_for_song uses a Dict[str, str] for active_lrc_jobs and
        # returns a bare status string; adapt to the (job_id, status) contract.
        tmp_active: Dict[str, str] = {}
        status = _submit_lrc_for_song(
            song_id,
            db_client,
            analysis_client,
            r2_client,
            force,
            stale_after_minutes,
            console,
            results,
            tmp_active,
            lrc_attempted,
            _add_manifest_entry,
        )
        return (tmp_active.get(song_id), status)
    elif step == "analyze":
        return _submit_analysis_for_song(
            song_id,
            db_client,
            analysis_client,
            r2_client,
            force,
            analysis_tier,
            stale_after_minutes,
            console,
            results,
            _add_manifest_entry,
        )
    elif step == "embedding":
        return _submit_embedding_for_song(
            song_id,
            db_client,
            analysis_client,
            r2_client,
            force,
            analysis_tier,
            stale_after_minutes,
            console,
            results,
            _add_manifest_entry,
        )
    elif step == "components":
        return _submit_components_for_song(
            song_id,
            db_client,
            analysis_client,
            config,
            force,  # already a param — forward it (v2 forgot this)
            console,
            results,
            _add_manifest_entry,
            newly_backfilled=(song_id in (newly_backfilled or set())),
        )
    return (None, "failed")


def _advance_song(
    song_id: str,
    completed_step: str,
    selected_steps: List[str],
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    active_jobs: dict,
    lrc_attempted: set,
    _add_manifest_entry: Any,
    config: AdminConfig,
    newly_backfilled: Optional[set[str]] = None,
) -> None:
    """Walk the step chain forward from *completed_step* and submit the next
    ready step, skipping steps that are already done or not selected.

    When the chain is exhausted, marks ``results[song_id]["_pipeline"]`` as
    ``"completed"``.
    """
    next_idx = _STEP_CHAIN.index(completed_step) + 1
    for step in _STEP_CHAIN[next_idx:]:
        if step not in selected_steps:
            continue

        # Skip if this step is already active (e.g. eagerly submitted by the
        # download worker) or already completed.
        if (song_id, step) in active_jobs:
            return
        if results.get(song_id, {}).get(step) in ("completed", "failed"):
            continue

        job_id, status = _submit_step(
            song_id,
            step,
            db_client,
            analysis_client,
            r2_client,
            force,
            analysis_tier,
            stale_after_minutes,
            console,
            results,
            lrc_attempted,
            _add_manifest_entry,
            config,
            newly_backfilled=newly_backfilled,
        )

        if status == "submitted" or status == "reused":
            if job_id is not None:
                active_jobs[(song_id, step)] = job_id
            return
        elif status in (
            "skipped_r2",
            "skipped_completed",
            "skipped_no_lyrics",
            "skipped_no_recording",
            "skipped_no_sections",
            "skipped_up_to_date",
            "skipped_published",
        ):
            continue  # try next step in chain
        else:  # failed
            results[song_id][step] = "failed"
            return

    # Chain exhausted — no further work for this song
    results[song_id]["_pipeline"] = "completed"


def _handle_lrc_completion(
    song_id: str,
    job_id: str,
    job: JobInfo,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    stale_after_minutes: int,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
    resubmit_counts: dict,
) -> Tuple[bool, Optional[str]]:
    """Process a completed/failed LRC job.

    Returns ``(is_terminal, new_job_id)``.  *new_job_id* is non-None when the
    job was lost (404) and a resubmit was issued; the caller should update
    ``active_jobs`` with the new id.
    """
    if job.status == "completed":
        recording = db_client.get_recording_by_song_id(song_id)
        lrc_url = _confirm_r2_lrc(r2_client, recording.hash_prefix, console)

        if lrc_url:
            db_client.update_recording_lrc(
                recording.hash_prefix,
                lrc_url,
                visibility_status="review",
                lrc_source=job.result.lrc_source if job.result else None,
            )
            results[song_id]["generate_lyrics"] = "completed"
            if job.result and job.result.lrc_source:
                results[song_id]["generate_lyrics_source"] = job.result.lrc_source

            _add_manifest_entry(
                song_id,
                recording.hash_prefix,
                "generate_lyrics",
                "lrc",
                job_id,
                "completed",
                completed_at=datetime.now(timezone.utc).isoformat(),
            )

            song = db_client.get_song(song_id)
            song_name = song.title if song else song_id
            console.print(f"  [green]✓[/green] {song_name} [{song_id}] — LRC completed")
            return (True, None)
        else:
            console.print(
                f"  [yellow]→ {song_id}: Job completed but LRC not on R2 yet, "
                f"retrying...[/yellow]"
            )
            return (False, None)

    elif job.status == "failed":
        recording = db_client.get_recording_by_song_id(song_id)
        hash_prefix = recording.hash_prefix if recording else ""
        db_client.update_recording_status(
            hash_prefix=hash_prefix,
            lrc_status="failed",
        )
        results[song_id]["generate_lyrics"] = "failed"
        results[song_id]["generate_lyrics_error"] = job.error_message or "Unknown error"

        _add_manifest_entry(
            song_id,
            hash_prefix,
            "generate_lyrics",
            "lrc",
            job_id,
            "failed",
            error_message=job.error_message or "Unknown error",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [red]✗[/red] {song_name} [{song_id}] — LRC failed: " f"{job.error_message or 'Unknown error'}"
        )
        return (True, None)

    elif job.status == "cancelled":
        recording = db_client.get_recording_by_song_id(song_id)
        hash_prefix = recording.hash_prefix if recording else ""
        db_client.update_recording_status(
            hash_prefix=hash_prefix,
            lrc_status="failed",
        )
        results[song_id]["generate_lyrics"] = "failed"
        results[song_id]["generate_lyrics_error"] = "Job cancelled"

        _add_manifest_entry(
            song_id,
            hash_prefix,
            "generate_lyrics",
            "lrc",
            job_id,
            "failed",
            error_message="Job cancelled",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        return (True, None)

    # Still processing
    return (False, None)


def _handle_lrc_404(
    song_id: str,
    job_id: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    force: bool,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
    resubmit_counts: dict,
) -> Tuple[bool, Optional[str]]:
    """Handle a 404 (lost job) for an LRC job.

    Checks R2 for an existing LRC; if found, marks completed.  Otherwise
    resubmits up to ``max_resubmits`` times, then marks failed.
    """
    max_resubmits = 3
    recording = db_client.get_recording_by_song_id(song_id)
    lrc_url = r2_client.lrc_exists(recording.hash_prefix)

    if lrc_url:
        db_client.update_recording_lrc(
            recording.hash_prefix,
            lrc_url,
            visibility_status=None,
            lrc_source=recording.lrc_source or "r2_preexisting",
        )
        results[song_id]["generate_lyrics"] = "completed"

        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "generate_lyrics",
            "lrc",
            job_id,
            "completed",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(f"  [green]✓[/green] {song_name} [{song_id}] — LRC found on R2 (job was lost)")
        return (True, None)

    resubmit_count = resubmit_counts.get(song_id, 0)
    if resubmit_count >= max_resubmits:
        console.print(
            f"  [red]✗ {song_id}: Job lost (404) after "
            f"{max_resubmits} resubmits, marking as failed[/red]"
        )
        results[song_id]["generate_lyrics"] = "failed"
        results[song_id][
            "generate_lyrics_error"
        ] = f"Job lost (404) and not found on R2 after {max_resubmits} resubmits"
        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            lrc_status="failed",
        )
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "generate_lyrics",
            "lrc",
            job_id,
            "failed",
            error_message=results[song_id]["generate_lyrics_error"],
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        return (True, None)

    console.print(
        f"  [yellow]→ {song_id}: LRC job lost (404), resubmitting "
        f"(attempt {resubmit_count + 1}/{max_resubmits})...[/yellow]"
    )
    try:
        song = db_client.get_song(song_id)
        if not song or not song.lyrics_raw:
            results[song_id]["generate_lyrics"] = "failed"
            results[song_id][
                "generate_lyrics_error"
            ] = "Job lost and no lyrics available for resubmit"
            db_client.update_recording_status(
                hash_prefix=recording.hash_prefix,
                lrc_status="failed",
            )
            _add_manifest_entry(
                song_id,
                recording.hash_prefix,
                "generate_lyrics",
                "lrc",
                job_id,
                "failed",
                error_message=results[song_id]["generate_lyrics_error"],
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return (True, None)
        new_job = analysis_client.submit_lrc(
            audio_url=recording.r2_audio_url,
            content_hash=recording.content_hash,
            lyrics_text=song.lyrics_raw,
            song_title=song.title,
            whisper_model="large-v3",
            language="auto",
            use_vocals_stem=True,
            force=force,
            force_whisper=False,
            youtube_url=recording.youtube_url or "",
            use_qwen3_asr=True,
            force_qwen3_asr=False,
            lrc_generator="auto",
            tempo_bpm=recording.tempo_bpm,
            duration_seconds=recording.duration_seconds,
        )
        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            lrc_status="processing",
            lrc_job_id=new_job.job_id,
        )
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "generate_lyrics",
            "lrc",
            new_job.job_id,
            "submitted",
            previous_job_id=job_id,
            submitted_at=datetime.now(timezone.utc).isoformat(),
        )
        resubmit_counts[song_id] = resubmit_count + 1
        return (False, new_job.job_id)
    except AnalysisServiceError as submit_err:
        console.print(f"  [red]✗ {song_id}: Resubmit failed: {submit_err}[/red]")
        results[song_id]["generate_lyrics"] = "failed"
        results[song_id]["generate_lyrics_error"] = f"Resubmit failed: {submit_err}"
        db_client.update_recording_status(
            hash_prefix=recording.hash_prefix,
            lrc_status="failed",
        )
        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "generate_lyrics",
            "lrc",
            job_id,
            "failed",
            error_message=results[song_id]["generate_lyrics_error"],
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        return (True, None)


def _handle_analysis_completion(
    song_id: str,
    job_id: str,
    job: JobInfo,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    analysis_tier: str,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
) -> Tuple[bool, Optional[str]]:
    """Process a completed/failed analysis job.

    Returns ``(is_terminal, new_job_id)``.
    """
    if job.status == "completed":
        recording = db_client.get_recording_by_song_id(song_id)
        if not recording:
            console.print(f"  [red]✗ {song_id}: recording vanished[/red]")
            results[song_id]["analyze"] = "failed"
            _add_manifest_entry(
                song_id,
                "",
                "analyze",
                analysis_tier,
                job_id,
                "failed",
                error_message="Recording vanished",
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return (True, None)

        effective_tier = "fast" if job.job_type == "fast_analyze" else "full"
        if effective_tier != analysis_tier:
            console.print(
                f"  [yellow]→ {song_id}: job type '{job.job_type}' does not "
                f"match requested tier '{analysis_tier}', treating as "
                f"'{effective_tier}'[/yellow]"
            )

        if job.result:
            result = job.result
            status_to_set = "partial" if effective_tier == "fast" else "completed"
            if effective_tier == "fast" and recording.analysis_status == "completed":
                status_to_set = "completed"
            db_client.update_recording_analysis(
                hash_prefix=recording.hash_prefix,
                duration_seconds=result.duration_seconds,
                tempo_bpm=result.tempo_bpm,
                musical_key=result.musical_key,
                musical_mode=result.musical_mode,
                key_confidence=result.key_confidence,
                key_algorithm_version=result.key_algorithm_version,
                key_score_margin=result.key_score_margin,
                key_window_agreement=result.key_window_agreement,
                key_candidates=(
                    json.dumps(result.key_candidates)
                    if isinstance(result.key_candidates, list)
                    else result.key_candidates
                ),
                key_detected_at=result.key_detected_at,
                loudness_db=result.loudness_db,
                beats=(
                    json.dumps(result.beats) if effective_tier == "full" and result.beats else None
                ),
                downbeats=(
                    json.dumps(result.downbeats)
                    if effective_tier == "full" and result.downbeats
                    else None
                ),
                sections=(
                    json.dumps(result.sections)
                    if effective_tier == "full" and result.sections
                    else None
                ),
                embeddings_shape=(
                    json.dumps(result.embeddings_shape)
                    if effective_tier == "full" and result.embeddings_shape
                    else None
                ),
                r2_stems_url=result.stems_url,
                analysis_status=status_to_set,
            )

        results[song_id]["analyze"] = "completed"
        results[song_id]["analysis_tier"] = effective_tier

        _add_manifest_entry(
            song_id,
            recording.hash_prefix,
            "analyze",
            effective_tier,
            job_id,
            "completed",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [green]✓[/green] {song_name} [{song_id}] — analysis completed ({effective_tier})"
        )
        return (True, None)

    elif job.status == "failed":
        recording = db_client.get_recording_by_song_id(song_id)
        hash_prefix = recording.hash_prefix if recording else ""
        db_client.update_recording_status(
            hash_prefix=hash_prefix,
            analysis_status="failed",
        )
        results[song_id]["analyze"] = "failed"
        results[song_id]["analyze_error"] = job.error_message or "Unknown error"

        _add_manifest_entry(
            song_id,
            hash_prefix,
            "analyze",
            analysis_tier,
            job_id,
            "failed",
            error_message=job.error_message or "Unknown error",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [red]✗[/red] {song_name} [{song_id}] — analysis failed: "
            f"{job.error_message or 'Unknown error'}"
        )
        return (True, None)

    elif job.status == "cancelled":
        recording = db_client.get_recording_by_song_id(song_id)
        hash_prefix = recording.hash_prefix if recording else ""
        db_client.update_recording_status(
            hash_prefix=hash_prefix,
            analysis_status="failed",
        )
        results[song_id]["analyze"] = "failed"
        results[song_id]["analyze_error"] = "Job cancelled"

        _add_manifest_entry(
            song_id,
            hash_prefix,
            "analyze",
            analysis_tier,
            job_id,
            "failed",
            error_message="Job cancelled",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        return (True, None)

    # Still processing
    return (False, None)


def _handle_embedding_completion(
    song_id: str,
    job_id: str,
    job: JobInfo,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    console: Console,
    results: dict,
    _add_manifest_entry: Any,
) -> Tuple[bool, Optional[str]]:
    """Process a completed/failed embedding job.

    Returns ``(is_terminal, new_job_id)``.
    """
    if job.status == "completed":
        write_ok = True
        if job.result and hasattr(job.result, "embedding"):
            write_ok = _write_embedding_result(job, db_client, console)
        if write_ok:
            results[song_id]["embedding"] = "completed"
        else:
            results[song_id]["embedding"] = "failed"
            results[song_id]["embedding_error"] = "DB write failed"

        recording = db_client.get_recording_by_song_id(song_id)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "embedding",
            "embedding",
            job_id,
            results[song_id]["embedding"],
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        if write_ok:
            console.print(
                f"  [green]✓[/green] {song_name} [{song_id}] — embedding completed"
            )
        else:
            console.print(
                f"  [red]✗[/red] {song_name} [{song_id}] — embedding DB write failed"
            )
        return (True, None)

    elif job.status == "failed":
        results[song_id]["embedding"] = "failed"
        results[song_id]["embedding_error"] = job.error_message or "Unknown error"

        recording = db_client.get_recording_by_song_id(song_id)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "embedding",
            "embedding",
            job_id,
            "failed",
            error_message=job.error_message or "Unknown error",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )

        song = db_client.get_song(song_id)
        song_name = song.title if song else song_id
        console.print(
            f"  [red]✗[/red] {song_name} [{song_id}] — embedding failed: "
            f"{job.error_message or 'Unknown error'}"
        )
        return (True, None)

    elif job.status == "cancelled":
        results[song_id]["embedding"] = "failed"
        results[song_id]["embedding_error"] = "Job cancelled"

        recording = db_client.get_recording_by_song_id(song_id)
        _add_manifest_entry(
            song_id,
            recording.hash_prefix if recording else "",
            "embedding",
            "embedding",
            job_id,
            "failed",
            error_message="Job cancelled",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        return (True, None)

    # Still processing
    return (False, None)


def _init_download_worker(database_url: str) -> None:
    """Per-thread initializer: create a ConnectionProvider + DatabaseClient.

    Called once per worker thread by ``ThreadPoolExecutor(initializer=...)``.
    """
    provider = ConnectionProvider(database_url)
    _worker_state.db = DatabaseClient(provider)
    _worker_state.provider = provider


def _download_worker(
    song_id: str,
    song: Song,
    r2_client: R2Client,
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    analysis_client: AnalysisClient,
    results: dict,
    results_lock: threading.Lock,
    lrc_attempted: set,
    _add_manifest_entry: Any,
    manifest_lock: threading.Lock,
    eager_generate_lyrics: bool,
    use_llm: bool = True,
) -> dict:
    """Download a single song in a worker thread.

    Wraps ``_download_and_create_recording`` (or ``_download_if_needed``) and,
    when *eager_generate_lyrics* is True, eagerly submits the LRC job so the slow step
    overlaps with remaining downloads.

    Returns a result dict with keys: ``song_id``, ``status``, ``updates``,
    and optionally ``recording`` (the Recording or None).
    """
    quiet_console = Console(quiet=True)
    thread_db: DatabaseClient = _worker_state.db

    try:
        recording = thread_db.get_recording_by_song_id(song_id)
        if not recording:
            # No recording yet → download + create
            recording, error = _download_and_create_recording(
                song_id, song, thread_db, r2_client, quiet_console, use_llm
            )
            if not recording:
                return {
                    "song_id": song_id,
                    "status": "failed",
                    "updates": {"download": "failed", "error": error},
                    "recording": None,
                }
            updates = {"download": "completed"}
        else:
            result = _download_if_needed(song_id, recording, thread_db, r2_client, quiet_console)
            updates = result
            if result["download"] == "failed":
                return {
                    "song_id": song_id,
                    "status": "failed",
                    "updates": updates,
                    "recording": None,
                }

        # Eager LRC handoff
        submitted_generate_lyrics_job = None
        if eager_generate_lyrics and updates.get("download") in ("completed", "skipped_r2"):
            with results_lock:
                tmp_active: Dict[str, str] = {}
                status = _submit_lrc_for_song(
                    song_id,
                    thread_db,
                    analysis_client,
                    r2_client,
                    force,
                    stale_after_minutes,
                    quiet_console,
                    results,
                    tmp_active,
                    lrc_attempted,
                    _add_manifest_entry,
                )
            if status == "submitted" and tmp_active.get(song_id):
                submitted_generate_lyrics_job = tmp_active[song_id]

        return {
            "song_id": song_id,
            "status": "ok",
            "updates": updates,
            "recording": recording,
            "generate_lyrics_job_id": submitted_generate_lyrics_job,
        }
    except Exception as e:
        return {
            "song_id": song_id,
            "status": "failed",
            "updates": {"download": "failed", "error": str(e)},
            "recording": None,
        }


def _print_unified_progress(
    pending_futures: Set[Future],
    active_jobs: dict,
    results: dict,
    start_time: float,
    console: Console,
) -> None:
    """Print a one-line progress summary for the unified loop."""
    generate_lyrics_active = sum(1 for (_, s) in active_jobs if s == "generate_lyrics")
    analyze_active = sum(1 for (_, s) in active_jobs if s == "analyze")
    embedding_active = sum(1 for (_, s) in active_jobs if s == "embedding")
    components_active = sum(1 for (_, s) in active_jobs if s == "components")

    generate_lyrics_done = sum(
        1 for r in results.values() if r.get("generate_lyrics") == "completed"
    )
    analyze_done = sum(1 for r in results.values() if r.get("analyze") == "completed")
    embedding_done = sum(1 for r in results.values() if r.get("embedding") == "completed")
    components_done = sum(1 for r in results.values() if r.get("components") == "completed")
    failed = sum(1 for r in results.values() for v in r.values() if v == "failed")
    completed = sum(1 for r in results.values() if r.get("_pipeline") == "completed")

    elapsed = time.time() - start_time
    console.print(
        f"⏳ pending(down/lrc/ana/emb/comp)={len(pending_futures)}/{generate_lyrics_active}/"
        f"{analyze_active}/{embedding_active}/{components_active}  "
        f"✓(lrc/ana/emb/comp)={generate_lyrics_done}/{analyze_done}/{embedding_done}/{components_done}  "
        f"pipeline={completed}  "
        f"✗={failed}  "
        f"(elapsed: {int(elapsed // 60)}m {int(elapsed % 60)}s)"
    )


def _poll_one_cycle(
    pending_futures: Set[Future],
    active_jobs: Dict[Tuple[str, str], str],
    results: dict,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    r2_client: R2Client,
    selected_steps: List[str],
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    _add_manifest_entry: Any,
    results_lock: threading.Lock,
    lrc_attempted: set,
    resubmit_counts: dict,
    last_completion_time: float,
    batch_start_time: float,
    config: AdminConfig,
    newly_backfilled: Optional[set[str]] = None,
) -> Tuple[Set[Future], float]:
    """Run one iteration of the interleaved loop.

    Returns ``(pending_futures, last_completion_time)``.
    """
    # A. Check downloads
    interval = adaptive_interval(last_completion_time, active_jobs)
    if pending_futures:
        done, pending_futures = wait(pending_futures, timeout=interval, return_when=FIRST_COMPLETED)
        for f in done:
            result = f.result()
            sid = result["song_id"]
            with results_lock:
                results[sid].update(result["updates"])
            if result.get("generate_lyrics_job_id"):
                active_jobs[(sid, "generate_lyrics")] = result["generate_lyrics_job_id"]
            if result.get("recording") and result["status"] != "failed":
                _advance_song(
                    sid,
                    "download",
                    selected_steps,
                    db_client,
                    analysis_client,
                    r2_client,
                    force,
                    analysis_tier,
                    stale_after_minutes,
                    console,
                    results,
                    active_jobs,
                    lrc_attempted,
                    _add_manifest_entry,
                    config,
                    newly_backfilled,
                )
            elif result["status"] == "failed":
                results[sid]["_pipeline"] = "completed"
            last_completion_time = time.time()
    else:
        # No pending downloads; just sleep for the adaptive interval
        time.sleep(interval)

    # B. Poll active service jobs
    for key in list(active_jobs.keys()):
        song_id, step = key
        job_id = active_jobs[key]
        try:
            job = analysis_client.get_job(job_id)

            if step == "generate_lyrics":
                is_terminal, new_job_id = _handle_lrc_completion(
                    song_id,
                    job_id,
                    job,
                    db_client,
                    analysis_client,
                    r2_client,
                    force,
                    stale_after_minutes,
                    console,
                    results,
                    _add_manifest_entry,
                    resubmit_counts,
                )
            elif step == "analyze":
                is_terminal, new_job_id = _handle_analysis_completion(
                    song_id,
                    job_id,
                    job,
                    db_client,
                    analysis_client,
                    analysis_tier,
                    console,
                    results,
                    _add_manifest_entry,
                )
            elif step == "embedding":
                is_terminal, new_job_id = _handle_embedding_completion(
                    song_id,
                    job_id,
                    job,
                    db_client,
                    analysis_client,
                    console,
                    results,
                    _add_manifest_entry,
                )
            elif step == "components":
                is_terminal, new_job_id = _handle_components_completion(
                    song_id,
                    job_id,
                    job,
                    db_client,
                    console,
                    results,
                    _add_manifest_entry,
                )
            else:
                continue

            if is_terminal:
                del active_jobs[key]
                last_completion_time = time.time()
                _advance_song(
                    song_id,
                    step,
                    selected_steps,
                    db_client,
                    analysis_client,
                    r2_client,
                    force,
                    analysis_tier,
                    stale_after_minutes,
                    console,
                    results,
                    active_jobs,
                    lrc_attempted,
                    _add_manifest_entry,
                    config,
                    newly_backfilled,
                )
            elif new_job_id:
                active_jobs[key] = new_job_id
        except AnalysisServiceError as e:
            if e.status_code == 404:
                if step == "generate_lyrics":
                    is_terminal, new_job_id = _handle_lrc_404(
                        song_id,
                        job_id,
                        db_client,
                        analysis_client,
                        r2_client,
                        force,
                        console,
                        results,
                        _add_manifest_entry,
                        resubmit_counts,
                    )
                    if is_terminal:
                        del active_jobs[key]
                        last_completion_time = time.time()
                        _advance_song(
                            song_id,
                            step,
                            selected_steps,
                            db_client,
                            analysis_client,
                            r2_client,
                            force,
                            analysis_tier,
                            stale_after_minutes,
                            console,
                            results,
                            active_jobs,
                            lrc_attempted,
                            _add_manifest_entry,
                            config,
                            newly_backfilled,
                        )
                    elif new_job_id:
                        active_jobs[key] = new_job_id
                else:
                    # No R2 fallback for analysis/embedding; components has no
                    # DB status field (update_recording_status would raise on
                    # components_status) — results/manifest only.
                    recording = db_client.get_recording_by_song_id(song_id)
                    hash_prefix = recording.hash_prefix if recording else ""
                    if step != "components":
                        db_client.update_recording_status(
                            hash_prefix=hash_prefix,
                            **{f"{step}_status": "failed"},
                        )
                    results[song_id][step] = "failed"
                    results[song_id][f"{step}_error"] = "Job lost (404)"
                    del active_jobs[key]
                    last_completion_time = time.time()
                    _add_manifest_entry(
                        song_id,
                        hash_prefix,
                        step,
                        analysis_tier if step == "analyze" else step,
                        job_id,
                        "failed",
                        error_message="Job lost (404)",
                        completed_at=datetime.now(timezone.utc).isoformat(),
                    )
            else:
                console.print(f"  [yellow]→ Error polling {song_id}/{step}: {e}[/yellow]")
        except Exception as e:
            console.print(f"  [yellow]→ Error polling {song_id}/{step}: {e}[/yellow]")

    # C. Print progress
    _print_unified_progress(pending_futures, active_jobs, results, batch_start_time, console)

    return pending_futures, last_completion_time


def _process_batch(
    db_client: DatabaseClient,
    r2_client: R2Client,
    analysis_client: AnalysisClient,
    song_ids: list[str],
    selected_steps: List[str],
    force: bool,
    analysis_tier: str,
    stale_after_minutes: int,
    console: Console,
    database_url: str,
    download_concurrency: int,
    initial_results: Optional[Dict[str, dict]] = None,
    config: AdminConfig = None,
    use_llm: bool = True,
    newly_backfilled: Optional[set[str]] = None,
) -> dict:
    """Process all songs in batch with an interleaved unified poll loop.

    A single main loop manages both pending downloads (via a
    ``ThreadPoolExecutor``) and active service jobs (LRC / analyze /
    embedding / components).  Each song advances independently through the
    step chain: download → lrc → analyze → embedding → components.  This
    eliminates the phase barriers of the previous design where one slow song
    blocked every other song's downstream work.

    Args:
        db_client: Database client (main thread)
        r2_client: R2 client
        analysis_client: Analysis service client
        song_ids: List of song IDs to process
        selected_steps: Steps to run (download/lrc/analyze/embedding/components)
        force: Force re-run of the single selected step
        analysis_tier: fast or full
        stale_after_minutes: Staleness threshold for processing jobs
        console: Rich console
        database_url: Database URL for per-thread connections
        download_concurrency: Max parallel downloads
        initial_results: Pre-existing results dict (e.g. from backfill step)
            to merge into. Keys for each song are preserved.
        config: AdminConfig (required for the components step)
        use_llm: Use LLM for structured-lyrics extraction during downloads
        newly_backfilled: Song IDs whose structured lyrics were backfilled
            this run — their components are re-identified (input changed).


    Returns:
        Dict with results for each song
    """
    results: Dict[str, dict] = {sid: {} for sid in song_ids}
    if initial_results:
        for sid, r in initial_results.items():
            if sid in results:
                results[sid].update(r)
    active_jobs: Dict[Tuple[str, str], str] = {}
    lrc_attempted: set = set()
    resubmit_counts: dict = {}
    results_lock = threading.Lock()
    manifest_lock = threading.Lock()

    batch_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%S") + "_batch"
    started_at = datetime.now(timezone.utc).isoformat()
    manifest_dir = _get_manifest_dir()
    manifest_entries: List[dict] = []

    def _flush_manifest() -> Optional[Path]:
        return _write_manifest(
            batch_id,
            results,
            manifest_dir,
            selected_steps,
            analysis_tier,
            stale_after_minutes,
            started_at,
            manifest_entries,
        )

    def _add_manifest_entry(
        song_id: str,
        hash_prefix: str,
        step: str,
        tier: str,
        job_id: Optional[str],
        status: str,
        attempts: int = 1,
        previous_job_id: Optional[str] = None,
        error_class: Optional[str] = None,
        error_message: Optional[str] = None,
        submitted_at: Optional[str] = None,
        completed_at: Optional[str] = None,
    ) -> None:
        entry = {
            "song_id": song_id,
            "hash_prefix": hash_prefix,
            "step": step,
            "tier": tier,
            "job_id": job_id,
            "status": status,
            "attempts": attempts,
            "previous_job_id": previous_job_id,
            "error_class": error_class,
            "error_message": error_message,
            "submitted_at": submitted_at,
            "completed_at": completed_at,
        }
        with manifest_lock:
            for i, existing in enumerate(manifest_entries):
                if (
                    existing["song_id"] == song_id
                    and existing["step"] == step
                    and existing["tier"] == tier
                ):
                    manifest_entries[i] = entry
                    return
            manifest_entries.append(entry)

    eager_generate_lyrics = "download" in selected_steps and "generate_lyrics" in selected_steps
    pending_futures: Set[Future] = set()
    batch_start_time = time.time()
    last_completion_time = time.time()

    try:
        # Submit all download tasks (if download step selected) or advance
        # songs directly to the first non-download step.
        if "download" in selected_steps:
            console.print(
                f"[cyan]Submitting {len(song_ids)} download(s) "
                f"(concurrency: {download_concurrency})[/cyan]"
            )
            executor = ThreadPoolExecutor(
                max_workers=download_concurrency,
                initializer=_init_download_worker,
                initargs=(database_url,),
            )
            for song_id in song_ids:
                song = db_client.get_song(song_id)
                if not song:
                    console.print(f"  [red]✗ {song_id}: Song not found[/red]")
                    results[song_id]["download"] = "failed"
                    results[song_id]["error"] = "Song not found"
                    results[song_id]["_pipeline"] = "completed"
                    continue
                future = executor.submit(
                    _download_worker,
                    song_id,
                    song,
                    r2_client,
                    force,
                    analysis_tier,
                    stale_after_minutes,
                    analysis_client,
                    results,
                    results_lock,
                    lrc_attempted,
                    _add_manifest_entry,
                    manifest_lock,
                    eager_generate_lyrics,
                    use_llm,
                )
                pending_futures.add(future)
        else:
            executor = None
            # No download phase — advance each song from the "download" step
            # so the cascade picks up the first selected step (lrc/analyze/
            # embedding/components).
            for song_id in song_ids:
                _advance_song(
                    song_id,
                    "download",
                    selected_steps,
                    db_client,
                    analysis_client,
                    r2_client,
                    force,
                    analysis_tier,
                    stale_after_minutes,
                    console,
                    results,
                    active_jobs,
                    lrc_attempted,
                    _add_manifest_entry,
                    config,
                    newly_backfilled,
                )

        # Interleaved main loop
        while pending_futures or active_jobs:
            pending_futures, last_completion_time = _poll_one_cycle(
                pending_futures,
                active_jobs,
                results,
                db_client,
                analysis_client,
                r2_client,
                selected_steps,
                force,
                analysis_tier,
                stale_after_minutes,
                console,
                _add_manifest_entry,
                results_lock,
                lrc_attempted,
                resubmit_counts,
                last_completion_time,
                batch_start_time,
                config,
                newly_backfilled,
            )
            _flush_manifest()

        if executor:
            executor.shutdown(wait=True)

    except KeyboardInterrupt:
        console.print("\n[yellow]Batch interrupted. Flushing manifest...[/yellow]")
        # Cancel pending download futures
        for fut in pending_futures:
            fut.cancel()
        if executor:
            executor.shutdown(wait=False, cancel_futures=True)
        # Reconcile active service jobs
        _reconcile_on_interrupt(
            active_jobs,
            results,
            db_client,
            r2_client,
            console,
            config,
        )
        _flush_manifest()
        raise

    _flush_manifest()
    return results


def _confirm_r2_lrc(
    r2_client: R2Client,
    hash_prefix: str,
    console: Console,
    max_retries: int = 3,
    retry_delay: float = 5.0,
) -> Optional[str]:
    """Confirm LRC file exists on R2 after service reports completion.

    Args:
        r2_client: R2 client
        hash_prefix: Recording hash prefix
        console: Rich console
        max_retries: Maximum number of retries
        retry_delay: Delay between retries in seconds

    Returns:
        LRC URL if found, None if not confirmed
    """
    for attempt in range(max_retries):
        lrc_url = r2_client.lrc_exists(hash_prefix)
        if lrc_url:
            return lrc_url
        if attempt < max_retries - 1:
            time.sleep(retry_delay)
    return None


def _reconcile_on_interrupt(
    active_jobs: Dict[Tuple[str, str], str],
    results: dict,
    db_client: DatabaseClient,
    r2_client: R2Client,
    console: Console,
    config: AdminConfig,
) -> None:
    """Reconcile status for in-progress jobs on Ctrl+C.

    Args:
        active_jobs: Dict of (song_id, step) -> job_id still in progress
        results: Results dict to update
        db_client: Database client
        r2_client: R2 client
        console: Rich console
        config: AdminConfig (needed for the components cache check)
    """
    console.print()
    console.print("[yellow]Batch interrupted. Reconciling status...[/yellow]")

    for (song_id, step), job_id in active_jobs.items():
        recording = db_client.get_recording_by_song_id(song_id)
        if not recording:
            continue

        hash_prefix = recording.hash_prefix

        if step == "generate_lyrics":
            # Check R2 for LRC
            lrc_url = r2_client.lrc_exists(hash_prefix)
            if lrc_url:
                db_client.update_recording_lrc(
                    hash_prefix,
                    lrc_url,
                    visibility_status=None,
                    lrc_source=recording.lrc_source or "r2_preexisting",
                )
                results[song_id]["generate_lyrics"] = "completed"

                song = db_client.get_song(song_id)
                song_name = song.title if song else song_id
                console.print(
                    f"  [green]✓[/green] {song_name} [{song_id}]: LRC found on R2 (completed)"
                )
            else:
                db_client.update_recording_status(
                    hash_prefix=hash_prefix,
                    lrc_status="failed",
                )
                results[song_id]["generate_lyrics"] = "failed"
                results[song_id]["generate_lyrics_error"] = "Batch interrupted, LRC not on R2"

                song = db_client.get_song(song_id)
                song_name = song.title if song else song_id
                console.print(
                    f"  [red]✗[/red] {song_name} [{song_id}]: LRC not on R2 (marked failed)"
                )

        elif step == "components":
            # No DB status field for components. If the finished job's result
            # already landed in the R2 cache, restore it; otherwise mark failed.
            try:
                inputs = _prepare_component_job_inputs(
                    recording,
                    song_id,
                    config.analysis_url,
                    config,
                    console,
                    False,
                    True,
                    True,
                )
                components = (
                    _parse_component_results(
                        inputs["cached_result"].get("components", []),
                        song_id,
                        recording.content_hash,
                    )
                    if inputs and inputs["cached_result"]
                    else None
                )
            except Exception:
                components = None
            if components:
                db_client.upsert_song_components(song_id, recording.content_hash, components)
                _persist_recording_theme(recording, components, db_client)
                results[song_id]["components"] = "completed"
                console.print(f"  [green]✓[/green] {song_id}: cached components restored from R2")
            else:
                results[song_id]["components"] = "failed"
                results[song_id]["components_error"] = "Batch interrupted"
                console.print(
                    f"  [red]✗[/red] {song_id}: components job interrupted "
                    f"(no cached result on R2)"
                )

        else:
            # analyze/embedding: job continues server-side; no DB change here.
            console.print(
                f"  [dim]→ {song_id}: {step} job continues server-side; "
                f"'audio status --reconcile' catches late completions[/dim]"
            )

    console.print()
    console.print(
        "[dim]Tip: Run 'sow-admin audio status --reconcile' later to catch "
        "late completions after the service finishes processing.[/dim]"
    )


def _is_retryable_poll_error(e: Exception) -> bool:
    """Whether a polling failure should be retried once (transient)."""
    import requests as _requests

    if isinstance(e, AnalysisServiceError):
        if e.status_code and e.status_code in {502, 503, 504}:
            return True
        if (
            e.status_code is None
            and e.__cause__
            and isinstance(
                e.__cause__,
                (_requests.exceptions.ConnectionError, _requests.exceptions.Timeout),
            )
        ):
            return True
        return False
    return isinstance(e, (_requests.exceptions.ConnectionError, _requests.exceptions.Timeout))


def _resume_from_manifest(
    manifest_data: dict,
    manifest_path: Path,
    db_client: DatabaseClient,
    r2_client: R2Client,
    analysis_client: AnalysisClient,
    stale_after_minutes: int,
    console: Console,
    database_url: str,
    download_concurrency: int,
    config: AdminConfig,
) -> dict:
    """Resume a batch from a manifest file using the unified interleaved loop.

    Reconstructs the unified ``active_jobs`` dict keyed by
    ``(song_id, step)`` and enters the same interleaved loop that fresh
    batches use.  Entries with status 'completed'/'failed'/'abandoned' are
    skipped (with DB writeback for completed entries).  This means a
    manifest with LRC jobs in 'processing' alongside analysis jobs in
    'processing' will poll both concurrently, and completions cascade
    immediately.

    Args:
        manifest_data: Parsed manifest dict
        manifest_path: Path to the manifest file
        db_client: Database client
        r2_client: R2 client
        analysis_client: Analysis service client
        stale_after_minutes: Staleness threshold
        console: Rich console
        database_url: Database URL (for API symmetry; resume has no downloads)
        download_concurrency: Max parallel downloads (unused on resume)
        config: AdminConfig (needed for the components step)


    Returns:
        Results dict
    """
    songs = manifest_data.get("songs", [])
    # Legacy-vocabulary migration: manifests written before the step rename
    # use ``"lrc"`` as the step id; normalize to ``"generate_lyrics"`` on
    # load (tier stays "lrc", the analysis-service job type). ``_flush()``
    # writes the migrated vocabulary back to disk.
    for entry in songs:
        if entry.get("step") == "lrc":
            entry["step"] = "generate_lyrics"
    if "lrc" in manifest_data.get("selected_steps", []):
        selected = manifest_data.get("selected_steps", [])
        manifest_data["selected_steps"] = ["generate_lyrics" if s == "lrc" else s for s in selected]
    results: Dict[str, dict] = {}
    manifest_entries: List[dict] = list(songs)
    active_jobs: Dict[Tuple[str, str], str] = {}
    lrc_attempted: set = set()
    resubmit_counts: dict = {}
    results_lock = threading.Lock()
    manifest_lock = threading.Lock()

    def _add_manifest_entry(
        song_id: str,
        hash_prefix: str,
        step: str,
        tier: str,
        job_id: Optional[str],
        status: str,
        **kwargs,
    ) -> None:
        entry = {
            "song_id": song_id,
            "hash_prefix": hash_prefix,
            "step": step,
            "tier": tier,
            "job_id": job_id,
            "status": status,
            **kwargs,
        }
        with manifest_lock:
            for i, existing in enumerate(manifest_entries):
                if (
                    existing["song_id"] == song_id
                    and existing["step"] == step
                    and existing["tier"] == tier
                ):
                    manifest_entries[i] = {**existing, **entry}
                    return
            manifest_entries.append(entry)

    skipped = 0

    for entry in songs:
        song_id = entry["song_id"]
        step = entry["step"]
        tier = entry["tier"]
        job_id = entry.get("job_id")
        status = entry.get("status", "")
        hash_prefix = entry.get("hash_prefix", "")

        results.setdefault(song_id, {})

        if status in ("completed", "failed", "abandoned"):
            skipped += 1
            if status == "failed":
                results[song_id][step] = "failed"
                results[song_id][f"{step}_error"] = entry.get("error_message", "")
            if status == "completed":
                _apply_manifest_writeback(
                    song_id,
                    step,
                    tier,
                    job_id,
                    hash_prefix,
                    db_client,
                    analysis_client,
                    console,
                )
            continue

        if not job_id:
            skipped += 1
            continue

        # Reconstruct active job
        active_jobs[(song_id, step)] = job_id

    if skipped:
        console.print(f"[dim]Skipped {skipped} terminal entries from manifest.[/dim]")

    batch_id = manifest_data.get("batch_id", manifest_path.stem)
    started_at = manifest_data.get("started_at", "")
    selected_steps = manifest_data.get("selected_steps", [])
    analysis_tier = manifest_data.get("analysis_tier", "fast")

    def _flush() -> None:
        manifest = {
            "batch_id": batch_id,
            "started_at": started_at,
            "selected_steps": selected_steps,
            "analysis_tier": analysis_tier,
            "stale_after_minutes": stale_after_minutes,
            "songs": manifest_entries,
        }
        try:
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
        except OSError as e:
            logger.warning(f"Failed to flush manifest on resume: {e}")

    pending_futures: Set[Future] = set()
    batch_start_time = time.time()
    last_completion_time = time.time()

    try:
        console.print(
            f"[cyan]Resume: polling {len(active_jobs)} active job(s) " f"(unified loop)[/cyan]"
        )
        while pending_futures or active_jobs:
            pending_futures, last_completion_time = _poll_one_cycle(
                pending_futures,
                active_jobs,
                results,
                db_client,
                analysis_client,
                r2_client,
                selected_steps,
                force=False,
                analysis_tier=analysis_tier,
                stale_after_minutes=stale_after_minutes,
                console=console,
                _add_manifest_entry=_add_manifest_entry,
                results_lock=results_lock,
                lrc_attempted=lrc_attempted,
                resubmit_counts=resubmit_counts,
                last_completion_time=last_completion_time,
                batch_start_time=batch_start_time,
                config=config,
            )
            _flush()
    except KeyboardInterrupt:
        console.print("\n[yellow]Resume interrupted. Flushing manifest...[/yellow]")
        _reconcile_on_interrupt(
            active_jobs,
            results,
            db_client,
            r2_client,
            console,
            config,
        )
        _flush()
        raise

    _flush()
    return results


def _apply_manifest_writeback(
    song_id: str,
    step: str,
    tier: str,
    job_id: Optional[str],
    hash_prefix: str,
    db_client: DatabaseClient,
    analysis_client: AnalysisClient,
    console: Console,
) -> None:
    """Apply idempotent DB writeback for a completed manifest entry on resume.

    Checks the DB first to skip the HTTP call if the result is already written.
    """
    try:
        if not job_id:
            return

        # DB-first short-circuit: skip HTTP if already written
        recording = db_client.get_recording_by_song_id(song_id)
        if recording:
            if step == "analyze" and recording.analysis_status in (
                "partial",
                "completed",
            ):
                return
            if step == "generate_lyrics" and recording.lrc_status == "completed":
                return
            if step == "embedding":
                existing_hash = db_client.get_embedding_content_hash(song_id)
                if existing_hash:
                    return
            if step == "components":
                comps = db_client.get_song_components(song_id)
                if _db_components_have_llm_fields(comps):
                    # Re-aggregate (self-guarding, idempotent) to refresh a
                    # stale recordings.theme when component rows changed.
                    _persist_recording_theme(recording, comps, db_client)
                    return

        job = analysis_client.get_job(job_id)
        if job.status != "completed":
            return

        if step == "generate_lyrics":
            # LRC writeback is R2-driven; skip if no R2 URL in result
            pass
        elif step == "analyze":
            if not recording or not job.result:
                return
            result = job.result
            # Derive effective tier from job type to guard against mismatch
            effective_tier = "fast" if job.job_type == "fast_analyze" else "full"
            status_to_set = "partial" if effective_tier == "fast" else "completed"
            db_client.update_recording_analysis(
                hash_prefix=recording.hash_prefix,
                duration_seconds=result.duration_seconds,
                tempo_bpm=result.tempo_bpm,
                musical_key=result.musical_key,
                musical_mode=result.musical_mode,
                key_confidence=result.key_confidence,
                key_algorithm_version=result.key_algorithm_version,
                key_score_margin=result.key_score_margin,
                key_window_agreement=result.key_window_agreement,
                key_candidates=(
                    json.dumps(result.key_candidates)
                    if isinstance(result.key_candidates, list)
                    else result.key_candidates
                ),
                key_detected_at=result.key_detected_at,
                loudness_db=result.loudness_db,
                beats=(
                    json.dumps(result.beats) if effective_tier == "full" and result.beats else None
                ),
                downbeats=(
                    json.dumps(result.downbeats)
                    if effective_tier == "full" and result.downbeats
                    else None
                ),
                sections=(
                    json.dumps(result.sections)
                    if effective_tier == "full" and result.sections
                    else None
                ),
                embeddings_shape=(
                    json.dumps(result.embeddings_shape)
                    if effective_tier == "full" and result.embeddings_shape
                    else None
                ),
                r2_stems_url=result.stems_url,
                analysis_status=status_to_set,
            )
        elif step == "embedding":
            if job.result and hasattr(job.result, "embedding"):
                _write_embedding_result(job, db_client, console)
        elif step == "components":
            raw = getattr(job.result, "components", None) if job.result else None
            if raw and recording:
                components = _parse_component_results(raw, song_id, recording.content_hash)
                db_client.upsert_song_components(song_id, recording.content_hash, components)
                _persist_recording_theme(recording, components, db_client)
    except Exception as e:
        logger.warning(f"Manifest writeback failed for {song_id}/{step}: {e}")


def _print_stats(
    results: dict,
    db_client: DatabaseClient,
    console: Console,
    format: str,
    selected_steps: Optional[List[str]] = None,
) -> None:
    """Print final batch statistics.

    Args:
        results: Results dict from batch processing
        db_client: Database client for looking up song info
        console: Rich console
        format: Output format (rich or json)
        selected_steps: Steps selected for this run. ``None`` means the
            selection is unknown; the LRC-skip-on-download-failure inference
            is then treated as present.
    """
    if format == "json":
        import json

        console.print(json.dumps(results, indent=2))
        return

    # Rich format
    total = len(results)

    # Download stats
    download_completed = sum(1 for r in results.values() if r.get("download") == "completed")
    download_skipped = sum(1 for r in results.values() if r.get("download") == "skipped_r2")
    download_failed = sum(1 for r in results.values() if r.get("download") == "failed")

    # LRC stats
    generate_lyrics_completed = sum(
        1 for r in results.values() if r.get("generate_lyrics") == "completed"
    )
    generate_lyrics_failed = sum(
        1 for r in results.values() if r.get("generate_lyrics") == "failed"
    )
    generate_lyrics_skipped_existing = sum(
        1 for r in results.values() if r.get("generate_lyrics_source") == "r2_preexisting"
    )
    lrc_skipped_download = sum(1 for r in results.values() if r.get("download") == "failed")

    # LRC source breakdown
    generate_lyrics_youtube = sum(
        1 for r in results.values() if r.get("generate_lyrics_source") == "youtube_transcript"
    )
    generate_lyrics_youtube_tail = sum(
        1
        for r in results.values()
        if r.get("generate_lyrics_source") == "youtube_transcript_asr_tail"
    )
    generate_lyrics_qwen_asr = sum(
        1 for r in results.values() if r.get("generate_lyrics_source") == "qwen3_asr"
    )
    generate_lyrics_whisper_asr = sum(
        1 for r in results.values() if r.get("generate_lyrics_source") == "whisper_asr"
    )
    generate_lyrics_unknown = (
        generate_lyrics_completed
        - generate_lyrics_skipped_existing
        - generate_lyrics_youtube
        - generate_lyrics_youtube_tail
        - generate_lyrics_qwen_asr
        - generate_lyrics_whisper_asr
    )

    # LRC timing stats (only for ASR/Whisper jobs, not YouTube or R2 pre-existing)
    lrc_timings = []
    for song_id, t in results.items():
        # Only track timings for jobs that were generated by ASR, not YouTube or R2 pre-existing
        if "elapsed" in t and t.get("generate_lyrics_source") in {"qwen3_asr", "whisper_asr"}:
            lrc_timings.append(t["elapsed"])

    if lrc_timings:
        avg_lrc_time = sum(lrc_timings) / len(lrc_timings)
        med_lrc_time = sorted(lrc_timings)[len(lrc_timings) // 2]
        min_lrc_time = min(lrc_timings)
        max_lrc_time = max(lrc_timings)
    else:
        avg_lrc_time = med_lrc_time = min_lrc_time = max_lrc_time = None

    # Songs requiring manual intervention: failed steps AND data-gap skips.
    attention: list[tuple[str, list[tuple[str, str]]]] = []
    for song_id, r in results.items():
        reasons: list[tuple[str, str]] = []
        if r.get("download") == "failed":
            reasons.append(("download", f"failed — {r.get('error') or 'unknown error'}"))
            if (
                selected_steps is None or "generate_lyrics" in selected_steps
            ) and "generate_lyrics" not in r:
                reasons.append(("generate_lyrics", "skipped (download failed)"))
        if r.get("generate_lyrics") == "failed":
            reasons.append(
                ("generate_lyrics", f"failed — {r.get('generate_lyrics_error') or 'unknown error'}")
            )
        elif r.get("generate_lyrics") in ("skipped_no_lyrics", "skipped_no_recording"):
            label = (
                "no lyrics in catalog"
                if r["generate_lyrics"] == "skipped_no_lyrics"
                else "no recording"
            )
            reasons.append(("generate_lyrics", f"skipped ({label})"))
        if r.get("analyze") == "failed":
            reasons.append(("analyze", f"failed — {r.get('analyze_error') or 'unknown error'}"))
        if r.get("embedding") == "failed":
            reasons.append(("embedding", f"failed — {r.get('embedding_error') or 'unknown error'}"))
        if r.get("components") == "failed":
            reasons.append(
                ("components", f"failed — {r.get('components_error') or 'unknown error'}")
            )
        elif r.get("components") in ("skipped_no_sections", "skipped_no_recording"):
            label = (
                "no sections or LRC — run 'lyrics generate' first"
                if r["components"] == "skipped_no_sections"
                else "no recording or audio"
            )
            reasons.append(("components", f"skipped ({label})"))
        if r.get("backfill_lyrics") == "failed":
            reasons.append(("backfill_lyrics", "failed — structured-lyrics backfill"))
        if reasons:
            attention.append((song_id, reasons))

    # Build summary table
    lines = [
        f"╭─ {'Batch Summary':^50} ╮",
        f"│ {'Songs processed:':<30} {total:>18} │",
        f"│ {'Needs attention:':<30} {len(attention):>18} │",
        f"│ {'':<30} {'':>18} │",
        f"│ {'Downloads:':<30} {'':>18} │",
        f"│ {'  Completed:':<30} {download_completed:>18} │",
        f"│ {'  Skipped (R2):':<30} {download_skipped:>18} │",
        f"│ {'  Failed:':<30} {download_failed:>18} │",
        f"│ {'':<30} {'':>18} │",
        f"│ {'LRC:':<30} {'':>18} │",
        f"│ {'  Completed:':<30} {generate_lyrics_completed:>18} │",
        f"│ {'  Failed:':<30} {generate_lyrics_failed:>18} │",
        f"│ {'  Skipped (R2):':<30} {generate_lyrics_skipped_existing:>18} │",
        f"│ {'  Skipped (dl failed):':<30} {lrc_skipped_download:>18} │",
    ]

    if (
        generate_lyrics_completed > 0
        and generate_lyrics_skipped_existing < generate_lyrics_completed
    ):
        lines.extend(
            [
                f"│ {'':<30} {'':>18} │",
                f"│ {'LRC source:':<30} {'':>18} │",
                f"│ {'  R2 pre-existing:':<30} {generate_lyrics_skipped_existing:>18} │",
                f"│ {'  YouTube Transcription:':<30} {generate_lyrics_youtube:>18} │",
                f"│ {'  YouTube + ASR tail:':<30} {generate_lyrics_youtube_tail:>18} │",
                f"│ {'  ASR (Qwen3):':<30} {generate_lyrics_qwen_asr:>18} │",
                f"│ {'  ASR (Whisper):':<30} {generate_lyrics_whisper_asr:>18} │",
            ]
        )
        if generate_lyrics_unknown > 0:
            lines.append(f"│ {'  Generated (unknown):':<30} {generate_lyrics_unknown:>18} │")

    if avg_lrc_time is not None:
        lines.extend(
            [
                f"│ {'':<30} {'':>18} │",
                f"│ {'LRC timing (ASR jobs only):':<30} {'':>18} │",
                f"│ {'  Average:':<30} {avg_lrc_time:.1f}s{'':>12} │",
                f"│ {'  Median:':<30} {med_lrc_time:.1f}s{'':>12} │",
                f"│ {'  Min/Max:':<30} {min_lrc_time:.1f}s / {max_lrc_time:.1f}s   │",
            ]
        )

    # Analysis stats
    analysis_completed = sum(1 for r in results.values() if r.get("analyze") == "completed")
    analysis_failed = sum(1 for r in results.values() if r.get("analyze") == "failed")
    if analysis_completed or analysis_failed:
        lines.extend(
            [
                f"│ {'':<30} {'':>18} │",
                f"│ {'Analysis:':<30} {'':>18} │",
                f"│ {'  Completed:':<30} {analysis_completed:>18} │",
                f"│ {'  Failed:':<30} {analysis_failed:>18} │",
            ]
        )

    # Embedding stats
    embedding_completed = sum(1 for r in results.values() if r.get("embedding") == "completed")
    embedding_failed = sum(1 for r in results.values() if r.get("embedding") == "failed")
    embedding_skipped = sum(1 for r in results.values() if r.get("embedding") == "skipped")
    if embedding_completed or embedding_failed or embedding_skipped:
        lines.extend(
            [
                f"│ {'':<30} {'':>18} │",
                f"│ {'Embedding:':<30} {'':>18} │",
                f"│ {'  Completed:':<30} {embedding_completed:>18} │",
                f"│ {'  Failed:':<30} {embedding_failed:>18} │",
                f"│ {'  Skipped:':<30} {embedding_skipped:>18} │",
            ]
        )

    # Components stats
    components_completed = sum(1 for r in results.values() if r.get("components") == "completed")
    components_failed = sum(1 for r in results.values() if r.get("components") == "failed")
    components_skipped = sum(
        1
        for r in results.values()
        if r.get("components") in ("skipped_no_sections", "skipped_no_recording")
    )
    if components_completed or components_failed or components_skipped:
        lines.extend(
            [
                f"│ {'':<30} {'':>18} │",
                f"│ {'Components:':<30} {'':>18} │",
                f"│ {'  Completed:':<30} {components_completed:>18} │",
                f"│ {'  Failed:':<30} {components_failed:>18} │",
                f"│ {'  Skipped:':<30} {components_skipped:>18} │",
            ]
        )

    lines.append("╰" + "─" * 52 + "╯")

    console.print("\n".join(lines))

    published_protected = sorted(
        song_id
        for song_id, r in results.items()
        if any(
            r.get(step) == "skipped_published"
            for step in (
                "download",
                "generate_lyrics",
                "analyze",
                "components",
                "backfill_lyrics",
            )
        )
    )
    if published_protected:
        console.print(
            f"\n[bold yellow]Published (protected from re-processing): "
            f"{len(published_protected)}[/bold yellow]"
        )
        for song_id in published_protected:
            song = db_client.get_song(song_id)
            title = song.title if song else song_id
            console.print(
                f"  - {title} [{song_id}] — "
                f"sow-admin audio set-visibility {song_id} --status review"
            )

    if attention:
        console.print("\n[bold red]Requires manual intervention:[/bold red]")
        for song_id, reasons in attention:
            song = db_client.get_song(song_id)
            song_name = song.title if song else song_id
            console.print(f"  - {song_name} [{song_id}]", markup=False)
            for step, reason in reasons:
                console.print(f"      {step}: {reason}", markup=False)


@app.command("probe")
def probe(
    song_id: str = typer.Argument(..., help="Song ID to probe"),
    force: bool = typer.Option(
        False, "--force", "-f", help="Re-probe even if duration_seconds is already set"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Probe audio duration via ffprobe and update the recording in the database.

    Downloads the audio file from R2 (using the local cache), runs ffprobe
    to determine duration, and updates recordings.duration_seconds.

    Use --force to re-probe recordings that already have a duration.
    """
    from stream_of_worship.admin.services.asset_cache import AssetCache

    if not is_ffprobe_available():
        console.print("[red]ffprobe is not installed or not on PATH.[/red]")
        console.print("[dim]Install FFmpeg: https://ffmpeg.org/download.html[/dim]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    recording = db_client.get_recording_by_song_id(song_id)
    if not recording:
        recording = db_client.get_recording_by_hash(song_id)
    if not recording:
        console.print(f"[red]No recording found for: {song_id}[/red]")
        raise typer.Exit(1)

    hash_prefix = recording.hash_prefix

    if recording.duration_seconds is not None and not force:
        console.print(
            f"[yellow]Duration already set: {recording.duration_seconds:.1f}s. "
            f"Use --force to re-probe.[/yellow]"
        )
        raise typer.Exit(0)

    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    cache_dir = get_cache_dir(config)
    cache = AssetCache(cache_dir=cache_dir, r2_client=r2_client)

    console.print("[cyan]Downloading audio from R2...[/cyan]")
    audio_path = cache.download_audio(hash_prefix)
    if not audio_path:
        console.print(f"[red]Failed to download audio for {hash_prefix}[/red]")
        raise typer.Exit(1)

    console.print("[cyan]Probing audio duration...[/cyan]")
    duration = probe_duration(audio_path)
    if duration is None:
        console.print("[red]ffprobe failed to determine duration[/red]")
        raise typer.Exit(1)

    db_client.update_recording_duration(hash_prefix, duration)
    console.print(f"[green]Duration updated: {duration:.1f}s[/green]")


@app.command("probe-batch")
def probe_batch(
    album: Optional[str] = typer.Option(
        None,
        "--album",
        help="Filter by album name (substring, case-insensitive; matches album_name or album_series)",
    ),
    song: Optional[str] = typer.Option(None, "--song", help="Filter by song name (partial match)"),
    analysis_status: Optional[str] = typer.Option(
        None, "--analysis-status", help="Filter by analysis status"
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Re-probe even if duration_seconds is already set"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be probed without executing"
    ),
    limit: Optional[int] = typer.Option(None, "--limit", help="Maximum number of songs to process"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Batch probe audio durations for recordings missing duration_seconds.

    Downloads audio from R2, runs ffprobe, and updates duration_seconds
    for all recordings that have NULL duration_seconds (or all if --force).
    """
    from stream_of_worship.admin.services.asset_cache import AssetCache

    if not is_ffprobe_available():
        console.print("[red]ffprobe is not installed or not on PATH.[/red]")
        console.print("[dim]Install FFmpeg: https://ffmpeg.org/download.html[/dim]")
        raise typer.Exit(1)

    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)

    db_client = get_db_client(config)

    if force:
        recordings = db_client.list_recordings(limit=limit)
    else:
        recordings = db_client.get_recordings_without_duration()
        if limit:
            recordings = recordings[:limit]

    if album:
        matching_songs = db_client.list_songs(album=album, include_deleted=False)
        allowed_song_ids = {s.id for s in matching_songs}
        recordings = [r for r in recordings if r.song_id in allowed_song_ids]

    if song:
        recordings = [
            r
            for r in recordings
            if r.song_id
            and db_client.get_song(r.song_id)
            and song.lower() in (db_client.get_song(r.song_id).title or "").lower()
        ]

    if analysis_status:
        recordings = [r for r in recordings if r.analysis_status == analysis_status]

    if not recordings:
        console.print("[yellow]No recordings to probe.[/yellow]")
        raise typer.Exit(0)

    console.print(f"[cyan]Found {len(recordings)} recording(s) to probe[/cyan]")

    if dry_run:
        table = Table(title="Recordings to probe")
        table.add_column("Hash Prefix", style="cyan")
        table.add_column("Song ID", style="green")
        table.add_column("Duration", style="yellow")
        table.add_column("Analysis Status", style="dim")
        for r in recordings:
            song_obj = db_client.get_song(r.song_id) if r.song_id else None
            song_name = song_obj.title if song_obj else r.song_id or "—"
            table.add_row(
                r.hash_prefix,
                song_name,
                f"{r.duration_seconds:.1f}s" if r.duration_seconds else "NULL",
                r.analysis_status,
            )
        console.print(table)
        raise typer.Exit(0)

    try:
        r2_client = R2Client(
            bucket=config.r2_bucket,
            endpoint_url=config.r2_endpoint_url,
            region=config.r2_region,
        )
    except ValueError as e:
        console.print(f"[red]R2 configuration error: {e}[/red]")
        raise typer.Exit(1)

    cache_dir = get_cache_dir(config)
    cache = AssetCache(cache_dir=cache_dir, r2_client=r2_client)

    probed = 0
    skipped = 0
    failed = 0

    for i, recording in enumerate(recordings, 1):
        hash_prefix = recording.hash_prefix
        song_obj = db_client.get_song(recording.song_id) if recording.song_id else None
        song_name = song_obj.title if song_obj else recording.song_id or hash_prefix

        console.print(f"\n[{i}/{len(recordings)}] {song_name} ({hash_prefix})")

        audio_path = cache.download_audio(hash_prefix)
        if not audio_path:
            console.print("  [red]Failed to download audio[/red]")
            failed += 1
            continue

        duration = probe_duration(audio_path)
        if duration is None:
            console.print("  [red]ffprobe failed[/red]")
            failed += 1
            continue

        db_client.update_recording_duration(hash_prefix, duration)
        console.print(f"  [green]Duration: {duration:.1f}s[/green]")
        probed += 1

    console.print(f"\n[bold]Summary:[/bold] {probed} probed, {skipped} skipped, {failed} failed")


def _load_key_review_rows(
    db_client: DatabaseClient, hash_prefix: Optional[str] = None
) -> list[dict]:
    cursor = db_client.connection.cursor()
    where_hash = "AND r.hash_prefix = %s" if hash_prefix else ""
    params = (hash_prefix,) if hash_prefix else ()
    cursor.execute(
        f"""
        SELECT
          s.id,
          s.title,
          s.musical_key AS catalog_key,
          s.musical_key_start_root AS catalog_start_root,
          s.musical_key_end_root AS catalog_end_root,
          r.content_hash,
          r.hash_prefix,
          r.original_filename,
          r.musical_key AS detected_key,
          r.musical_mode,
          r.key_confidence,
          r.key_score_margin,
          r.key_window_agreement,
          r.key_algorithm_version,
          r.key_candidates
        FROM recordings r
        JOIN songs s ON s.id = r.song_id
        WHERE s.deleted_at IS NULL
          AND r.deleted_at IS NULL
          AND NULLIF(TRIM(s.musical_key), '') IS NOT NULL
          AND NULLIF(TRIM(r.musical_key), '') IS NOT NULL
          AND r.key_algorithm_version = 'ks_segment_vote_v1'
          {where_hash}
        ORDER BY s.title, r.hash_prefix
        """,
        params,
    )
    rows = []
    for row in cursor.fetchall():
        (
            song_id,
            title,
            catalog_key,
            catalog_start_root,
            catalog_end_root,
            content_hash,
            hash_prefix_value,
            original_filename,
            detected_key,
            musical_mode,
            key_confidence,
            key_score_margin,
            key_window_agreement,
            key_algorithm_version,
            key_candidates,
        ) = row
        catalog = parse_musical_key(catalog_key)
        detected = parse_musical_key(detected_key)
        if (
            catalog.start_pitch_class is None
            or detected.start_pitch_class is None
            or catalog.start_pitch_class == detected.start_pitch_class
        ):
            continue
        rows.append(
            {
                "song_id": song_id,
                "title": title,
                "catalog_key": catalog_key,
                "catalog_start_root": catalog_start_root,
                "catalog_end_root": catalog_end_root,
                "content_hash": content_hash,
                "hash_prefix": hash_prefix_value,
                "original_filename": original_filename,
                "detected_key": detected_key,
                "musical_mode": musical_mode,
                "key_confidence": key_confidence,
                "key_score_margin": key_score_margin,
                "key_window_agreement": key_window_agreement,
                "key_algorithm_version": key_algorithm_version,
                "key_candidates": key_candidates,
            }
        )
    return rows


def _print_key_review_caveat() -> None:
    console.print(f"[yellow]{KEY_REVIEW_CAVEAT}[/yellow]")


@key_review_app.command("list")
def key_review_list(
    limit: int = typer.Option(50, "--limit", min=1),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """List catalog/audio key disagreements for new detector rows."""
    config = AdminConfig.load(config_path)
    db_client = get_db_client(config)
    _print_key_review_caveat()
    rows = _load_key_review_rows(db_client)[:limit]
    table = Table(title="Key Review Queue")
    table.add_column("Hash", style="cyan")
    table.add_column("Title")
    table.add_column("Catalog")
    table.add_column("Detected")
    table.add_column("Confidence")
    table.add_column("Margin")
    table.add_column("Agreement")
    for row in rows:
        table.add_row(
            row["hash_prefix"],
            row["title"],
            row["catalog_key"] or "",
            f"{row['detected_key'] or ''} {row['musical_mode'] or ''}".strip(),
            f"{row['key_confidence']:.3f}" if row["key_confidence"] is not None else "",
            f"{row['key_score_margin']:.3f}" if row["key_score_margin"] is not None else "",
            f"{row['key_window_agreement']:.3f}" if row["key_window_agreement"] is not None else "",
        )
    console.print(table)


@key_review_app.command("show")
def key_review_show(
    hash_prefix: str = typer.Option(..., "--hash-prefix"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """Show a single catalog/audio key disagreement."""
    config = AdminConfig.load(config_path)
    db_client = get_db_client(config)
    _print_key_review_caveat()
    rows = _load_key_review_rows(db_client, hash_prefix)
    if not rows:
        console.print("[yellow]No key-review disagreement found.[/yellow]")
        raise typer.Exit(0)
    row = rows[0]
    console.print(
        Panel.fit(
            "\n".join(
                [
                    f"[cyan]Title:[/cyan] {row['title']}",
                    f"[cyan]Hash:[/cyan] {row['hash_prefix']}",
                    f"[cyan]Catalog:[/cyan] {row['catalog_key']}",
                    f"[cyan]Detected:[/cyan] {row['detected_key']} {row['musical_mode'] or ''}",
                    f"[cyan]Confidence:[/cyan] {row['key_confidence']}",
                    f"[cyan]Margin:[/cyan] {row['key_score_margin']}",
                    f"[cyan]Window Agreement:[/cyan] {row['key_window_agreement']}",
                    f"[cyan]Candidates:[/cyan] {row['key_candidates'] or ''}",
                ]
            ),
            title="Key Review",
        )
    )


def _accept_key(hash_prefix: str, use_catalog: bool, config_path: Optional[Path]) -> None:
    config = AdminConfig.load(config_path)
    db_client = get_db_client(config)
    _print_key_review_caveat()
    cursor = db_client.connection.cursor()
    cursor.execute(
        """
        SELECT s.musical_key, r.musical_key, r.musical_mode
        FROM recordings r
        JOIN songs s ON s.id = r.song_id
        WHERE r.hash_prefix = %s AND r.deleted_at IS NULL
        """,
        (hash_prefix,),
    )
    row = cursor.fetchone()
    if not row:
        console.print("[red]Recording not found.[/red]")
        raise typer.Exit(1)
    key = row[0] if use_catalog else row[1]
    parsed = parse_musical_key(key)
    mode = parsed.mode if use_catalog and parsed.mode != "unknown" else row[2]
    with db_client.transaction() as conn:
        conn.cursor().execute(
            """
            UPDATE recordings
            SET musical_key = %s,
                musical_mode = %s,
                key_confidence = 1.0,
                updated_at = NOW()
            WHERE hash_prefix = %s
            """,
            (key, mode, hash_prefix),
        )
    console.print(
        f"[green]Accepted {'catalog' if use_catalog else 'detected'} key for {hash_prefix}.[/green]"
    )


@key_review_app.command("accept-catalog")
def key_review_accept_catalog(
    hash_prefix: str = typer.Option(..., "--hash-prefix"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """Accept the catalog key by mutating the recording row."""
    _accept_key(hash_prefix, True, config_path)


@key_review_app.command("accept-detected")
def key_review_accept_detected(
    hash_prefix: str = typer.Option(..., "--hash-prefix"),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
) -> None:
    """Accept the detected key by marking confidence as admin-accepted."""
    _accept_key(hash_prefix, False, config_path)


STEM_VISIBILITY_ORDER = ("published", "review", "hold", "none")


def _resolve_stdin_recordings(
    db_client: DatabaseClient,
    console: Console,
) -> Optional[List[Recording]]:
    """Resolve stdin song IDs or hash prefixes to unique active recordings.

    Returns None when stdin yielded no IDs (the message is already printed).
    """
    tokens = read_song_ids_from_stdin()
    if not tokens:
        console.print("[yellow]No song IDs provided via stdin[/yellow]")
        return None
    selected: List[Recording] = []
    seen: Set[str] = set()
    not_found: List[str] = []
    for token in tokens:
        try:
            recording = _get_single_active_recording_for_song(db_client, token, console)
        except typer.Exit:
            recording = None
        if recording is None:
            recording = db_client.get_recording_by_hash(token)
        if recording is None:
            not_found.append(token)
            continue
        if recording.hash_prefix in seen:
            continue
        seen.add(recording.hash_prefix)
        selected.append(recording)
    if not_found:
        preview = ", ".join(not_found[:5])
        suffix = "..." if len(not_found) > 5 else ""
        console.print(
            f"[yellow]No active recording for {len(not_found)} id(s): {preview}{suffix}[/yellow]"
        )
    return selected


# Mirrors analysis-service STEM_LEGACY_NAMES (storage/r2.py): canonical first, legacy fallback.
STEM_FILENAME_CANDIDATES = {
    "instrumental": ("instrumental.flac", "instrumental_clean.flac"),
    "vocals": ("vocals.flac", "vocals_reverb.flac"),
    "vocals_dry": ("vocals_dry.flac", "vocals_clean.flac"),
}


def _resolve_stem_url(
    hash_prefix: str,
    stem: str,
    bucket: str,
    exists: Callable[[str], bool],
) -> Optional[str]:
    """Return the S3 URL of the first existing file for ``stem``, canonical first."""
    for filename in STEM_FILENAME_CANDIDATES[stem]:
        key = f"{hash_prefix}/stems/{filename}"
        if exists(key):
            return f"s3://{bucket}/{key}"
    return None


def _resolve_stem_urls(
    hash_prefix: str,
    bucket: str,
    exists: Callable[[str], bool],
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Return (r2_stems_url, r2_instrumental_url, r2_vocals_url, r2_vocals_dry_url)."""
    instrumental = _resolve_stem_url(hash_prefix, "instrumental", bucket, exists)
    vocals = _resolve_stem_url(hash_prefix, "vocals", bucket, exists)
    vocals_dry = _resolve_stem_url(hash_prefix, "vocals_dry", bucket, exists)
    stems_dir = (
        f"s3://{bucket}/{hash_prefix}/stems/" if instrumental or vocals or vocals_dry else None
    )
    return stems_dir, instrumental, vocals, vocals_dry


STEM_KINDS: Tuple[str, ...] = ("instrumental", "vocals")
STEM_AUDIT_VALUES = {"instrumental", "vocals", "all"}
# The audit reports missing canonical assets. Legacy names are not "present":
# backfill re-generates them rather than blessing them.
STEM_PRESENCE_FILES = {
    "instrumental": ("instrumental.flac",),
    "vocals": ("vocals.flac", "vocals_dry.flac"),
}
# Result URLs produced by the analysis-service R2 cache short-circuit.
LEGACY_STEM_FILENAMES = (
    "instrumental_clean.flac",
    "vocals_reverb.flac",
    "vocals_clean.flac",
)
_STEM_LABELS = {"instrumental": "instrumental", "vocals": "vocal"}


def _canonical_stem_url(hash_prefix: str, bucket: str, filename: str) -> str:
    """S3 URL of a canonical stem under the CLI's configured bucket."""
    return f"s3://{bucket}/{hash_prefix}/stems/{filename}"


def _result_stem_filename(url: Optional[str], hash_prefix: str) -> Optional[str]:
    """Filename when ``url`` is ``s3://<bucket>/{hash_prefix}/stems/<file>``.

    Bucket-agnostic on purpose: the analysis service reports URLs built from
    its own ``SOW_R2_BUCKET``, which need not match the CLI's ``r2.bucket``.
    """
    if not url or not url.startswith("s3://"):
        return None
    key = url[len("s3://"):].split("/", 1)[-1]
    parent, _, filename = key.rpartition("/")
    return filename if parent == f"{hash_prefix}/stems" else None


def _required_stems(missing: Sequence[str]) -> Tuple[str, ...]:
    """Stems a completed job must supply: instrumental always, plus each gap."""
    return ("instrumental",) + tuple(stem for stem in missing if stem != "instrumental")


def _result_stem_filenames(result: AnalysisResult, hash_prefix: str) -> Dict[str, Optional[str]]:
    return {
        "instrumental": _result_stem_filename(result.instrumental_url, hash_prefix),
        "vocals": _result_stem_filename(result.vocals_url, hash_prefix),
        "vocals_dry": _result_stem_filename(result.vocals_dry_url, hash_prefix),
    }


def _unsatisfied_stems(
    result: AnalysisResult,
    hash_prefix: str,
    missing: Sequence[str],
    exists: Callable[[str], bool],
) -> List[str]:
    """Required stems whose canonical file the result does not deliver.

    The reported filename must be canonical *and* the object must exist under
    the CLI's configured bucket. The worker uploads to its own
    ``SOW_R2_BUCKET`` while it downloads the audio from the URL this CLI
    passes, so a bucket mismatch still completes a job whose outputs are absent
    from ``r2.bucket``; persisting a URL for a missing object would hide the gap
    from every later reader.
    """
    filenames = _result_stem_filenames(result, hash_prefix)
    unsatisfied: List[str] = []
    for stem in _required_stems(missing):
        if stem == "instrumental":
            ok = filenames["instrumental"] == "instrumental.flac"
        else:
            # Either canonical vocal file satisfies the gap, matching
            # STEM_PRESENCE_FILES: the worker can upload vocals_dry.flac with
            # vocals_url=None when Stage 1 generates no vocals file, and the
            # audit calls that present.
            ok = (
                filenames["vocals"] == "vocals.flac"
                or filenames["vocals_dry"] == "vocals_dry.flac"
            )
        if ok and not _stem_present(hash_prefix, stem, exists):
            ok = False
        if not ok:
            unsatisfied.append(stem)
    return unsatisfied


def _retryable_stems(
    result: AnalysisResult, hash_prefix: str, missing: Sequence[str]
) -> List[str]:
    """Unsatisfied required stems that returned a file under a non-canonical name.

    This is the analysis service's R2 cache short-circuit: it reports a legacy
    filename instead of regenerating. A result with no file at all for a stem
    is a job failure, not a cache artifact, and never spends a forced retry.
    """
    filenames = _result_stem_filenames(result, hash_prefix)
    retryable: List[str] = []
    for stem in _required_stems(missing):
        if stem == "instrumental":
            if filenames["instrumental"] not in (None, "instrumental.flac"):
                retryable.append(stem)
        elif (
            filenames["vocals"] != "vocals.flac"
            and filenames["vocals_dry"] != "vocals_dry.flac"
            and (filenames["vocals"] is not None or filenames["vocals_dry"] is not None)
        ):
            retryable.append(stem)
    return retryable


def _selected_stems(stem: str) -> Tuple[str, ...]:
    """Map the CLI value to an ordered tuple of stem kinds."""
    return STEM_KINDS if stem == "all" else (stem,)


def _stems_phrase(stems: Sequence[str]) -> str:
    """'instrumental', 'vocal', or 'instrumental and vocal' for messages."""
    return " and ".join(_STEM_LABELS[stem] for stem in stems)


def _stem_present(hash_prefix: str, stem: str, exists: Callable[[str], bool]) -> bool:
    """True when any canonical filename accepted for ``stem`` exists."""
    return any(
        exists(f"{hash_prefix}/stems/{filename}")
        for filename in STEM_PRESENCE_FILES[stem]
    )


def _missing_stems(
    recordings: Sequence[Recording],
    exists: Callable[[str], bool],
    stems: Sequence[str],
    limit: Optional[int] = None,
) -> List[Tuple[Recording, List[str]]]:
    """Recordings missing at least one of ``stems``, with the missing kinds.

    Recordings with no ``{prefix}/audio.mp3`` are skipped: there is nothing to
    separate. ``limit`` caps the number of recordings, not the number of stems.
    """
    missing: List[Tuple[Recording, List[str]]] = []
    for recording in recordings:
        if not exists(f"{recording.hash_prefix}/audio.mp3"):
            continue
        gaps = [
            stem
            for stem in stems
            if not _stem_present(recording.hash_prefix, stem, exists)
        ]
        if not gaps:
            continue
        missing.append((recording, gaps))
        if limit is not None and len(missing) >= limit:
            break
    return missing


def _missing_by_visibility(
    recordings: Sequence[Recording],
    missing_rows: Sequence[Tuple[Recording, List[str]]],
    stems: Sequence[str],
) -> List[Tuple[str, List[str], int, Dict[str, int]]]:
    """Return (visibility, gap prefixes, recording count, per-stem counts).

    ``missing_by_stem`` counts Recordings per stem and may sum higher than the
    number of gap Recordings. Buckets follow ``STEM_VISIBILITY_ORDER``, then
    unknown values sorted.
    """
    gaps_by_prefix = {recording.hash_prefix: gap for recording, gap in missing_rows}
    totals: Dict[str, int] = {}
    prefixes: Dict[str, List[str]] = {}
    counts: Dict[str, Dict[str, int]] = {}
    for recording in recordings:
        bucket = recording.visibility_status or "none"
        totals[bucket] = totals.get(bucket, 0) + 1
        counts.setdefault(bucket, {stem: 0 for stem in stems})
        gap = gaps_by_prefix.get(recording.hash_prefix)
        if gap:
            prefixes.setdefault(bucket, []).append(recording.hash_prefix)
            for stem in gap:
                counts[bucket][stem] += 1
    known = [bucket for bucket in STEM_VISIBILITY_ORDER if bucket in totals]
    unknown = sorted(bucket for bucket in totals if bucket not in STEM_VISIBILITY_ORDER)
    return [
        (bucket, prefixes.get(bucket, []), totals[bucket], counts[bucket])
        for bucket in known + unknown
    ]


def _load_stem_settings(
    config_path: Optional[Path],
) -> Tuple[AdminConfig, DatabaseClient, R2Client]:
    """Load config plus the DB and R2 clients both stem commands need."""
    try:
        config = AdminConfig.load(config_path)
    except FileNotFoundError:
        console.print("[red]Config file not found. Run 'sow-admin db init' first.[/red]")
        raise typer.Exit(1)
    db_client = get_db_client(config)
    r2_client = R2Client(config.r2_bucket, config.r2_endpoint_url, config.r2_region)
    return config, db_client, r2_client


@stems_app.command("audit")
def stems_audit(
    format_: str = typer.Option("table", "--format", help="Output format (table|json|ids)"),
    stem: str = typer.Option(
        "all",
        "--stem",
        help="Stem asset to audit: instrumental, vocals (canonical only), or all (default)",
    ),
    limit: Optional[int] = typer.Option(None, "--limit", "-l", help="Maximum rows to report"),
    by_visibility: bool = typer.Option(
        False,
        "--by-visibility",
        help="Summarize gaps by visibility status instead of listing recordings",
    ),
    songsets_only: bool = typer.Option(
        False,
        "--songsets-only",
        help="Only recordings whose song appears in a songset (the deploy gate)",
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """List recordings that have audio but miss a canonical stem.

    ``--stem`` defaults to ``all`` and reports a Recording missing either
    canonical stem. ``--stem instrumental`` checks only
    ``{hash_prefix}/stems/instrumental.flac``, which is the SimDPS Glue
    requirement (the deploy gate). ``--stem vocals`` accepts canonical
    ``vocals.flac`` or ``vocals_dry.flac``.

    Legacy filenames (``instrumental_clean.flac``, ``vocals_reverb.flac``,
    ``vocals_clean.flac``) do not count as present: ``stems backfill``
    regenerates them rather than blessing them. ``stems sync-urls`` still
    records them, because it repairs URLs rather than gating quality.

    Exit 1 when any gap exists, 0 when none does. ``--songsets-only`` scopes
    the check to songs a user can pick into a songset, which is the number that
    decides whether the strict path can ship; the default covers the whole
    catalog.

    Only the stem-separation job writes these objects; ``audio analyze
    --analysis-tier full`` writes the allin1 Demucs set and is not a remedy.

    ``--by-visibility`` replaces the per-recording list with a summary grouped
    by ``visibility_status`` (NULL is reported as ``none``). Its JSON form also
    lists each bucket's gap hash prefixes, which ``stems backfill --visibility``
    can reproduce as a batch. It cannot be combined with ``--limit`` or
    ``--format ids``.

    ``--format ids`` prints the union once per Recording, so the audit pipes
    straight into ``stems backfill --stdin``. ``--format json`` adds
    ``missing_stems`` per row.
    """
    _validate_choice(format_, {"table", "json", "ids"}, "--format")
    _validate_choice(stem, STEM_AUDIT_VALUES, "--stem")
    if by_visibility and limit is not None:
        console.print("[red]--by-visibility cannot be combined with --limit.[/red]")
        raise typer.Exit(1)
    if by_visibility and format_ == "ids":
        console.print("[red]--by-visibility cannot be combined with --format ids.[/red]")
        raise typer.Exit(1)
    selected = _selected_stems(stem)
    _, db_client, r2_client = _load_stem_settings(config_path)
    try:
        recordings = (
            db_client.list_recordings_in_songsets() if songsets_only
            else db_client.list_recordings()
        )
        missing_rows = _missing_stems(
            recordings, r2_client.file_exists, selected, limit
        )
    finally:
        db_client.close()
    missing = [recording for recording, _ in missing_rows]

    if format_ == "ids":
        for recording, _ in missing_rows:
            print(recording.hash_prefix)
    elif format_ == "json" and by_visibility:
        buckets = _missing_by_visibility(recordings, missing_rows, selected)
        print(
            json.dumps(
                {
                    "stems": list(selected),
                    "missing_total": len(missing),
                    "recordings_total": len(recordings),
                    "missing_by_stem": {
                        kind: sum(
                            counts[kind] for _, _, _, counts in buckets
                        )
                        for kind in selected
                    },
                    "by_visibility": [
                        {
                            "visibility": bucket,
                            "missing_count": len(prefixes),
                            "recording_count": total,
                            "missing_by_stem": counts,
                            "hash_prefixes": prefixes,
                        }
                        for bucket, prefixes, total, counts in buckets
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif format_ == "json":
        print(
            json.dumps(
                [
                    {
                        "song_id": recording.song_id,
                        "hash_prefix": recording.hash_prefix,
                        "original_filename": recording.original_filename,
                        "missing_stems": gap,
                    }
                    for recording, gap in missing_rows
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
    elif by_visibility:
        table = Table(title="Stem gaps by visibility")
        table.add_column("Visibility", style="cyan")
        for kind in selected:
            table.add_column(_STEM_LABELS[kind].capitalize(), justify="right")
        table.add_column("Recordings", justify="right")
        buckets = _missing_by_visibility(recordings, missing_rows, selected)
        for bucket, _, total, counts in buckets:
            table.add_row(bucket, *(str(counts[kind]) for kind in selected), str(total))
        table.add_row(
            "Total",
            *(
                str(sum(counts[kind] for _, _, _, counts in buckets))
                for kind in selected
            ),
            str(len(recordings)),
        )
        console.print(table)
        if missing:
            console.print(
                "[yellow]Remedy:[/yellow] sow-admin audio stems backfill <hash_prefix>"
            )
    elif not missing:
        console.print(
            f"[green]All {len(recordings)} recording(s) have "
            f"{_stems_phrase(selected)} stems.[/green]"
        )
    else:
        table = Table(title=f"Recordings missing {_stems_phrase(selected)} stems")
        table.add_column("Song", style="cyan")
        table.add_column("Hash")
        table.add_column("File")
        table.add_column("Missing")
        for recording, gap in missing_rows:
            table.add_row(
                recording.song_id or "",
                recording.hash_prefix,
                recording.original_filename,
                ", ".join(gap),
            )
        console.print(table)
        console.print(
            f"[yellow]{len(missing)} of {len(recordings)} recording(s) are missing "
            f"{_stems_phrase(selected)} stems.[/yellow]"
        )
        console.print(
            "[yellow]Remedy:[/yellow] sow-admin audio stems backfill <hash_prefix>"
        )

    if missing:
        raise typer.Exit(1)


BACKUP_STEM_FILENAMES = ("instrumental.flac", "vocals.flac", "vocals_dry.flac")


def _backup_existing_stems(
    recording: Recording, bucket: str, r2_client: R2Client
) -> List[str]:
    """Server-side copy canonical stems to {prefix}/stems/backup/ before a job.

    The separation worker overwrites canonical keys unconditionally, so a job
    that regenerates a stem destroys the previous derivation. Copies are
    first-write-wins: an existing backup is never replaced, so a later run
    cannot bury the pre-regeneration copy. Returns the destination keys.
    """
    backed_up: List[str] = []
    for filename in BACKUP_STEM_FILENAMES:
        source = f"{recording.hash_prefix}/stems/{filename}"
        if not r2_client.file_exists(source):
            continue
        destination = f"{recording.hash_prefix}/stems/backup/{filename}"
        if r2_client.file_exists(destination):
            continue
        r2_client.copy_object(f"s3://{bucket}/{source}", f"s3://{bucket}/{destination}")
        backed_up.append(destination)
    return backed_up


def _canonical_result_url(
    result_url: Optional[str], hash_prefix: str, bucket: str, filename: str
) -> Optional[str]:
    """CLI-bucket URL of ``filename`` when a job result reports that canonical file."""
    if _result_stem_filename(result_url, hash_prefix) != filename:
        return None
    return _canonical_stem_url(hash_prefix, bucket, filename)


def _is_legacy_stem_url(url: Optional[str]) -> bool:
    """True when a result URL names one of the analysis-service legacy stems."""
    return bool(url) and url.rsplit("/", 1)[-1] in LEGACY_STEM_FILENAMES


@stems_app.command("backfill")
def stems_backfill(
    hash_prefix: Optional[str] = typer.Argument(
        None, help="Backfill one hash prefix instead of every gap"
    ),
    no_wait: bool = typer.Option(False, "--no-wait", help="Submit and exit without polling"),
    stdin: bool = typer.Option(
        False, "--stdin", help="Read song IDs (or hash prefixes) from stdin, one per line"
    ),
    force: bool = typer.Option(
        False, "--force", help="Re-generate even if the stems are cached"
    ),
    limit: Optional[int] = typer.Option(None, "--limit", "-l", help="Maximum songs to submit"),
    visibility: Optional[str] = typer.Option(
        None,
        "--visibility",
        help="Only backfill recordings with this visibility status (published|review|hold|none)",
    ),
    songsets_only: bool = typer.Option(
        False,
        "--songsets-only",
        help="Only backfill songs that appear in a songset",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the confirmation for a bulk submission"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Submit stem separation for recordings missing a canonical stem.

    Targets recordings missing the canonical instrumental stem
    (``{hash_prefix}/stems/instrumental.flac``) or the canonical vocal stem
    (``vocals.flac`` or ``vocals_dry.flac``), which is the union
    ``sow-admin audio stems audit`` reports. One paid stem-separation job
    produces both kinds, so a gap in either is fixed by the same job. Exit 1
    when any submission or queued job fails.

    Each submission first copies any existing canonical stem to
    ``{prefix}/stems/backup/`` (first-write-wins; existing backups are never
    replaced), because the worker overwrites canonical keys.

    A completion that leaves a required stem non-canonical triggers one
    automatic ``force=True`` re-separation: the analysis service answers a
    cached job with a legacy filename (``instrumental_clean.flac``,
    ``vocals_reverb.flac``, ``vocals_clean.flac``) instead of regenerating.
    A result that reports no file at all for a required stem is a job failure
    and never spends a forced retry. ``--no-wait`` and ``--force`` submissions
    never retry.

    Rows are written only when the instrumental and every targeted stem are
    canonical and present in the configured bucket:
    ``r2_stems_url = s3://{bucket}/{hash_prefix}/stems/``, ``r2_vocals_url``,
    ``r2_vocals_dry_url`` and ``r2_instrumental_url`` are rebuilt from the
    CLI's configured bucket, so a legacy or foreign-bucket result URL is never
    persisted. The worker uploads to its own ``SOW_R2_BUCKET``, so a completion
    whose canonical objects are missing from ``r2.bucket`` counts as a failure
    with the row untouched rather than persisting a URL to an absent object.
    ``stems sync-urls`` remains the only command that may write legacy URLs.

    Each submission is a paid GPU separation, so a bulk run (more than one
    target) asks for confirmation unless ``--yes`` is given. A named hash
    prefix that already has both canonical stems is a free no-op; ``--force``
    regenerates it.

    ``--visibility`` restricts the batch to one ``visibility_status`` bucket
    reported by ``stems audit --by-visibility`` (``none`` = unset).

    Batch mode reads song IDs (or hash prefixes) from stdin:

        sow-admin audio list --format ids | sow-admin audio stems backfill --stdin --yes
        sow-admin audio stems audit --format ids | sow-admin audio stems backfill --stdin --yes
    """
    if visibility is not None:
        _validate_choice(visibility, VISIBILITY_FILTER_VALUES, "--visibility")
    if hash_prefix and visibility is not None:
        console.print("[red]--visibility cannot be combined with a hash prefix.[/red]")
        raise typer.Exit(1)
    if stdin and hash_prefix:
        console.print("[red]--stdin cannot be combined with a hash prefix.[/red]")
        raise typer.Exit(1)
    if stdin and songsets_only:
        console.print("[red]--songsets-only cannot be combined with --stdin.[/red]")
        raise typer.Exit(1)
    config, db_client, r2_client = _load_stem_settings(config_path)
    try:
        if hash_prefix:
            recording = db_client.get_recording_by_hash(hash_prefix)
            if recording is None:
                console.print(f"[red]No recording with hash prefix {hash_prefix}.[/red]")
                raise typer.Exit(1)
            if not r2_client.file_exists(f"{hash_prefix}/audio.mp3"):
                console.print(
                    f"[red]{hash_prefix}: no audio.mp3 in R2; upload the audio "
                    "before backfilling stems.[/red]"
                )
                raise typer.Exit(1)
            missing = [
                stem
                for stem in STEM_KINDS
                if not _stem_present(hash_prefix, stem, r2_client.file_exists)
            ]
            if not missing:
                if not force:
                    console.print(
                        f"[green]Nothing to backfill: {hash_prefix} already has "
                        "instrumental and vocal stems.[/green]"
                    )
                    return
                missing = list(STEM_KINDS)
            targets: List[Tuple[Recording, List[str]]] = [(recording, missing)]
        elif stdin:
            selected = _resolve_stdin_recordings(db_client, console)
            if selected is None:
                return
            if visibility is not None:
                selected = [
                    recording
                    for recording in selected
                    if (recording.visibility_status or "none") == visibility
                ]
            targets = _missing_stems(selected, r2_client.file_exists, STEM_KINDS, limit)
        else:
            recordings = (
                db_client.list_recordings_in_songsets() if songsets_only
                else db_client.list_recordings()
            )
            if visibility is not None:
                recordings = [
                    recording
                    for recording in recordings
                    if (recording.visibility_status or "none") == visibility
                ]
            targets = _missing_stems(recordings, r2_client.file_exists, STEM_KINDS, limit)
    finally:
        db_client.close()

    if not targets:
        if stdin:
            console.print(
                "[green]Nothing to backfill: the supplied recordings already have "
                "instrumental and vocal stems, or have no audio.mp3 in R2.[/green]"
            )
        else:
            console.print(
                "[green]Nothing to backfill: every recording with audio.mp3 has "
                "instrumental and vocal stems.[/green]"
            )
        return

    if len(targets) > 1 and not yes:
        if not typer.confirm(
            f"Submit {len(targets)} paid stem-separation job(s)?", default=False
        ):
            console.print("[yellow]Aborted. Pass --limit or --yes to submit.[/yellow]")
            raise typer.Exit(1)

    try:
        client = AnalysisClient(config.analysis_url, timeout=300)
    except ValueError as e:
        console.print(f"[red]Analysis service not configured: {e}[/red]")
        raise typer.Exit(1)

    submitted: List[Tuple[Recording, List[str], str]] = []
    submission_failures: List[str] = []
    for recording, missing in targets:
        try:
            backed_up = _backup_existing_stems(recording, config.r2_bucket, r2_client)
        except Exception as e:
            console.print(
                f"  [red]{recording.hash_prefix}: could not back up existing stems: {e}[/red]"
            )
            submission_failures.append(recording.hash_prefix)
            continue
        if backed_up:
            console.print(
                f"  [dim]{recording.hash_prefix}: backed up {len(backed_up)} existing "
                f"stem file(s) to s3://{config.r2_bucket}/"
                f"{recording.hash_prefix}/stems/backup/[/dim]"
            )
        try:
            job = client.submit_stem_separation(
                f"s3://{config.r2_bucket}/{recording.hash_prefix}/audio.mp3",
                recording.content_hash,
                force=force,
            )
        except AnalysisServiceError as e:
            console.print(f"  [red]{recording.hash_prefix}: submit failed: {e}[/red]")
            submission_failures.append(recording.hash_prefix)
            continue
        submitted.append((recording, missing, job.job_id))
        console.print(
            f"  [cyan]{recording.hash_prefix}: stem-separation job {job.job_id} "
            f"(missing: {', '.join(missing)})[/cyan]"
        )

    if not submitted:
        console.print(
            f"[red]No stem-separation jobs were submitted "
            f"({len(submission_failures)} submission(s) failed).[/red]"
        )
        raise typer.Exit(1)

    if no_wait:
        console.print(f"Job IDs: {', '.join(job_id for _, _, job_id in submitted)}")
        console.print("Not waiting (--no-wait). Poll with 'sow-admin audio status <job_id>'.")
        console.print("Recording rows are not updated in --no-wait mode.")
        if submission_failures:
            console.print(
                f"[red]{len(submission_failures)} of {len(targets)} submissions failed: "
                f"{', '.join(submission_failures)}[/red]"
            )
            raise typer.Exit(1)
        return

    console.print("Waiting for stem separation to complete...")
    completion_failures = 0
    persisted: List[Tuple[Recording, AnalysisResult]] = []
    for recording, missing, job_id in submitted:
        try:
            result = client.wait_for_completion(
                job_id, poll_interval=5.0, timeout=STEM_JOB_WAIT_TIMEOUT_SECONDS
            )
        except AnalysisServiceError as e:
            console.print(f"  [red]{recording.hash_prefix}: {e}[/red]")
            completion_failures += 1
            continue
        if result.status != "completed":
            console.print(
                f"  [red]{recording.hash_prefix}: {result.status} "
                f"{result.error_message or ''}[/red]"
            )
            completion_failures += 1
            continue
        stem_result = result.result if isinstance(result.result, AnalysisResult) else None
        if stem_result is None:
            console.print(
                f"  [red]{recording.hash_prefix}: job completed without an analysis "
                "result; recording row not updated. "
                "Verify with 'sow-admin audio stems audit'.[/red]"
            )
            completion_failures += 1
            continue
        retryable = _retryable_stems(stem_result, recording.hash_prefix, missing)
        if retryable and not force:
            legacy_urls = [
                url
                for url in (
                    stem_result.instrumental_url,
                    stem_result.vocals_url,
                    stem_result.vocals_dry_url,
                )
                if _is_legacy_stem_url(url)
            ]
            console.print(
                f"  [yellow]{recording.hash_prefix}: cached legacy stem "
                f"{', '.join(legacy_urls)}; resubmitting with force=True[/yellow]"
            )
            try:
                retry_job = client.submit_stem_separation(
                    f"s3://{config.r2_bucket}/{recording.hash_prefix}/audio.mp3",
                    recording.content_hash,
                    force=True,
                )
                retry_info = client.wait_for_completion(
                    retry_job.job_id,
                    poll_interval=5.0,
                    timeout=STEM_JOB_WAIT_TIMEOUT_SECONDS,
                )
            except AnalysisServiceError as e:
                console.print(
                    f"  [red]{recording.hash_prefix}: forced re-separation failed: "
                    f"{e}; recording row not updated.[/red]"
                )
                completion_failures += 1
                continue
            retry_result = (
                retry_info.result if isinstance(retry_info.result, AnalysisResult) else None
            )
            if retry_info.status != "completed" or retry_result is None:
                console.print(
                    f"  [red]{recording.hash_prefix}: forced re-separation "
                    f"{retry_info.status}; recording row not updated.[/red]"
                )
                completion_failures += 1
                continue
            stem_result = retry_result
        unsatisfied = _unsatisfied_stems(
            stem_result, recording.hash_prefix, missing, r2_client.file_exists
        )
        if unsatisfied:
            console.print(
                f"  [red]{recording.hash_prefix}: job completed without "
                f"{', '.join(unsatisfied)} in s3://{config.r2_bucket}; "
                "recording row not updated.[/red]"
            )
            completion_failures += 1
            continue
        console.print(f"  [green]{recording.hash_prefix}: stems ready[/green]")
        persisted.append((recording, stem_result))

    if persisted:
        writer = get_db_client(config)
        try:
            for recording, stem_result in persisted:
                try:
                    writer.update_recording_stem_urls(
                        hash_prefix=recording.hash_prefix,
                        r2_stems_url=(
                            f"s3://{config.r2_bucket}/{recording.hash_prefix}/stems/"
                        ),
                        r2_vocals_url=_canonical_result_url(
                            stem_result.vocals_url,
                            recording.hash_prefix,
                            config.r2_bucket,
                            "vocals.flac",
                        ),
                        r2_vocals_dry_url=_canonical_result_url(
                            stem_result.vocals_dry_url,
                            recording.hash_prefix,
                            config.r2_bucket,
                            "vocals_dry.flac",
                        ),
                        r2_instrumental_url=_canonical_result_url(
                            stem_result.instrumental_url,
                            recording.hash_prefix,
                            config.r2_bucket,
                            "instrumental.flac",
                        ),
                    )
                except Exception as e:
                    completion_failures += 1
                    console.print(
                        f"  [red]{recording.hash_prefix}: stem URLs not recorded: {e}. "
                        "Run 'sow-admin db init' if the schema predates the stem URL columns.[/red]"
                    )
        finally:
            writer.close()

    failed = len(submission_failures) + completion_failures
    console.print(f"\nDone: {len(submitted) - completion_failures} succeeded, {failed} failed")
    if failed:
        raise typer.Exit(1)


@stems_app.command("sync-urls")
def stems_sync_urls(
    stdin: bool = typer.Option(
        False, "--stdin", help="Read song IDs (or hash prefixes) from stdin, one per line"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report resolved URLs without writing"),
    limit: Optional[int] = typer.Option(None, "--limit", "-l", help="Maximum recordings to scan"),
    visibility: Optional[str] = typer.Option(
        None,
        "--visibility",
        help="Only recordings with this visibility status (published|review|hold|none)",
    ),
    songsets_only: bool = typer.Option(
        False, "--songsets-only", help="Only recordings whose song appears in a songset"
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config file"),
) -> None:
    """Fill stem URL columns from stem files already in R2 (no GPU jobs).

    Free: only R2 HEAD requests. Fills the instrumental, vocals, and
    dry-vocals columns from the same HEAD pass, accepting canonical or legacy
    filenames (``instrumental_clean.flac``, ``vocals_reverb.flac``,
    ``vocals_clean.flac``), matching the analysis service's cache lookup. Only
    NULL columns are filled; a value already present in the row is never
    rewritten. Recordings with no separation FLAC are reported and left
    untouched (full-tier Demucs ``.wav`` sets are not covered; their
    ``r2_stems_url`` comes from the analyze writeback).

        sow-admin audio stems sync-urls --dry-run
        sow-admin audio stems sync-urls --songsets-only
        sow-admin audio list --format ids | sow-admin audio stems sync-urls --stdin
    """
    if visibility is not None:
        _validate_choice(visibility, VISIBILITY_FILTER_VALUES, "--visibility")
    if stdin and songsets_only:
        console.print("[red]--songsets-only cannot be combined with --stdin.[/red]")
        raise typer.Exit(1)
    config, db_client, r2_client = _load_stem_settings(config_path)
    try:
        if stdin:
            recordings = _resolve_stdin_recordings(db_client, console)
            if recordings is None:
                return
        else:
            recordings = (
                db_client.list_recordings_in_songsets() if songsets_only
                else db_client.list_recordings()
            )
        if visibility is not None:
            recordings = [
                recording
                for recording in recordings
                if (recording.visibility_status or "none") == visibility
            ]
        if limit is not None:
            recordings = recordings[:limit]
    finally:
        db_client.close()

    resolved: List[Tuple[Recording, str, Optional[str], Optional[str], Optional[str]]] = []
    without_stems = 0
    unchanged = 0
    for recording in recordings:
        stems_url, instrumental, vocals, vocals_dry = _resolve_stem_urls(
            recording.hash_prefix, config.r2_bucket, r2_client.file_exists
        )
        if stems_url is None:
            without_stems += 1
            continue
        current = (
            recording.r2_stems_url,
            recording.r2_instrumental_url,
            recording.r2_vocals_url,
            recording.r2_vocals_dry_url,
        )
        merged = (
            current[0] or stems_url,
            current[1] or instrumental,
            current[2] or vocals,
            current[3] or vocals_dry,
        )
        if merged == current:
            unchanged += 1
            continue
        resolved.append((recording, *merged))

    if not resolved:
        console.print(
            f"[green]Nothing to sync: {unchanged} already recorded, "
            f"{without_stems} without stem files.[/green]"
        )
        return

    if dry_run:
        table = Table(title=f"Stem URLs to record ({len(resolved)})")
        table.add_column("Hash")
        table.add_column("Instrumental")
        table.add_column("Vocals")
        table.add_column("Vocals dry")
        for recording, _stems_url, instrumental, vocals, vocals_dry in resolved:
            table.add_row(
                recording.hash_prefix, instrumental or "-", vocals or "-", vocals_dry or "-"
            )
        console.print(table)
        console.print(
            f"[dim]{unchanged} already recorded, {without_stems} without stem files.[/dim]"
        )
        return

    writer = get_db_client(config)
    try:
        for recording, stems_url, instrumental, vocals, vocals_dry in resolved:
            writer.update_recording_stem_urls(
                hash_prefix=recording.hash_prefix,
                r2_stems_url=stems_url,
                r2_vocals_url=vocals,
                r2_vocals_dry_url=vocals_dry,
                r2_instrumental_url=instrumental,
            )
    finally:
        writer.close()
    console.print(
        f"[green]Recorded stem URLs for {len(resolved)} recording(s).[/green] "
        f"[dim]{unchanged} already recorded, {without_stems} without stem files.[/dim]"
    )
