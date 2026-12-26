"""Create and restore a portable snapshot of the bot's local data directory."""

import argparse
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath


def create_backup(data_dir: Path, archive_path: Path) -> Path:
    data_dir = data_dir.resolve()
    archive_path = archive_path.resolve()
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="6mans-backup-") as temp_dir:
        staging = Path(temp_dir)
        for source in data_dir.rglob("*"):
            if not source.is_file() or source.name.endswith(".tmp"):
                continue
            relative = source.relative_to(data_dir)
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                src_db = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
                dst_db = sqlite3.connect(destination)
                try:
                    src_db.backup(dst_db)
                finally:
                    dst_db.close()
                    src_db.close()
            else:
                shutil.copy2(source, destination)

        temporary_archive = archive_path.with_suffix(archive_path.suffix + ".tmp")
        try:
            with zipfile.ZipFile(temporary_archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for item in staging.rglob("*"):
                    if item.is_file():
                        bundle.write(item, item.relative_to(staging).as_posix())
            os.replace(temporary_archive, archive_path)
        finally:
            temporary_archive.unlink(missing_ok=True)
    return archive_path


def restore_backup(archive_path: Path, data_dir: Path) -> None:
    """Restore a snapshot. Stop the bot first so it cannot overwrite restored data."""
    data_dir = data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "r") as bundle:
        entries = bundle.infolist()
        for entry in entries:
            name = PurePosixPath(entry.filename)
            if name.is_absolute() or ".." in name.parts or not name.parts:
                raise ValueError(f"Unsafe backup path: {entry.filename}")
        for entry in entries:
            if entry.is_dir():
                continue
            destination = (data_dir / Path(*PurePosixPath(entry.filename).parts)).resolve()
            if data_dir not in destination.parents:
                raise ValueError(f"Unsafe backup path: {entry.filename}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".restore", dir=destination.parent)
            try:
                with os.fdopen(fd, "wb") as stream, bundle.open(entry, "r") as source:
                    shutil.copyfileobj(source, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, destination)
            finally:
                Path(temporary).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="operation", required=True)
    create = subparsers.add_parser("create", help="write a timestamped data backup")
    create.add_argument("--data-dir", type=Path, default=Path("data"))
    create.add_argument("--output-dir", type=Path, default=Path("backups"))
    restore = subparsers.add_parser("restore", help="restore a backup; stop the bot first")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()

    if args.operation == "create":
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        result = create_backup(args.data_dir, args.output_dir / f"6mans-data-{stamp}.zip")
        print(f"Created {result}")
    else:
        restore_backup(args.archive, args.data_dir)
        print(f"Restored {args.archive} into {args.data_dir}; restart the bot and verify logs.")


if __name__ == "__main__":
    main()
