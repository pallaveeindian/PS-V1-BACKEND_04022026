# pragati_setu/TMS/services/lokos_beneficiary_sync.py
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
import hashlib
import json
import logging
import os
import random
import threading
import time

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from TMS.models import (
    BeneficiaryPLDTransitionLog,
    LokosSHGSyncTracker,
    TRBeneficiary,
)

logger = logging.getLogger(__name__)

LOKOS_SHG_API_URL = "https://apisetu.gov.in/mord/lokos/srv/v1/up/shg"

# Non-generic office-bearer roles prioritized over "Member"
OFFICE_BEARER_KEYWORDS = (
    "president",
    "secretary",
    "treasurer",
    "bookkeeper",
    "chairperson",
)

TRB_SYNC_UPDATE_FIELDS = [
    "lokos_shg_name",
    "relation",
    "relation_name",
    "designation",
    "pld_status",
    "mobile",
    "email",
    "education",
    "address",
    "pri_occupation",
    "sec_occupation",
    "tert_occupation",
    "remarks",
    "last_lokos_synced_at",
    "updated_at",
]


def _clean_str(val, max_len=None):
    if val is None:
        return ""
    s = str(val).strip()
    if max_len and len(s) > max_len:
        s = s[:max_len]
    return s


def parse_pld_to_bool(val):
    """Maps LokOS booleans and legacy DB strings to True / False / None."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return int(val) != 0
    s = str(val).strip().lower()
    if s in ("yes", "true", "1", "y"):
        return True
    if s in ("no", "false", "0", "n"):
        return False
    return None


def _extract_member_mobile(member_dict):
    phones = member_dict.get("member_phones") or []
    if not isinstance(phones, list) or not phones:
        return ""

    # Prefer is_default == 1, otherwise first non-empty phone_no
    default_phone = ""
    fallback_phone = ""
    for entry in phones:
        if not isinstance(entry, dict):
            continue
        raw_num = _clean_str(entry.get("phone_no"), max_len=20)
        if not raw_num:
            continue
        if not fallback_phone:
            fallback_phone = raw_num
        if entry.get("is_default") in (1, True, "1", "true", "True"):
            default_phone = raw_num
            break

    return default_phone or fallback_phone


def _extract_member_designation(member_dict, top_level_designations_map):
    member_code = _clean_str(member_dict.get("member_code"))
    candidates = []

    raw_list = member_dict.get("member_designations") or []
    if isinstance(raw_list, list):
        candidates.extend(c for c in raw_list if isinstance(c, dict))

    if member_code and member_code in top_level_designations_map:
        candidates.extend(top_level_designations_map[member_code])

    if not candidates:
        return ""

    def _rank(item):
        title = _clean_str(item.get("designation")).lower()
        is_sig = 1 if item.get("is_signatory") in (1, True, "1") else 0
        is_office_bearer = 1 if any(k in title for k in OFFICE_BEARER_KEYWORDS) else 0
        is_non_generic = 1 if (title and title != "member") else 0
        return (is_office_bearer, is_sig, is_non_generic)

    best = max(candidates, key=_rank)
    return _clean_str(best.get("designation"), max_len=255)


def _extract_member_address(member_dict, shg_addresses):
    addr_list = member_dict.get("member_addresses") or []
    addr = addr_list[0] if (isinstance(addr_list, list) and addr_list and isinstance(addr_list[0], dict)) else None

    if not addr and isinstance(shg_addresses, list) and shg_addresses and isinstance(shg_addresses[0], dict):
        addr = shg_addresses[0]

    if not addr:
        return ""

    parts = [
        _clean_str(addr.get("address_line1")),
        _clean_str(addr.get("address_line2")),
        _clean_str(addr.get("landmark")),
        _clean_str(addr.get("village_name")),
        _clean_str(addr.get("panchayat_name")),
        _clean_str(addr.get("block_name")),
        _clean_str(addr.get("district_name")),
        _clean_str(addr.get("postal_code")),
    ]

    # Deduplicate consecutive identical tokens while preserving order
    cleaned_parts = []
    for p in parts:
        if not p:
            continue
        if cleaned_parts and cleaned_parts[-1].lower() == p.lower():
            continue
        cleaned_parts.append(p)

    return ", ".join(cleaned_parts)


def compute_shg_payload_hash(shg_payload):
    """Deterministic SHA-256 over relevant SHG & member fields to skip unchanged writes."""
    relevant = {
        "shg_name": _clean_str(shg_payload.get("shg_name")),
        "updated_date": _clean_str(shg_payload.get("updated_date")),
        "shg_addresses": shg_payload.get("shg_addresses") or [],
        "member_designations": shg_payload.get("member_designations") or [],
        "shg_members": shg_payload.get("shg_members") or [],
    }
    raw_bytes = json.dumps(relevant, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw_bytes).hexdigest()


def build_lokos_session():
    client_id = getattr(settings, "APISETU_CLIENT_ID", None) or os.getenv("APISETU_CLIENT_ID", "")
    api_key = getattr(settings, "APISETU_API_KEY", None) or os.getenv("APISETU_API_KEY", "")

    session = requests.Session()
    session.headers.update(
        {
            "accept": "application/json",
            "scope": "members",
            "X-APISETU-CLIENTID": client_id,
            "X-APISETU-APIKEY": api_key,
            "User-Agent": "PragatiSetu-LokOS-BeneficiarySync/1.0",
        }
    )
    return session


def fetch_shg_from_lokos(
    session, shg_code, max_retries=3, timeout=(5, 15), stop_event=None
):
    """
    Fetches a single SHG JSON from API Setu with dynamic `ts` and exponential backoff.
    Returns tuple: (status_str, payload_or_none, error_or_none)
      status_str in {"OK", "NOT_FOUND", "FAILED"}
    """
    last_error = None
    for attempt in range(1, max_retries + 1):
        if stop_event is not None and stop_event.is_set():
            return ("FAILED", None, "Cancelled by user interrupt.")

        params = {
            "shg_code": shg_code,
            "ts": str(int(time.time() * 1000)),
        }
        try:
            resp = session.get(LOKOS_SHG_API_URL, params=params, timeout=timeout)

            if resp.status_code == 404:
                return ("NOT_FOUND", None, "SHG not found in LokOS (HTTP 404).")

            if resp.status_code in (429, 500, 502, 503, 504):
                last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
                if attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    wait_sec = (
                        min(15.0, float(retry_after))
                        if (retry_after and str(retry_after).isdigit())
                        else min(15.0, (1.5 ** attempt) + random.uniform(0.2, 0.8))
                    )
                    if stop_event is not None:
                        if stop_event.wait(wait_sec):
                            return ("FAILED", None, "Cancelled by user interrupt.")
                    else:
                        time.sleep(wait_sec)
                    continue
                return ("FAILED", None, last_error)

            if resp.status_code != 200:
                return ("FAILED", None, f"HTTP {resp.status_code}: {resp.text[:300]}")

            if not resp.content or not resp.text.strip():
                return ("NOT_FOUND", None, "Empty response returned by LokOS API.")

            data = resp.json()
            if not isinstance(data, dict) or (
                not data.get("shg_code") and not data.get("shg_members")
            ):
                return ("NOT_FOUND", None, "LokOS returned empty/unrecognized SHG payload.")

            return ("OK", data, None)

        except (requests.exceptions.RequestException, ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            if attempt < max_retries:
                wait_sec = min(15.0, (1.5 ** attempt) + random.uniform(0.2, 0.8))
                if stop_event is not None:
                    if stop_event.wait(wait_sec):
                        return ("FAILED", None, "Cancelled by user interrupt.")
                else:
                    time.sleep(wait_sec)
            else:
                return ("FAILED", None, last_error)

    return ("FAILED", None, last_error or "Unknown fetch error")


def _parse_shg_members_map(shg_payload):
    shg_name = _clean_str(shg_payload.get("shg_name"), max_len=255)
    shg_addresses = shg_payload.get("shg_addresses") or []

    # Index top-level member_designations by member_code as fallback
    top_desig_map = defaultdict(list)
    for d in shg_payload.get("member_designations") or []:
        if isinstance(d, dict):
            mc = _clean_str(d.get("member_code"))
            if mc:
                top_desig_map[mc].append(d)

    members_map = {}
    for member in shg_payload.get("shg_members") or []:
        if not isinstance(member, dict):
            continue
        m_code = _clean_str(member.get("member_code"), max_len=100)
        if not m_code:
            continue

        pld_bool = parse_pld_to_bool(member.get("pld_status"))
        members_map[m_code] = {
            "lokos_shg_name": shg_name,
            "member_name": _clean_str(member.get("member_name"), max_len=255),
            "relation": _clean_str(member.get("father_husband"), max_len=255),
            "relation_name": _clean_str(member.get("relation_name"), max_len=255),
            "designation": _extract_member_designation(member, top_desig_map),
            "pld_bool": pld_bool,
            "pld_status": ("YES" if pld_bool else "NO") if pld_bool is not None else "",
            "mobile": _extract_member_mobile(member),
            "email": _clean_str(member.get("email"), max_len=254),
            "education": _clean_str(member.get("education"), max_len=255),
            "address": _extract_member_address(member, shg_addresses),
            "pri_occupation": _clean_str(member.get("primary_occupation"), max_len=255),
            "sec_occupation": _clean_str(member.get("secondary_occupation"), max_len=255),
            "tert_occupation": _clean_str(member.get("tertiary_occupation"), max_len=255),
            "remarks": _clean_str(member.get("remarks")),
            "lokos_member_updated_date": _clean_str(member.get("updated_date"), max_len=50),
        }

    return shg_name, members_map


def apply_shg_payload_to_db(shg_code, tracker, fetch_status, shg_payload, fetch_error, force=False, by_user=None):
    """
    Applies a fetched LokOS SHG payload to MariaDB atomically (main thread only):
    - Updates all active TRBeneficiary rows for this SHG.
    - Emits exactly ONE BeneficiaryPLDTransitionLog per unique member PLD flip.
    - Updates LokosSHGSyncTracker state, payload_hash, and retry schedule.
    """
    now = timezone.now()

    if fetch_status == "NOT_FOUND":
        with transaction.atomic():
            tracker.sync_status = "NOT_FOUND"
            tracker.priority = 5
            tracker.last_synced_at = now
            tracker.next_retry_at = now + timedelta(days=7)
            tracker.last_error = (fetch_error or "Not found in LokOS")[:2000]
            tracker.updated_by = by_user
            tracker.save(
                update_fields=[
                    "sync_status",
                    "priority",
                    "last_synced_at",
                    "next_retry_at",
                    "last_error",
                    "updated_by",
                    "updated_at",
                ]
            )
        return {
            "lokos_shg_code": shg_code,
            "status": "NOT_FOUND",
            "beneficiaries_matched": 0,
            "beneficiaries_updated": 0,
            "pld_transitions_logged": 0,
            "error": fetch_error,
        }

    if fetch_status != "OK" or not shg_payload:
        next_retry_count = (tracker.retry_count or 0) + 1
        backoff_minutes = min(360, 5 * (2 ** min(next_retry_count, 7)))
        with transaction.atomic():
            tracker.sync_status = "FAILED"
            tracker.retry_count = next_retry_count
            tracker.next_retry_at = now + timedelta(minutes=backoff_minutes)
            tracker.last_error = (fetch_error or "LokOS fetch failed")[:2000]
            tracker.updated_by = by_user
            tracker.save(
                update_fields=[
                    "sync_status",
                    "retry_count",
                    "next_retry_at",
                    "last_error",
                    "updated_by",
                    "updated_at",
                ]
            )
        return {
            "lokos_shg_code": shg_code,
            "status": "FAILED",
            "beneficiaries_matched": 0,
            "beneficiaries_updated": 0,
            "pld_transitions_logged": 0,
            "error": fetch_error,
        }

    new_hash = compute_shg_payload_hash(shg_payload)
    lokos_shg_updated = _clean_str(shg_payload.get("updated_date"), max_len=50)

    # Check whether any active TRBeneficiary in this SHG has never been synced yet
    has_unsynced_rows = TRBeneficiary.objects.filter(
        is_active=True,
        training__is_active=True,
        lokos_shg_code=shg_code,
        last_lokos_synced_at__isnull=True,
    ).exists()

    # Fast hash short-circuit when payload is identical & no new unsynced TRBeneficiary rows exist
    if (
        not force
        and not has_unsynced_rows
        and tracker.sync_status == "SUCCESS"
        and tracker.payload_hash == new_hash
    ):
        with transaction.atomic():
            tracker.last_synced_at = now
            tracker.priority = 5
            tracker.retry_count = 0
            tracker.next_retry_at = None
            tracker.last_error = None
            tracker.updated_by = by_user
            tracker.save(
                update_fields=[
                    "last_synced_at",
                    "priority",
                    "retry_count",
                    "next_retry_at",
                    "last_error",
                    "updated_by",
                    "updated_at",
                ]
            )
        return {
            "lokos_shg_code": shg_code,
            "status": "UNCHANGED",
            "beneficiaries_matched": 0,
            "beneficiaries_updated": 0,
            "pld_transitions_logged": 0,
            "error": None,
        }

    shg_name, members_map = _parse_shg_members_map(shg_payload)
    is_initial_sync = tracker.last_synced_at is None

    # Fetch all active TRBeneficiary registrations for this SHG in ONE indexed query
    active_trbs = list(
        TRBeneficiary.objects.filter(
            is_active=True,
            training__is_active=True,
            lokos_shg_code=shg_code,
        )
    )

    trbs_by_member = defaultdict(list)
    for row in active_trbs:
        m_code = _clean_str(row.lokos_member_code)
        if m_code:
            trbs_by_member[m_code].append(row)

    rows_to_update = []
    transitions_to_create = []
    matched_members_count = 0

    for m_code, member_rows in trbs_by_member.items():
        incoming = members_map.get(m_code)
        if not incoming:
            continue

        matched_members_count += 1

        # Pick the most recent row as canonical baseline for deduplicated PLD transition tracking
        canonical_row = max(
            member_rows,
            key=lambda r: (
                r.last_lokos_synced_at or r.updated_at or r.registered_on or now,
                r.id,
            ),
        )

        old_pld_bool = parse_pld_to_bool(canonical_row.pld_status)
        new_pld_bool = incoming["pld_bool"]

        if (
            old_pld_bool is not None
            and new_pld_bool is not None
            and old_pld_bool != new_pld_bool
        ):
            t_type = (
                "FALSE_TO_TRUE"
                if (not old_pld_bool and new_pld_bool)
                else "TRUE_TO_FALSE"
            )
            transitions_to_create.append(
                BeneficiaryPLDTransitionLog(
                    lokos_shg_code=shg_code,
                    lokos_shg_name=shg_name or canonical_row.lokos_shg_name,
                    lokos_member_code=m_code,
                    member_name=incoming["member_name"] or canonical_row.member_name,
                    tr_beneficiary=canonical_row,
                    district_id=canonical_row.district_id,
                    block_id=canonical_row.block_id,
                    panchayat_id=canonical_row.panchayat_id,
                    village_id=canonical_row.village_id,
                    previous_pld_status=old_pld_bool,
                    new_pld_status=new_pld_bool,
                    transition_type=t_type,
                    transitioned_at=now,
                    lokos_member_updated_date=incoming["lokos_member_updated_date"] or None,
                    pri_occupation=incoming["pri_occupation"] or canonical_row.pri_occupation,
                    sec_occupation=incoming["sec_occupation"] or canonical_row.sec_occupation,
                    tert_occupation=incoming["tert_occupation"] or canonical_row.tert_occupation,
                    prev_pri_occupation=canonical_row.pri_occupation,
                    prev_sec_occupation=canonical_row.sec_occupation,
                    prev_tert_occupation=canonical_row.tert_occupation,
                    is_initial_sync=is_initial_sync,
                    created_by=by_user,
                    is_active=True,
                )
            )

        # Apply Phase 2 field mapping & non-destructive rules to EVERY active TRBeneficiary row
        for row in member_rows:
            changed = False

            # Non-destructive string fields (update only when LokOS supplies a non-empty value)
            non_destructive_fields = (
                ("lokos_shg_name", incoming["lokos_shg_name"]),
                ("relation", incoming["relation"]),
                ("relation_name", incoming["relation_name"]),
                ("designation", incoming["designation"]),
                ("mobile", incoming["mobile"]),
                ("email", incoming["email"]),
                ("education", incoming["education"]),
                ("address", incoming["address"]),
                ("pri_occupation", incoming["pri_occupation"]),
                ("sec_occupation", incoming["sec_occupation"]),
                ("tert_occupation", incoming["tert_occupation"]),
            )
            for field_name, new_val in non_destructive_fields:
                if new_val and (getattr(row, field_name) or "") != new_val:
                    setattr(row, field_name, new_val)
                    changed = True

            # PLD status normalized strictly to "YES" / "NO"
            if incoming["pld_status"] and (row.pld_status or "").strip().upper() != incoming["pld_status"]:
                row.pld_status = incoming["pld_status"]
                changed = True

            # Remarks: never overwrite existing user-entered remarks
            if incoming["remarks"] and not (row.remarks or "").strip():
                row.remarks = incoming["remarks"]
                changed = True

            # Always stamp last_lokos_synced_at if changed or never stamped before
            if changed or row.last_lokos_synced_at is None:
                row.last_lokos_synced_at = now
                row.updated_at = now
                rows_to_update.append(row)

    with transaction.atomic():
        if rows_to_update:
            TRBeneficiary.objects.bulk_update(
                rows_to_update,
                TRB_SYNC_UPDATE_FIELDS,
                batch_size=500,
            )
        if transitions_to_create:
            BeneficiaryPLDTransitionLog.objects.bulk_create(
                transitions_to_create,
                batch_size=500,
            )

        tracker.sync_status = "SUCCESS"
        tracker.priority = 5
        tracker.last_synced_at = now
        tracker.next_retry_at = None
        tracker.retry_count = 0
        tracker.lokos_shg_updated_date = lokos_shg_updated or None
        tracker.payload_hash = new_hash
        tracker.last_error = None
        tracker.updated_by = by_user
        tracker.save(
            update_fields=[
                "sync_status",
                "priority",
                "last_synced_at",
                "next_retry_at",
                "retry_count",
                "lokos_shg_updated_date",
                "payload_hash",
                "last_error",
                "updated_by",
                "updated_at",
            ]
        )

    return {
        "lokos_shg_code": shg_code,
        "status": "SYNCED",
        "beneficiaries_matched": matched_members_count,
        "beneficiaries_updated": len(rows_to_update),
        "pld_transitions_logged": len(transitions_to_create),
        "error": None,
    }


def sync_shg_codes_batch(
    shg_codes,
    *,
    force=False,
    cooldown_minutes=10,
    max_workers=6,
    max_retries=3,
    timeout=(5, 15),
    on_progress=None,
    by_user=None,
):
    """
    Syncs a list of unique lokos_shg_codes immediately:
    1. Ensures tracker rows exist for all codes.
    2. Respects cooldown (unless force=True or unsynced TRBeneficiary rows exist).
    3. Fetches due SHGs in parallel via ThreadPoolExecutor (HTTP I/O only).
    4. Commits DB updates sequentially on the main thread (single DB connection).
    """
    clean_codes = list(
        dict.fromkeys(c.strip() for c in shg_codes if c and str(c).strip())
    )
    if not clean_codes:
        return []

    now = timezone.now()
    cooldown_cutoff = now - timedelta(minutes=cooldown_minutes) if cooldown_minutes else None

    # 1. Ensure tracker rows exist
    existing_trackers = {
        t.lokos_shg_code: t
        for t in LokosSHGSyncTracker.objects.filter(lokos_shg_code__in=clean_codes)
    }
    missing_codes = [c for c in clean_codes if c not in existing_trackers]
    if missing_codes:
        LokosSHGSyncTracker.objects.bulk_create(
            [
                LokosSHGSyncTracker(
                    lokos_shg_code=c,
                    sync_status="PENDING",
                    priority=1,
                    created_by=by_user,
                    is_active=True,
                )
                for c in missing_codes
            ],
            ignore_conflicts=True,
        )
        existing_trackers = {
            t.lokos_shg_code: t
            for t in LokosSHGSyncTracker.objects.filter(lokos_shg_code__in=clean_codes)
        }

    # Check which SHGs have unsynced TRBeneficiary rows (bypass cooldown for fresh TRs)
    unsynced_shg_set = set(
        TRBeneficiary.objects.filter(
            is_active=True,
            training__is_active=True,
            lokos_shg_code__in=clean_codes,
            last_lokos_synced_at__isnull=True,
        )
        .values_list("lokos_shg_code", flat=True)
        .distinct()
    )

    results = []
    due_codes = []

    for code in clean_codes:
        tracker = existing_trackers[code]
        within_cooldown = (
            not force
            and cooldown_cutoff is not None
            and code not in unsynced_shg_set
            and tracker.sync_status == "SUCCESS"
            and tracker.last_synced_at is not None
            and tracker.last_synced_at >= cooldown_cutoff
        )
        if within_cooldown:
            results.append(
                {
                    "lokos_shg_code": code,
                    "status": "SKIPPED_COOLDOWN",
                    "last_synced_at": tracker.last_synced_at.isoformat(),
                    "beneficiaries_matched": 0,
                    "beneficiaries_updated": 0,
                    "pld_transitions_logged": 0,
                    "error": None,
                }
            )
        else:
            due_codes.append(code)

    if not due_codes:
        return results

    # 2. Fetch in parallel (thread-local HTTP sessions) & commit immediately on main thread
    thread_local = threading.local()
    created_sessions = []
    sessions_lock = threading.Lock()
    stop_event = threading.Event()

    def _worker_fetch(code):
        if stop_event.is_set():
            return ("FAILED", None, "Cancelled by user interrupt.")
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = build_lokos_session()
            thread_local.session = sess
            with sessions_lock:
                created_sessions.append(sess)
        return fetch_shg_from_lokos(
            sess,
            code,
            max_retries=max_retries,
            timeout=timeout,
            stop_event=stop_event,
        )

    worker_count = max(1, min(max_workers, len(due_codes)))
    total_due = len(due_codes)
    completed_count = 0
    executor = ThreadPoolExecutor(max_workers=worker_count)

    try:
        future_to_code = {
            executor.submit(_worker_fetch, code): code for code in due_codes
        }
        for future in as_completed(future_to_code):
            code = future_to_code[future]
            try:
                fetch_status, payload, fetch_error = future.result()
            except Exception as exc:
                fetch_status, payload, fetch_error = ("FAILED", None, str(exc))

            # Main-thread atomic DB commit as each SHG completes (single DB connection)
            res = apply_shg_payload_to_db(
                shg_code=code,
                tracker=existing_trackers[code],
                fetch_status=fetch_status,
                shg_payload=payload,
                fetch_error=fetch_error,
                force=force,
                by_user=by_user,
            )
            results.append(res)
            completed_count += 1

            if on_progress is not None:
                on_progress(completed_count, total_due, res)
    except KeyboardInterrupt:
        stop_event.set()
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
    finally:
        stop_event.set()
        for sess in created_sessions:
            try:
                sess.close()
            except Exception:
                pass

    return results