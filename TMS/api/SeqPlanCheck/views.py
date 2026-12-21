# pragati_setu/TMS/api/SeqPlanCheck/views.py
from django.db.models import Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from TMS.models import (
    BatchBeneficiary,
    BatchStaff,
    BatchTrainer,
    BeneficiaryAttendanceSummary,
    TRBeneficiary,
    TRStaff,
    TRTrainer,
    TrainingPlan,
    TrainingPlanSequence,
)
from .serializers import (
    SeqPlanCheckRequestSerializer,
    serialize_batch_detail,
    serialize_training_plan,
    serialize_training_request,
)


class SeqPlanCheckAPIView(APIView):
    """
    Checks sequential training plan eligibility for a participant
    (BENEFICIARY, TRAINER, or STAFF) strictly using is_active=True records.

    Supports both GET (query params) and POST (JSON body).
    """

    permission_classes = [IsAuthenticated]

    ACTIVE_BATCH_STATUSES = ["DRAFT", "PENDING", "SCHEDULED", "ONGOING", "REJECTED"]
    COMPLETED_BATCH_STATUSES = ["COMPLETED", "REVIEW", "CLOSED"]

    def get(self, request, *args, **kwargs):
        return self._handle_check(request.query_params)

    def post(self, request, *args, **kwargs):
        return self._handle_check(request.data)

    # ------------------------------------------------------------------
    # Active-only Participant Lookups
    # ------------------------------------------------------------------

    def _get_tr_registrations(self, p_type, validated, plan):
        """
        Returns all active, non-replaced, non-rejected TR registrations
        for this participant in the given training plan.
        """
        common_tr_filters = {
            "is_active": True,
            "is_replaced": False,
            "training__is_active": True,
            "training__training_plan": plan,
            "training__training_plan__is_active": True,
        }
        tr_select = (
            "training",
            "training__training_plan",
            "training__training_plan__theme",
            "training__partner",
            "training__district",
            "training__block",
            "district",
            "block",
        )

        if p_type == "BENEFICIARY":
            qs = TRBeneficiary.objects.filter(
                lokos_member_code=validated["lokos_member_code"],
                lokos_shg_code=validated["lokos_shg_code"],
                **common_tr_filters,
            )
        elif p_type == "TRAINER":
            mobile = validated["mobile_no"]
            qs = TRTrainer.objects.filter(
                Q(mobile_no=mobile)
                | Q(trainer__mobile_no=mobile, trainer__is_active=True),
                **common_tr_filters,
            )
        else:  # STAFF
            qs = TRStaff.objects.filter(
                staff__employee_id=validated["employee_id"],
                staff__is_active=True,
                **common_tr_filters,
            )

        return list(
            qs.exclude(training__status="REJECTED")
            .select_related(*tr_select)
            .order_by("-id")
        )

    def _get_batch_participations(self, p_type, validated, plan):
        """
        Returns all active, non-replaced batch participations for this
        participant in the given training plan.
        """
        common_batch_filters = {
            "is_active": True,
            "is_replaced": False,
            "batch__is_active": True,
            "batch__training_plan": plan,
            "batch__training_plan__is_active": True,
        }
        batch_select = (
            "batch",
            "batch__training_plan",
            "batch__training_plan__theme",
            "batch__partner",
            "batch__centre",
            "batch__centre__district",
            "batch__centre__block",
            "batch__district",
            "batch__block",
            "training_request",
            "training_request__training_plan",
            "training_request__training_plan__theme",
            "training_request__partner",
            "training_request__district",
            "training_request__block",
        )

        if p_type == "BENEFICIARY":
            qs = BatchBeneficiary.objects.filter(
                beneficiary__is_active=True,
                beneficiary__lokos_member_code=validated["lokos_member_code"],
                beneficiary__lokos_shg_code=validated["lokos_shg_code"],
                **common_batch_filters,
            )
        elif p_type == "TRAINER":
            mobile = validated["mobile_no"]
            qs = BatchTrainer.objects.filter(
                Q(trainer__mobile_no=mobile)
                | Q(
                    trainer__trainer__mobile_no=mobile,
                    trainer__trainer__is_active=True,
                ),
                trainer__is_active=True,
                **common_batch_filters,
            )
        else:  # STAFF
            qs = BatchStaff.objects.filter(
                staff__is_active=True,
                staff__staff__is_active=True,
                staff__staff__employee_id=validated["employee_id"],
                **common_batch_filters,
            )

        return list(qs.select_related(*batch_select).order_by("-id"))

    def _get_attendance_summaries_map(self, p_type, batch_part_ids):
        """
        Returns {batch_participation_id: BeneficiaryAttendanceSummary}
        strictly filtered by is_active=True.
        """
        if not batch_part_ids:
            return {}

        if p_type == "BENEFICIARY":
            fk_field = "batch_beneficiary_id"
        elif p_type == "TRAINER":
            fk_field = "batch_trainer_id"
        else:
            fk_field = "batch_staff_id"

        summaries = BeneficiaryAttendanceSummary.objects.filter(
            is_active=True,
            batch__is_active=True,
            **{f"{fk_field}__in": batch_part_ids},
        )
        return {getattr(s, fk_field): s for s in summaries}

    # ------------------------------------------------------------------
    # Step Evaluation Engine
    # ------------------------------------------------------------------

    def _evaluate_previous_step(self, p_type, validated, seq_step):
        prev_plan = seq_step.training_plan
        tr_regs = self._get_tr_registrations(p_type, validated, prev_plan)
        batch_parts = self._get_batch_participations(p_type, validated, prev_plan)

        base_step_info = {
            "step_order": seq_step.step_order,
            "training_plan_id": prev_plan.id,
            "training_plan_name": prev_plan.training_name,
        }

        # 1. Not present in any Training Request (or Batch) for this step -> Lateral Entry
        if not tr_regs and not batch_parts:
            return {
                **base_step_info,
                "step_eligible": True,
                "is_lateral": True,
                "step_status": "LATERAL_ENTRY",
                "reason": (
                    f"Participant has no record in Step {seq_step.step_order} "
                    f"({prev_plan.training_name}); treated as lateral entry."
                ),
            }

        summaries_map = self._get_attendance_summaries_map(
            p_type, [bp.id for bp in batch_parts]
        )

        # Partition batch participations by batch status
        active_batch_parts = []
        completed_batch_parts = []
        for bp in batch_parts:
            b_status = (bp.batch.status or "").upper()
            if b_status in self.COMPLETED_BATCH_STATUSES:
                completed_batch_parts.append(bp)
            elif b_status in self.ACTIVE_BATCH_STATUSES:
                active_batch_parts.append(bp)

        # 2. If participant ALREADY succeeded in any completed batch of this step -> PASSED
        for bp in completed_batch_parts:
            att_summary = summaries_map.get(bp.id)
            if att_summary and att_summary.is_successful:
                return {
                    **base_step_info,
                    "step_eligible": True,
                    "is_lateral": False,
                    "step_status": "COMPLETED_SUCCESSFUL",
                    "reason": (
                        f"Participant successfully completed Step {seq_step.step_order} "
                        f"({prev_plan.training_name}) in Batch {bp.batch.code or bp.batch_id}."
                    ),
                    "batch_details": serialize_batch_detail(
                        bp.batch, batch_part=bp, attendance_summary=att_summary
                    ),
                }

        # 3. Check if participant is in a BATCHING Training Request (not yet in a batch)
        batched_tr_ids = {
            bp.training_request_id for bp in batch_parts if bp.training_request_id
        }
        batching_tr_regs = [
            reg
            for reg in tr_regs
            if (reg.training.status or "").upper() == "BATCHING"
            and reg.training_id not in batched_tr_ids
        ]

        if batching_tr_regs:
            return {
                **base_step_info,
                "step_eligible": False,
                "is_lateral": False,
                "step_status": "IN_BATCHING_TRAINING_REQUEST",
                "reason": (
                    f"Ineligible: Participant is currently in a BATCHING Training Request "
                    f"for Step {seq_step.step_order} ({prev_plan.training_name})."
                ),
                "training_requests": [
                    serialize_training_request(reg.training, participant_reg=reg)
                    for reg in batching_tr_regs
                ],
            }

        # 4. Check if participant is in an ACTIVE batch (DRAFT, PENDING, SCHEDULED, ONGOING, REJECTED)
        if active_batch_parts:
            return {
                **base_step_info,
                "step_eligible": False,
                "is_lateral": False,
                "step_status": "IN_ACTIVE_BATCH",
                "reason": (
                    f"Ineligible: Participant is enrolled in an active batch for "
                    f"Step {seq_step.step_order} ({prev_plan.training_name})."
                ),
                "batches": [
                    serialize_batch_detail(
                        bp.batch,
                        batch_part=bp,
                        attendance_summary=summaries_map.get(bp.id),
                    )
                    for bp in active_batch_parts
                ],
            }

        # 5. Completed batches exist, but participant was NOT successful in any of them
        if completed_batch_parts:
            return {
                **base_step_info,
                "step_eligible": False,
                "is_lateral": False,
                "step_status": "FAILED_IN_COMPLETED_BATCH",
                "reason": (
                    f"Ineligible: Participant did not successfully complete "
                    f"Step {seq_step.step_order} ({prev_plan.training_name})."
                ),
                "failed_batches": [
                    serialize_batch_detail(
                        bp.batch,
                        batch_part=bp,
                        attendance_summary=summaries_map.get(bp.id),
                    )
                    for bp in completed_batch_parts
                ],
            }

        # 6. Fallback: Participant is in an active TR (e.g., BATCHING/PENDING/ONGOING/REVIEW/COMPLETED)
        #    with no active batch record found
        return {
            **base_step_info,
            "step_eligible": False,
            "is_lateral": False,
            "step_status": "TRAINING_REQUEST_PENDING_COMPLETION",
            "reason": (
                f"Ineligible: Participant is registered in a Training Request for "
                f"Step {seq_step.step_order} ({prev_plan.training_name}) without a completed successful batch."
            ),
            "training_requests": [
                serialize_training_request(reg.training, participant_reg=reg)
                for reg in tr_regs
            ],
        }

    # ------------------------------------------------------------------
    # Main Request Handler
    # ------------------------------------------------------------------

    def _handle_check(self, raw_data):
        serializer = SeqPlanCheckRequestSerializer(data=raw_data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        p_type = validated["participant_type"]
        plan_id = validated["training_plan_id"]

        target_plan = (
            TrainingPlan.objects.filter(id=plan_id, is_active=True)
            .select_related("theme")
            .first()
        )
        if not target_plan:
            return Response(
                {"error": f"Active TrainingPlan with id={plan_id} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        participant_identifier = (
            {
                "participant_type": "BENEFICIARY",
                "lokos_member_code": validated["lokos_member_code"],
                "lokos_shg_code": validated["lokos_shg_code"],
            }
            if p_type == "BENEFICIARY"
            else (
                {
                    "participant_type": "TRAINER",
                    "mobile_no": validated["mobile_no"],
                }
                if p_type == "TRAINER"
                else {
                    "participant_type": "STAFF",
                    "employee_id": validated["employee_id"],
                }
            )
        )

        # 1. Check if target training plan is part of an active TrainingPlanSequence
        current_seq = (
            TrainingPlanSequence.objects.filter(
                training_plan=target_plan,
                is_active=True,
                training_plan__is_active=True,
            )
            .order_by("step_order", "id")
            .first()
        )

        if not current_seq:
            return Response(
                {
                    "eligible": True,
                    "is_sequential": False,
                    "is_lateral": False,
                    "sequence_group_name": None,
                    "step_order": None,
                    "participant": participant_identifier,
                    "training_plan": serialize_training_plan(target_plan),
                    "reason": "Training plan is not part of a sequential plan. Participant is eligible.",
                    "previous_steps_checked": [],
                    "blocking_step": None,
                },
                status=status.HTTP_200_OK,
            )

        # 2. If sequence step is 1st -> Eligible directly
        if current_seq.step_order <= 1:
            return Response(
                {
                    "eligible": True,
                    "is_sequential": True,
                    "is_lateral": False,
                    "sequence_group_name": current_seq.sequence_group_name,
                    "step_order": current_seq.step_order,
                    "participant": participant_identifier,
                    "training_plan": serialize_training_plan(target_plan),
                    "reason": "Training plan is Step 1 of the sequence. Participant is eligible.",
                    "previous_steps_checked": [],
                    "blocking_step": None,
                },
                status=status.HTTP_200_OK,
            )

        # 3. Fetch all active previous steps in ascending order (1, 2, ..., step_order - 1)
        previous_steps = list(
            TrainingPlanSequence.objects.filter(
                sequence_group_name=current_seq.sequence_group_name,
                step_order__lt=current_seq.step_order,
                is_active=True,
                training_plan__isnull=False,
                training_plan__is_active=True,
            )
            .select_related("training_plan", "training_plan__theme")
            .order_by("step_order", "id")
        )

        checked_steps = []
        lateral_steps = []

        for prev_step in previous_steps:
            step_result = self._evaluate_previous_step(p_type, validated, prev_step)
            checked_steps.append(step_result)

            if step_result.get("is_lateral"):
                lateral_steps.append(prev_step.step_order)

            if not step_result["step_eligible"]:
                return Response(
                    {
                        "eligible": False,
                        "is_sequential": True,
                        "is_lateral": len(lateral_steps) > 0,
                        "lateral_steps": lateral_steps,
                        "sequence_group_name": current_seq.sequence_group_name,
                        "step_order": current_seq.step_order,
                        "participant": participant_identifier,
                        "training_plan": serialize_training_plan(target_plan),
                        "reason": step_result["reason"],
                        "blocking_step": step_result,
                        "previous_steps_checked": checked_steps,
                    },
                    status=status.HTTP_200_OK,
                )

        # 4. All previous steps either passed successfully or qualified as lateral entry
        is_lateral = len(lateral_steps) > 0
        reason = (
            f"Participant is eligible for Step {current_seq.step_order} "
            f"({target_plan.training_name}) as a lateral entry "
            f"(no prior record in step(s): {', '.join(map(str, lateral_steps))})."
            if is_lateral
            else f"Participant successfully completed all prior sequential steps and is eligible for "
            f"Step {current_seq.step_order} ({target_plan.training_name})."
        )

        return Response(
            {
                "eligible": True,
                "is_sequential": True,
                "is_lateral": is_lateral,
                "lateral_steps": lateral_steps,
                "sequence_group_name": current_seq.sequence_group_name,
                "step_order": current_seq.step_order,
                "participant": participant_identifier,
                "training_plan": serialize_training_plan(target_plan),
                "reason": reason,
                "blocking_step": None,
                "previous_steps_checked": checked_steps,
            },
            status=status.HTTP_200_OK,
        )