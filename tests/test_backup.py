"""Tests for backup service functionality."""

import gzip
import io
import json
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from invoice_machine.config import get_settings
from invoice_machine.crypto import encrypt_credential
from invoice_machine.service.backups import BackupService


def _make_sqlite_db(path: Path) -> None:
    """Create a real (minimal) SQLite database with the required tables."""
    conn = sqlite3.connect(str(path))
    try:
        for table in ("users", "business_profile", "clients", "invoices", "invoice_items"):
            conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO invoices (id) VALUES (1)")
        conn.commit()
    finally:
        conn.close()


def _backup_filename(when: datetime, compressed: bool = True) -> str:
    suffix = ".db.gz" if compressed else ".db"
    return f"invoice_machine_backup_{when.strftime('%Y%m%d_%H%M%S')}{suffix}"


class TestBackupServiceInit:
    """Tests for BackupService initialization."""

    def test_init_creates_backup_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            assert not backup_dir.exists()

            service = BackupService(backup_dir=backup_dir)

            assert backup_dir.exists()
            assert service.backup_dir == backup_dir

    def test_init_custom_retention(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir, retention_days=7)

            assert service.retention_days == 7

    def test_init_s3_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            s3_config = {
                "enabled": True,
                "bucket": "my-bucket",
                "access_key_id": "key",
            }
            service = BackupService(backup_dir=backup_dir, s3_config=s3_config)

            assert service.s3_config == s3_config


class TestCreateBackup:
    """Tests for backup creation."""

    @pytest.fixture
    def mock_db_file(self):
        """Create a mock database file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_dir.mkdir()
            db_file = data_dir / "invoice_machine.db"
            _make_sqlite_db(db_file)
            yield db_file

    def test_create_backup_compressed(self, mock_db_file):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = mock_db_file.parent

                result = service.create_backup(compress=True)

                assert result["compressed"] is True
                assert result["filename"].endswith(".tar.gz")
                assert Path(result["path"]).exists()
                assert result["size_bytes"] > 0
                assert result["uploaded_to_s3"] is False

                # The archive holds a real SQLite database.
                with tarfile.open(result["path"], "r:gz") as archive:
                    assert "invoice_machine.db" in archive.getnames()
                    assert (
                        archive.extractfile("invoice_machine.db")
                        .read()
                        .startswith(b"SQLite format 3")
                    )

    def test_create_backup_uncompressed(self, mock_db_file):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = mock_db_file.parent

                result = service.create_backup(compress=False)

                assert result["compressed"] is False
                assert result["filename"].endswith(".tar")
                assert not result["filename"].endswith(".db.gz")
                assert Path(result["path"]).exists()

                # An uncompressed archive still carries a real database.
                with tarfile.open(result["path"], "r") as archive:
                    assert (
                        archive.extractfile("invoice_machine.db")
                        .read()
                        .startswith(b"SQLite format 3")
                    )

    def test_create_backup_db_not_found(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = Path("/nonexistent")

                with pytest.raises(FileNotFoundError, match="Database not found"):
                    service.create_backup()

    def test_create_backup_with_s3_upload(self, mock_db_file):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            s3_config = {
                "enabled": True,
                "bucket": "test-bucket",
                "endpoint_url": "https://s3.example.com",
                "access_key_id": "test-key",
                "secret_access_key": "test-secret",
            }
            service = BackupService(backup_dir=backup_dir, s3_config=s3_config)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = mock_db_file.parent

                with patch.object(service, "_upload_to_s3") as mock_upload:
                    result = service.create_backup()

                    assert result["uploaded_to_s3"] is True
                    mock_upload.assert_called_once()

    def test_create_backup_s3_upload_failure(self, mock_db_file):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            s3_config = {"enabled": True, "bucket": "test-bucket"}
            service = BackupService(backup_dir=backup_dir, s3_config=s3_config)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = mock_db_file.parent

                with patch.object(service, "_upload_to_s3", side_effect=Exception("S3 error")):
                    result = service.create_backup()

                    # Backup should still succeed locally
                    assert Path(result["path"]).exists()
                    assert result["uploaded_to_s3"] is False
                    assert "S3 error" in result["s3_error"]

    def test_create_backup_timestamp_in_filename(self, mock_db_file):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = mock_db_file.parent

                result = service.create_backup()

                assert "invoice_machine_backup_" in result["filename"]
                import re

                pattern = r"invoice_machine_backup_\d{8}_\d{6}$"
                assert re.match(
                    pattern, result["filename"].replace(".tar.gz", "").replace(".tar", "")
                )


class TestListBackups:
    """Tests for backup listing."""

    def test_list_backups_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            result = service.list_backups()

            assert result == []

    def test_list_backups_multiple(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            old_backup = backup_dir / "invoice_machine_backup_20250101_120000.db.gz"
            old_backup.write_bytes(b"old backup")

            new_backup = backup_dir / "invoice_machine_backup_20250115_120000.db.gz"
            new_backup.write_bytes(b"new backup content")

            uncompressed = backup_dir / "invoice_machine_backup_20250110_120000.db"
            uncompressed.write_bytes(b"uncompressed")

            service = BackupService(backup_dir=backup_dir)
            result = service.list_backups()

            assert len(result) == 3
            filenames = [b["filename"] for b in result]
            assert "invoice_machine_backup_20250101_120000.db.gz" in filenames
            assert "invoice_machine_backup_20250115_120000.db.gz" in filenames
            assert "invoice_machine_backup_20250110_120000.db" in filenames

    def test_list_backups_includes_metadata(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            backup_file = backup_dir / "invoice_machine_backup_20250115_120000.db.gz"
            backup_file.write_bytes(b"test content here")

            service = BackupService(backup_dir=backup_dir)
            result = service.list_backups()

            assert len(result) == 1
            backup = result[0]
            assert backup["filename"] == "invoice_machine_backup_20250115_120000.db.gz"
            assert backup["size_bytes"] == len(b"test content here")
            assert backup["compressed"] is True
            assert "created_at" in backup

    def test_list_backups_ignores_other_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            (backup_dir / "invoice_machine_backup_20250115_120000.db.gz").write_bytes(b"backup")
            (backup_dir / "random_file.txt").write_bytes(b"text")
            (backup_dir / "other_backup.db").write_bytes(b"other")

            service = BackupService(backup_dir=backup_dir)
            result = service.list_backups()

            assert len(result) == 1
            assert result[0]["filename"] == "invoice_machine_backup_20250115_120000.db.gz"


class TestS3Upload:
    """Tests for S3 upload functionality."""

    def test_upload_to_s3_no_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            service = BackupService(backup_dir=backup_dir)

            with pytest.raises(ValueError, match="configuration not provided"):
                service._upload_to_s3(Path("/test/file"), "test.db.gz")

    def test_upload_to_s3_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            backup_file = backup_dir / "test.db.gz"
            backup_file.write_bytes(b"backup content")

            s3_config = {
                "enabled": True,
                "bucket": "test-bucket",
                "endpoint_url": "https://s3.example.com",
                "access_key_id": "key",
                "secret_access_key": "secret",
                "region": "us-east-1",
                "prefix": "backups",
            }
            service = BackupService(backup_dir=backup_dir, s3_config=s3_config)

            with patch("invoice_machine.service.backups.boto3.client") as mock_boto:
                mock_client = MagicMock()
                mock_boto.return_value = mock_client

                service._upload_to_s3(backup_file, "test.db.gz")

                mock_client.upload_file.assert_called_once()
                call_args = mock_client.upload_file.call_args
                assert call_args[0][0] == str(backup_file)  # local path
                assert call_args[0][1] == "test-bucket"  # bucket
                assert call_args[0][2] == "backups/test.db.gz"  # key

    def test_upload_to_s3_default_prefix(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            backup_file = backup_dir / "test.db.gz"
            backup_file.write_bytes(b"backup content")

            s3_config = {
                "enabled": True,
                "bucket": "test-bucket",
                "access_key_id": "key",
                "secret_access_key": "secret",
            }
            service = BackupService(backup_dir=backup_dir, s3_config=s3_config)

            with patch("invoice_machine.service.backups.boto3.client") as mock_boto:
                mock_client = MagicMock()
                mock_boto.return_value = mock_client

                service._upload_to_s3(backup_file, "test.db.gz")

                call_args = mock_client.upload_file.call_args
                assert call_args[0][2] == "invoice-machine-backups/test.db.gz"


class TestS3Listing:
    """What the bucket listing returns is what cleanup may delete."""

    def _service(self, tmp_path, objects, prefix="backups"):
        client = MagicMock()

        def paginate(**query):
            matching = [o for o in objects if o["Key"].startswith(query["Prefix"])]
            # Two per page, so anything reading one page misses the rest.
            for start in range(0, len(matching), 2):
                yield {"Contents": matching[start : start + 2]}

        client.get_paginator.return_value.paginate.side_effect = paginate
        service = BackupService(
            backup_dir=tmp_path,
            retention_days=30,
            s3_config={"enabled": True, "bucket": "b", "prefix": prefix},
        )
        service._s3_client = lambda: client
        return service, client

    def _object(self, key, days_old=90):
        return {"Key": key, "Size": 1, "LastModified": datetime.now(UTC) - timedelta(days=days_old)}

    def test_cleanup_deletes_only_this_apps_backups_across_every_page(self, tmp_path):
        ours = [f"backups/invoice_machine_backup_{n}.tar.gz" for n in range(5)]
        others = [
            "backups/photos.zip",
            "backups/2019/invoice_machine_backup_x.tar.gz",
            "backups-staging/invoice_machine_backup_1.tar.gz",
        ]
        recent = self._object("backups/invoice_machine_backup_new.tar.gz", days_old=1)
        service, client = self._service(
            tmp_path, [*(self._object(key) for key in [*ours, *others]), recent]
        )

        assert service._cleanup_s3_backups(datetime.now(UTC) - timedelta(days=30)) == 5
        assert [call.kwargs["Key"] for call in client.delete_object.call_args_list] == ours

    def test_listing_ignores_a_neighbouring_prefix(self, tmp_path):
        service, _ = self._service(
            tmp_path,
            [
                self._object("backups/invoice_machine_backup_1.tar.gz"),
                self._object("backups-staging/invoice_machine_backup_2.tar.gz"),
            ],
        )
        assert [b["filename"] for b in service.list_s3_backups()] == [
            "invoice_machine_backup_1.tar.gz"
        ]

    def test_a_null_prefix_means_the_default(self, tmp_path):
        """A cleared field is stored as null and used to become a "None/" folder."""
        service, client = self._service(tmp_path, [], prefix=None)
        service._upload_to_s3(tmp_path / "x", "x.tar.gz")
        assert client.upload_file.call_args[0][2] == "invoice-machine-backups/x.tar.gz"

    def test_a_missing_object_is_file_not_found(self, tmp_path):
        from botocore.exceptions import ClientError

        service, client = self._service(tmp_path, [])
        client.download_file.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        with pytest.raises(FileNotFoundError):
            service.download_from_s3("invoice_machine_backup_1.tar.gz")


class TestPreRestoreCopies:
    def test_they_are_listed_but_do_not_count_as_a_backup(self, tmp_path):
        """The only way back from a wrong restore must be visible."""
        now = datetime.now(UTC)
        (tmp_path / f"pre_restore_{now:%Y%m%d_%H%M%S}.db").write_bytes(b"x")
        service = BackupService(backup_dir=tmp_path)

        assert [b["pre_restore"] for b in service.list_backups()] == [True]
        assert service.newest_backup_at() is None

        (tmp_path / _backup_filename(now)).write_bytes(b"x")
        assert service.newest_backup_at() is not None


class TestRetentionCleanup:
    """Tests for backup retention cleanup."""

    def test_cleanup_old_backups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            # Retention keys on the timestamp in the filename, not mtime, so
            # names are built relative to now.
            now = datetime.now(UTC)
            old_backup = backup_dir / _backup_filename(now - timedelta(days=40))
            old_backup.write_bytes(b"old")
            new_backup = backup_dir / _backup_filename(now - timedelta(days=1))
            new_backup.write_bytes(b"new")

            service = BackupService(backup_dir=backup_dir, retention_days=30)

            deleted_count = service.cleanup_old_backups()

            assert deleted_count == 1
            assert not old_backup.exists()
            assert new_backup.exists()

    def test_cleanup_preserves_recent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            now = datetime.now(UTC)
            for i in range(3):
                backup = backup_dir / _backup_filename(now - timedelta(days=i))
                backup.write_bytes(b"recent")

            service = BackupService(backup_dir=backup_dir, retention_days=30)
            deleted_count = service.cleanup_old_backups()

            assert deleted_count == 0
            backups = list(backup_dir.glob("invoice_machine_backup_*.db.gz"))
            assert len(backups) == 3

    def test_pre_restore_backups_are_capped(self):
        """Pre-restore safety copies are bounded by count, not age."""
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            now = datetime.now(UTC)
            # 14 pre-restore copies with distinct timestamps.
            for i in range(14):
                ts = (now - timedelta(minutes=i)).strftime("%Y%m%d_%H%M%S")
                (backup_dir / f"pre_restore_{ts}.db").write_bytes(b"x")

            service = BackupService(backup_dir=backup_dir, retention_days=3650)
            service.cleanup_old_backups()

            remaining = list(backup_dir.glob("pre_restore_*.db"))
            assert len(remaining) == 10


class TestRestoreBackup:
    """Tests for backup restoration."""

    def test_restore_backup_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_dir.mkdir()
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            db_file = data_dir / "invoice_machine.db"
            db_file.write_bytes(b"original database content")

            # Create backup (uncompressed for simplicity) with valid SQLite header
            backup_content = b"SQLite format 3\x00" + b"\x00" * 100
            backup_file = backup_dir / "invoice_machine_backup_20250115_120000.db"
            backup_file.write_bytes(backup_content)

            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = data_dir

                result = service.restore_backup(
                    "invoice_machine_backup_20250115_120000.db", validate=False
                )

                assert "restored_from" in result
                assert result["restored_from"] == "invoice_machine_backup_20250115_120000.db"
                assert result["pre_restore_backup"] is not None
                assert db_file.read_bytes() == backup_content

    def test_restore_compressed_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_dir.mkdir()
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            db_file = data_dir / "invoice_machine.db"
            db_file.write_bytes(b"original")

            # Create compressed backup with valid SQLite header
            backup_content = b"SQLite format 3\x00" + b"\x00" * 100
            backup_file = backup_dir / "invoice_machine_backup_20250115_120000.db.gz"
            with gzip.open(backup_file, "wb") as f:
                f.write(backup_content)

            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = data_dir

                result = service.restore_backup(
                    "invoice_machine_backup_20250115_120000.db.gz", validate=False
                )

                assert "restored_from" in result
                assert db_file.read_bytes() == backup_content

    def test_restore_backup_not_found(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            service = BackupService(backup_dir=backup_dir)

            with pytest.raises(FileNotFoundError, match="Backup not found"):
                service.restore_backup("nonexistent.db.gz")

    def test_restore_creates_pre_restore_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_dir.mkdir()
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            db_file = data_dir / "invoice_machine.db"
            original_content = b"original database"
            db_file.write_bytes(original_content)

            # Create backup with valid SQLite header
            backup_content = b"SQLite format 3\x00" + b"\x00" * 100
            backup_file = backup_dir / "invoice_machine_backup_20250115_120000.db"
            backup_file.write_bytes(backup_content)

            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = data_dir

                result = service.restore_backup(
                    "invoice_machine_backup_20250115_120000.db", validate=False
                )

                pre_restore_file = backup_dir / result["pre_restore_backup"]
                assert pre_restore_file.exists()
                assert pre_restore_file.read_bytes() == original_content

    def test_restore_backup_cleans_up_temporary_restore_file(self):
        """Temporary restore files are removed after an atomic replace."""
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_dir.mkdir()
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()

            db_file = data_dir / "invoice_machine.db"
            db_file.write_bytes(b"original database content")

            backup_content = b"SQLite format 3\x00" + b"\x00" * 100
            backup_file = backup_dir / "invoice_machine_backup_20250115_120000.db"
            backup_file.write_bytes(backup_content)

            service = BackupService(backup_dir=backup_dir)

            with patch("invoice_machine.service.backups.get_settings") as mock_settings:
                mock_settings.return_value.data_dir = data_dir

                service.restore_backup("invoice_machine_backup_20250115_120000.db", validate=False)

            assert db_file.read_bytes() == backup_content
            assert list(data_dir.glob("invoice_machine.db.restore-*.tmp")) == []


class TestS3ConfigResolution:
    """get_backup_service must degrade gracefully on unusable S3 credentials."""

    @pytest.mark.asyncio
    async def test_undecryptable_credentials_disable_s3_instead_of_500ing(
        self, db_session, business_profile
    ):
        """A legacy/plaintext credential must not break the whole backups page."""
        from invoice_machine.api.backup import get_backup_service

        business_profile.backup_s3_enabled = 1
        business_profile.backup_s3_config = json.dumps(
            {
                "endpoint_url": "https://example.com",
                "bucket": "b",
                "access_key_id": "plaintext-not-encrypted",
                "secret_access_key": "plaintext-not-encrypted",
            }
        )
        await db_session.commit()

        with patch(
            "invoice_machine.api.backup.decrypt_credential",
            side_effect=ValueError("Failed to decrypt credential"),
        ):
            service = await get_backup_service(db_session)

        assert service.s3_config is None

    @pytest.mark.asyncio
    async def test_malformed_s3_config_json_disables_s3(self, db_session, business_profile):
        """Corrupt stored JSON must not leave a half-built S3 config in play."""
        from invoice_machine.api.backup import get_backup_service

        business_profile.backup_s3_enabled = 1
        business_profile.backup_s3_config = "{not json"
        await db_session.commit()

        service = await get_backup_service(db_session)
        assert service.s3_config is None

    @pytest.mark.asyncio
    async def test_valid_credentials_enable_s3(self, db_session, business_profile):
        from invoice_machine.api.backup import get_backup_service

        business_profile.backup_s3_enabled = 1
        business_profile.backup_s3_config = json.dumps(
            {
                "bucket": "b",
                "access_key_id": encrypt_credential("AKIA-test"),
                "secret_access_key": encrypt_credential("secret-test"),
            }
        )
        await db_session.commit()

        service = await get_backup_service(db_session)
        assert service.s3_config is not None
        assert service.s3_config["enabled"] is True
        assert service.s3_config["access_key_id"] == "AKIA-test"


class TestLogoBackupAndRestore:
    """Logos are the only user files the app cannot regenerate."""

    def _service(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data"
        logo_dir = data_dir / "logos"
        logo_dir.mkdir(parents=True)
        # A real database: create_backup uses SQLite's online backup API.
        connection = sqlite3.connect(data_dir / "invoice_machine.db")
        connection.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY)")
        connection.commit()
        connection.close()

        settings = get_settings()
        monkeypatch.setattr(settings, "data_dir", data_dir)
        return BackupService(backup_dir=tmp_path / "backups"), data_dir, logo_dir

    def test_backup_includes_logos(self, tmp_path, monkeypatch):
        service, _, logo_dir = self._service(tmp_path, monkeypatch)
        (logo_dir / "logo-abc.png").write_bytes(b"\x89PNG\r\n\x1a\nlogo-bytes")

        result = service.create_backup(compress=True)

        with tarfile.open(result["path"], "r:gz") as archive:
            names = archive.getnames()
        assert "invoice_machine.db" in names
        assert "logos/logo-abc.png" in names

    def test_restore_brings_the_logo_back(self, tmp_path, monkeypatch):
        service, data_dir, logo_dir = self._service(tmp_path, monkeypatch)
        original = b"\x89PNG\r\n\x1a\noriginal-logo"
        (logo_dir / "logo-abc.png").write_bytes(original)

        result = service.create_backup(compress=True)

        # Lose the logo, as a fresh machine or a wiped volume would.
        (logo_dir / "logo-abc.png").unlink()
        assert not (logo_dir / "logo-abc.png").exists()

        restored = service.restore_backup(result["filename"], validate=False)

        assert restored["logos_restored"] == 1
        assert (logo_dir / "logo-abc.png").read_bytes() == original

    def test_restore_leaves_unrelated_logos_alone(self, tmp_path, monkeypatch):
        """Restoring must not delete files the archive simply does not mention."""
        service, _, logo_dir = self._service(tmp_path, monkeypatch)
        (logo_dir / "in-backup.png").write_bytes(b"\x89PNG\r\n\x1a\na")
        result = service.create_backup(compress=True)

        (logo_dir / "added-later.png").write_bytes(b"\x89PNG\r\n\x1a\nb")
        service.restore_backup(result["filename"], validate=False)

        assert (logo_dir / "added-later.png").exists()

    def test_old_database_only_backups_still_restore(self, tmp_path, monkeypatch):
        service, data_dir, _ = self._service(tmp_path, monkeypatch)
        legacy = service.backup_dir / "invoice_machine_backup_20260101_120000.db"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"SQLite format 3\x00" + b"\x00" * 300)

        result = service.restore_backup(legacy.name, validate=False)

        assert result["logos_restored"] == 0
        assert (data_dir / "invoice_machine.db").read_bytes().startswith(b"SQLite format 3")

    def test_old_gzipped_backups_still_restore(self, tmp_path, monkeypatch):
        service, data_dir, _ = self._service(tmp_path, monkeypatch)
        legacy = service.backup_dir / "invoice_machine_backup_20260101_120000.db.gz"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(legacy, "wb") as handle:
            handle.write(b"SQLite format 3\x00" + b"\x00" * 300)

        result = service.restore_backup(legacy.name, validate=False)

        assert result["logos_restored"] == 0
        assert (data_dir / "invoice_machine.db").read_bytes().startswith(b"SQLite format 3")

    def test_listing_shows_both_formats(self, tmp_path, monkeypatch):
        service, _, _ = self._service(tmp_path, monkeypatch)
        service.backup_dir.mkdir(parents=True, exist_ok=True)
        (service.backup_dir / "invoice_machine_backup_20260101_120000.db.gz").write_bytes(b"x")
        service.create_backup(compress=True)

        names = {entry["filename"] for entry in service.list_backups()}
        assert any(n.endswith(".tar.gz") for n in names)
        assert any(n.endswith(".db.gz") for n in names)
        # A file matching two globs must not be listed twice.
        assert len(names) == len(service.list_backups())

    def test_crafted_archive_cannot_escape_the_logo_directory(self, tmp_path, monkeypatch):
        """A hostile archive must not write outside logos/ or over the database."""
        service, data_dir, logo_dir = self._service(tmp_path, monkeypatch)
        service.backup_dir.mkdir(parents=True, exist_ok=True)
        archive_path = service.backup_dir / "invoice_machine_backup_20260101_120000.tar.gz"

        outside = tmp_path / "escaped.txt"
        with tarfile.open(archive_path, "w:gz") as archive:
            db = tarfile.TarInfo("invoice_machine.db")
            payload = b"SQLite format 3\x00" + b"\x00" * 100
            db.size = len(payload)
            archive.addfile(db, io.BytesIO(payload))

            for hostile in ("logos/../../escaped.txt", "logos/../invoice_machine.db"):
                info = tarfile.TarInfo(hostile)
                info.size = 4
                archive.addfile(info, io.BytesIO(b"evil"))

        service.restore_backup(archive_path.name, validate=False)

        assert not outside.exists(), "archive escaped the logo directory"
        assert (data_dir / "invoice_machine.db").read_bytes().startswith(b"SQLite format 3")


class TestRestoreKeepsLiveCredentials:
    """A restore must not revive an old password, a stolen session, or a revoked key."""

    @staticmethod
    def _db(path: Path, password_hash: str, key_id: int, session_token: str) -> None:
        from sqlalchemy import create_engine

        from invoice_machine.database import Base

        engine = create_engine(f"sqlite:///{path}")
        Base.metadata.create_all(engine)
        engine.dispose()
        conn = sqlite3.connect(path)
        with conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, singleton, created_at)"
                " VALUES (1, 'me', ?, 1, '2026-01-01')",
                (password_hash,),
            )
            conn.execute(
                "INSERT INTO api_keys (id, kind, label, key_hash, created_at)"
                " VALUES (?, 'bot', 'k', 'hash', '2026-01-01')",
                (key_id,),
            )
            conn.execute(
                "INSERT INTO sessions (token, user_id, expires_at, created_at, csrf_token)"
                " VALUES (?, 1, '2999-01-01', '2026-01-01', 'c')",
                (session_token,),
            )
            conn.execute(
                "INSERT INTO invoices (id, invoice_number, status, document_type,"
                " show_payment_instructions, issue_date, payment_terms_days, currency_code,"
                " subtotal, tax_enabled, tax_rate, tax_name, tax_amount, total, created_at,"
                " updated_at, pdf_path, pdf_generated_at) VALUES (1, 'INV-1', 'sent', 'invoice',"
                " 1, '2026-01-01', 30, 'USD', 0, 0, 0, 'Tax', 0, 0, '2026-01-01', '2026-01-01',"
                " 'pdfs/INV-1-1.pdf', '2026-01-02')"
            )
        conn.close()

    def test_restore_keeps_live_login_and_keys_and_ends_sessions(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(get_settings(), "data_dir", data_dir)
        service = BackupService(backup_dir=tmp_path / "backups")

        self._db(data_dir / "invoice_machine.db", "live-hash", key_id=2, session_token="live")
        backup_name = "invoice_machine_backup_20260101_120000.db"
        self._db(service.backup_dir / backup_name, "old-hash", key_id=1, session_token="stolen")

        result = service.restore_backup(backup_name, validate=False)
        service.keep_live_credentials(result["pre_restore_backup"])

        conn = sqlite3.connect(data_dir / "invoice_machine.db")
        try:
            assert conn.execute("SELECT password_hash FROM users").fetchall() == [("live-hash",)]
            assert conn.execute("SELECT id FROM api_keys").fetchall() == [(2,)]
            assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)
            assert conn.execute("SELECT pdf_generated_at FROM invoices").fetchall() == [(None,)]
        finally:
            conn.close()

    def test_without_a_pre_restore_copy_restored_keys_are_dropped(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(get_settings(), "data_dir", data_dir)
        service = BackupService(backup_dir=tmp_path / "backups")
        self._db(data_dir / "invoice_machine.db", "old-hash", key_id=1, session_token="stolen")

        service.keep_live_credentials(None)

        conn = sqlite3.connect(data_dir / "invoice_machine.db")
        try:
            assert conn.execute("SELECT COUNT(*) FROM api_keys").fetchone() == (0,)
            assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)
        finally:
            conn.close()

    def test_a_logo_failure_after_the_swap_still_returns(self, tmp_path, monkeypatch):
        """The caller must learn the swap happened so it can reset credentials."""
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(get_settings(), "data_dir", data_dir)
        service = BackupService(backup_dir=tmp_path / "backups")
        self._db(data_dir / "invoice_machine.db", "live-hash", key_id=2, session_token="live")
        backup_name = "invoice_machine_backup_20260101_120000.db"
        self._db(service.backup_dir / backup_name, "old-hash", key_id=1, session_token="stolen")

        def disk_full(_path):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(service, "_restore_logos", disk_full)
        result = service.restore_backup(backup_name, validate=False)

        assert result["pre_restore_backup"]
        assert result["logos_restored"] == 0

    def test_legacy_key_columns_of_an_old_backup_are_cleared(self, tmp_path, monkeypatch):
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(get_settings(), "data_dir", data_dir)
        db = data_dir / "invoice_machine.db"
        self._db(db, "old-hash", key_id=1, session_token="stolen")
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from invoice_machine.database import BusinessProfile

        engine = create_engine(f"sqlite:///{db}")
        with Session(engine) as orm:
            orm.add(BusinessProfile(id=1, name="B"))
            orm.commit()
        engine.dispose()
        conn = sqlite3.connect(db)
        with conn:
            conn.execute("ALTER TABLE business_profile ADD COLUMN bot_api_key VARCHAR(128)")
            conn.execute("UPDATE business_profile SET bot_api_key = 'h'")
            # Older than migration 010, whose upgrade failed: no sessions table yet.
            conn.execute("DROP TABLE sessions")
        conn.close()

        BackupService(backup_dir=tmp_path / "backups").keep_live_credentials(None)

        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT bot_api_key FROM business_profile").fetchone() == (None,)
        finally:
            conn.close()
