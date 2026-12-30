# pragati_setu/TMS/management/commands/sync_lokos_beneficiaries.py
from datetime import timedelta
import time

from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone

from TMS.models import LokosSHGSyncTracker, TRBeneficiary
from TMS.services.lokos_beneficiary_sync import (
    build_lokos_session,
    fetch_shg_from_lokos,
    sync_shg_codes_batch,
    _parse_shg_members_map,
)


class Command(BaseCommand):
    help = (
        "Seeds new SHG codes from active TRBeneficiary records and syncs due SHGs "
        "against the LokOS SHG API in bounded chunks (safe for 5-minute systemd ticks)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=300,
            help="Maximum number of due SHGs to sync in this run (default: 300).",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=6,
            help="Concurrent HTTP worker threads for LokOS API calls (default: 6).",
        )
        parser.add_argument(
            "--ttl-hours",
            type=int,
            default=24,
            help="Re-sync interval in hours for SUCCESS SHGs (default: 24).",
        )
        parser.add_argument(
            "--max-retries",
            type=int,
            default=8,
            help="Maximum failure retry count before pausing an SHG (default: 8).",
        )
        parser.add_argument(
            "--http-retries",
            type=int,
            default=3,
            help="Per-request HTTP retries on 429/5xx/timeout (default: 3).",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=15,
            help="HTTP read timeout in seconds per LokOS API call (default: 15).",
        )
        parser.add_argument(
            "--shg-code",
            type=str,
            default=None,
            help="Sync a single specific lokos_shg_code immediately (ignores queue).",
        )
        parser.add_argument(
            "--seed-only",
            action="store_true",
            help="Only seed missing lokos_shg_codes into LokosSHGSyncTracker without calling LokOS.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Force update even if payload_hash has not changed.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview queue discovery and due SHGs without writing to MariaDB.",
        )

    def _seed_missing_shg_codes(self, dry_run=False):
        active_shg_codes = set(
            TRBeneficiary.objects.filter(
                is_active=True,
                training__is_active=True,
            )
            .exclude(lokos_shg_code__isnull=True)
            .exclude(lokos_shg_code="")
            .values_list("lokos_shg_code", flat=True)
            .distinct()
        )
        clean_active_codes = {c.strip() for c in active_shg_codes if c and c.strip()}

        existing_codes = set(
            LokosSHGSyncTracker.objects.values_list("lokos_shg_code", flat=True)
        )
        new_codes = sorted(clean_active_codes - existing_codes)

        if new_codes and not dry_run:
            LokosSHGSyncTracker.objects.bulk_create(
                [
                    LokosSHGSyncTracker(
                        lokos_shg_code=code,
                        sync_status="PENDING",
                        priority=1,
                        is_active=True,
                    )
                    for code in new_codes
                ],
                batch_size=1000,
                ignore_conflicts=True,
            )

        return len(clean_active_codes), len(new_codes)

    def _select_due_shg_codes(self, limit, ttl_hours, max_retries):
        now = timezone.now()
        ttl_cutoff = now - timedelta(hours=ttl_hours)

        due_q = (
            Q(sync_status="PENDING")
            | Q(
                sync_status="FAILED",
                retry_count__lt=max_retries,
                next_retry_at__lte=now,
            )
            | Q(
                sync_status="FAILED",
                retry_count__lt=max_retries,
                next_retry_at__isnull=True,
            )
            | Q(sync_status="SUCCESS", last_synced_at__lt=ttl_cutoff)
            | Q(sync_status="SUCCESS", last_synced_at__isnull=True)
            | Q(sync_status="NOT_FOUND", next_retry_at__lte=now)
        )

        return list(
            LokosSHGSyncTracker.objects.filter(due_q, is_active=True)
            .order_by("priority", F("last_synced_at").asc(nulls_first=True), "id")
            .values_list("lokos_shg_code", flat=True)[:limit]
        )

    def handle(self, *args, **options):
        t0 = time.monotonic()
        limit = max(1, options["limit"])
        workers = max(1, options["workers"])
        ttl_hours = max(1, options["ttl_hours"])
        max_retries = max(1, options["max_retries"])
        http_retries = max(1, options["http_retries"])
        read_timeout = max(3, options["timeout"])
        single_shg = (options.get("shg_code") or "").strip()
        seed_only = bool(options["seed_only"])
        force = bool(options["force"])
        dry_run = bool(options["dry_run"])

        ts_label = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
        self.stdout.write(
            f"[{ts_label}] Starting sync_lokos_beneficiaries "
            f"(limit={limit}, workers={workers}, ttl={ttl_hours}h, dry_run={dry_run})"
        )

        # Single-SHG direct mode
        if single_shg:
            if dry_run:
                session = build_lokos_session()
                try:
                    st, payload, err = fetch_shg_from_lokos(
                        session, single_shg, max_retries=http_retries
                    )
                finally:
                    session.close()
                if st != "OK":
                    self.stdout.write(
                        self.style.WARNING(
                            f"[DRY-RUN] SHG {single_shg} -> status={st}, error={err}"
                        )
                    )
                    return
                shg_name, members_map = _parse_shg_members_map(payload)
                local_cnt = TRBeneficiary.objects.filter(
                    is_active=True,
                    training__is_active=True,
                    lokos_shg_code=single_shg,
                ).count()
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[DRY-RUN] SHG {single_shg} ({shg_name}) -> "
                        f"API members: {len(members_map)} | Local active TRBeneficiary rows: {local_cnt}"
                    )
                )
                return

            results = sync_shg_codes_batch(
                [single_shg],
                force=force,
                cooldown_minutes=0,
                max_workers=1,
                max_retries=http_retries,
            )
            self.stdout.write(self.style.SUCCESS(f"Result: {results}"))
            return

        # 1. Queue Discovery (Seed any new SHG codes)
        total_active_shgs, newly_seeded = self._seed_missing_shg_codes(dry_run=dry_run)
        self.stdout.write(
            f"  Queue Discovery -> Active unique SHGs: {total_active_shgs:,} | "
            f"Newly seeded: {newly_seeded:,}" + (" (DRY RUN)" if dry_run else "")
        )

        if seed_only:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Seed-only completed in {time.monotonic() - t0:.2f}s."
                )
            )
            return

        # 2. Select Due SHGs
        due_codes = self._select_due_shg_codes(
            limit=limit,
            ttl_hours=ttl_hours,
            max_retries=max_retries,
        )

        if not due_codes:
            self.stdout.write(
                self.style.SUCCESS(
                    f"No due SHGs to sync right now. Completed in {time.monotonic() - t0:.2f}s."
                )
            )
            return

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f"[DRY-RUN] {len(due_codes)} due SHG(s) selected. "
                    f"First 10: {due_codes[:10]}"
                )
            )
            return

        self.stdout.write(
            f"  Selected {len(due_codes)} due SHG(s). Starting LokOS fetch "
            f"(workers={workers}, timeout={read_timeout}s)..."
        )
        self.stdout.flush()

        def _print_progress(done_idx, total_due, res):
            err_part = f" | error={res['error']}" if res.get("error") else ""
            self.stdout.write(
                f"  [{done_idx}/{total_due}] SHG {res['lokos_shg_code']} -> {res['status']} "
                f"| matched={res.get('beneficiaries_matched', 0)} "
                f"| updated={res.get('beneficiaries_updated', 0)} "
                f"| pld_flips={res.get('pld_transitions_logged', 0)}{err_part}"
            )
            self.stdout.flush()

        # 3. Execute Parallel Fetch + Main-Thread Atomic DB Commit
        results = sync_shg_codes_batch(
            due_codes,
            force=force,
            cooldown_minutes=0,
            max_workers=workers,
            max_retries=http_retries,
            timeout=(5, read_timeout),
            on_progress=_print_progress,
        )

        counts = {
            "SYNCED": 0,
            "UNCHANGED": 0,
            "NOT_FOUND": 0,
            "FAILED": 0,
            "beneficiaries_updated": 0,
            "pld_transitions_logged": 0,
        }
        for r in results:
            st = r["status"]
            if st in counts:
                counts[st] += 1
            counts["beneficiaries_updated"] += r.get("beneficiaries_updated", 0)
            counts["pld_transitions_logged"] += r.get("pld_transitions_logged", 0)

        elapsed = time.monotonic() - t0
        self.stdout.write(
            self.style.SUCCESS(
                f"Done in {elapsed:.2f}s | Processed: {len(due_codes)} SHGs | "
                f"Synced: {counts['SYNCED']} | Unchanged: {counts['UNCHANGED']} | "
                f"NotFound: {counts['NOT_FOUND']} | Failed: {counts['FAILED']} | "
                f"Beneficiaries Updated: {counts['beneficiaries_updated']} | "
                f"PLD Transitions Logged: {counts['pld_transitions_logged']}"
            )
        )