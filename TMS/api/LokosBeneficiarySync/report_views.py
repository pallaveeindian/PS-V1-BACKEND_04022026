# pragati_setu/TMS/api/LokosBeneficiarySync/report_views.py
from datetime import datetime, time as dt_time, timedelta
import io
import math

from django.db.models import Count, Max, Min, Q
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from TMS.models import (
    BeneficiaryPLDTransitionLog,
    LokosSHGSyncTracker,
    TRBeneficiary,
)
from .serializers import (
    LokosSyncHealthQuerySerializer,
    PLDTransitionReportQuerySerializer,
)


PLD_REPORT_COLUMNS = [
    ("__sno__", "S.No.", 9, False),
    ("transitioned_at", "Transition Timestamp (IST)", 22, False),
    ("transition_type", "Transition Type", 18, False),
    ("previous_pld_status", "Previous PLD", 14, False),
    ("new_pld_status", "New PLD", 12, False),
    ("is_initial_sync", "Initial Backfill Sync?", 20, False),
    ("lokos_member_updated_date", "LokOS Member Updated Date", 24, True),
    ("lokos_shg_code", "LokOS SHG Code", 20, True),
    ("lokos_shg_name", "LokOS SHG Name", 28, False),
    ("lokos_member_code", "LokOS Member Code", 20, True),
    ("member_name", "Member Name", 24, False),
    ("district_name_en", "District", 20, False),
    ("block_name_en", "Block", 20, False),
    ("panchayat_name_en", "Panchayat", 22, False),
    ("village_name_english", "Village", 22, False),
    ("pri_occupation", "Primary Occupation (At Transition)", 28, False),
    ("sec_occupation", "Secondary Occupation (At Transition)", 28, False),
    ("tert_occupation", "Tertiary Occupation (At Transition)", 28, False),
    ("prev_pri_occupation", "Previous Primary Occupation", 26, False),
    ("prev_sec_occupation", "Previous Secondary Occupation", 26, False),
    ("prev_tert_occupation", "Previous Tertiary Occupation", 26, False),
]

PLD_VALUE_FIELDS = (
    "id",
    "tr_beneficiary_id",
    "lokos_shg_code",
    "lokos_shg_name",
    "lokos_member_code",
    "member_name",
    "district_id",
    "district__district_name_en",
    "block_id",
    "block__block_name_en",
    "panchayat_id",
    "panchayat__panchayat_name_en",
    "village_id",
    "village__village_name_english",
    "previous_pld_status",
    "new_pld_status",
    "transition_type",
    "transitioned_at",
    "lokos_member_updated_date",
    "pri_occupation",
    "sec_occupation",
    "tert_occupation",
    "prev_pri_occupation",
    "prev_sec_occupation",
    "prev_tert_occupation",
    "is_initial_sync",
)


def _clean_excel_text(val):
    if val is None:
        return ""
    return ILLEGAL_CHARACTERS_RE.sub("", str(val))


# ==============================================================================
# 1. PLD TRANSITION REPORT API (GET /api/v1/tms/reports/pld-transitions/)
# ==============================================================================
class PLDTransitionReportAPIView(APIView):
    """
    Read-only reporting API for Beneficiary PLD status transitions
    (FALSE_TO_TRUE / TRUE_TO_FALSE) with exact transition timestamps and
    all 3 occupations captured at the time of transition.
    Supports pagination (default 25/page, custom page_size, or ALL)
    and full decorated Excel export (?export=excel).
    """

    permission_classes = [IsAuthenticated]

    def _build_queryset(self, validated):
        qs = BeneficiaryPLDTransitionLog.objects.filter(is_active=True)

        current_tz = timezone.get_current_timezone()
        if validated["parsed_from_date"]:
            start_dt = timezone.make_aware(
                datetime.combine(validated["parsed_from_date"], dt_time.min),
                current_tz,
            )
            qs = qs.filter(transitioned_at__gte=start_dt)

        if validated["parsed_to_date"]:
            end_dt = timezone.make_aware(
                datetime.combine(validated["parsed_to_date"], dt_time.max),
                current_tz,
            )
            qs = qs.filter(transitioned_at__lte=end_dt)

        if validated["transition_type"]:
            qs = qs.filter(transition_type=validated["transition_type"])

        if validated["district_ids"]:
            qs = qs.filter(district_id__in=validated["district_ids"])

        if validated["block_ids"]:
            qs = qs.filter(block_id__in=validated["block_ids"])

        if validated["exclude_initial_sync"]:
            qs = qs.filter(is_initial_sync=False)

        if validated["search"]:
            term = validated["search"]
            qs = qs.filter(
                Q(member_name__icontains=term)
                | Q(lokos_member_code__icontains=term)
                | Q(lokos_shg_code__icontains=term)
                | Q(lokos_shg_name__icontains=term)
            )

        return qs.order_by("-transitioned_at", "-id")

    def _format_row(self, row):
        return {
            "id": row["id"],
            "tr_beneficiary_id": row["tr_beneficiary_id"],
            "lokos_shg_code": row["lokos_shg_code"],
            "lokos_shg_name": row["lokos_shg_name"],
            "lokos_member_code": row["lokos_member_code"],
            "member_name": row["member_name"],
            "district_id": row["district_id"],
            "district_name_en": row["district__district_name_en"],
            "block_id": row["block_id"],
            "block_name_en": row["block__block_name_en"],
            "panchayat_id": row["panchayat_id"],
            "panchayat_name_en": row["panchayat__panchayat_name_en"],
            "village_id": row["village_id"],
            "village_name_english": row["village__village_name_english"],
            "previous_pld_status": "YES" if row["previous_pld_status"] else "NO",
            "new_pld_status": "YES" if row["new_pld_status"] else "NO",
            "transition_type": row["transition_type"],
            "transitioned_at": row["transitioned_at"],
            "lokos_member_updated_date": row["lokos_member_updated_date"],
            "pri_occupation": row["pri_occupation"],
            "sec_occupation": row["sec_occupation"],
            "tert_occupation": row["tert_occupation"],
            "prev_pri_occupation": row["prev_pri_occupation"],
            "prev_sec_occupation": row["prev_sec_occupation"],
            "prev_tert_occupation": row["prev_tert_occupation"],
            "is_initial_sync": row["is_initial_sync"],
        }

    def _build_excel_response(self, qs, validated, summary_counts):
        total_count = summary_counts["total_transitions"]
        total_cols = len(PLD_REPORT_COLUMNS)
        last_col_letter = get_column_letter(total_cols)

        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title="PLD_Transitions")
        ws.sheet_properties.tabColor = "1E3A8A"

        for idx, (_, _, width, _) in enumerate(PLD_REPORT_COLUMNS, start=1):
            ws.column_dimensions[get_column_letter(idx)].width = width

        ws.freeze_panes = "A5"
        ws.auto_filter.ref = f"A4:{last_col_letter}{max(4, 4 + total_count)}"

        # Styling Palette
        navy_fill = PatternFill("solid", fgColor="1E3A8A")
        sub_fill = PatternFill("solid", fgColor="EBF2FE")
        hdr_trans_fill = PatternFill("solid", fgColor="1D4ED8")
        hdr_occ_fill = PatternFill("solid", fgColor="0F766E")
        zebra_fill = PatternFill("solid", fgColor="F8FAFC")
        white_fill = PatternFill("solid", fgColor="FFFFFF")
        green_badge_fill = PatternFill("solid", fgColor="DCFCE7")
        red_badge_fill = PatternFill("solid", fgColor="FEE2E2")

        title_font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
        sub_font = Font(name="Calibri", size=10, bold=True, color="1E3A8A")
        note_font = Font(name="Calibri", size=9, italic=True, color="475569")
        hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        data_font = Font(name="Calibri", size=10, color="0F172A")
        green_font = Font(name="Calibri", size=10, bold=True, color="166534")
        red_font = Font(name="Calibri", size=10, bold=True, color="991B1B")

        thin_side = Side(style="thin", color="CBD5E1")
        med_navy = Side(style="medium", color="0F172A")
        data_border = Border(
            left=thin_side, right=thin_side, top=thin_side, bottom=thin_side
        )
        hdr_border = Border(
            left=thin_side, right=thin_side, top=thin_side, bottom=med_navy
        )

        align_left = Alignment(vertical="center", horizontal="left")
        align_center = Alignment(vertical="center", horizontal="center")
        align_hdr = Alignment(vertical="center", horizontal="center", wrap_text=True)

        # Row 1: Title
        row1 = []
        for i in range(total_cols):
            cell = WriteOnlyCell(
                ws,
                value=(
                    "PRAGATI SETU TMS — BENEFICIARY PLD STATUS TRANSITION REPORT"
                    if i == 0
                    else ""
                ),
            )
            cell.fill = navy_fill
            cell.font = title_font
            cell.alignment = align_left
            row1.append(cell)
        ws.append(row1)

        # Row 2: Subtitle & Totals
        generated_str = timezone.localtime().strftime("%d-%b-%Y %I:%M %p IST")
        date_range_str = (
            f"{validated['parsed_from_date'] or 'Start'} to {validated['parsed_to_date'] or 'Present'}"
        )
        subtitle = (
            f"Date Range: {date_range_str}   |   "
            f"Total: {total_count:,}   |   "
            f"FALSE -> TRUE (Became PLD): {summary_counts['false_to_true']:,}   |   "
            f"TRUE -> FALSE (Removed): {summary_counts['true_to_false']:,}   |   "
            f"Exclude Initial Sync: {'Yes' if validated['exclude_initial_sync'] else 'No'}   |   "
            f"Generated: {generated_str}"
        )
        row2 = []
        for i in range(total_cols):
            cell = WriteOnlyCell(ws, value=(subtitle if i == 0 else ""))
            cell.fill = sub_fill
            cell.font = sub_font
            cell.alignment = align_left
            row2.append(cell)
        ws.append(row2)

        # Row 3: Section Markers
        occ_start_idx = 15
        row3 = []
        for i in range(total_cols):
            val = ""
            if i == 1:
                val = "▼ TRANSITION & BENEFICIARY DETAILS"
            elif i == occ_start_idx:
                val = "▼ OCCUPATION SNAPSHOT AT TRANSITION"
            cell = WriteOnlyCell(ws, value=val)
            cell.font = note_font
            cell.alignment = align_left
            row3.append(cell)
        ws.append(row3)

        # Row 4: Column Headers
        header_row = []
        for i, (_, label, _, _) in enumerate(PLD_REPORT_COLUMNS):
            cell = WriteOnlyCell(ws, value=label)
            cell.font = hdr_font
            cell.fill = hdr_trans_fill if i < occ_start_idx else hdr_occ_fill
            cell.border = hdr_border
            cell.alignment = align_hdr
            header_row.append(cell)
        ws.append(header_row)

        # Stream Data Rows
        sno = 0
        for raw_row in qs.values(*PLD_VALUE_FIELDS).iterator(chunk_size=2000):
            sno += 1
            formatted = self._format_row(raw_row)
            row_fill = zebra_fill if (sno % 2 == 0) else white_fill
            excel_row = []

            for key, _, _, is_text_code in PLD_REPORT_COLUMNS:
                if key == "__sno__":
                    cell = WriteOnlyCell(ws, value=sno)
                    cell.alignment = align_center
                    cell.number_format = "#,##0"
                    cell.font = data_font
                    cell.fill = row_fill
                else:
                    val = formatted.get(key)
                    cell_font = data_font
                    cell_fill = row_fill

                    if val is None or val == "":
                        cell = WriteOnlyCell(ws, value="")
                        cell.alignment = align_left
                    elif isinstance(val, bool):
                        cell = WriteOnlyCell(ws, value="Yes" if val else "No")
                        cell.alignment = align_center
                    elif isinstance(val, datetime):
                        naive_dt = (
                            timezone.localtime(val).replace(tzinfo=None)
                            if timezone.is_aware(val)
                            else val
                        )
                        cell = WriteOnlyCell(ws, value=naive_dt)
                        cell.alignment = align_center
                        cell.number_format = "dd-mmm-yyyy hh:mm:ss"
                    elif key == "transition_type":
                        label = (
                            "False -> True (Became PLD)"
                            if val == "FALSE_TO_TRUE"
                            else "True -> False (Removed)"
                        )
                        cell = WriteOnlyCell(ws, value=label)
                        cell.alignment = align_center
                        cell_font = green_font if val == "FALSE_TO_TRUE" else red_font
                        cell_fill = (
                            green_badge_fill
                            if val == "FALSE_TO_TRUE"
                            else red_badge_fill
                        )
                    elif is_text_code:
                        cell = WriteOnlyCell(ws, value=_clean_excel_text(val))
                        cell.alignment = align_left
                        cell.number_format = "@"
                    else:
                        cell = WriteOnlyCell(ws, value=_clean_excel_text(val))
                        cell.alignment = (
                            align_center
                            if key in ("previous_pld_status", "new_pld_status")
                            else align_left
                        )

                    cell.font = cell_font
                    cell.fill = cell_fill

                cell.border = data_border
                excel_row.append(cell)

            ws.append(excel_row)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        stamp = timezone.localdate().strftime("%Y-%m-%d")
        filename = f"TMS_Beneficiary_PLD_Transitions_{stamp}.xlsx"
        response = HttpResponse(
            buf.getvalue(),
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def get(self, request, *args, **kwargs):
        serializer = PLDTransitionReportQuerySerializer(data=request.query_params)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        qs = self._build_queryset(validated)

        agg = qs.aggregate(
            total_transitions=Count("id"),
            false_to_true=Count("id", filter=Q(transition_type="FALSE_TO_TRUE")),
            true_to_false=Count("id", filter=Q(transition_type="TRUE_TO_FALSE")),
        )
        summary_counts = {
            "total_transitions": agg["total_transitions"] or 0,
            "false_to_true": agg["false_to_true"] or 0,
            "true_to_false": agg["true_to_false"] or 0,
        }

        # Excel Export (All Matching Rows)
        if validated["is_excel_export"]:
            return self._build_excel_response(qs, validated, summary_counts)

        # JSON Paginated (25 default / custom / ALL)
        total_count = summary_counts["total_transitions"]
        page_size_all = validated["page_size_all"]

        if page_size_all:
            current_page = 1
            total_pages = 1
            raw_rows = list(qs.values(*PLD_VALUE_FIELDS))
            effective_page_size = "ALL"
        else:
            page_size = validated["page_size_int"]
            current_page = validated["page"]
            total_pages = max(1, math.ceil(total_count / page_size))
            offset = (current_page - 1) * page_size
            raw_rows = list(qs.values(*PLD_VALUE_FIELDS)[offset : offset + page_size])
            effective_page_size = page_size

        results = [self._format_row(r) for r in raw_rows]

        def _page_url(target_page):
            qd = request.query_params.copy()
            qd["page"] = str(target_page)
            return request.build_absolute_uri(f"{request.path}?{qd.urlencode()}")

        return Response(
            {
                "status": "success",
                "filters": {
                    "from_date": (
                        validated["parsed_from_date"].isoformat()
                        if validated["parsed_from_date"]
                        else None
                    ),
                    "to_date": (
                        validated["parsed_to_date"].isoformat()
                        if validated["parsed_to_date"]
                        else None
                    ),
                    "transition_type": validated["transition_type"] or None,
                    "district_ids": validated["district_ids"],
                    "block_ids": validated["block_ids"],
                    "exclude_initial_sync": validated["exclude_initial_sync"],
                },
                "summary": summary_counts,
                "count": total_count,
                "total_pages": total_pages,
                "current_page": current_page,
                "page_size": effective_page_size,
                "next": (
                    _page_url(current_page + 1)
                    if (not page_size_all and current_page < total_pages)
                    else None
                ),
                "previous": (
                    _page_url(current_page - 1)
                    if (not page_size_all and current_page > 1)
                    else None
                ),
                "results": results,
            },
            status=status.HTTP_200_OK,
        )


# ==============================================================================
# 2. SYNC HEALTH STATUS API (GET /api/v1/tms/lokos-sync/status/)
# ==============================================================================
class LokosSyncHealthStatusAPIView(APIView):
    """
    Operational observability endpoint for the LokOS TRBeneficiary sync pipeline.
    Returns queue depth, 24h freshness coverage, failure/retry health,
    TRBeneficiary sync progress, PLD transition counters, and recent errors.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        serializer = LokosSyncHealthQuerySerializer(data=request.query_params)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        window_hours = validated["window_hours"]
        recent_errors_limit = validated["recent_errors_limit"]
        max_retries = validated["max_retries"]

        now = timezone.now()
        window_cutoff = now - timedelta(hours=window_hours)

        # 1. Tracker Queue Health (Single SQL Aggregation)
        tracker_qs = LokosSHGSyncTracker.objects.filter(is_active=True)
        tracker_agg = tracker_qs.aggregate(
            total_tracked_shgs=Count("id"),
            pending_count=Count("id", filter=Q(sync_status="PENDING")),
            urgent_pending_count=Count(
                "id", filter=Q(sync_status="PENDING", priority=1)
            ),
            success_count=Count("id", filter=Q(sync_status="SUCCESS")),
            synced_within_window=Count(
                "id",
                filter=Q(sync_status="SUCCESS", last_synced_at__gte=window_cutoff),
            ),
            stale_success_count=Count(
                "id",
                filter=Q(sync_status="SUCCESS")
                & (Q(last_synced_at__lt=window_cutoff) | Q(last_synced_at__isnull=True)),
            ),
            failed_count=Count("id", filter=Q(sync_status="FAILED")),
            failed_retryable_due=Count(
                "id",
                filter=Q(
                    sync_status="FAILED",
                    retry_count__lt=max_retries,
                )
                & (Q(next_retry_at__lte=now) | Q(next_retry_at__isnull=True)),
            ),
            failed_exhausted_retries=Count(
                "id",
                filter=Q(sync_status="FAILED", retry_count__gte=max_retries),
            ),
            not_found_count=Count("id", filter=Q(sync_status="NOT_FOUND")),
            latest_sync_at=Max("last_synced_at"),
            oldest_sync_at=Min("last_synced_at", filter=Q(sync_status="SUCCESS")),
        )

        # 2. Active TRBeneficiary Coverage
        active_trb_qs = TRBeneficiary.objects.filter(
            is_active=True,
            training__is_active=True,
        )
        trb_agg = active_trb_qs.aggregate(
            total_active_beneficiaries=Count("id"),
            synced_beneficiaries=Count(
                "id", filter=Q(last_lokos_synced_at__isnull=False)
            ),
            unsynced_beneficiaries=Count(
                "id", filter=Q(last_lokos_synced_at__isnull=True)
            ),
            distinct_active_shgs=Count(
                "lokos_shg_code",
                filter=~Q(lokos_shg_code__isnull=True) & ~Q(lokos_shg_code=""),
                distinct=True,
            ),
        )

        total_tracked = tracker_agg["total_tracked_shgs"] or 0
        distinct_trb_shgs = trb_agg["distinct_active_shgs"] or 0
        synced_in_win = tracker_agg["synced_within_window"] or 0
        freshness_pct = (
            round((synced_in_win / total_tracked) * 100, 2)
            if total_tracked > 0
            else 0.0
        )

        # 3. PLD Transition Counters
        pld_agg = BeneficiaryPLDTransitionLog.objects.filter(is_active=True).aggregate(
            total_logged=Count("id"),
            initial_sync_transitions=Count("id", filter=Q(is_initial_sync=True)),
            live_transitions_total=Count("id", filter=Q(is_initial_sync=False)),
            live_false_to_true=Count(
                "id",
                filter=Q(is_initial_sync=False, transition_type="FALSE_TO_TRUE"),
            ),
            live_true_to_false=Count(
                "id",
                filter=Q(is_initial_sync=False, transition_type="TRUE_TO_FALSE"),
            ),
            live_transitions_in_window=Count(
                "id",
                filter=Q(is_initial_sync=False, transitioned_at__gte=window_cutoff),
            ),
        )

        # 4. Recent Errors (FAILED & NOT_FOUND)
        recent_errors = list(
            tracker_qs.filter(sync_status__in=["FAILED", "NOT_FOUND"])
            .order_by("-updated_at")
            .values(
                "lokos_shg_code",
                "sync_status",
                "priority",
                "retry_count",
                "next_retry_at",
                "last_synced_at",
                "last_error",
                "updated_at",
            )[:recent_errors_limit]
        )

        return Response(
            {
                "status": "success",
                "checked_at": now,
                "window_hours": window_hours,
                "tracker_summary": {
                    "total_unique_shgs_in_tr_beneficiary": distinct_trb_shgs,
                    "total_unique_shgs_in_tracker": total_tracked,
                    "unseeded_shgs_estimate": max(0, distinct_trb_shgs - total_tracked),
                    "synced_within_window": synced_in_win,
                    "freshness_coverage_percentage": f"{freshness_pct}%",
                    "success_total": tracker_agg["success_count"] or 0,
                    "stale_success_count": tracker_agg["stale_success_count"] or 0,
                    "pending_count": tracker_agg["pending_count"] or 0,
                    "urgent_priority_1_pending": tracker_agg["urgent_pending_count"] or 0,
                    "failed_count": tracker_agg["failed_count"] or 0,
                    "failed_retryable_due": tracker_agg["failed_retryable_due"] or 0,
                    "failed_exhausted_retries": tracker_agg["failed_exhausted_retries"] or 0,
                    "not_found_count": tracker_agg["not_found_count"] or 0,
                    "latest_sync_at": tracker_agg["latest_sync_at"],
                    "oldest_success_sync_at": tracker_agg["oldest_sync_at"],
                },
                "beneficiary_coverage": {
                    "total_active_tr_beneficiaries": trb_agg["total_active_beneficiaries"] or 0,
                    "synced_tr_beneficiaries": trb_agg["synced_beneficiaries"] or 0,
                    "unsynced_tr_beneficiaries": trb_agg["unsynced_beneficiaries"] or 0,
                },
                "pld_transition_summary": {
                    "total_logged": pld_agg["total_logged"] or 0,
                    "initial_sync_transitions": pld_agg["initial_sync_transitions"] or 0,
                    "live_transitions_total": pld_agg["live_transitions_total"] or 0,
                    "live_false_to_true": pld_agg["live_false_to_true"] or 0,
                    "live_true_to_false": pld_agg["live_true_to_false"] or 0,
                    "live_transitions_in_window": pld_agg["live_transitions_in_window"] or 0,
                },
                "recent_errors_count": len(recent_errors),
                "recent_errors": recent_errors,
            },
            status=status.HTTP_200_OK,
        )