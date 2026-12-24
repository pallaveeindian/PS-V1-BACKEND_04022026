# pragati_setu/core/management/commands/sync_lokos_masterdata.py
import json
import os
import random
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.models import (
    MasterBlock,
    MasterDistrict,
    MasterPanchayat,
    MasterVillage,
)


STATE_ID_DEFAULT = 29
BASE_LOKOS_URL = "https://cdn.lokos.in/lokos-masterdata"


def norm_str(val, max_len=None, allow_none=True):
    """Normalizes API string values by trimming whitespace and bounding length."""
    if val is None:
        return None if allow_none else ""
    cleaned = str(val).strip()
    if not cleaned:
        return None if allow_none else ""
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def parse_int(val):
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def parse_bool_to_int(val):
    """Converts API boolean/int isActive values to MariaDB IntegerField (1/0/None)."""
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if int(val) != 0 else 0
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "y"):
        return 1
    if s in ("false", "0", "no", "n"):
        return 0
    return None


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as fp:
        return json.load(fp)


class Command(BaseCommand):
    help = (
        "Fetches Uttar Pradesh (State 29) Districts, Blocks, Panchayats, and Villages "
        "from LokOS CDN APIs into structured <date>_json folders, compares every record "
        "with MariaDB, and creates/updates MasterDistrict, MasterBlock, MasterPanchayat, "
        "and MasterVillage rows."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--state-id",
            type=int,
            default=STATE_ID_DEFAULT,
            help="State ID for LokOS masterdata (default: 29 for Uttar Pradesh).",
        )
        parser.add_argument(
            "--storage-dir",
            type=str,
            default=None,
            help=(
                "Base directory where <YYYY-MM-DD>_json folders are stored "
                "(default: <BASE_DIR>/lokos_masterdata_sync)."
            ),
        )
        parser.add_argument(
            "--fresh",
            action="store_true",
            help=(
                "Non-interactive mode for systemd: deletes all previous *_json folders, "
                "downloads fresh JSONs from LokOS, and syncs to DB."
            ),
        )
        parser.add_argument(
            "--sync-only",
            action="store_true",
            help="Skip prompt and API downloads; run DB sync immediately from the latest *_json folder.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Compare JSON data against DB and log all diffs without writing to DB.",
        )
        parser.add_argument(
            "--retries",
            type=int,
            default=6,
            help="Max retry attempts per LokOS API call (default: 6).",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=60,
            help="Read timeout in seconds per LokOS API call (default: 60).",
        )
        parser.add_argument(
            "--delay",
            type=float,
            default=0.15,
            help="Polite delay in seconds between consecutive API requests (default: 0.15).",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Batch size for Django bulk_create / bulk_update (default: 500).",
        )

    # ------------------------------------------------------------------
    # Verbose Logging Helpers
    # ------------------------------------------------------------------

    def log(self, msg, style=None):
        ts = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        if style:
            self.stdout.write(style(line))
        else:
            self.stdout.write(line)
        self.stdout.flush()

    def log_info(self, msg):
        self.log(msg)

    def log_ok(self, msg):
        self.log(msg, self.style.SUCCESS)

    def log_warn(self, msg):
        self.log(msg, self.style.WARNING)

    def log_err(self, msg):
        self.log(msg, self.style.ERROR)

    # ------------------------------------------------------------------
    # HTTP Client with Exponential Backoff + Jitter Retries
    # ------------------------------------------------------------------

    def _build_session(self):
        client_id = getattr(settings, "APISETU_CLIENT_ID", None) or os.getenv(
            "APISETU_CLIENT_ID", ""
        )
        api_key = getattr(settings, "APISETU_API_KEY", None) or os.getenv(
            "APISETU_API_KEY", ""
        )

        if not client_id or not api_key:
            self.log_warn(
                "APISETU_CLIENT_ID or APISETU_API_KEY is empty in settings/environment. "
                "Requests may be rejected if LokOS CDN requires authentication."
            )

        session = requests.Session()
        session.headers.update(
            {
                "accept": "application/json",
                "scope": "lgd",
                "X-APISETU-CLIENTID": client_id,
                "X-APISETU-APIKEY": api_key,
                "User-Agent": "PragatiSetu-LokOS-MasterSync/1.0",
            }
        )
        return session

    def _fetch_json_with_retries(
        self, session, url, label, max_retries=6, read_timeout=60
    ):
        last_exc = None
        for attempt in range(1, max_retries + 1):
            try:
                self.log_info(
                    f"  [HTTP GET] ({attempt}/{max_retries}) {label} -> {url}"
                )
                resp = session.get(url, timeout=(15, read_timeout))

                # Handle rate-limiting or transient server failures
                if resp.status_code in (429, 500, 502, 503, 504):
                    retry_after = resp.headers.get("Retry-After")
                    wait_sec = (
                        float(retry_after)
                        if (retry_after and str(retry_after).isdigit())
                        else min(60.0, (2 ** attempt) + random.uniform(0.5, 2.0))
                    )
                    self.log_warn(
                        f"  [HTTP {resp.status_code}] Transient failure for {label}. "
                        f"Retrying in {wait_sec:.1f}s..."
                    )
                    time.sleep(wait_sec)
                    last_exc = RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                    continue

                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Non-retryable HTTP {resp.status_code} for {url}: {resp.text[:300]}"
                    )

                # Guard against empty/corrupted payloads
                if not resp.content or not resp.text.strip():
                    raise ValueError("Empty response body from LokOS CDN")

                payload = resp.json()
                if not isinstance(payload, list):
                    raise ValueError(
                        f"Expected JSON list for {label}, received {type(payload).__name__}"
                    )

                self.log_ok(
                    f"  [HTTP 200] {label} -> {len(payload)} record(s) received."
                )
                return payload

            except (
                requests.exceptions.RequestException,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                last_exc = exc
                if attempt < max_retries:
                    wait_sec = min(60.0, (2 ** attempt) + random.uniform(0.5, 2.5))
                    self.log_warn(
                        f"  [RETRY] Attempt {attempt}/{max_retries} failed for {label}: {exc}. "
                        f"Sleeping {wait_sec:.1f}s..."
                    )
                    time.sleep(wait_sec)
                else:
                    self.log_err(
                        f"  [FAILED] Exhausted all {max_retries} attempts for {label}: {exc}"
                    )

        raise RuntimeError(f"Failed to fetch {label} ({url}): {last_exc}")

    # ------------------------------------------------------------------
    # Folder Management
    # ------------------------------------------------------------------

    def _find_existing_json_folders(self, storage_root: Path):
        if not storage_root.exists():
            return []
        return sorted(
            [
                p
                for p in storage_root.iterdir()
                if p.is_dir() and p.name.endswith("_json")
            ],
            key=lambda p: p.name,
            reverse=True,
        )

    def _cleanup_previous_folders(self, existing_folders):
        for folder in existing_folders:
            self.log_warn(f"Deleting previous JSON snapshot folder: {folder}")
            shutil.rmtree(folder)
            self.log_ok(f"Deleted: {folder}")

    # ------------------------------------------------------------------
    # Phase 1: Download & Save Exact Folder Tree
    # ------------------------------------------------------------------

    def _save_block_panchayats_and_villages(
        self, block_dir: Path, panchayats_list, district_id, block_id
    ):
        """
        Saves:
          <block_dir>/panchayats_response.json
          <block_dir>/<panchayat_id>/panchayat_<panchayat_id>.json
          <block_dir>/<panchayat_id>/<village_id>/village_<village_id>.json
        """
        write_json(block_dir / "panchayats_response.json", panchayats_list)

        p_count = 0
        v_count = 0
        for p in panchayats_list:
            pid = parse_int(p.get("panchayat_id"))
            if pid is None:
                continue
            p_count += 1
            p_dir = block_dir / str(pid)
            write_json(p_dir / f"panchayat_{pid}.json", p)

            villages = p.get("villagelist") or []
            for v in villages:
                vid = parse_int(v.get("villageId") if "villageId" in v else v.get("village_id"))
                if vid is None:
                    continue
                v_count += 1
                v_dir = p_dir / str(vid)
                write_json(v_dir / f"village_{vid}.json", v)

        return p_count, v_count

    def _download_all_jsons(
        self,
        session,
        state_id,
        date_folder: Path,
        max_retries,
        read_timeout,
        delay_sec,
    ):
        self.log_info("=" * 78)
        self.log_info(f"PHASE 1: DOWNLOADING LOKOS MASTERDATA -> {date_folder}")
        self.log_info("=" * 78)

        date_folder.mkdir(parents=True, exist_ok=True)

        # 1. Fetch Districts
        districts_url = f"{BASE_LOKOS_URL}/state/{state_id}.json"
        districts = self._fetch_json_with_retries(
            session,
            districts_url,
            f"State {state_id} Districts",
            max_retries=max_retries,
            read_timeout=read_timeout,
        )
        write_json(date_folder / "districts_response.json", districts)

        total_districts = len(districts)
        total_blocks_downloaded = 0
        total_panchayats_downloaded = 0
        total_villages_downloaded = 0

        failed_district_blocks = []  # [(district_id, district_name, dist_dir)]
        failed_block_panchayats = []  # [(district_id, block_id, block_name, block_dir)]

        # 2. Fetch Blocks for each District, then Panchayats/Villages for each Block
        for d_idx, dist in enumerate(districts, start=1):
            did = parse_int(dist.get("district_id"))
            dname = norm_str(dist.get("district_name_en"), allow_none=False)
            if did is None:
                self.log_warn(f"Skipping district entry without district_id: {dist}")
                continue

            self.log_info("-" * 70)
            self.log_info(
                f"[DISTRICT {d_idx}/{total_districts}] ID={did} | {dname}"
            )

            dist_dir = date_folder / str(did)
            write_json(dist_dir / f"district_{did}.json", dist)

            blocks_url = f"{BASE_LOKOS_URL}/state/{state_id}/district/{did}.json"
            try:
                blocks = self._fetch_json_with_retries(
                    session,
                    blocks_url,
                    f"District {did} ({dname}) Blocks",
                    max_retries=max_retries,
                    read_timeout=read_timeout,
                )
            except Exception as exc:
                self.log_err(
                    f"  [QUEUED FOR RECOVERY] Blocks fetch failed for District {did} ({dname}): {exc}"
                )
                failed_district_blocks.append((did, dname, dist_dir))
                continue

            write_json(dist_dir / "blocks_response.json", blocks)
            total_blocks_downloaded += len(blocks)

            if delay_sec > 0:
                time.sleep(delay_sec)

            # Fetch Panchayats & Villages for each Block in this District
            for b_idx, blk in enumerate(blocks, start=1):
                bid = parse_int(blk.get("block_id"))
                bname = norm_str(blk.get("block_name_en"), allow_none=False)
                if bid is None:
                    self.log_warn(f"  Skipping block entry without block_id: {blk}")
                    continue

                block_dir = dist_dir / str(bid)
                write_json(block_dir / f"block_{bid}.json", blk)

                panch_url = (
                    f"{BASE_LOKOS_URL}/state/{state_id}/district/{did}/block/{bid}.json"
                )
                try:
                    panchayats = self._fetch_json_with_retries(
                        session,
                        panch_url,
                        f"Dist {did} -> Block {b_idx}/{len(blocks)} ({bid} - {bname})",
                        max_retries=max_retries,
                        read_timeout=read_timeout,
                    )
                    p_cnt, v_cnt = self._save_block_panchayats_and_villages(
                        block_dir, panchayats, did, bid
                    )
                    total_panchayats_downloaded += p_cnt
                    total_villages_downloaded += v_cnt
                    self.log_info(
                        f"    Saved Block {bid} ({bname}): {p_cnt} panchayat(s), {v_cnt} village(s)."
                    )
                except Exception as exc:
                    self.log_err(
                        f"    [QUEUED FOR RECOVERY] Panchayats fetch failed for Block {bid} ({bname}): {exc}"
                    )
                    failed_block_panchayats.append((did, bid, bname, block_dir))

                if delay_sec > 0:
                    time.sleep(delay_sec)

        # ------------------------------------------------------------------
        # Recovery Pass for Any Transiently Failed Districts / Blocks
        # ------------------------------------------------------------------
        permanent_failures = []

        if failed_district_blocks:
            self.log_warn("=" * 78)
            self.log_warn(
                f"RECOVERY PASS A: Retrying {len(failed_district_blocks)} failed District block list(s)..."
            )
            self.log_warn("=" * 78)
            time.sleep(5)

            for did, dname, dist_dir in failed_district_blocks:
                blocks_url = f"{BASE_LOKOS_URL}/state/{state_id}/district/{did}.json"
                try:
                    blocks = self._fetch_json_with_retries(
                        session,
                        blocks_url,
                        f"[RECOVERY] District {did} ({dname}) Blocks",
                        max_retries=max_retries,
                        read_timeout=read_timeout,
                    )
                    write_json(dist_dir / "blocks_response.json", blocks)
                    total_blocks_downloaded += len(blocks)

                    for blk in blocks:
                        bid = parse_int(blk.get("block_id"))
                        bname = norm_str(blk.get("block_name_en"), allow_none=False)
                        if bid is None:
                            continue
                        block_dir = dist_dir / str(bid)
                        write_json(block_dir / f"block_{bid}.json", blk)
                        failed_block_panchayats.append((did, bid, bname, block_dir))
                except Exception as exc:
                    permanent_failures.append(f"District {did} ({dname}): {exc}")

        if failed_block_panchayats:
            self.log_warn("=" * 78)
            self.log_warn(
                f"RECOVERY PASS B: Retrying {len(failed_block_panchayats)} failed Block panchayat/village list(s)..."
            )
            self.log_warn("=" * 78)
            time.sleep(5)

            for did, bid, bname, block_dir in failed_block_panchayats:
                panch_url = (
                    f"{BASE_LOKOS_URL}/state/{state_id}/district/{did}/block/{bid}.json"
                )
                try:
                    panchayats = self._fetch_json_with_retries(
                        session,
                        panch_url,
                        f"[RECOVERY] Dist {did} -> Block {bid} ({bname})",
                        max_retries=max_retries,
                        read_timeout=read_timeout,
                    )
                    p_cnt, v_cnt = self._save_block_panchayats_and_villages(
                        block_dir, panchayats, did, bid
                    )
                    total_panchayats_downloaded += p_cnt
                    total_villages_downloaded += v_cnt
                    self.log_ok(
                        f"    [RECOVERED] Block {bid} ({bname}): {p_cnt} panchayat(s), {v_cnt} village(s)."
                    )
                except Exception as exc:
                    permanent_failures.append(
                        f"District {did} / Block {bid} ({bname}): {exc}"
                    )

        # Save download manifest
        manifest = {
            "state_id": state_id,
            "downloaded_at": timezone.localtime().isoformat(),
            "totals": {
                "districts": total_districts,
                "blocks": total_blocks_downloaded,
                "panchayats": total_panchayats_downloaded,
                "villages": total_villages_downloaded,
            },
            "permanent_failures": permanent_failures,
        }
        write_json(date_folder / "sync_manifest.json", manifest)

        self.log_ok("=" * 78)
        self.log_ok(
            f"PHASE 1 COMPLETE | Districts: {total_districts} | Blocks: {total_blocks_downloaded} | "
            f"Panchayats: {total_panchayats_downloaded} | Villages: {total_villages_downloaded} | "
            f"Permanent Failures: {len(permanent_failures)}"
        )
        self.log_ok("=" * 78)

        if permanent_failures:
            for pf in permanent_failures:
                self.log_err(f"  PERMANENT FAILURE: {pf}")

        return permanent_failures

    # ------------------------------------------------------------------
    # Phase 2: Load Stored JSON Tree
    # ------------------------------------------------------------------

    def _load_data_from_folder(self, date_folder: Path, state_id: int):
        self.log_info("=" * 78)
        self.log_info(f"PHASE 2: READING STORED JSON DATA FROM {date_folder}")
        self.log_info("=" * 78)

        districts_map = {}
        blocks_map = {}
        panchayats_map = {}
        villages_map = {}

        # Walk <district_id> directories
        district_dirs = sorted(
            [p for p in date_folder.iterdir() if p.is_dir() and p.name.isdigit()],
            key=lambda p: int(p.name),
        )

        if not district_dirs:
            # Fallback if only districts_response.json exists
            raw_d_file = date_folder / "districts_response.json"
            if raw_d_file.exists():
                for d in read_json(raw_d_file):
                    did = parse_int(d.get("district_id"))
                    if did is not None:
                        districts_map[did] = d
            return districts_map, blocks_map, panchayats_map, villages_map

        for dist_dir in district_dirs:
            did = int(dist_dir.name)
            dist_file = dist_dir / f"district_{did}.json"
            if dist_file.exists():
                d_obj = read_json(dist_file)
                districts_map[did] = d_obj

            # Walk <block_id> directories inside this district
            block_dirs = sorted(
                [p for p in dist_dir.iterdir() if p.is_dir() and p.name.isdigit()],
                key=lambda p: int(p.name),
            )

            for blk_dir in block_dirs:
                bid = int(blk_dir.name)
                blk_file = blk_dir / f"block_{bid}.json"
                if blk_file.exists():
                    b_obj = read_json(blk_file)
                    b_obj.setdefault("district_id", did)
                    b_obj.setdefault("state_id", state_id)
                    blocks_map[bid] = b_obj

                # Fast path: read block's panchayats_response.json if present
                raw_p_file = blk_dir / "panchayats_response.json"
                if raw_p_file.exists():
                    p_list = read_json(raw_p_file)
                    for p_obj in p_list:
                        pid = parse_int(p_obj.get("panchayat_id"))
                        if pid is None:
                            continue
                        p_obj.setdefault("district_id", did)
                        p_obj.setdefault("block_id", bid)
                        p_obj.setdefault("state_id", state_id)
                        panchayats_map[pid] = p_obj

                        for v_obj in p_obj.get("villagelist") or []:
                            vid = parse_int(
                                v_obj.get("villageId")
                                if "villageId" in v_obj
                                else v_obj.get("village_id")
                            )
                            if vid is None:
                                continue
                            v_obj.setdefault("districtId", did)
                            v_obj.setdefault("blockId", bid)
                            v_obj.setdefault("panchayatId", pid)
                            v_obj.setdefault("stateId", state_id)
                            villages_map[vid] = v_obj
                else:
                    # Fallback: walk individual <panchayat_id> and <village_id> folders
                    p_dirs = [
                        p
                        for p in blk_dir.iterdir()
                        if p.is_dir() and p.name.isdigit()
                    ]
                    for p_dir in p_dirs:
                        pid = int(p_dir.name)
                        p_file = p_dir / f"panchayat_{pid}.json"
                        if p_file.exists():
                            p_obj = read_json(p_file)
                            p_obj.setdefault("district_id", did)
                            p_obj.setdefault("block_id", bid)
                            p_obj.setdefault("state_id", state_id)
                            panchayats_map[pid] = p_obj

                        v_dirs = [
                            v
                            for v in p_dir.iterdir()
                            if v.is_dir() and v.name.isdigit()
                        ]
                        for v_dir in v_dirs:
                            vid = int(v_dir.name)
                            v_file = v_dir / f"village_{vid}.json"
                            if v_file.exists():
                                v_obj = read_json(v_file)
                                v_obj.setdefault("districtId", did)
                                v_obj.setdefault("blockId", bid)
                                v_obj.setdefault("panchayatId", pid)
                                v_obj.setdefault("stateId", state_id)
                                villages_map[vid] = v_obj

        self.log_ok(
            f"Loaded from disk -> Districts: {len(districts_map)} | "
            f"Blocks: {len(blocks_map)} | Panchayats: {len(panchayats_map)} | "
            f"Villages: {len(villages_map)}"
        )
        return districts_map, blocks_map, panchayats_map, villages_map

    # ------------------------------------------------------------------
    # Phase 3: Compare & Sync to MariaDB
    # ------------------------------------------------------------------

    def _sync_districts(self, districts_map, state_id, dry_run, batch_size):
        self.log_info("-" * 70)
        self.log_info(f"[SYNC 1/4] Syncing MasterDistrict ({len(districts_map)} records)...")

        now = timezone.now()
        existing_map = {
            obj.district_id: obj
            for obj in MasterDistrict.objects.filter(state_id=state_id)
        }
        # Also load any matching PKs outside state filter to avoid PK collision
        missing_pks = [pk for pk in districts_map.keys() if pk not in existing_map]
        if missing_pks:
            for obj in MasterDistrict.objects.filter(district_id__in=missing_pks):
                existing_map[obj.district_id] = obj

        to_create = []
        to_update = []
        unchanged = 0
        compare_fields = [
            "district_code",
            "state_id",
            "district_name_en",
            "district_short_name_en",
            "district_name_local",
            "lgd_code",
            "language_id",
        ]

        for did, raw in districts_map.items():
            incoming = {
                "district_code": norm_str(raw.get("district_code"), 50),
                "state_id": parse_int(raw.get("state_id")) or state_id,
                "district_name_en": norm_str(
                    raw.get("district_name_en"), 255, allow_none=False
                ),
                "district_short_name_en": norm_str(
                    raw.get("district_short_name_en"), 50
                ),
                "district_name_local": norm_str(raw.get("district_name_local"), 255),
                "lgd_code": norm_str(raw.get("lgd_code"), 50),
                "language_id": norm_str(raw.get("language_id"), 20),
            }

            existing = existing_map.get(did)
            if existing is None:
                self.log_info(
                    f"  [CREATE District] id={did} | name='{incoming['district_name_en']}' | code={incoming['district_code']}"
                )
                to_create.append(
                    MasterDistrict(
                        district_id=did,
                        created_at=now,
                        updated_at=now,
                        **incoming,
                    )
                )
            else:
                diffs = []
                for f in compare_fields:
                    old_val = getattr(existing, f)
                    new_val = incoming[f]
                    if old_val != new_val:
                        diffs.append(f"{f}: {old_val!r} -> {new_val!r}")
                        setattr(existing, f, new_val)

                if diffs:
                    existing.updated_at = now
                    to_update.append(existing)
                    self.log_info(
                        f"  [UPDATE District] id={did} ({incoming['district_name_en']}): "
                        + "; ".join(diffs)
                    )
                else:
                    unchanged += 1

        if not dry_run:
            with transaction.atomic():
                if to_create:
                    MasterDistrict.objects.bulk_create(to_create, batch_size=batch_size)
                if to_update:
                    MasterDistrict.objects.bulk_update(
                        to_update,
                        compare_fields + ["updated_at"],
                        batch_size=batch_size,
                    )

        self.log_ok(
            f"[SYNC 1/4 DONE] MasterDistrict -> Created: {len(to_create)} | "
            f"Updated: {len(to_update)} | Unchanged: {unchanged}"
            + (" (DRY RUN)" if dry_run else "")
        )

    def _sync_blocks(self, blocks_map, state_id, dry_run, batch_size):
        self.log_info("-" * 70)
        self.log_info(f"[SYNC 2/4] Syncing MasterBlock ({len(blocks_map)} records)...")

        now = timezone.now()
        valid_district_ids = set(
            MasterDistrict.objects.values_list("district_id", flat=True)
        )
        if dry_run:
            valid_district_ids |= {
                parse_int(b.get("district_id"))
                for b in blocks_map.values()
                if parse_int(b.get("district_id")) is not None
            }

        existing_map = {
            obj.block_id: obj
            for obj in MasterBlock.objects.filter(state_id=state_id)
        }
        missing_pks = [pk for pk in blocks_map.keys() if pk not in existing_map]
        if missing_pks:
            for obj in MasterBlock.objects.filter(block_id__in=missing_pks):
                existing_map[obj.block_id] = obj

        to_create = []
        to_update = []
        unchanged = 0
        skipped_orphan = 0
        compare_fields = [
            "state_id",
            "district_id",
            "block_code",
            "block_name_en",
            "rural_urban_area",
            "lgd_code",
            "language_id",
        ]

        for bid, raw in blocks_map.items():
            did = parse_int(raw.get("district_id"))
            if did not in valid_district_ids:
                skipped_orphan += 1
                self.log_warn(
                    f"  [SKIP ORPHAN Block] id={bid} references missing district_id={did}"
                )
                continue

            incoming = {
                "state_id": parse_int(raw.get("state_id")) or state_id,
                "district_id": did,
                "block_code": norm_str(raw.get("block_code"), 50),
                "block_name_en": norm_str(raw.get("block_name_en"), 255),
                "rural_urban_area": norm_str(raw.get("rural_urban_area"), 1),
                "lgd_code": norm_str(raw.get("lgd_code"), 50),
                "language_id": norm_str(raw.get("language_id"), 20),
            }

            existing = existing_map.get(bid)
            if existing is None:
                self.log_info(
                    f"  [CREATE Block] id={bid} | dist={did} | name='{incoming['block_name_en']}'"
                )
                to_create.append(
                    MasterBlock(
                        block_id=bid,
                        created_at=now,
                        updated_at=now,
                        **incoming,
                    )
                )
            else:
                diffs = []
                for f in compare_fields:
                    old_val = getattr(existing, f)
                    new_val = incoming[f]
                    if old_val != new_val:
                        diffs.append(f"{f}: {old_val!r} -> {new_val!r}")
                        setattr(existing, f, new_val)

                if diffs:
                    existing.updated_at = now
                    to_update.append(existing)
                    self.log_info(
                        f"  [UPDATE Block] id={bid} ({incoming['block_name_en']}): "
                        + "; ".join(diffs)
                    )
                else:
                    unchanged += 1

        if not dry_run:
            with transaction.atomic():
                if to_create:
                    MasterBlock.objects.bulk_create(to_create, batch_size=batch_size)
                if to_update:
                    MasterBlock.objects.bulk_update(
                        to_update,
                        compare_fields + ["updated_at"],
                        batch_size=batch_size,
                    )

        self.log_ok(
            f"[SYNC 2/4 DONE] MasterBlock -> Created: {len(to_create)} | "
            f"Updated: {len(to_update)} | Unchanged: {unchanged} | "
            f"Skipped Orphans: {skipped_orphan}"
            + (" (DRY RUN)" if dry_run else "")
        )

    def _sync_panchayats(self, panchayats_map, state_id, dry_run, batch_size):
        self.log_info("-" * 70)
        self.log_info(
            f"[SYNC 3/4] Syncing MasterPanchayat ({len(panchayats_map)} records)..."
        )

        now = timezone.now()
        valid_district_ids = set(
            MasterDistrict.objects.values_list("district_id", flat=True)
        )
        valid_block_ids = set(MasterBlock.objects.values_list("block_id", flat=True))
        if dry_run:
            valid_district_ids |= {
                parse_int(p.get("district_id"))
                for p in panchayats_map.values()
                if parse_int(p.get("district_id")) is not None
            }
            valid_block_ids |= {
                parse_int(p.get("block_id"))
                for p in panchayats_map.values()
                if parse_int(p.get("block_id")) is not None
            }

        self.log_info("  Loading existing MasterPanchayat records from DB into memory...")
        existing_map = {
            obj.panchayat_id: obj
            for obj in MasterPanchayat.objects.filter(state_id=state_id).iterator(
                chunk_size=5000
            )
        }
        missing_pks = [pk for pk in panchayats_map.keys() if pk not in existing_map]
        for i in range(0, len(missing_pks), 5000):
            chunk = missing_pks[i : i + 5000]
            for obj in MasterPanchayat.objects.filter(panchayat_id__in=chunk):
                existing_map[obj.panchayat_id] = obj

        to_create = []
        to_update = []
        unchanged = 0
        skipped_orphan = 0
        compare_fields = [
            "state_id",
            "district_id",
            "block_id",
            "panchayat_code",
            "panchayat_name_en",
            "panchayat_name_local",
            "rural_urban_area",
            "language_id",
        ]

        total_items = len(panchayats_map)
        for idx, (pid, raw) in enumerate(panchayats_map.items(), start=1):
            did = parse_int(raw.get("district_id"))
            bid = parse_int(raw.get("block_id"))
            if did not in valid_district_ids or bid not in valid_block_ids:
                skipped_orphan += 1
                self.log_warn(
                    f"  [SKIP ORPHAN Panchayat] id={pid} (dist={did}, block={bid})"
                )
                continue

            incoming = {
                "state_id": parse_int(raw.get("state_id")) or state_id,
                "district_id": did,
                "block_id": bid,
                "panchayat_code": norm_str(raw.get("panchayat_code"), 100),
                "panchayat_name_en": norm_str(raw.get("panchayat_name_en"), 255),
                "panchayat_name_local": norm_str(raw.get("panchayat_name_local"), 255),
                "rural_urban_area": norm_str(raw.get("rural_urban_area"), 1),
                "language_id": norm_str(raw.get("language_id"), 20),
            }

            existing = existing_map.get(pid)
            if existing is None:
                self.log_info(
                    f"  [CREATE Panchayat] id={pid} | dist={did} | blk={bid} | name='{incoming['panchayat_name_en']}'"
                )
                to_create.append(
                    MasterPanchayat(
                        panchayat_id=pid,
                        created_at=now,
                        updated_at=now,
                        **incoming,
                    )
                )
            else:
                diffs = []
                for f in compare_fields:
                    old_val = getattr(existing, f)
                    new_val = incoming[f]
                    if old_val != new_val:
                        diffs.append(f"{f}: {old_val!r} -> {new_val!r}")
                        setattr(existing, f, new_val)

                if diffs:
                    existing.updated_at = now
                    to_update.append(existing)
                    self.log_info(
                        f"  [UPDATE Panchayat] id={pid} ({incoming['panchayat_name_en']}): "
                        + "; ".join(diffs)
                    )
                else:
                    unchanged += 1

            if idx % 10000 == 0:
                self.log_info(
                    f"  ...compared {idx}/{total_items} panchayats "
                    f"(create={len(to_create)}, update={len(to_update)}, unchanged={unchanged})"
                )

        if not dry_run:
            self.log_info(
                f"  Writing MasterPanchayat changes (create={len(to_create)}, update={len(to_update)})..."
            )
            with transaction.atomic():
                if to_create:
                    MasterPanchayat.objects.bulk_create(
                        to_create, batch_size=batch_size
                    )
                if to_update:
                    MasterPanchayat.objects.bulk_update(
                        to_update,
                        compare_fields + ["updated_at"],
                        batch_size=batch_size,
                    )

        self.log_ok(
            f"[SYNC 3/4 DONE] MasterPanchayat -> Created: {len(to_create)} | "
            f"Updated: {len(to_update)} | Unchanged: {unchanged} | "
            f"Skipped Orphans: {skipped_orphan}"
            + (" (DRY RUN)" if dry_run else "")
        )

    def _sync_villages(self, villages_map, state_id, dry_run, batch_size):
        self.log_info("-" * 70)
        self.log_info(
            f"[SYNC 4/4] Syncing MasterVillage ({len(villages_map)} records)..."
        )

        now = timezone.now()
        valid_district_ids = set(
            MasterDistrict.objects.values_list("district_id", flat=True)
        )
        valid_block_ids = set(MasterBlock.objects.values_list("block_id", flat=True))
        valid_panchayat_ids = set(
            MasterPanchayat.objects.values_list("panchayat_id", flat=True)
        )
        if dry_run:
            valid_district_ids |= {
                parse_int(v.get("districtId") or v.get("district_id"))
                for v in villages_map.values()
                if parse_int(v.get("districtId") or v.get("district_id")) is not None
            }
            valid_block_ids |= {
                parse_int(v.get("blockId") or v.get("block_id"))
                for v in villages_map.values()
                if parse_int(v.get("blockId") or v.get("block_id")) is not None
            }
            valid_panchayat_ids |= {
                parse_int(v.get("panchayatId") or v.get("panchayat_id"))
                for v in villages_map.values()
                if parse_int(v.get("panchayatId") or v.get("panchayat_id")) is not None
            }

        self.log_info("  Loading existing MasterVillage records from DB into memory...")
        existing_map = {
            obj.village_id: obj
            for obj in MasterVillage.objects.filter(state_id=state_id).iterator(
                chunk_size=10000
            )
        }
        missing_pks = [pk for pk in villages_map.keys() if pk not in existing_map]
        for i in range(0, len(missing_pks), 5000):
            chunk = missing_pks[i : i + 5000]
            for obj in MasterVillage.objects.filter(village_id__in=chunk):
                existing_map[obj.village_id] = obj

        to_create = []
        to_update = []
        unchanged = 0
        skipped_orphan = 0
        compare_fields = [
            "state_id",
            "district_id",
            "block_id",
            "panchayat_id",
            "village_code",
            "village_name_english",
            "village_name_local",
            "rural_urban_area",
            "is_active",
        ]

        total_items = len(villages_map)
        for idx, (vid, raw) in enumerate(villages_map.items(), start=1):
            did = parse_int(
                raw.get("districtId") if "districtId" in raw else raw.get("district_id")
            )
            bid = parse_int(
                raw.get("blockId") if "blockId" in raw else raw.get("block_id")
            )
            pid = parse_int(
                raw.get("panchayatId")
                if "panchayatId" in raw
                else raw.get("panchayat_id")
            )

            if (
                did not in valid_district_ids
                or bid not in valid_block_ids
                or pid not in valid_panchayat_ids
            ):
                skipped_orphan += 1
                self.log_warn(
                    f"  [SKIP ORPHAN Village] id={vid} (dist={did}, block={bid}, panchayat={pid})"
                )
                continue

            raw_code = (
                raw.get("villageCode")
                if "villageCode" in raw
                else raw.get("village_code")
            )
            raw_name_en = (
                raw.get("villageNameEnglish")
                if "villageNameEnglish" in raw
                else raw.get("village_name_english")
            )
            raw_name_local = (
                raw.get("villageNameLocal")
                if "villageNameLocal" in raw
                else raw.get("village_name_local")
            )
            raw_ru = (
                raw.get("ruralUrbanArea")
                if "ruralUrbanArea" in raw
                else raw.get("rural_urban_area")
            )
            raw_active = (
                raw.get("isActive") if "isActive" in raw else raw.get("is_active")
            )

            incoming = {
                "state_id": parse_int(
                    raw.get("stateId") if "stateId" in raw else raw.get("state_id")
                )
                or state_id,
                "district_id": did,
                "block_id": bid,
                "panchayat_id": pid,
                "village_code": norm_str(raw_code, 100),
                "village_name_english": norm_str(raw_name_en, 255),
                "village_name_local": norm_str(raw_name_local, 255),
                "rural_urban_area": norm_str(raw_ru, 1),
                "is_active": parse_bool_to_int(raw_active),
            }

            existing = existing_map.get(vid)
            if existing is None:
                self.log_info(
                    f"  [CREATE Village] id={vid} | dist={did} | blk={bid} | gp={pid} | name='{incoming['village_name_english']}'"
                )
                to_create.append(
                    MasterVillage(
                        village_id=vid,
                        created_at=now,
                        updated_at=now,
                        **incoming,
                    )
                )
            else:
                diffs = []
                for f in compare_fields:
                    old_val = getattr(existing, f)
                    new_val = incoming[f]
                    if old_val != new_val:
                        diffs.append(f"{f}: {old_val!r} -> {new_val!r}")
                        setattr(existing, f, new_val)

                if diffs:
                    existing.updated_at = now
                    to_update.append(existing)
                    self.log_info(
                        f"  [UPDATE Village] id={vid} ({incoming['village_name_english']}): "
                        + "; ".join(diffs)
                    )
                else:
                    unchanged += 1

            if idx % 20000 == 0:
                self.log_info(
                    f"  ...compared {idx}/{total_items} villages "
                    f"(create={len(to_create)}, update={len(to_update)}, unchanged={unchanged})"
                )

        if not dry_run:
            self.log_info(
                f"  Writing MasterVillage changes (create={len(to_create)}, update={len(to_update)})..."
            )
            with transaction.atomic():
                if to_create:
                    MasterVillage.objects.bulk_create(to_create, batch_size=batch_size)
                if to_update:
                    MasterVillage.objects.bulk_update(
                        to_update,
                        compare_fields + ["updated_at"],
                        batch_size=batch_size,
                    )

        self.log_ok(
            f"[SYNC 4/4 DONE] MasterVillage -> Created: {len(to_create)} | "
            f"Updated: {len(to_update)} | Unchanged: {unchanged} | "
            f"Skipped Orphans: {skipped_orphan}"
            + (" (DRY RUN)" if dry_run else "")
        )

    # ------------------------------------------------------------------
    # Main Entrypoint
    # ------------------------------------------------------------------

    def handle(self, *args, **options):
        started = time.monotonic()
        state_id = options["state_id"]
        fresh = options["fresh"]
        sync_only = options["sync_only"]
        dry_run = options["dry_run"]
        max_retries = options["retries"]
        read_timeout = options["timeout"]
        delay_sec = options["delay"]
        batch_size = options["batch_size"]

        storage_root = (
            Path(options["storage_dir"])
            if options["storage_dir"]
            else Path(settings.BASE_DIR) / "lokos_masterdata_sync"
        )
        storage_root.mkdir(parents=True, exist_ok=True)

        self.log_ok("=" * 78)
        self.log_ok(
            f"LOKOS MASTERDATA SYNC STARTED | State={state_id} | Storage={storage_root}"
            + (" | MODE=DRY-RUN" if dry_run else "")
        )
        self.log_ok("=" * 78)

        existing_folders = self._find_existing_json_folders(storage_root)
        target_folder = None
        should_download = True

        # Determine whether to reuse existing JSONs or wipe & download fresh
        if sync_only:
            if not existing_folders:
                raise CommandError(
                    f"--sync-only specified, but no *_json folder found in {storage_root}"
                )
            target_folder = existing_folders[0]
            should_download = False
            self.log_info(
                f"--sync-only active: Using latest existing JSON folder -> {target_folder}"
            )

        elif fresh:
            if existing_folders:
                self._cleanup_previous_folders(existing_folders)
            today_str = timezone.localdate().strftime("%Y-%m-%d")
            target_folder = storage_root / f"{today_str}_json"
            should_download = True
            self.log_info(
                f"--fresh active: Starting fresh download into -> {target_folder}"
            )

        else:
            # Interactive check when previous JSON folder exists
            if existing_folders:
                latest_existing = existing_folders[0]
                self.log_warn(
                    f"Existing LokOS JSON folder found: {latest_existing} "
                    f"(total previous folders: {len(existing_folders)})"
                )
                if sys.stdin.isatty():
                    answer = (
                        input(
                            f"\nPrevious API JSON data exists at '{latest_existing.name}'.\n"
                            "Do you want to start the DB sync process right away using this existing data?\n"
                            "  [y] Yes -> Skip download and start DB sync immediately\n"
                            "  [N] No  -> Delete previous JSON folder(s) and download fresh JSONs\n"
                            "Your choice [y/N]: "
                        )
                        .strip()
                        .lower()
                    )
                    if answer in ("y", "yes"):
                        target_folder = latest_existing
                        should_download = False
                        self.log_ok(
                            f"Proceeding directly to DB sync using: {target_folder}"
                        )
                    else:
                        self._cleanup_previous_folders(existing_folders)
                        today_str = timezone.localdate().strftime("%Y-%m-%d")
                        target_folder = storage_root / f"{today_str}_json"
                        should_download = True
                else:
                    # Non-TTY fallback (e.g. cron/systemd without --fresh)
                    self.log_warn(
                        "Non-interactive shell detected. Deleting previous JSON folders and downloading fresh data..."
                    )
                    self._cleanup_previous_folders(existing_folders)
                    today_str = timezone.localdate().strftime("%Y-%m-%d")
                    target_folder = storage_root / f"{today_str}_json"
                    should_download = True
            else:
                today_str = timezone.localdate().strftime("%Y-%m-%d")
                target_folder = storage_root / f"{today_str}_json"
                should_download = True

        # Phase 1: Download if needed
        permanent_failures = []
        if should_download:
            session = self._build_session()
            try:
                permanent_failures = self._download_all_jsons(
                    session=session,
                    state_id=state_id,
                    date_folder=target_folder,
                    max_retries=max_retries,
                    read_timeout=read_timeout,
                    delay_sec=delay_sec,
                )
            finally:
                session.close()

        # Phase 2: Load structured JSONs from disk
        (
            districts_map,
            blocks_map,
            panchayats_map,
            villages_map,
        ) = self._load_data_from_folder(target_folder, state_id)

        if not districts_map:
            raise CommandError(
                f"No district records found in {target_folder}. Aborting DB sync."
            )

        # Phase 3: Compare & Sync strictly in FK hierarchy order
        self.log_info("=" * 78)
        self.log_info("PHASE 3: COMPARING & SYNCING WITH MARIADB")
        self.log_info("=" * 78)

        self._sync_districts(districts_map, state_id, dry_run, batch_size)
        self._sync_blocks(blocks_map, state_id, dry_run, batch_size)
        self._sync_panchayats(panchayats_map, state_id, dry_run, batch_size)
        self._sync_villages(villages_map, state_id, dry_run, batch_size)

        elapsed = time.monotonic() - started
        self.log_ok("=" * 78)
        self.log_ok(
            f"ALL PHASES COMPLETED IN {elapsed:.2f}s | Folder: {target_folder}"
            + (
                f" | WARNING: {len(permanent_failures)} endpoint(s) failed during download"
                if permanent_failures
                else " | 0 download failures"
            )
        )
        self.log_ok("=" * 78)