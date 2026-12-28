# pragati_setu/TMS/api/TrainedParticipantsReport/views.py
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import io
import math

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Coalesce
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

from core.models import MasterDistrict, MasterDistrictCategoryMapping
from TMS.models import (
    BatchBeneficiary,
    BatchMasterTrainer,
    BatchStaff,
    BatchTrainer,
)
from .serializers import TrainedParticipantsQuerySerializer


COMPLETED_BATCH_STATUSES = ("COMPLETED", "REVIEW", "CLOSED")


# ==============================================================================
# COLUMN DEFINITIONS: (output_key, excel_header, excel_width, is_text_code)
# ==============================================================================
BATCH_COLUMNS = [
    ("training_plan_id", "Training Plan ID", 16, False),
    ("training_plan_training_name", "Training Plan Name", 30, False),
    ("training_plan_theme_id", "Theme ID", 12, False),
    ("training_plan_theme_theme_name", "Theme Name", 22, False),
    ("training_plan_type_of_training", "Type of Training", 18, False),
    ("training_plan_level_of_training", "Training Plan Level", 20, False),
    ("training_plan_no_of_days", "No. of Days", 13, False),
    ("batch_district_id", "Batch District ID", 17, False),
    ("batch_district_name_en", "Batch District", 20, False),
    ("batch_block_id", "Batch Block ID", 15, False),
    ("batch_block_name_en", "Batch Block", 20, False),
    ("partner_id", "Partner ID", 12, False),
    ("partner_name", "Training Partner", 28, False),
    ("partner_tp_short_name", "Partner Short Name", 18, False),
    ("centre_id", "Centre ID", 12, False),
    ("centre_venue_name", "Centre Venue Name", 28, False),
    ("master_trainers", "Master Trainers (Name & Mobile)", 36, False),
    ("batch_level", "Batch Level", 14, False),
    ("batch_type", "Batch Type", 14, False),
    ("code", "Batch Code", 26, True),
    ("is_old", "Is Backlog Batch", 16, False),
    ("start_date", "Start Date", 14, False),
    ("end_date", "End Date", 14, False),
    ("financial_year", "Financial Year", 15, True),
    ("includes_lateral_entries", "Includes Lateral Entries", 21, False),
]

BENEFICIARY_COLUMNS = [
    ("lokos_shg_code", "LokOS SHG Code", 20, True),
    ("lokos_shg_name", "LokOS SHG Name", 24, False),
    ("lokos_member_code", "LokOS Member Code", 20, True),
    ("member_name", "Member Name", 24, False),
    ("relation", "Relation", 14, False),
    ("relation_name", "Relation Name", 22, False),
    ("age", "Age", 8, False),
    ("gender", "Gender", 12, False),
    ("designation", "Designation", 18, False),
    ("pld_status", "PLD Status", 13, False),
    ("social_category", "Social Category", 16, False),
    ("religion", "Religion", 14, False),
    ("mobile", "Mobile", 16, True),
    ("email", "Email", 24, False),
    ("education", "Education", 18, False),
    ("address", "Address", 30, False),
    ("district_id", "Participant District ID", 20, False),
    ("district_name_en", "Participant District", 20, False),
    ("block_id", "Participant Block ID", 18, False),
    ("block_name_en", "Participant Block", 20, False),
    ("panchayat_id", "Panchayat ID", 15, False),
    ("panchayat_name_en", "Panchayat Name", 22, False),
    ("village_id", "Village ID", 15, False),
    ("village_name_english", "Village Name", 22, False),
    ("pri_occupation", "Primary Occupation", 20, False),
    ("sec_occupation", "Secondary Occupation", 20, False),
    ("tert_occupation", "Tertiary Occupation", 20, False),
    ("remarks", "Remarks", 26, False),
    ("attended", "Attended", 12, False),
    ("is_replaced", "Is Replaced", 13, False),
    ("registered_on", "Registered On", 20, False),
    ("CB_selected", "CB Selected", 13, False),
]

TRAINER_COLUMNS = [
    ("master_user_username", "Username", 20, True),
    ("master_user_id", "Master User ID", 15, False),
    ("full_name", "Full Name", 24, False),
    ("profile_picture", "Profile Picture", 30, False),
    ("date_of_birth", "Date of Birth", 15, False),
    ("mobile_no", "Mobile No.", 16, True),
    ("aadhaar_no", "Aadhaar No.", 18, True),
    ("theme_id", "Trainer Theme ID", 16, False),
    ("theme_name", "Trainer Theme Name", 22, False),
    ("induction", "Induction", 12, False),
    ("tot_smcb", "TOT SMCB", 12, False),
    ("tot_mffi", "TOT MFFI", 12, False),
    ("tot_sisd", "TOT SISD", 12, False),
    ("tot_farm_lh", "TOT Farm LH", 13, False),
    ("tot_non_farm_lh", "TOT Non-Farm LH", 16, False),
    ("tot_model_clf", "TOT Model CLF", 15, False),
    ("tot_lokos", "TOT LokOS", 12, False),
    ("empanel_district_id", "Empanel District ID", 18, False),
    ("empanel_district_name_en", "Empanel District", 20, False),
    ("empanel_block_id", "Empanel Block ID", 16, False),
    ("empanel_block_name_en", "Empanel Block", 20, False),
    ("social_category", "Social Category", 16, False),
    ("gender", "Gender", 12, False),
    ("education", "Education", 20, False),
    ("marital_status", "Marital Status", 15, False),
    ("parent_or_spouse_name", "Parent / Spouse Name", 24, False),
    ("skills", "Skills", 28, False),
    ("success_rate", "Success Rate", 14, False),
    ("any_other_tots", "Any Other TOTs", 24, False),
    ("other_achievements", "Other Achievements", 24, False),
    ("recommended_tots_by_dmmu", "Recommended TOTs by DMMU", 26, False),
    ("success_story_publications", "Success Story Publications", 26, False),
    ("bank_account_number", "Bank Account Number", 22, True),
    ("ifsc", "IFSC", 16, True),
    ("branch_name", "Branch Name", 22, False),
    ("bank_name", "Bank Name", 22, False),
    ("designation", "Designation", 16, False),
]

STAFF_COLUMNS = [
    ("mobile", "Mobile", 16, True),
    ("email", "Email", 24, False),
    ("employee_id", "Employee ID", 18, True),
    ("full_name", "Full Name", 24, False),
    ("designation", "Designation", 22, False),
    ("employment_type", "Employment Type", 18, False),
    ("theme_id", "Staff Theme ID", 15, False),
    ("theme_name", "Staff Theme Name", 22, False),
    ("doj", "Date of Joining", 16, False),
    ("dob", "Date of Birth", 16, False),
    ("gender", "Gender", 12, False),
    ("marital_status", "Marital Status", 15, False),
    ("district_id", "Staff District ID", 16, False),
    ("district_name_en", "Staff District", 20, False),
    ("block_id", "Staff Block ID", 15, False),
    ("block_name_en", "Staff Block", 20, False),
    ("perma_address", "Permanent Address", 30, False),
    ("program", "Program", 20, False),
    ("social_category", "Social Category", 16, False),
    ("aadhar", "Aadhaar", 18, True),
    ("pan", "PAN", 16, True),
    ("uan", "UAN", 18, True),
    ("epf", "EPF", 18, True),
    ("esic", "ESIC", 18, True),
    ("bank_id", "Bank ID", 12, False),
    ("bank_bank_name", "Bank Name", 22, False),
    ("bank_branch_id", "Bank Branch ID", 15, False),
    ("bank_branch_branch_name", "Bank Branch Name", 22, False),
    ("bank_ifsc_id", "Bank IFSC ID", 14, False),
    ("bank_ifsc_ifsc_code", "Bank IFSC Code", 18, True),
    ("bank_account_no", "Bank Account No.", 22, True),
]


# Shared Batch .values() fields
BATCH_VALUE_FIELDS = (
    "id",
    "batch_id",
    "batch__training_plan_id",
    "batch__training_plan__training_name",
    "batch__training_plan__theme_id",
    "batch__training_plan__theme__theme_name",
    "batch__training_plan__type_of_training",
    "batch__training_plan__level_of_training",
    "batch__training_plan__no_of_days",
    "batch__district_id",
    "batch__district__district_name_en",
    "batch__block_id",
    "batch__block__block_name_en",
    "batch__partner_id",
    "batch__partner__name",
    "batch__partner__tp_short_name",
    "batch__centre_id",
    "batch__centre__venue_name",
    "batch__level",
    "batch__batch_type",
    "batch__code",
    "batch__is_old",
    "batch__start_date",
    "batch__end_date",
    "batch__financial_year",
    "batch__includes_lateral_entries",
)

BENEFICIARY_VALUE_FIELDS = BATCH_VALUE_FIELDS + (
    "beneficiary__lokos_shg_code",
    "beneficiary__lokos_shg_name",
    "beneficiary__lokos_member_code",
    "beneficiary__member_name",
    "beneficiary__relation",
    "beneficiary__relation_name",
    "beneficiary__age",
    "beneficiary__gender",
    "beneficiary__designation",
    "beneficiary__pld_status",
    "beneficiary__social_category",
    "beneficiary__religion",
    "beneficiary__mobile",
    "beneficiary__email",
    "beneficiary__education",
    "beneficiary__address",
    "beneficiary__district_id",
    "beneficiary__district__district_name_en",
    "beneficiary__block_id",
    "beneficiary__block__block_name_en",
    "beneficiary__panchayat_id",
    "beneficiary__panchayat__panchayat_name_en",
    "beneficiary__village_id",
    "beneficiary__village__village_name_english",
    "beneficiary__pri_occupation",
    "beneficiary__sec_occupation",
    "beneficiary__tert_occupation",
    "beneficiary__remarks",
    "beneficiary__attended",
    "beneficiary__is_replaced",
    "beneficiary__registered_on",
    "beneficiary__CB_selected",
)

TRAINER_VALUE_FIELDS = BATCH_VALUE_FIELDS + (
    "trainer__full_name",
    "trainer__mobile_no",
    "trainer__aadhaar_no",
    "trainer__district_id",
    "trainer__district__district_name_en",
    "trainer__block_id",
    "trainer__block__block_name_en",
    "trainer__trainer__master_user__username",
    "trainer__trainer__master_user_id",
    "trainer__trainer__full_name",
    "trainer__trainer__profile_picture",
    "trainer__trainer__date_of_birth",
    "trainer__trainer__mobile_no",
    "trainer__trainer__aadhaar_no",
    "trainer__trainer__theme_id",
    "trainer__trainer__theme__theme_name",
    "trainer__trainer__induction",
    "trainer__trainer__tot_smcb",
    "trainer__trainer__tot_mffi",
    "trainer__trainer__tot_sisd",
    "trainer__trainer__tot_farm_lh",
    "trainer__trainer__tot_non_farm_lh",
    "trainer__trainer__tot_model_clf",
    "trainer__trainer__tot_lokos",
    "trainer__trainer__empanel_district_id",
    "trainer__trainer__empanel_district__district_name_en",
    "trainer__trainer__empanel_block_id",
    "trainer__trainer__empanel_block__block_name_en",
    "trainer__trainer__social_category",
    "trainer__trainer__gender",
    "trainer__trainer__education",
    "trainer__trainer__marital_status",
    "trainer__trainer__parent_or_spouse_name",
    "trainer__trainer__skills",
    "trainer__trainer__success_rate",
    "trainer__trainer__any_other_tots",
    "trainer__trainer__other_achievements",
    "trainer__trainer__recommended_tots_by_dmmu",
    "trainer__trainer__success_story_publications",
    "trainer__trainer__bank_account_number",
    "trainer__trainer__ifsc",
    "trainer__trainer__branch_name",
    "trainer__trainer__bank_name",
    "trainer__trainer__designation",
)

STAFF_VALUE_FIELDS = BATCH_VALUE_FIELDS + (
    "staff__full_name",
    "staff__designation",
    "staff__theme_id",
    "staff__theme__theme_name",
    "staff__district_id",
    "staff__district__district_name_en",
    "staff__block_id",
    "staff__block__block_name_en",
    "staff__staff__mobile",
    "staff__staff__email",
    "staff__staff__employee_id",
    "staff__staff__full_name",
    "staff__staff__designation",
    "staff__staff__employment_type",
    "staff__staff__theme_id",
    "staff__staff__theme__theme_name",
    "staff__staff__doj",
    "staff__staff__dob",
    "staff__staff__gender",
    "staff__staff__marital_status",
    "staff__staff__district_id",
    "staff__staff__district__district_name_en",
    "staff__staff__block_id",
    "staff__staff__block__block_name_en",
    "staff__staff__perma_address",
    "staff__staff__program",
    "staff__staff__social_category",
    "staff__staff__aadhar",
    "staff__staff__pan",
    "staff__staff__uan",
    "staff__staff__epf",
    "staff__staff__esic",
    "staff__staff__bank_id",
    "staff__staff__bank__bank_name",
    "staff__staff__bank_branch_id",
    "staff__staff__bank_branch__branch_name",
    "staff__staff__bank_ifsc_id",
    "staff__staff__bank_ifsc__ifsc_code",
    "staff__staff__bank_account_no",
)


def _case_insensitive_in_q(field_name, values):
    """Builds an OR Q-expression using iexact for clean case-insensitive matching."""
    q = Q()
    for val in values:
        q |= Q(**{f"{field_name}__iexact": val})
    return q


def _sanitize_excel_str(val):
    if val is None:
        return ""
    s = str(val)
    return ILLEGAL_CHARACTERS_RE.sub("", s)


class TrainedParticipantsReportAPIView(APIView):
    """
    High-performance paginated & Excel-exportable API for Trained (default) or
    Dropout participants across BENEFICIARY, TRAINER, and STAFF.

    Strictly requires:
      - financial_year (e.g., 2026-27)
      - participant_type (BENEFICIARY | TRAINER | STAFF)
    """

    permission_classes = [IsAuthenticated]

    # ------------------------------------------------------------------
    # Query Builder
    # ------------------------------------------------------------------
    def _resolve_allowed_district_ids(self, validated):
        """
        Pre-resolves mandals, district_category, and explicit district filters
        into a single intersected set of district IDs (avoiding extra JOINs).
        Returns:
          - None if no district-level filter was supplied.
          - set() if filters contradict each other (short-circuits to 0 rows).
          - non-empty set of district IDs otherwise.
        """
        sets_to_intersect = []

        if validated["district_ids"]:
            sets_to_intersect.append(set(validated["district_ids"]))

        if validated["mandal_ids"]:
            mandal_dists = set(
                MasterDistrict.objects.filter(
                    mandal_id__in=validated["mandal_ids"]
                ).values_list("district_id", flat=True)
            )
            sets_to_intersect.append(mandal_dists)

        if validated["district_category_ids"]:
            cat_dists = set(
                MasterDistrictCategoryMapping.objects.filter(
                    category_id__in=validated["district_category_ids"],
                    deleted_at__isnull=True,
                ).values_list("district_id", flat=True)
            )
            sets_to_intersect.append(cat_dists)

        if not sets_to_intersect:
            return None

        allowed = sets_to_intersect[0]
        for s in sets_to_intersect[1:]:
            allowed &= s
        return allowed

    def _build_queryset(self, validated):
        p_type = validated["participant_type"]
        fy = validated["financial_year"]
        is_dropout = validated["dropout"]

        if p_type == "BENEFICIARY":
            model = BatchBeneficiary
            p_fk = "beneficiary"
            value_fields = BENEFICIARY_VALUE_FIELDS
        elif p_type == "TRAINER":
            model = BatchTrainer
            p_fk = "trainer"
            value_fields = TRAINER_VALUE_FIELDS
        else:
            model = BatchStaff
            p_fk = "staff"
            value_fields = STAFF_VALUE_FIELDS

        allowed_district_ids = self._resolve_allowed_district_ids(validated)
        if allowed_district_ids is not None and len(allowed_district_ids) == 0:
            return model.objects.none(), value_fields

        qs = model.objects.filter(
            is_active=True,
            batch__is_active=True,
            batch__financial_year=fy,
            batch__status__in=COMPLETED_BATCH_STATUSES,
            **{f"{p_fk}__is_active": True},
        )

        # Trained vs Dropout Toggle (100% consistent with PortalSummaryReportAPIView)
        if is_dropout:
            qs = qs.exclude(
                attendance_summary__is_active=True,
                attendance_summary__is_successful=True,
            )
        else:
            qs = qs.filter(
                attendance_summary__is_active=True,
                attendance_summary__is_successful=True,
            )

        # Batch / Plan / Theme / Partner Filters
        if validated["partner_ids"]:
            qs = qs.filter(batch__partner_id__in=validated["partner_ids"])

        if validated["theme_ids"]:
            qs = qs.filter(batch__training_plan__theme_id__in=validated["theme_ids"])

        if validated["training_plan_ids"]:
            qs = qs.filter(batch__training_plan_id__in=validated["training_plan_ids"])

        if validated["type_of_training_list"]:
            qs = qs.filter(
                _case_insensitive_in_q(
                    "batch__training_plan__type_of_training",
                    validated["type_of_training_list"],
                )
            )

        if validated["training_plan_level_list"]:
            qs = qs.filter(
                _case_insensitive_in_q(
                    "batch__training_plan__level_of_training",
                    validated["training_plan_level_list"],
                )
            )

        # Effective District Filter (only annotate Coalesce when needed)
        if allowed_district_ids is not None:
            if p_type == "TRAINER":
                dist_expr = Coalesce(
                    "batch__district_id",
                    "batch__block__district_id",
                    "batch__centre__district_id",
                    "training_request__district_id",
                    "training_request__block__district_id",
                    "trainer__district_id",
                    "trainer__trainer__empanel_district_id",
                    output_field=models.BigIntegerField(),
                )
            elif p_type == "STAFF":
                dist_expr = Coalesce(
                    "batch__district_id",
                    "batch__block__district_id",
                    "batch__centre__district_id",
                    "training_request__district_id",
                    "training_request__block__district_id",
                    "staff__district_id",
                    "staff__staff__district_id",
                    output_field=models.BigIntegerField(),
                )
            else:
                dist_expr = Coalesce(
                    "batch__district_id",
                    "batch__block__district_id",
                    "batch__centre__district_id",
                    "training_request__district_id",
                    "training_request__block__district_id",
                    "beneficiary__district_id",
                    output_field=models.BigIntegerField(),
                )
            qs = qs.annotate(eff_district_id=dist_expr).filter(
                eff_district_id__in=allowed_district_ids
            )

        # Effective Block Filter (only annotate Coalesce when needed)
        if validated["block_ids"]:
            if p_type == "TRAINER":
                blk_expr = Coalesce(
                    "batch__block_id",
                    "training_request__block_id",
                    "trainer__block_id",
                    "trainer__trainer__empanel_block_id",
                    "batch__centre__block_id",
                    output_field=models.BigIntegerField(),
                )
            elif p_type == "STAFF":
                blk_expr = Coalesce(
                    "batch__block_id",
                    "training_request__block_id",
                    "staff__block_id",
                    "staff__staff__block_id",
                    "batch__centre__block_id",
                    output_field=models.BigIntegerField(),
                )
            else:
                blk_expr = Coalesce(
                    "batch__block_id",
                    "training_request__block_id",
                    "beneficiary__block_id",
                    "batch__centre__block_id",
                    output_field=models.BigIntegerField(),
                )
            qs = qs.annotate(eff_block_id=blk_expr).filter(
                eff_block_id__in=validated["block_ids"]
            )

        # Participant-Specific Attribute Filters
        if p_type == "BENEFICIARY":
            if validated["pld_status_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "beneficiary__pld_status", validated["pld_status_list"]
                    )
                )
            if validated["religion_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "beneficiary__religion", validated["religion_list"]
                    )
                )
            if validated["designation_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "beneficiary__designation", validated["designation_list"]
                    )
                )
            if validated["social_category_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "beneficiary__social_category",
                        validated["social_category_list"],
                    )
                )

        elif p_type == "TRAINER":
            if validated["marital_status_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "trainer__trainer__marital_status",
                        validated["marital_status_list"],
                    )
                )
            if validated["designation_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "trainer__trainer__designation",
                        validated["designation_list"],
                    )
                )
            if validated["social_category_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "trainer__trainer__social_category",
                        validated["social_category_list"],
                    )
                )

        else:  # STAFF
            if validated["marital_status_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "staff__staff__marital_status",
                        validated["marital_status_list"],
                    )
                )
            if validated["designation_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "staff__staff__designation", validated["designation_list"]
                    )
                    | _case_insensitive_in_q(
                        "staff__designation", validated["designation_list"]
                    )
                )
            if validated["social_category_list"]:
                qs = qs.filter(
                    _case_insensitive_in_q(
                        "staff__staff__social_category",
                        validated["social_category_list"],
                    )
                )

        return qs.order_by("-batch__end_date", "-id"), value_fields

    # ------------------------------------------------------------------
    # Single-Query Master Trainer Mapper (Zero N+1)
    # ------------------------------------------------------------------
    def _fetch_master_trainers_map(self, batch_ids):
        if not batch_ids:
            return {}

        mt_rows = (
            BatchMasterTrainer.objects.filter(
                batch_id__in=batch_ids,
                is_active=True,
                master_trainer__is_active=True,
            )
            .values_list(
                "batch_id",
                "master_trainer__full_name",
                "master_trainer__mobile_no",
            )
            .order_by("batch_id", "id")
        )

        grouped = defaultdict(list)
        seen = defaultdict(set)
        for bid, name, mobile in mt_rows:
            name_clean = (name or "").strip()
            mobile_clean = (mobile or "").strip()
            if not name_clean and not mobile_clean:
                continue
            entry = (
                f"{name_clean} ({mobile_clean})"
                if (name_clean and mobile_clean)
                else (name_clean or mobile_clean)
            )
            if entry not in seen[bid]:
                seen[bid].add(entry)
                grouped[bid].append(entry)

        return {bid: ", ".join(entries) for bid, entries in grouped.items()}

    # ------------------------------------------------------------------
    # Row Formatter (Flat Dict Matching Exact Required Keys)
    # ------------------------------------------------------------------
    def _format_row(self, row, p_type, mt_map, media_base_url=""):
        base = {
            "training_plan_id": row["batch__training_plan_id"],
            "training_plan_training_name": row["batch__training_plan__training_name"],
            "training_plan_theme_id": row["batch__training_plan__theme_id"],
            "training_plan_theme_theme_name": row[
                "batch__training_plan__theme__theme_name"
            ],
            "training_plan_type_of_training": row[
                "batch__training_plan__type_of_training"
            ],
            "training_plan_level_of_training": row[
                "batch__training_plan__level_of_training"
            ],
            "training_plan_no_of_days": row["batch__training_plan__no_of_days"],
            "batch_district_id": row["batch__district_id"],
            "batch_district_name_en": row["batch__district__district_name_en"],
            "batch_block_id": row["batch__block_id"],
            "batch_block_name_en": row["batch__block__block_name_en"],
            "partner_id": row["batch__partner_id"],
            "partner_name": row["batch__partner__name"],
            "partner_tp_short_name": row["batch__partner__tp_short_name"],
            "centre_id": row["batch__centre_id"],
            "centre_venue_name": row["batch__centre__venue_name"],
            "master_trainers": mt_map.get(row["batch_id"], ""),
            "batch_level": row["batch__level"],
            "batch_type": row["batch__batch_type"],
            "code": row["batch__code"],
            "is_old": row["batch__is_old"],
            "start_date": row["batch__start_date"],
            "end_date": row["batch__end_date"],
            "financial_year": row["batch__financial_year"],
            "includes_lateral_entries": row["batch__includes_lateral_entries"],
        }

        if p_type == "BENEFICIARY":
            base.update(
                {
                    "lokos_shg_code": row["beneficiary__lokos_shg_code"],
                    "lokos_shg_name": row["beneficiary__lokos_shg_name"],
                    "lokos_member_code": row["beneficiary__lokos_member_code"],
                    "member_name": row["beneficiary__member_name"],
                    "relation": row["beneficiary__relation"],
                    "relation_name": row["beneficiary__relation_name"],
                    "age": row["beneficiary__age"],
                    "gender": row["beneficiary__gender"],
                    "designation": row["beneficiary__designation"],
                    "pld_status": row["beneficiary__pld_status"],
                    "social_category": row["beneficiary__social_category"],
                    "religion": row["beneficiary__religion"],
                    "mobile": row["beneficiary__mobile"],
                    "email": row["beneficiary__email"],
                    "education": row["beneficiary__education"],
                    "address": row["beneficiary__address"],
                    "district_id": row["beneficiary__district_id"],
                    "district_name_en": row["beneficiary__district__district_name_en"],
                    "block_id": row["beneficiary__block_id"],
                    "block_name_en": row["beneficiary__block__block_name_en"],
                    "panchayat_id": row["beneficiary__panchayat_id"],
                    "panchayat_name_en": row[
                        "beneficiary__panchayat__panchayat_name_en"
                    ],
                    "village_id": row["beneficiary__village_id"],
                    "village_name_english": row[
                        "beneficiary__village__village_name_english"
                    ],
                    "pri_occupation": row["beneficiary__pri_occupation"],
                    "sec_occupation": row["beneficiary__sec_occupation"],
                    "tert_occupation": row["beneficiary__tert_occupation"],
                    "remarks": row["beneficiary__remarks"],
                    "attended": row["beneficiary__attended"],
                    "is_replaced": row["beneficiary__is_replaced"],
                    "registered_on": row["beneficiary__registered_on"],
                    "CB_selected": row["beneficiary__CB_selected"],
                }
            )

        elif p_type == "TRAINER":
            pfp = row["trainer__trainer__profile_picture"] or ""
            if pfp and media_base_url and not str(pfp).startswith(("http://", "https://")):
                pfp = f"{media_base_url}{str(pfp).lstrip('/')}"

            sr = row["trainer__trainer__success_rate"]
            base.update(
                {
                    "master_user_username": row[
                        "trainer__trainer__master_user__username"
                    ],
                    "master_user_id": row["trainer__trainer__master_user_id"],
                    "full_name": row["trainer__trainer__full_name"]
                    or row["trainer__full_name"],
                    "profile_picture": pfp or None,
                    "date_of_birth": row["trainer__trainer__date_of_birth"],
                    "mobile_no": row["trainer__trainer__mobile_no"]
                    or row["trainer__mobile_no"],
                    "aadhaar_no": row["trainer__trainer__aadhaar_no"]
                    or row["trainer__aadhaar_no"],
                    "theme_id": row["trainer__trainer__theme_id"],
                    "theme_name": row["trainer__trainer__theme__theme_name"],
                    "induction": row["trainer__trainer__induction"],
                    "tot_smcb": row["trainer__trainer__tot_smcb"],
                    "tot_mffi": row["trainer__trainer__tot_mffi"],
                    "tot_sisd": row["trainer__trainer__tot_sisd"],
                    "tot_farm_lh": row["trainer__trainer__tot_farm_lh"],
                    "tot_non_farm_lh": row["trainer__trainer__tot_non_farm_lh"],
                    "tot_model_clf": row["trainer__trainer__tot_model_clf"],
                    "tot_lokos": row["trainer__trainer__tot_lokos"],
                    "empanel_district_id": row[
                        "trainer__trainer__empanel_district_id"
                    ]
                    or row["trainer__district_id"],
                    "empanel_district_name_en": row[
                        "trainer__trainer__empanel_district__district_name_en"
                    ]
                    or row["trainer__district__district_name_en"],
                    "empanel_block_id": row["trainer__trainer__empanel_block_id"]
                    or row["trainer__block_id"],
                    "empanel_block_name_en": row[
                        "trainer__trainer__empanel_block__block_name_en"
                    ]
                    or row["trainer__block__block_name_en"],
                    "social_category": row["trainer__trainer__social_category"],
                    "gender": row["trainer__trainer__gender"],
                    "education": row["trainer__trainer__education"],
                    "marital_status": row["trainer__trainer__marital_status"],
                    "parent_or_spouse_name": row[
                        "trainer__trainer__parent_or_spouse_name"
                    ],
                    "skills": row["trainer__trainer__skills"],
                    "success_rate": float(sr) if isinstance(sr, Decimal) else sr,
                    "any_other_tots": row["trainer__trainer__any_other_tots"],
                    "other_achievements": row["trainer__trainer__other_achievements"],
                    "recommended_tots_by_dmmu": row[
                        "trainer__trainer__recommended_tots_by_dmmu"
                    ],
                    "success_story_publications": row[
                        "trainer__trainer__success_story_publications"
                    ],
                    "bank_account_number": row[
                        "trainer__trainer__bank_account_number"
                    ],
                    "ifsc": row["trainer__trainer__ifsc"],
                    "branch_name": row["trainer__trainer__branch_name"],
                    "bank_name": row["trainer__trainer__bank_name"],
                    "designation": row["trainer__trainer__designation"],
                }
            )

        else:  # STAFF
            base.update(
                {
                    "mobile": row["staff__staff__mobile"],
                    "email": row["staff__staff__email"],
                    "employee_id": row["staff__staff__employee_id"],
                    "full_name": row["staff__staff__full_name"]
                    or row["staff__full_name"],
                    "designation": row["staff__staff__designation"]
                    or row["staff__designation"],
                    "employment_type": row["staff__staff__employment_type"],
                    "theme_id": row["staff__staff__theme_id"]
                    or row["staff__theme_id"],
                    "theme_name": row["staff__staff__theme__theme_name"]
                    or row["staff__theme__theme_name"],
                    "doj": row["staff__staff__doj"],
                    "dob": row["staff__staff__dob"],
                    "gender": row["staff__staff__gender"],
                    "marital_status": row["staff__staff__marital_status"],
                    "district_id": row["staff__staff__district_id"]
                    or row["staff__district_id"],
                    "district_name_en": row[
                        "staff__staff__district__district_name_en"
                    ]
                    or row["staff__district__district_name_en"],
                    "block_id": row["staff__staff__block_id"]
                    or row["staff__block_id"],
                    "block_name_en": row["staff__staff__block__block_name_en"]
                    or row["staff__block__block_name_en"],
                    "perma_address": row["staff__staff__perma_address"],
                    "program": row["staff__staff__program"],
                    "social_category": row["staff__staff__social_category"],
                    "aadhar": row["staff__staff__aadhar"],
                    "pan": row["staff__staff__pan"],
                    "uan": row["staff__staff__uan"],
                    "epf": row["staff__staff__epf"],
                    "esic": row["staff__staff__esic"],
                    "bank_id": row["staff__staff__bank_id"],
                    "bank_bank_name": row["staff__staff__bank__bank_name"],
                    "bank_branch_id": row["staff__staff__bank_branch_id"],
                    "bank_branch_branch_name": row[
                        "staff__staff__bank_branch__branch_name"
                    ],
                    "bank_ifsc_id": row["staff__staff__bank_ifsc_id"],
                    "bank_ifsc_ifsc_code": row["staff__staff__bank_ifsc__ifsc_code"],
                    "bank_account_no": row["staff__staff__bank_account_no"],
                }
            )

        return base

    # ------------------------------------------------------------------
    # Streaming Decorated Excel Export (ALL Matching Rows, Ignores Pagination)
    # ------------------------------------------------------------------
    def _build_excel_response(
        self, request, qs, value_fields, validated, total_count, media_base_url
    ):
        p_type = validated["participant_type"]
        fy = validated["financial_year"]
        is_dropout = validated["dropout"]
        mode_label = "DROPOUT" if is_dropout else "TRAINED"

        if p_type == "BENEFICIARY":
            part_cols = BENEFICIARY_COLUMNS
        elif p_type == "TRAINER":
            part_cols = TRAINER_COLUMNS
        else:
            part_cols = STAFF_COLUMNS

        all_cols = [("__sno__", "S.No.", 9, False)] + BATCH_COLUMNS + part_cols
        total_cols = len(all_cols)
        last_col_letter = get_column_letter(total_cols)

        # Fetch master trainers for all distinct batches in the filtered set in ONE query
        distinct_batch_ids = list(
            qs.values_list("batch_id", flat=True).distinct()
        )
        mt_map = self._fetch_master_trainers_map(distinct_batch_ids)

        wb = Workbook(write_only=True)
        ws = wb.create_sheet(title=f"{mode_label}_{p_type}"[:31])
        ws.sheet_properties.tabColor = "1E3A8A"

        # Column Widths (must be set before appending rows in write_only mode)
        for col_idx, (_, _, width, _) in enumerate(all_cols, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        # Freeze header rows & enable AutoFilter over full data range
        ws.freeze_panes = "A5"
        ws.auto_filter.ref = f"A4:{last_col_letter}{max(4, 4 + total_count)}"

        # Styles
        navy_fill = PatternFill("solid", fgColor="1E3A8A")
        sub_fill = PatternFill("solid", fgColor="EBF2FE")
        batch_hdr_fill = PatternFill("solid", fgColor="1D4ED8")
        part_hdr_fill = PatternFill("solid", fgColor="0F766E")
        zebra_fill = PatternFill("solid", fgColor="F8FAFC")
        white_fill = PatternFill("solid", fgColor="FFFFFF")

        title_font = Font(name="Calibri", size=15, bold=True, color="FFFFFF")
        sub_font = Font(name="Calibri", size=10, bold=True, color="1E3A8A")
        note_font = Font(name="Calibri", size=9, italic=True, color="475569")
        hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        data_font = Font(name="Calibri", size=10, color="0F172A")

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
        align_hdr = Alignment(
            vertical="center", horizontal="center", wrap_text=True
        )

        # Row 1: Title Banner
        generated_str = timezone.localtime().strftime("%d-%b-%Y %I:%M %p IST")
        row1 = []
        for idx in range(total_cols):
            cell = WriteOnlyCell(
                ws,
                value=(
                    f"PRAGATI SETU TMS — {mode_label} {p_type} PARTICIPANTS REPORT (FY {fy})"
                    if idx == 0
                    else ""
                ),
            )
            cell.fill = navy_fill
            cell.font = title_font
            cell.alignment = align_left
            row1.append(cell)
        ws.append(row1)

        # Row 2: Subtitle & Active Filter Metadata
        active_filters_desc = [
            f"Financial Year: {fy}",
            f"Participant Type: {p_type}",
            f"Category: {mode_label}",
            f"Total Records: {total_count:,}",
            f"Generated: {generated_str}",
        ]
        row2 = []
        for idx in range(total_cols):
            cell = WriteOnlyCell(
                ws, value=("   |   ".join(active_filters_desc) if idx == 0 else "")
            )
            cell.fill = sub_fill
            cell.font = sub_font
            cell.alignment = align_left
            row2.append(cell)
        ws.append(row2)

        # Row 3: Section Legend
        batch_end_idx = 1 + len(BATCH_COLUMNS)
        row3 = []
        for idx in range(total_cols):
            val = ""
            if idx == 1:
                val = "▼ BATCH INFORMATION"
            elif idx == batch_end_idx:
                val = f"▼ {p_type} PARTICIPANT DETAILS"
            cell = WriteOnlyCell(ws, value=val)
            cell.font = note_font
            cell.alignment = align_left
            row3.append(cell)
        ws.append(row3)

        # Row 4: Styled Column Headers (Blue for Batch cols, Teal for Participant cols)
        header_cells = []
        for idx, (_, header_label, _, _) in enumerate(all_cols):
            cell = WriteOnlyCell(ws, value=header_label)
            cell.font = hdr_font
            cell.fill = batch_hdr_fill if idx < batch_end_idx else part_hdr_fill
            cell.border = hdr_border
            cell.alignment = align_hdr
            header_cells.append(cell)
        ws.append(header_cells)

        # Stream Data Rows
        sno = 0
        for raw_row in qs.values(*value_fields).iterator(chunk_size=2000):
            sno += 1
            formatted = self._format_row(raw_row, p_type, mt_map, media_base_url)
            row_fill = zebra_fill if (sno % 2 == 0) else white_fill
            excel_row = []

            for key, _, _, is_text_code in all_cols:
                if key == "__sno__":
                    val = sno
                    cell = WriteOnlyCell(ws, value=val)
                    cell.alignment = align_center
                    cell.number_format = "#,##0"
                else:
                    val = formatted.get(key)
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
                        cell.number_format = "dd-mmm-yyyy hh:mm"
                    elif isinstance(val, date):
                        cell = WriteOnlyCell(ws, value=val)
                        cell.alignment = align_center
                        cell.number_format = "dd-mmm-yyyy"
                    elif is_text_code:
                        # Force string format so SHG/Member/Mobile/Aadhaar/Account numbers
                        # never degrade into scientific notation in Excel
                        cell = WriteOnlyCell(ws, value=_sanitize_excel_str(val))
                        cell.alignment = align_left
                        cell.number_format = "@"
                    elif isinstance(val, (int, float, Decimal)):
                        cell = WriteOnlyCell(
                            ws,
                            value=float(val) if isinstance(val, Decimal) else val,
                        )
                        cell.alignment = align_center
                    else:
                        cell = WriteOnlyCell(ws, value=_sanitize_excel_str(val))
                        cell.alignment = align_left

                cell.font = data_font
                cell.fill = row_fill
                cell.border = data_border
                excel_row.append(cell)

            ws.append(excel_row)

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        date_stamp = timezone.localdate().strftime("%Y-%m-%d")
        filename = f"TMS_{mode_label}_{p_type}_{fy}_{date_stamp}.xlsx"

        response = HttpResponse(
            output.getvalue(),
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    # ------------------------------------------------------------------
    # Main GET Handler
    # ------------------------------------------------------------------
    def get(self, request, *args, **kwargs):
        serializer = TrainedParticipantsQuerySerializer(data=request.query_params)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        p_type = validated["participant_type"]
        fy = validated["financial_year"]
        is_dropout = validated["dropout"]

        qs, value_fields = self._build_queryset(validated)
        total_count = qs.count()

        media_url = getattr(settings, "MEDIA_URL", "/media/") or "/media/"
        media_base_url = request.build_absolute_uri(media_url)
        if not media_base_url.endswith("/"):
            media_base_url += "/"

        # 1. Excel Export Mode (ALL filtered rows regardless of pagination)
        if validated["is_excel_export"]:
            return self._build_excel_response(
                request=request,
                qs=qs,
                value_fields=value_fields,
                validated=validated,
                total_count=total_count,
                media_base_url=media_base_url,
            )

        # 2. JSON Paginated (25 default / custom page_size / ALL)
        page_size_all = validated["page_size_all"]
        if page_size_all:
            current_page = 1
            total_pages = 1
            raw_rows = list(qs.values(*value_fields))
            effective_page_size = "ALL"
        else:
            page_size = validated["page_size_int"]
            current_page = validated["page"]
            total_pages = max(1, math.ceil(total_count / page_size))
            offset = (current_page - 1) * page_size
            raw_rows = list(qs.values(*value_fields)[offset : offset + page_size])
            effective_page_size = page_size

        # Single batched lookup for master_trainers on only the returned rows' batches
        page_batch_ids = {r["batch_id"] for r in raw_rows if r.get("batch_id")}
        mt_map = self._fetch_master_trainers_map(page_batch_ids)

        results = [
            self._format_row(r, p_type, mt_map, media_base_url) for r in raw_rows
        ]

        # Build next/previous pagination links
        def _build_page_url(target_page):
            qd = request.query_params.copy()
            qd["page"] = str(target_page)
            return request.build_absolute_uri(f"{request.path}?{qd.urlencode()}")

        next_url = (
            _build_page_url(current_page + 1)
            if (not page_size_all and current_page < total_pages)
            else None
        )
        prev_url = (
            _build_page_url(current_page - 1)
            if (not page_size_all and current_page > 1)
            else None
        )

        return Response(
            {
                "status": "success",
                "financial_year": fy,
                "participant_type": p_type,
                "mode": "DROPOUT" if is_dropout else "TRAINED",
                "count": total_count,
                "total_pages": total_pages,
                "current_page": current_page,
                "page_size": effective_page_size,
                "next": next_url,
                "previous": prev_url,
                "results": results,
            },
            status=status.HTTP_200_OK,
        )