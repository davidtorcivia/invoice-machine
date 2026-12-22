"""Backup-related service operations."""

import gzip
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from invoice_machine.config import get_settings
from invoice_machine.utils import refuse_disallowed_url, utc_now

logger = logging.getLogger(__name__)

# Keep at most this many pre-restore safety copies (they are never age-pruned
# by retention since they are the most important recovery artifact).
_MAX_PRE_RESTORE_BACKUPS = 10

# Embedded timestamp like 20260115_120000 in backup filenames.
_BACKUP_TS_RE = re.compile(r"(\d{8}_\d{6})")

# Layout inside a tar backup.
DB_MEMBER = "invoice_machine.db"
LOGO_PREFIX = "logos"

# Filename patterns covering both the tar archives written now and the bare
# database files written by earlier releases, under both product names.
BACKUP_GLOBS = (
    "invoice_machine_backup_*.tar*",
    "invoice_machine_backup_*.db*",
    "invoicely_backup_*.tar*",
    "invoicely_backup_*.db*",
)

# The automatic safety copies taken before a restore.
PRE_RESTORE_GLOB = "pre_restore_*.db"

DEFAULT_S3_PREFIX = "invoice-machine-backups"
_S3_BACKUP_NAMES = ("invoice_machine_backup_", "invoicely_backup_")


def _is_tar_backup(path: Path) -> bool:
    """Whether a backup is the archive format rather than a bare database."""
    return path.name.endswith((".tar", ".tar.gz"))


def _extract_member(archive: tarfile.TarFile, member: tarfile.TarInfo, destination: Path) -> None:
    """Write one regular file from a tar to an exact path.

    Members are streamed by hand rather than via ``extract``/``extractall``:
    that keeps a crafted archive from writing outside the destination through
    absolute paths, ``..`` segments, symlinks or hard links, without depending
    on the extraction filters added in Python 3.12.
    """
    if not member.isfile():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = archive.extractfile(member)
    if source is None:
        return
    with source, open(destination, "wb") as target:
        shutil.copyfileobj(source, target)


def _parse_backup_timestamp(filename: str) -> datetime | None:
    """Parse the embedded YYYYMMDD_HHMMSS timestamp from a backup filename."""
    match = _BACKUP_TS_RE.search(filename)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _snapshot_database(db_path: Path, dest_path: Path) -> None:
    """Write a transactionally-consistent copy of the SQLite DB to dest_path.

    Uses the SQLite online backup API, which is safe under WAL and concurrent
    writers (a plain file copy can capture a torn page or miss the -wal file).
    """
    src = sqlite3.connect(str(db_path))
    try:
        dst = sqlite3.connect(str(dest_path))
        try:
            with dst:
                src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


class BackupService:
    """Service for creating and managing backups."""

    def __init__(
        self,
        backup_dir: Path | None = None,
        retention_days: int = 30,
        s3_config: dict | None = None,
    ):
        if backup_dir is None:
            backup_dir = get_settings().data_dir / "backups"
        self.backup_dir = backup_dir
        self.retention_days = retention_days
        self.s3_config = s3_config
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def create_backup(self, compress: bool = True) -> dict:
        """Create a backup of the database and uploaded logos.

        Produces a tar archive holding the database snapshot alongside the
        ``logos/`` directory. Logos are the only user-supplied files the app
        cannot regenerate; PDFs are deliberately excluded because they are
        rebuilt on demand from the database.
        """
        settings = get_settings()
        timestamp = utc_now()
        timestamp_str = timestamp.strftime("%Y%m%d_%H%M%S")

        db_path = settings.data_dir / "invoice_machine.db"
        if not db_path.exists():
            raise FileNotFoundError(f"Database not found at {db_path}")

        suffix = ".tar.gz" if compress else ".tar"
        backup_filename = f"invoice_machine_backup_{timestamp_str}{suffix}"
        backup_path = self.backup_dir / backup_filename

        # Snapshot first (safe under WAL and concurrent writers), then archive.
        snapshot_fd, snapshot_name = tempfile.mkstemp(suffix=".db", dir=self.backup_dir)
        os.close(snapshot_fd)
        snapshot_path = Path(snapshot_name)
        try:
            _snapshot_database(db_path, snapshot_path)
            with tarfile.open(backup_path, "w:gz" if compress else "w") as archive:
                archive.add(snapshot_path, arcname=DB_MEMBER)
                logo_dir = settings.logo_dir
                if logo_dir.is_dir():
                    for logo in sorted(logo_dir.iterdir()):
                        if logo.is_file():
                            archive.add(logo, arcname=f"{LOGO_PREFIX}/{logo.name}")
        finally:
            snapshot_path.unlink(missing_ok=True)

        result = {
            "filename": backup_filename,
            "path": str(backup_path),
            "size_bytes": backup_path.stat().st_size,
            "timestamp": timestamp.isoformat(),
            "compressed": compress,
            "uploaded_to_s3": False,
        }

        if self.s3_config and self.s3_config.get("enabled"):
            try:
                self._upload_to_s3(backup_path, backup_filename)
                result["uploaded_to_s3"] = True
            except Exception as exc:
                result["s3_error"] = str(exc)

        return result

    def _s3_client(self):
        """Build a boto3 client after refusing loopback/metadata endpoints."""
        if not self.s3_config:
            raise ValueError("S3 configuration not provided")
        endpoint = self.s3_config.get("endpoint_url")
        if endpoint:
            refuse_disallowed_url(endpoint, kind="S3 endpoint")
        return boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=self.s3_config.get("access_key_id"),
            aws_secret_access_key=self.s3_config.get("secret_access_key"),
            region_name=self.s3_config.get("region", "auto"),
            config=Config(signature_version="s3v4"),
        )

    def _s3_prefix(self) -> str:
        """The configured key prefix. Blank means the default: a stored null would
        otherwise become a literal "None/" folder."""
        return (self.s3_config or {}).get("prefix") or DEFAULT_S3_PREFIX

    def _s3_backups(self, s3_client) -> Iterator[tuple[str, dict]]:
        """Yield (filename, object) for each backup this app wrote under its prefix.

        Cleanup deletes what this yields, so it must never match anything else: a
        bare prefix also matches "<prefix>-staging/..." and whatever else shares the
        bucket. The prefix is used exactly as stored, since a trailing slash in it is
        part of the existing keys.
        """
        folder = f"{self._s3_prefix()}/"
        pages = s3_client.get_paginator("list_objects_v2").paginate(
            Bucket=(self.s3_config or {}).get("bucket"), Prefix=folder
        )
        for page in pages:
            for obj in page.get("Contents", []):
                filename = obj["Key"].removeprefix(folder)
                if "/" not in filename and filename.startswith(_S3_BACKUP_NAMES):
                    yield filename, obj

    def _upload_to_s3(self, local_path: Path, filename: str):
        """Upload a backup to S3-compatible storage."""
        if not self.s3_config:
            raise ValueError("S3 configuration not provided")
        s3_client = self._s3_client()
        bucket = self.s3_config.get("bucket")
        s3_client.upload_file(str(local_path), bucket, f"{self._s3_prefix()}/{filename}")

    def list_backups(self) -> list[dict]:
        """List all local backups sorted newest first, pre-restore copies included."""
        backups = []
        seen: set[str] = set()
        # Added here and not to BACKUP_GLOBS, which cleanup prunes by age.
        for pattern in (*BACKUP_GLOBS, PRE_RESTORE_GLOB):
            for path in self.backup_dir.glob(pattern):
                if path.name in seen:
                    continue
                seen.add(path.name)
                stat = path.stat()
                # Prefer the timestamp embedded in the filename; fall back to mtime.
                created = _parse_backup_timestamp(path.name) or datetime.fromtimestamp(
                    stat.st_mtime, tz=UTC
                )
                backups.append(
                    {
                        "filename": path.name,
                        "path": str(path),
                        "size_bytes": stat.st_size,
                        "created_at": created.isoformat(),
                        "compressed": path.suffix == ".gz",
                        "pre_restore": pattern == PRE_RESTORE_GLOB,
                    }
                )

        backups.sort(key=lambda backup: backup["created_at"], reverse=True)
        return backups

    def newest_backup_at(self) -> datetime | None:
        """When the latest local backup was taken, ignoring pre-restore copies."""
        for backup in self.list_backups():
            if not backup["pre_restore"]:
                return datetime.fromisoformat(backup["created_at"])
        return None

    def cleanup_old_backups(self) -> int:
        """Delete local and optional S3 backups older than retention_days.

        Age is taken from the timestamp embedded in the filename (not mtime,
        which a copy/rsync/restore would reset). Pre-restore safety copies are
        capped by count rather than age.
        """
        cutoff = utc_now() - timedelta(days=self.retention_days)
        deleted = 0
        pruned: set[str] = set()

        for pattern in BACKUP_GLOBS:
            for path in self.backup_dir.glob(pattern):
                if path.name in pruned:
                    continue
                created = _parse_backup_timestamp(path.name) or datetime.fromtimestamp(
                    path.stat().st_mtime, tz=UTC
                )
                if created < cutoff:
                    pruned.add(path.name)
                    path.unlink()
                    deleted += 1

        deleted += self._cleanup_pre_restore_backups()

        if self.s3_config and self.s3_config.get("enabled"):
            try:
                deleted += self._cleanup_s3_backups(cutoff)
            except Exception:
                logger.warning("S3 backup cleanup failed", exc_info=True)

        return deleted

    def _cleanup_pre_restore_backups(self) -> int:
        """Keep only the most recent _MAX_PRE_RESTORE_BACKUPS pre-restore copies."""
        pre_restore = sorted(
            self.backup_dir.glob(PRE_RESTORE_GLOB),
            key=lambda p: (
                _parse_backup_timestamp(p.name) or datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)
            ),
            reverse=True,
        )
        deleted = 0
        for path in pre_restore[_MAX_PRE_RESTORE_BACKUPS:]:
            path.unlink(missing_ok=True)
            deleted += 1
        return deleted

    def _cleanup_s3_backups(self, cutoff: datetime) -> int:
        """Delete old backups from S3-compatible storage."""
        if not self.s3_config:
            return 0

        s3_client = self._s3_client()
        bucket = self.s3_config.get("bucket")

        deleted = 0
        # Listed in full first: deleting while paging can skip entries.
        for _, obj in list(self._s3_backups(s3_client)):
            # boto3 returns a tz-aware LastModified and cutoff (from utc_now()) is
            # also tz-aware; stripping either tzinfo makes the comparison a TypeError.
            if obj["LastModified"] < cutoff:
                s3_client.delete_object(Bucket=bucket, Key=obj["Key"])
                deleted += 1

        return deleted

    def _materialize_database(self, backup_path: Path, destination: Path) -> None:
        """Write the database from a backup to ``destination``.

        Handles all three formats this app has produced: the tar archive written
        now, and the bare .db / .db.gz files written before logos were included.
        """
        if _is_tar_backup(backup_path):
            with tarfile.open(backup_path, "r:*") as archive:
                member = next(
                    (m for m in archive.getmembers() if Path(m.name).name == DB_MEMBER), None
                )
                if member is None:
                    raise ValueError("Backup archive contains no database")
                _extract_member(archive, member, destination)
        elif backup_path.suffix == ".gz":
            with gzip.open(backup_path, "rb") as src, open(destination, "wb") as dst:
                shutil.copyfileobj(src, dst)
        else:
            shutil.copy2(backup_path, destination)

    def _restore_logos(self, backup_path: Path) -> int:
        """Restore uploaded logos from a tar backup. Returns how many were written.

        Files already present are overwritten, but nothing is deleted: an extra
        logo left behind is a harmless orphan, whereas removing files the archive
        happens not to contain would destroy data the backup never claimed to
        replace.
        """
        if not _is_tar_backup(backup_path):
            return 0

        logo_dir = get_settings().logo_dir
        logo_dir.mkdir(parents=True, exist_ok=True)
        restored = 0
        with tarfile.open(backup_path, "r:*") as archive:
            for member in archive.getmembers():
                parts = Path(member.name).parts
                if len(parts) != 2 or parts[0] != LOGO_PREFIX or not member.isfile():
                    continue
                # parts[1] is used as a bare filename, so the destination cannot
                # escape logo_dir even for a hand-crafted archive.
                _extract_member(archive, member, logo_dir / Path(parts[1]).name)
                restored += 1
        return restored

    def validate_backup(self, backup_path: Path) -> bool:
        """Validate that a backup contains a readable SQLite database."""
        if backup_path.suffix == ".db":
            test_path, tmp_path = backup_path, None
        else:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".db") as tmp:
                tmp_path = Path(tmp.name)
            try:
                self._materialize_database(backup_path, tmp_path)
                test_path = tmp_path
            except ValueError:
                tmp_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                raise ValueError(f"Failed to read backup: {exc}")

        try:
            conn = sqlite3.connect(test_path)
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {row[0] for row in cursor.fetchall()}
            conn.close()

            required_tables = {"users", "business_profile", "clients", "invoices", "invoice_items"}
            missing = required_tables - tables
            if missing:
                raise ValueError(f"Backup is missing required tables: {missing}")
            return True
        except sqlite3.Error as exc:
            raise ValueError(f"Invalid SQLite database: {exc}")
        finally:
            if tmp_path:
                tmp_path.unlink(missing_ok=True)

    def _validate_backup_filename(self, filename: str) -> Path:
        """Validate a backup filename and keep access inside the backup directory."""
        if "/" in filename or "\\" in filename:
            raise ValueError("Invalid backup filename: path separators not allowed")
        if ".." in filename:
            raise ValueError("Invalid backup filename: parent directory reference not allowed")

        backup_path = self.backup_dir / filename
        try:
            backup_path.resolve().relative_to(self.backup_dir.resolve())
        except (OSError, ValueError) as exc:
            raise ValueError(f"Invalid backup filename: {exc}")

        return backup_path

    def get_backup_path(self, backup_filename: str, must_exist: bool = True) -> Path:
        """Return a validated backup path, optionally requiring it to exist."""
        backup_path = self._validate_backup_filename(backup_filename)
        if must_exist and not backup_path.exists():
            raise FileNotFoundError(f"Backup not found: {backup_filename}")
        return backup_path

    def restore_backup(self, backup_filename: str, validate: bool = True) -> dict:
        """Restore the database from a backup using atomic replacement."""
        settings = get_settings()
        backup_path = self.get_backup_path(backup_filename)
        if validate:
            self.validate_backup(backup_path)

        db_path = settings.data_dir / "invoice_machine.db"
        pre_restore_filename = None
        tmp_path = db_path.with_name(
            f"{db_path.name}.restore-{utc_now().strftime('%Y%m%d%H%M%S%f')}.tmp"
        )

        try:
            self._materialize_database(backup_path, tmp_path)

            if db_path.exists():
                pre_restore_filename = f"pre_restore_{utc_now().strftime('%Y%m%d_%H%M%S')}.db"
                # The online backup API rather than a raw copy: the restore
                # endpoint proceeds after its drain timeout, so a connection
                # (or a scheduler job) may still hold uncheckpointed WAL.
                pre_restore_path = self.backup_dir / pre_restore_filename
                try:
                    _snapshot_database(db_path, pre_restore_path)
                except sqlite3.DatabaseError:
                    # A corrupt live file is a reason to restore; keep it as-is.
                    logger.warning("Live database is not readable; keeping a raw copy")
                    pre_restore_path.unlink(missing_ok=True)
                    shutil.copy2(db_path, pre_restore_path)

            os.replace(tmp_path, db_path)

            # Remove stale WAL/SHM sidecars so the restored DB isn't read with
            # leftover write-ahead log data from the previous database.
            for sidecar in (
                db_path.with_name(db_path.name + "-wal"),
                db_path.with_name(db_path.name + "-shm"),
            ):
                sidecar.unlink(missing_ok=True)
        finally:
            tmp_path.unlink(missing_ok=True)

        # Logos only after the database is in place: if the swap fails there is
        # nothing to point at them, and the originals are still where they were.
        # Past the swap nothing may raise: the caller must still reach
        # keep_live_credentials for the database that is now live.
        try:
            logos_restored = self._restore_logos(backup_path)
        except (OSError, tarfile.TarError):
            logger.error("Database restored but its logos were not", exc_info=True)
            logos_restored = 0
        try:
            self._cleanup_pre_restore_backups()
        except OSError:
            logger.warning("Could not prune old pre-restore backups", exc_info=True)

        return {
            "restored_from": backup_filename,
            "pre_restore_backup": pre_restore_filename,
            "logos_restored": logos_restored,
            "timestamp": utc_now().isoformat(),
            "message": "Database restored. Every session was ended, so sign in again."
            + (
                f" The previous data was kept as {pre_restore_filename}."
                if pre_restore_filename
                else ""
            ),
        }

    def keep_live_credentials(self, pre_restore_filename: str | None) -> None:
        """After a restore, reinstate the pre-restore login and API keys and end every session.

        A backup carries the password hash, sessions and API keys of its day, so
        restoring one would revive a changed password, a stolen session or a
        revoked key. Runs after the schema upgrade, and best effort after a failed
        one. Without a readable pre-restore copy the restored keys are dropped.
        Cached PDFs are marked stale because the pdfs/ directory is not restored.
        """
        db_path = get_settings().data_dir / "invoice_machine.db"
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            live_attached = False
            if pre_restore_filename:
                try:
                    conn.execute(
                        "ATTACH DATABASE ? AS live",
                        (str(self.backup_dir / pre_restore_filename),),
                    )
                    conn.execute("SELECT 1 FROM live.users LIMIT 1")
                    live_attached = True
                except sqlite3.DatabaseError:
                    logger.warning("Pre-restore database unreadable; keeping restored credentials")

            def columns_of(schema: str, table: str) -> list[str]:
                return [row[1] for row in conn.execute(f"PRAGMA {schema}.table_info({table})")]

            # After a failed upgrade an old backup can lack any of these tables.
            with conn:
                if columns_of("main", "sessions"):
                    conn.execute("DELETE FROM main.sessions")
                if "pdf_generated_at" in columns_of("main", "invoices"):
                    conn.execute("UPDATE main.invoices SET pdf_generated_at = NULL")
                # A backup from before migration 021 keeps its keys in these
                # columns until a later upgrade turns them into api_keys rows.
                legacy = set(columns_of("main", "business_profile")) & {
                    "mcp_api_key",
                    "bot_api_key",
                }
                for column in sorted(legacy):
                    conn.execute(f"UPDATE main.business_profile SET {column} = NULL")
                for table in ("users", "api_keys"):
                    restored_columns = columns_of("main", table)
                    if not restored_columns:
                        continue
                    if not live_attached:
                        # Nothing to carry over; a restored key must not outlive the restore.
                        if table == "api_keys":
                            conn.execute("DELETE FROM main.api_keys")
                        continue
                    live_columns = set(columns_of("live", table))
                    # An old backup whose schema upgrade failed can lack newer columns.
                    columns = ", ".join(c for c in restored_columns if c in live_columns)
                    conn.execute(f"DELETE FROM main.{table}")
                    conn.execute(
                        f"INSERT INTO main.{table} ({columns}) SELECT {columns} FROM live.{table}"
                    )
        finally:
            conn.close()

    def download_from_s3(self, filename: str) -> Path:
        """Download a backup from S3-compatible storage to the local backup directory."""
        if not self.s3_config or not self.s3_config.get("enabled"):
            raise ValueError("S3 is not configured")

        local_path = self._validate_backup_filename(filename)
        s3_client = self._s3_client()

        bucket = self.s3_config.get("bucket")
        try:
            s3_client.download_file(bucket, f"{self._s3_prefix()}/{filename}", str(local_path))
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                raise FileNotFoundError(f"Backup not found in S3: {filename}") from exc
            raise
        return local_path

    def list_s3_backups(self) -> list[dict]:
        """List backups stored in S3-compatible storage."""
        if not self.s3_config or not self.s3_config.get("enabled"):
            return []

        try:
            backups = [
                {
                    "filename": filename,
                    "size_bytes": obj["Size"],
                    "created_at": obj["LastModified"].isoformat(),
                    "location": "s3",
                }
                for filename, obj in self._s3_backups(self._s3_client())
            ]
            backups.sort(key=lambda backup: backup["created_at"], reverse=True)
            return backups
        except Exception:
            # Listing is best-effort so the local backup list still renders, but a
            # misconfigured bucket must not vanish without a trace in the logs.
            logger.warning("Could not list S3 backups", exc_info=True)
            return []

    def delete_backup(self, backup_filename: str) -> bool:
        """Delete a specific local backup file."""
        backup_path = self.get_backup_path(backup_filename, must_exist=False)
        if backup_path.exists():
            backup_path.unlink()
            return True
        return False
