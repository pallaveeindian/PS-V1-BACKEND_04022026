# pragati_setu/TMS/api/SeqPlanCheck/serializers.py
from rest_framework import serializers


class SeqPlanCheckRequestSerializer(serializers.Serializer):
    PARTICIPANT_TYPE_CHOICES = (
        ("BENEFICIARY", "Beneficiary"),
        ("TRAINER", "Master Trainer"),
        ("STAFF", "Staff"),
    )

    training_plan_id = serializers.IntegerField(required=True, min_value=1)
    participant_type = serializers.ChoiceField(
        choices=PARTICIPANT_TYPE_CHOICES,
        required=False,
        allow_blank=True,
        allow_null=True,
    )

    # Beneficiary identifiers
    lokos_member_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, trim_whitespace=True
    )
    lokos_shg_code = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, trim_whitespace=True
    )

    # Master Trainer identifier
    mobile_no = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, trim_whitespace=True
    )

    # Staff identifier
    employee_id = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, trim_whitespace=True
    )

    def to_internal_value(self, data):
        mutable = data.copy() if hasattr(data, "copy") else dict(data)
        if mutable.get("participant_type"):
            mutable["participant_type"] = str(mutable["participant_type"]).strip().upper()
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        p_type = (attrs.get("participant_type") or "").strip().upper()
        member_code = (attrs.get("lokos_member_code") or "").strip()
        shg_code = (attrs.get("lokos_shg_code") or "").strip()
        mobile_no = (attrs.get("mobile_no") or "").strip()
        employee_id = (attrs.get("employee_id") or "").strip()

        # Infer participant_type if not explicitly provided
        if not p_type:
            inferred = []
            if member_code or shg_code:
                inferred.append("BENEFICIARY")
            if mobile_no:
                inferred.append("TRAINER")
            if employee_id:
                inferred.append("STAFF")

            if len(inferred) == 0:
                raise serializers.ValidationError(
                    "Provide participant identifiers: (lokos_member_code + lokos_shg_code) for BENEFICIARY, "
                    "(mobile_no) for TRAINER, or (employee_id) for STAFF."
                )
            if len(inferred) > 1:
                raise serializers.ValidationError(
                    "Multiple participant identifier types provided. Specify 'participant_type' explicitly."
                )
            p_type = inferred[0]

        if p_type == "BENEFICIARY":
            if not member_code or not shg_code:
                raise serializers.ValidationError(
                    "Both 'lokos_member_code' and 'lokos_shg_code' are required for BENEFICIARY."
                )
        elif p_type == "TRAINER":
            if not mobile_no:
                raise serializers.ValidationError(
                    "'mobile_no' is required for TRAINER."
                )
        elif p_type == "STAFF":
            if not employee_id:
                raise serializers.ValidationError(
                    "'employee_id' is required for STAFF."
                )

        attrs["participant_type"] = p_type
        attrs["lokos_member_code"] = member_code
        attrs["lokos_shg_code"] = shg_code
        attrs["mobile_no"] = mobile_no
        attrs["employee_id"] = employee_id
        return attrs


def serialize_training_plan(plan):
    if not plan or not plan.is_active:
        return None
    theme = plan.theme if (plan.theme and plan.theme.is_active) else None
    return {
        "id": plan.id,
        "TH_urid": plan.TH_urid,
        "training_name": plan.training_name,
        "type_of_training": plan.type_of_training,
        "level_of_training": plan.level_of_training,
        "no_of_days": plan.no_of_days,
        "approval_status": plan.approval_status,
        "theme": (
            {
                "id": theme.id,
                "theme_name": theme.theme_name,
            }
            if theme
            else None
        ),
    }


def serialize_partner(partner):
    if not partner or not partner.is_active:
        return None
    return {
        "id": partner.id,
        "name": partner.name,
        "tp_short_name": partner.tp_short_name,
        "tpm_registration_no": partner.tpm_registration_no,
        "email": partner.email,
    }


def serialize_centre(centre):
    if not centre or not centre.is_active:
        return None
    return {
        "id": centre.id,
        "venue_name": centre.venue_name,
        "venue_address": centre.venue_address,
        "centre_type": centre.centre_type,
        "district_id": centre.district_id,
        "district_name_en": getattr(centre.district, "district_name_en", None)
        if centre.district
        else None,
        "block_id": centre.block_id,
        "block_name_en": getattr(centre.block, "block_name_en", None)
        if centre.block
        else None,
    }


def serialize_training_request(tr, participant_reg=None):
    if not tr or not tr.is_active:
        return None

    data = {
        "id": tr.id,
        "TH_urid": tr.TH_urid,
        "status": tr.status,
        "training_type": tr.training_type,
        "level": tr.level,
        "financial_year": tr.financial_year,
        "remarks": tr.remarks,
        "rejection_reason": tr.rejection_reason,
        "is_old": tr.is_old,
        "created_at": tr.created_at,
        "updated_at": tr.updated_at,
        "training_plan_id": tr.training_plan_id,
        "training_plan_name": (
            tr.training_plan.training_name
            if (tr.training_plan and tr.training_plan.is_active)
            else None
        ),
        "training_plan": serialize_training_plan(tr.training_plan),
        "partner_id": tr.partner_id,
        "partner_name": (
            tr.partner.name if (tr.partner and tr.partner.is_active) else None
        ),
        "partner": serialize_partner(tr.partner),
        "district_id": tr.district_id,
        "district_name_en": (
            getattr(tr.district, "district_name_en", None) if tr.district else None
        ),
        "block_id": tr.block_id,
        "block_name_en": (
            getattr(tr.block, "block_name_en", None) if tr.block else None
        ),
        "block_name_local": (
            getattr(tr.block, "block_name_local", None) if tr.block else None
        ),
    }

    if participant_reg is not None:
        data["participant_registration"] = {
            "id": participant_reg.id,
            "CB_selected": participant_reg.CB_selected,
            "attended": participant_reg.attended,
            "is_replaced": participant_reg.is_replaced,
            "registered_on": participant_reg.registered_on,
            "district_id": participant_reg.district_id,
            "district_name_en": (
                getattr(participant_reg.district, "district_name_en", None)
                if participant_reg.district
                else None
            ),
            "block_id": participant_reg.block_id,
            "block_name_en": (
                getattr(participant_reg.block, "block_name_en", None)
                if participant_reg.block
                else None
            ),
        }

    return data


def serialize_attendance_summary(summary):
    if not summary or not summary.is_active:
        return None
    return {
        "id": summary.id,
        "total_training_days": summary.total_training_days,
        "days_present": summary.days_present,
        "attendance_percentage": float(summary.attendance_percentage or 0),
        "is_dropout": summary.is_dropout,
        "is_successful": summary.is_successful,
    }


def serialize_batch_detail(batch, batch_part=None, attendance_summary=None):
    if not batch or not batch.is_active:
        return None

    linked_tr = (
        batch_part.training_request
        if (
            batch_part
            and batch_part.training_request
            and batch_part.training_request.is_active
        )
        else None
    )

    return {
        "id": batch.id,
        "TH_urid": batch.TH_urid,
        "code": batch.code,
        "status": batch.status,
        "batch_type": batch.batch_type,
        "level": batch.level,
        "participant_type": batch.participant_type,
        "financial_year": batch.financial_year,
        "start_date": batch.start_date,
        "end_date": batch.end_date,
        "time_of_training": batch.time_of_training,
        "is_old": batch.is_old,
        "rejection_reason": batch.rejection_reason,
        "includes_lateral_entries": batch.includes_lateral_entries,
        "created_at": batch.created_at,
        "updated_at": batch.updated_at,
        "training_plan_id": batch.training_plan_id,
        "training_plan_name": (
            batch.training_plan.training_name
            if (batch.training_plan and batch.training_plan.is_active)
            else None
        ),
        "training_plan": serialize_training_plan(batch.training_plan),
        "partner_id": batch.partner_id,
        "partner_name": (
            batch.partner.name if (batch.partner and batch.partner.is_active) else None
        ),
        "partner": serialize_partner(batch.partner),
        "centre_id": batch.centre_id,
        "centre": serialize_centre(batch.centre),
        "district_id": batch.district_id,
        "district_name_en": (
            getattr(batch.district, "district_name_en", None)
            if batch.district
            else None
        ),
        "block_id": batch.block_id,
        "block_name_en": (
            getattr(batch.block, "block_name_en", None) if batch.block else None
        ),
        "block_name_local": (
            getattr(batch.block, "block_name_local", None) if batch.block else None
        ),
        "batch_participation_id": batch_part.id if batch_part else None,
        "is_lateral_in_batch": batch_part.is_lateral if batch_part else None,
        "training_request": serialize_training_request(linked_tr),
        "attendance_summary": serialize_attendance_summary(attendance_summary),
    }