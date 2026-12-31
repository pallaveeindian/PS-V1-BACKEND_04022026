# pragati_setu/TMS/api/LokosBeneficiarySync/serializers.py
from datetime import datetime
from rest_framework import serializers


def _extract_str_list(val):
    if val is None or val == "":
        return []
    if isinstance(val, (list, tuple, set)):
        items = []
        for x in val:
            if x is not None:
                items.extend(str(x).split(","))
    else:
        items = str(val).split(",")
    return [s.strip() for s in items if s and s.strip()]


def _extract_int_list(val, field_name):
    tokens = _extract_str_list(val)
    out = []
    for tok in tokens:
        if not tok.isdigit():
            raise serializers.ValidationError(
                {field_name: f"Invalid numeric ID '{tok}'."}
            )
        out.append(int(tok))
    return out


def _parse_flexible_date(val, field_name):
    if not val:
        return None
    raw = str(val).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise serializers.ValidationError(
        {field_name: f"Invalid date '{raw}'. Expected YYYY-MM-DD."}
    )


class LokosOnDemandSyncSerializer(serializers.Serializer):
    shg_code = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    lokos_shg_code = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    shg_codes = serializers.ListField(
        child=serializers.CharField(allow_blank=False),
        required=False,
        allow_empty=True,
    )
    lokos_shg_codes = serializers.ListField(
        child=serializers.CharField(allow_blank=False),
        required=False,
        allow_empty=True,
    )

    training_request_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    training_request_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    force = serializers.BooleanField(required=False, default=False)

    def to_internal_value(self, data):
        mutable = data.copy() if hasattr(data, "copy") else dict(data)

        for list_field in ("shg_codes", "lokos_shg_codes"):
            if list_field in mutable and isinstance(mutable[list_field], str):
                mutable[list_field] = _extract_str_list(mutable[list_field])

        if "training_request_ids" in mutable and isinstance(
            mutable["training_request_ids"], str
        ):
            mutable["training_request_ids"] = _extract_int_list(
                mutable["training_request_ids"], "training_request_ids"
            )

        return super().to_internal_value(mutable)

    def validate(self, attrs):
        resolved_shg_codes = list(
            dict.fromkeys(
                _extract_str_list(attrs.get("shg_code"))
                + _extract_str_list(attrs.get("lokos_shg_code"))
                + _extract_str_list(attrs.get("shg_codes"))
                + _extract_str_list(attrs.get("lokos_shg_codes"))
            )
        )

        tr_ids_raw = list(attrs.get("training_request_ids") or [])
        if attrs.get("training_request_id"):
            tr_ids_raw.append(attrs["training_request_id"])
        resolved_tr_ids = list(dict.fromkeys(tr_ids_raw))

        if not resolved_shg_codes and not resolved_tr_ids:
            raise serializers.ValidationError(
                "Provide at least one of 'lokos_shg_code', 'lokos_shg_codes', "
                "'training_request_id', or 'training_request_ids'."
            )

        attrs["resolved_shg_codes"] = resolved_shg_codes
        attrs["resolved_tr_ids"] = resolved_tr_ids
        return attrs


class PLDTransitionReportQuerySerializer(serializers.Serializer):
    TRANSITION_CHOICES = (
        ("FALSE_TO_TRUE", "False -> True"),
        ("TRUE_TO_FALSE", "True -> False"),
    )

    from_date = serializers.CharField(required=False, allow_blank=True, default="")
    to_date = serializers.CharField(required=False, allow_blank=True, default="")
    transition_type = serializers.ChoiceField(
        choices=TRANSITION_CHOICES,
        required=False,
        allow_blank=True,
        default="",
    )
    district_id = serializers.CharField(required=False, allow_blank=True, default="")
    block_id = serializers.CharField(required=False, allow_blank=True, default="")
    exclude_initial_sync = serializers.BooleanField(required=False, default=False)
    search = serializers.CharField(required=False, allow_blank=True, default="")

    page = serializers.IntegerField(required=False, default=1, min_value=1)
    page_size = serializers.CharField(required=False, default="25")
    export = serializers.CharField(required=False, allow_blank=True, default="")

    def to_internal_value(self, data):
        mutable = {}
        for k in data.keys():
            vals = data.getlist(k) if hasattr(data, "getlist") else [data[k]]
            mutable[k] = ",".join(
                str(v) for v in vals if v is not None and str(v) != ""
            )

        # Support convenient parameter aliases
        aliases = {
            "start_date": "from_date",
            "end_date": "to_date",
            "district": "district_id",
            "block": "block_id",
        }
        for alias, canonical in aliases.items():
            if alias in mutable and not mutable.get(canonical):
                mutable[canonical] = mutable[alias]

        if mutable.get("transition_type"):
            mutable["transition_type"] = mutable["transition_type"].strip().upper()

        return super().to_internal_value(mutable)

    def validate(self, attrs):
        parsed_from = _parse_flexible_date(attrs.get("from_date"), "from_date")
        parsed_to = _parse_flexible_date(attrs.get("to_date"), "to_date")

        if parsed_from and parsed_to and parsed_from > parsed_to:
            raise serializers.ValidationError(
                {"from_date": "'from_date' cannot be greater than 'to_date'."}
            )

        attrs["parsed_from_date"] = parsed_from
        attrs["parsed_to_date"] = parsed_to
        attrs["district_ids"] = _extract_int_list(attrs.get("district_id"), "district_id")
        attrs["block_ids"] = _extract_int_list(attrs.get("block_id"), "block_id")
        attrs["search"] = (attrs.get("search") or "").strip()

        raw_ps = str(attrs.get("page_size") or "25").strip().upper()
        if raw_ps in ("ALL", "MAX"):
            attrs["page_size_all"] = True
            attrs["page_size_int"] = None
        else:
            if not raw_ps.isdigit() or int(raw_ps) < 1:
                raise serializers.ValidationError(
                    {"page_size": "Must be a positive integer or 'ALL'."}
                )
            attrs["page_size_all"] = False
            attrs["page_size_int"] = int(raw_ps)

        raw_export = str(attrs.get("export") or "").strip().lower()
        attrs["is_excel_export"] = raw_export in ("1", "true", "yes", "excel", "xlsx")

        return attrs


class LokosSyncHealthQuerySerializer(serializers.Serializer):
    window_hours = serializers.IntegerField(
        required=False, default=24, min_value=1, max_value=720
    )
    recent_errors_limit = serializers.IntegerField(
        required=False, default=20, min_value=1, max_value=200
    )
    max_retries = serializers.IntegerField(
        required=False, default=8, min_value=1, max_value=50
    )