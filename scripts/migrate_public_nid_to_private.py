"""One-off idempotent script to copy existing public NID images into private KYC storage.

Defaults to ``--dry-run``. Pass ``--apply`` to perform copies and set
``dropshipper_profiles.nid_front_key`` / ``nid_back_key`` ONLY after verifying
that each copied object exists in private storage with the exact expected byte
length.

IMPORTANT:
- NEVER deletes public originals (R2 or local disk) and NEVER clears legacy
  ``nid_front_url`` / ``nid_back_url`` columns.
- Prints a list of public original object keys at the end so Tushar can remove
  them from the public bucket manually after verifying the migration.

Usage:
    uv run python -m scripts.migrate_public_nid_to_private              # dry-run
    uv run python -m scripts.migrate_public_nid_to_private --dry-run    # dry-run
    uv run python -m scripts.migrate_public_nid_to_private --apply      # execute
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict, dataclass, field
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import SessionLocal
from app.models.dropshipping import DropshipperProfile
from app.services import private_kyc_storage

SideName = Literal["nid_front", "nid_back"]


@dataclass
class MigratedItem:
    profile_id: str
    user_id: str
    side: SideName
    public_ref: str
    public_object_key: str
    bytes_size: int
    private_key: str | None = None
    verified: bool = False
    status: str = "dry_run"
    error: str | None = None


@dataclass
class MigrationReport:
    mode: Literal["dry_run", "apply"]
    scanned_profiles: int = 0
    migrated: list[MigratedItem] = field(default_factory=list)
    failed: list[MigratedItem] = field(default_factory=list)
    public_originals_for_later_deletion: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "scanned_profiles": self.scanned_profiles,
            "migrated_count": len(self.migrated),
            "failed_count": len(self.failed),
            "migrated": [asdict(item) for item in self.migrated],
            "failed": [asdict(item) for item in self.failed],
            "public_originals_for_later_deletion": self.public_originals_for_later_deletion,
        }


async def migrate_public_nids(
    db: AsyncSession,
    *,
    apply: bool = False,
) -> MigrationReport:
    """Copy legacy public NID images into private storage and verify each copy.

    In dry-run mode (default), inspects public source files and validates image
    bytes without writing to private storage or modifying the database.
    """
    report = MigrationReport(mode="apply" if apply else "dry_run")
    rows = list(
        (
            await db.scalars(
                select(DropshipperProfile)
                .where(
                    or_(
                        (
                            DropshipperProfile.nid_front_url.is_not(None)
                            & DropshipperProfile.nid_front_key.is_(None)
                        ),
                        (
                            DropshipperProfile.nid_back_url.is_not(None)
                            & DropshipperProfile.nid_back_key.is_(None)
                        ),
                    )
                )
                .order_by(DropshipperProfile.created_at.asc())
            )
        ).all()
    )
    report.scanned_profiles = len(rows)

    for profile in rows:
        dirty = False
        pairs: tuple[tuple[SideName, str | None, str | None], ...] = (
            ("nid_front", profile.nid_front_url, profile.nid_front_key),
            ("nid_back", profile.nid_back_url, profile.nid_back_key),
        )
        for side, legacy_url, existing_key in pairs:
            if not legacy_url or not legacy_url.strip() or existing_key:
                continue

            public_key = private_kyc_storage.public_ref_to_object_key(legacy_url) or ""
            try:
                resolved_key, data = private_kyc_storage.read_public_media_bytes(legacy_url)
                public_key = resolved_key
                private_kyc_storage.sniff_kyc_image(data)
            except Exception as exc:
                report.failed.append(
                    MigratedItem(
                        profile_id=str(profile.id),
                        user_id=str(profile.user_id),
                        side=side,
                        public_ref=legacy_url,
                        public_object_key=public_key,
                        bytes_size=0,
                        status="failed",
                        error=str(exc),
                    )
                )
                continue

            if not apply:
                report.migrated.append(
                    MigratedItem(
                        profile_id=str(profile.id),
                        user_id=str(profile.user_id),
                        side=side,
                        public_ref=legacy_url,
                        public_object_key=public_key,
                        bytes_size=len(data),
                        status="dry_run",
                    )
                )
                report.public_originals_for_later_deletion.append(public_key)
                continue

            try:
                private_key = private_kyc_storage.store_kyc_image(
                    data,
                    user_id=profile.user_id,
                    side=side,
                )
                verified = private_kyc_storage.verify_private_object(
                    private_key,
                    expected_size=len(data),
                )
                if not verified:
                    raise RuntimeError(
                        "Copied private object failed existence or byte-size verification"
                    )
            except Exception as exc:
                report.failed.append(
                    MigratedItem(
                        profile_id=str(profile.id),
                        user_id=str(profile.user_id),
                        side=side,
                        public_ref=legacy_url,
                        public_object_key=public_key,
                        bytes_size=len(data),
                        status="failed",
                        error=str(exc),
                    )
                )
                continue

            if side == "nid_front":
                profile.nid_front_key = private_key
            else:
                profile.nid_back_key = private_key
            dirty = True
            report.migrated.append(
                MigratedItem(
                    profile_id=str(profile.id),
                    user_id=str(profile.user_id),
                    side=side,
                    public_ref=legacy_url,
                    public_object_key=public_key,
                    bytes_size=len(data),
                    private_key=private_key,
                    verified=True,
                    status="migrated",
                )
            )
            report.public_originals_for_later_deletion.append(public_key)

        if apply and dirty:
            await db.commit()

    return report


async def _main(*, apply: bool) -> int:
    async with SessionLocal() as db:
        report = await migrate_public_nids(db, apply=apply)
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    return 1 if report.failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Copy legacy public NID images into private KYC storage and set "
            "nid_front_key / nid_back_key after verifying each copy. "
            "Defaults to --dry-run; never deletes public originals."
        )
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Inspect and report without writing files or DB updates (default).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Copy verified files to private storage and populate nid_*_key columns.",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(apply=bool(args.apply))))


if __name__ == "__main__":
    main()
