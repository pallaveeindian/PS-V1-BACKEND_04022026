# pragati_setu/TMS/api/TrainedParticipantsReport/serializers.py
from rest_framework import serializers


def _split_csv(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            parts.extend(str(item).split(","))
    else:
        parts = str(value).split(",")
    return [p.strip() for p in parts if p and p.strip()]


def _parse_int_list(value, field_name):
    tokens = _split_csv(value)
    result = []
    for tok in tokens:
        if not tok.isdigit():
            raise serializers.ValidationError(
                {field_name: f"Invalid numeric ID '{tok}'."}
            )
        result.append(int(tok))
    return result


class TrainedParticipantsQuerySerializer(serializers.Serializer):
    PARTICIPANT_TYPE_CHOICES = (
        ("BENEFICIARY", "Beneficiary"),
        ("TRAINER", "Trainer"),
        ("STAFF", "Staff"),
    )

    # Strictly Required
    financial_year = serializers.CharField(
        required=True,
        allow_blank=False,
        max_length=9,
        error_messages={
            "required": "'financial_year' is required (e.g., '2026-27').",
            "blank": "'financial_year' cannot be blank.",
        },
    )
    participant_type = serializers.ChoiceField(
        required=True,
        choices=PARTICIPANT_TYPE_CHOICES,
        error_messages={
            "required": "'participant_type' is required ('BENEFICIARY', 'TRAINER', or 'STAFF').",
            "invalid_choice": "Invalid 'participant_type'. Allowed values: BENEFICIARY, TRAINER, STAFF.",
        },
    )

    # Mode Toggle (Default: Trained only; True: Dropouts only)
    dropout = serializers.BooleanField(required=False, default=False)

    # Geographic Filters (single ID or comma-separated IDs)
    mandals = serializers.CharField(required=False, allow_blank=True, default="")
    district_category = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    district = serializers.CharField(required=False, allow_blank=True, default="")
    block = serializers.CharField(required=False, allow_blank=True, default="")

    # Participant Attribute Filters (single value or comma-separated)
    pld_status = serializers.CharField(required=False, allow_blank=True, default="")
    religion = serializers.CharField(required=False, allow_blank=True, default="")
    marital_status = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    designation = serializers.CharField(required=False, allow_blank=True, default="")
    social_category = serializers.CharField(
        required=False, allow_blank=True, default=""
    )

    # Training / Partner Filters
    training_partner = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    theme = serializers.CharField(required=False, allow_blank=True, default="")
    training_plan = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    type_of_training = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    training_plan_level = serializers.CharField(
        required=False, allow_blank=True, default=""
    )

    # Pagination & Export Controls
    page = serializers.IntegerField(required=False, default=1, min_value=1)
    page_size = serializers.CharField(required=False, default="25")
    export = serializers.CharField(required=False, allow_blank=True, default="")

    def to_internal_value(self, data):
        # Support common query param aliases seamlessly
        mutable = {}
        for k in data.keys():
            vals = data.getlist(k) if hasattr(data, "getlist") else [data[k]]
            mutable[k] = ",".join(str(v) for v in vals if v is not None and str(v) != "")

        alias_map = {
            "mandal": "mandals",
            "mandal_id": "mandals",
            "district_category_id": "district_category",
            "district_id": "district",
            "block_id": "block",
            "partner": "training_partner",
            "partner_id": "training_partner",
            "theme_id": "theme",
            "training_plan_id": "training_plan",
            "level_of_training": "training_plan_level",
            "plan_level": "training_plan_level",
        }
        for alias, canonical in alias_map.items():
            if alias in mutable and not mutable.get(canonical):
                mutable[canonical] = mutable[alias]

        if mutable.get("participant_type"):
            mutable["participant_type"] = mutable["participant_type"].strip().upper()
        if mutable.get("financial_year"):
            mutable["financial_year"] = mutable["financial_year"].strip()

        return super().to_internal_value(mutable)

    def validate(self, attrs):
        # Parse numeric ID lists
        attrs["mandal_ids"] = _parse_int_list(attrs.get("mandals"), "mandals")
        attrs["district_category_ids"] = _parse_int_list(
            attrs.get("district_category"), "district_category"
        )
        attrs["district_ids"] = _parse_int_list(attrs.get("district"), "district")
        attrs["block_ids"] = _parse_int_list(attrs.get("block"), "block")
        attrs["partner_ids"] = _parse_int_list(
            attrs.get("training_partner"), "training_partner"
        )
        attrs["theme_ids"] = _parse_int_list(attrs.get("theme"), "theme")
        attrs["training_plan_ids"] = _parse_int_list(
            attrs.get("training_plan"), "training_plan"
        )

        # Parse string lists
        attrs["pld_status_list"] = _split_csv(attrs.get("pld_status"))
        attrs["religion_list"] = _split_csv(attrs.get("religion"))
        attrs["marital_status_list"] = _split_csv(attrs.get("marital_status"))
        attrs["designation_list"] = _split_csv(attrs.get("designation"))
        attrs["social_category_list"] = _split_csv(attrs.get("social_category"))
        attrs["type_of_training_list"] = _split_csv(attrs.get("type_of_training"))
        attrs["training_plan_level_list"] = _split_csv(
            attrs.get("training_plan_level")
        )

        # Parse page_size: integer OR "ALL" / "MAX"
        raw_ps = str(attrs.get("page_size") or "25").strip().upper()
        if raw_ps in ("ALL", "MAX"):
            attrs["page_size_all"] = True
            attrs["page_size_int"] = None
        else:
            if not raw_ps.isdigit() or int(raw_ps) < 1:
                raise serializers.ValidationError(
                    {
                        "page_size": "Must be a positive integer or 'ALL'."
                    }
                )
            attrs["page_size_all"] = False
            attrs["page_size_int"] = int(raw_ps)

        # Parse export toggle
        raw_export = str(attrs.get("export") or "").strip().lower()
        attrs["is_excel_export"] = raw_export in ("1", "true", "yes", "excel", "xlsx")

        return attrs