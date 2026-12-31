# pragati_setu/TMS/api/LokosBeneficiarySync/views.py
import logging

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from TMS.models import LokosSHGSyncTracker, TRBeneficiary, TrainingRequest
from TMS.services.lokos_beneficiary_sync import sync_shg_codes_batch
from .serializers import LokosOnDemandSyncSerializer

logger = logging.getLogger(__name__)


class LokosOnDemandSHGSyncAPIView(APIView):
    """
    On-Demand Instant Sync API for TRBeneficiary records from LokOS SHG API.
    Accepts single or bulk `lokos_shg_code(s)` and/or `training_request_id(s)`.
    Enforces a 10-minute cooldown per SHG unless `force=true` or unsynced rows exist.
    """

    permission_classes = [IsAuthenticated]

    COOLDOWN_MINUTES = 10
    MAX_SYNC_SHGS_PER_REQUEST = 50
    HTTP_WORKERS = 6

    def _enqueue_overflow_shgs(self, overflow_codes, by_user):
        if not overflow_codes:
            return
        existing = set(
            LokosSHGSyncTracker.objects.filter(
                lokos_shg_code__in=overflow_codes
            ).values_list("lokos_shg_code", flat=True)
        )
        new_codes = [c for c in overflow_codes if c not in existing]
        if new_codes:
            LokosSHGSyncTracker.objects.bulk_create(
                [
                    LokosSHGSyncTracker(
                        lokos_shg_code=c,
                        sync_status="PENDING",
                        priority=1,
                        created_by=by_user,
                        is_active=True,
                    )
                    for c in new_codes
                ],
                ignore_conflicts=True,
            )
        if existing:
            LokosSHGSyncTracker.objects.filter(
                lokos_shg_code__in=existing
            ).update(
                sync_status="PENDING",
                priority=1,
                next_retry_at=None,
                retry_count=0,
                is_active=True,
                updated_by=by_user,
                updated_at=timezone.now(),
            )

    def post(self, request, *args, **kwargs):
        serializer = LokosOnDemandSyncSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        explicit_shg_codes = validated["resolved_shg_codes"]
        tr_ids = validated["resolved_tr_ids"]
        force = validated["force"]
        auth_user = (
            request.user if getattr(request.user, "is_authenticated", False) else None
        )

        # 1. Resolve SHG codes from active Training Requests (if provided)
        tr_shg_codes = []
        missing_tr_ids = []
        if tr_ids:
            valid_tr_ids = set(
                TrainingRequest.objects.filter(
                    id__in=tr_ids,
                    is_active=True,
                ).values_list("id", flat=True)
            )
            missing_tr_ids = [tid for tid in tr_ids if tid not in valid_tr_ids]

            if valid_tr_ids:
                tr_shg_codes = list(
                    TRBeneficiary.objects.filter(
                        training_id__in=valid_tr_ids,
                        is_active=True,
                        training__is_active=True,
                    )
                    .exclude(lokos_shg_code__isnull=True)
                    .exclude(lokos_shg_code="")
                    .values_list("lokos_shg_code", flat=True)
                    .distinct()
                )

        # 2. Merge & Deduplicate All Target SHG Codes
        all_shg_codes = list(
            dict.fromkeys(
                [c.strip() for c in (explicit_shg_codes + tr_shg_codes) if c and c.strip()]
            )
        )

        if not all_shg_codes:
            return Response(
                {
                    "status": "no_shgs_found",
                    "message": "No active SHG codes found for the provided input.",
                    "missing_training_request_ids": missing_tr_ids,
                    "total_shgs_requested": 0,
                    "results": [],
                },
                status=status.HTTP_200_OK,
            )

        # 3. Split Immediate Sync vs. Background Overflow (Protects Gunicorn Workers)
        immediate_codes = all_shg_codes[: self.MAX_SYNC_SHGS_PER_REQUEST]
        overflow_codes = all_shg_codes[self.MAX_SYNC_SHGS_PER_REQUEST :]

        if overflow_codes:
            self._enqueue_overflow_shgs(overflow_codes, by_user=auth_user)

        # 4. Run Immediate Sync
        try:
            sync_results = sync_shg_codes_batch(
                immediate_codes,
                force=force,
                cooldown_minutes=self.COOLDOWN_MINUTES,
                max_workers=self.HTTP_WORKERS,
                max_retries=3,
                by_user=auth_user,
            )
        except Exception as exc:
            logger.exception("LokOS on-demand SHG sync failed: %s", exc)
            return Response(
                {
                    "error": "Failed to execute LokOS on-demand sync.",
                    "detail": str(exc),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # 5. Aggregate Summary Counts
        counts = {
            "synced": 0,
            "unchanged": 0,
            "skipped_cooldown": 0,
            "not_found": 0,
            "failed": 0,
            "queued_for_background": len(overflow_codes),
            "total_beneficiaries_updated": 0,
            "total_pld_transitions_logged": 0,
        }

        for r in sync_results:
            st = r["status"]
            if st == "SYNCED":
                counts["synced"] += 1
            elif st == "UNCHANGED":
                counts["unchanged"] += 1
            elif st == "SKIPPED_COOLDOWN":
                counts["skipped_cooldown"] += 1
            elif st == "NOT_FOUND":
                counts["not_found"] += 1
            elif st == "FAILED":
                counts["failed"] += 1

            counts["total_beneficiaries_updated"] += r.get("beneficiaries_updated", 0)
            counts["total_pld_transitions_logged"] += r.get("pld_transitions_logged", 0)

        return Response(
            {
                "status": "success",
                "total_shgs_requested": len(all_shg_codes),
                "processed_immediately": len(immediate_codes),
                "missing_training_request_ids": missing_tr_ids,
                "cooldown_minutes": self.COOLDOWN_MINUTES,
                "summary": counts,
                "results": sync_results,
                "queued_overflow_shg_codes": overflow_codes,
            },
            status=status.HTTP_200_OK,
        )