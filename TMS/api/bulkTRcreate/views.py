import logging
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from TMS.models import *
from .serializers import BulkTrainingRequestOneShotSerializer

logger = logging.getLogger(__name__)


class CreateBulkTrainingRequestOneShotAPIView(APIView):
    """
    Creates one or multiple TrainingRequests along with all of their
    respective participants (TRBeneficiary / TRTrainer / TRStaff) inside
    a single strict atomic transaction. Automatically generates requests
    for subsequent sequence steps if defined in TrainingPlanSequence,
    skipping conflicted participants on subsequent sequential plans.
    """
    permission_classes = [IsAuthenticated]

    ACTIVE_BATCH_STATUSES = ["DRAFT", "PENDING", "SCHEDULED", "ONGOING", "REJECTED"]
    COMPLETED_BATCH_STATUSES = ["COMPLETED", "REVIEW", "CLOSED"]

    def _get_participant_conflict(self, t_type, p, plan_obj, fin_year, district):
        """
        Checks whether a single participant is conflicted for a given training_plan:
        1. Already in an active 'BATCHING' TrainingRequest for (fin_year, district, plan_obj).
        2. Already engaged in an active batch or successfully completed batch of plan_obj in fin_year.
        Returns a conflict dict if conflicted, else None.
        """
        batch_status_q = Q(batch__status__in=self.ACTIVE_BATCH_STATUSES) | Q(
            batch__status__in=self.COMPLETED_BATCH_STATUSES,
            attendance_summary__is_active=True,
            attendance_summary__is_successful=True,
        )

        if t_type == "BENEFICIARY":
            member_code = p["lokos_member_code"]
            shg_code = p.get("lokos_shg_code") or ""

            # Check 1: Active BATCHING TR
            existing_ben = (
                TRBeneficiary.objects.filter(
                    is_active=True,
                    is_replaced=False,
                    lokos_member_code=member_code,
                    training__is_active=True,
                    training__status="BATCHING",
                    training__financial_year=fin_year,
                    training__district=district,
                    training__training_plan=plan_obj,
                )
                .select_related("training")
                .first()
            )
            if existing_ben:
                return {
                    "training_type": "BENEFICIARY",
                    "member_name": p["member_name"],
                    "lokos_shg_code": shg_code,
                    "lokos_member_code": member_code,
                    "training_request_id": existing_ben.training_id,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": "Participant is already in an active Training Request with status BATCHING for this financial year, district, and training plan.",
                }

            # Check 2: Active or Successfully Completed Batch of this Training Plan
            existing_batch_ben = (
                BatchBeneficiary.objects.filter(
                    batch_status_q,
                    is_active=True,
                    is_replaced=False,
                    beneficiary__is_active=True,
                    beneficiary__lokos_member_code=member_code,
                    batch__is_active=True,
                    batch__training_plan=plan_obj,
                    batch__financial_year=fin_year,
                )
                .select_related("batch")
                .first()
            )
            if existing_batch_ben:
                batch = existing_batch_ben.batch
                return {
                    "training_type": "BENEFICIARY",
                    "member_name": p["member_name"],
                    "lokos_shg_code": shg_code,
                    "lokos_member_code": member_code,
                    "batch_id": batch.id,
                    "batch_code": batch.code,
                    "batch_status": batch.status,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": f"Participant is already engaged in Batch {batch.code or batch.id} ({batch.status}) for this training plan and financial year.",
                }

        elif t_type == "TRAINER":
            mt = p["trainer"]
            mobile = p.get("mobile_no") or getattr(mt, "mobile_no", None)

            trainer_q = Q(trainer=mt, trainer__is_active=True)
            if mobile:
                trainer_q |= Q(mobile_no=mobile) | Q(
                    trainer__mobile_no=mobile, trainer__is_active=True
                )

            # Check 1: Active BATCHING TR
            existing_tr = (
                TRTrainer.objects.filter(
                    trainer_q,
                    is_active=True,
                    is_replaced=False,
                    training__is_active=True,
                    training__status="BATCHING",
                    training__financial_year=fin_year,
                    training__district=district,
                    training__training_plan=plan_obj,
                )
                .select_related("training")
                .first()
            )
            if existing_tr:
                return {
                    "training_type": "TRAINER",
                    "trainer_id": mt.id,
                    "full_name": p.get("full_name") or mt.full_name or "",
                    "mobile_no": mobile or "",
                    "training_request_id": existing_tr.training_id,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": "Participant is already in an active Training Request with status BATCHING for this financial year, district, and training plan.",
                }

            # Check 2a: Active or Successfully Completed Batch as Trainer Trainee
            bt_q = Q(trainer__trainer=mt, trainer__trainer__is_active=True)
            if mobile:
                bt_q |= Q(trainer__mobile_no=mobile) | Q(
                    trainer__trainer__mobile_no=mobile,
                    trainer__trainer__is_active=True,
                )

            existing_batch_tr = (
                BatchTrainer.objects.filter(
                    bt_q,
                    batch_status_q,
                    is_active=True,
                    is_replaced=False,
                    trainer__is_active=True,
                    batch__is_active=True,
                    batch__training_plan=plan_obj,
                    batch__financial_year=fin_year,
                )
                .select_related("batch")
                .first()
            )
            if existing_batch_tr:
                batch = existing_batch_tr.batch
                return {
                    "training_type": "TRAINER",
                    "trainer_id": mt.id,
                    "full_name": p.get("full_name") or mt.full_name or "",
                    "mobile_no": mobile or "",
                    "batch_id": batch.id,
                    "batch_code": batch.code,
                    "batch_status": batch.status,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": f"Participant is already engaged in Batch {batch.code or batch.id} ({batch.status}) for this training plan and financial year.",
                }

            # Check 2b: Active Batch as Assigned Master Trainer (matches ParticipantStatusCheckAPI)
            bmt_q = Q(master_trainer=mt, master_trainer__is_active=True)
            if mobile:
                bmt_q |= Q(
                    master_trainer__mobile_no=mobile,
                    master_trainer__is_active=True,
                )

            existing_batch_mt = (
                BatchMasterTrainer.objects.filter(
                    bmt_q,
                    is_active=True,
                    batch__is_active=True,
                    batch__training_plan=plan_obj,
                    batch__financial_year=fin_year,
                    batch__status__in=self.ACTIVE_BATCH_STATUSES,
                )
                .select_related("batch")
                .first()
            )
            if existing_batch_mt:
                batch = existing_batch_mt.batch
                return {
                    "training_type": "TRAINER",
                    "trainer_id": mt.id,
                    "full_name": p.get("full_name") or mt.full_name or "",
                    "mobile_no": mobile or "",
                    "batch_id": batch.id,
                    "batch_code": batch.code,
                    "batch_status": batch.status,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": f"Trainer is already engaged as Master Trainer in Batch {batch.code or batch.id} ({batch.status}) for this training plan and financial year.",
                }

        elif t_type == "STAFF":
            sp = p["staff"]
            emp_id = getattr(sp, "employee_id", None)

            staff_q = Q(staff=sp, staff__is_active=True)
            if emp_id:
                staff_q |= Q(staff__employee_id=emp_id, staff__is_active=True)

            # Check 1: Active BATCHING TR
            existing_st = (
                TRStaff.objects.filter(
                    staff_q,
                    is_active=True,
                    is_replaced=False,
                    training__is_active=True,
                    training__status="BATCHING",
                    training__financial_year=fin_year,
                    training__district=district,
                    training__training_plan=plan_obj,
                )
                .select_related("training")
                .first()
            )
            if existing_st:
                return {
                    "training_type": "STAFF",
                    "staff_id": sp.id,
                    "full_name": p.get("full_name") or sp.full_name or "",
                    "employee_id": emp_id or "",
                    "training_request_id": existing_st.training_id,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": "Participant is already in an active Training Request with status BATCHING for this financial year, district, and training plan.",
                }

            # Check 2: Active or Successfully Completed Batch of this Training Plan
            bs_q = Q(staff__staff=sp, staff__staff__is_active=True)
            if emp_id:
                bs_q |= Q(
                    staff__staff__employee_id=emp_id,
                    staff__staff__is_active=True,
                )

            existing_batch_st = (
                BatchStaff.objects.filter(
                    bs_q,
                    batch_status_q,
                    is_active=True,
                    is_replaced=False,
                    staff__is_active=True,
                    batch__is_active=True,
                    batch__training_plan=plan_obj,
                    batch__financial_year=fin_year,
                )
                .select_related("batch")
                .first()
            )
            if existing_batch_st:
                batch = existing_batch_st.batch
                return {
                    "training_type": "STAFF",
                    "staff_id": sp.id,
                    "full_name": p.get("full_name") or sp.full_name or "",
                    "employee_id": emp_id or "",
                    "batch_id": batch.id,
                    "batch_code": batch.code,
                    "batch_status": batch.status,
                    "training_plan_id": plan_obj.id,
                    "district_id": district.district_id if district else None,
                    "financial_year": fin_year,
                    "reason": f"Participant is already engaged in Batch {batch.code or batch.id} ({batch.status}) for this training plan and financial year.",
                }

        return None

    def post(self, request, *args, **kwargs):
        serializer = BulkTrainingRequestOneShotSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        tr_list_data = serializer.validated_data["training_requests"]
        og_req_user = request.user if getattr(request.user, "is_authenticated", False) else None
        request_user = MasterUser.objects.filter(username=og_req_user.username).first() if og_req_user else None

        # =================================================================
        # PRE-TRANSACTION CHECK (BASE PLAN):
        # 1) PARTICIPANT NOT IN ANOTHER 'BATCHING' TR
        # 2) PARTICIPANT NOT ALREADY ENGAGED IN A BATCH OF THIS TRAINING PLAN
        # =================================================================
        engaged_participants = []

        for tr_data in tr_list_data:
            t_type = tr_data["training_type"]
            participants_data = tr_data["validated_participants"]
            fin_year = tr_data["financial_year"]
            district = tr_data["district"]
            base_training_plan = tr_data["training_plan"]

            for p in participants_data:
                conflict = self._get_participant_conflict(
                    t_type=t_type,
                    p=p,
                    plan_obj=base_training_plan,
                    fin_year=fin_year,
                    district=district,
                )
                if conflict:
                    engaged_participants.append(conflict)

        if engaged_participants:
            return Response(
                {
                    "error": "One or more participants are already engaged in an active Training Request (BATCHING) or Batch for the same financial year and training plan.",
                    "engaged_participants": engaged_participants,
                },
                status=status.HTTP_409_CONFLICT,
            )

        created_requests_summary = []
        skipped_sequential_plans = []
        shg_codes_to_enqueue = set()

        try:
            # =================================================================
            # STRICT ATOMIC TRANSACTION: ALL TRs + ALL SEQUENTIAL STEPS OR NOTHING
            # =================================================================
            with transaction.atomic():
                for tr_data in tr_list_data:
                    t_type = tr_data["training_type"]
                    participants_data = tr_data["validated_participants"]
                    creator = tr_data.get("created_by") or request_user
                    base_training_plan = tr_data["training_plan"]
                    fin_year = tr_data["financial_year"]
                    district = tr_data["district"]

                    # 1. Determine all training plans to create (Base plan + any subsequent sequence steps)
                    current_seq = TrainingPlanSequence.objects.filter(
                        training_plan=base_training_plan,
                        is_active=True,
                        training_plan__is_active=True,
                    ).first()

                    plans_to_create = [base_training_plan]

                    if current_seq:
                        sequence_steps = TrainingPlanSequence.objects.filter(
                            sequence_group_name=current_seq.sequence_group_name,
                            step_order__gte=current_seq.step_order,  # includes step 2 and later
                            is_active=True,
                            training_plan__isnull=False,
                            training_plan__is_active=True,
                        ).order_by("step_order")

                        plans_to_create = list(
                            dict.fromkeys(step.training_plan for step in sequence_steps)
                        )

                    # 2. Iterate and create a TrainingRequest for each plan in the chain,
                    #    filtering out conflicted participants for subsequent sequential steps.
                    for plan_obj in plans_to_create:
                        is_sequential_step = plan_obj.id != base_training_plan.id
                        eligible_participants = []
                        skipped_for_plan = []

                        if is_sequential_step:
                            for p in participants_data:
                                conflict = self._get_participant_conflict(
                                    t_type=t_type,
                                    p=p,
                                    plan_obj=plan_obj,
                                    fin_year=fin_year,
                                    district=district,
                                )
                                if conflict:
                                    skipped_for_plan.append(conflict)
                                else:
                                    eligible_participants.append(p)

                            # Do not create an empty sequential TrainingRequest if all participants conflicted
                            if not eligible_participants:
                                skipped_sequential_plans.append({
                                    "training_plan_id": plan_obj.id,
                                    "training_plan_name": plan_obj.training_name,
                                    "reason": "All participants were already engaged in a BATCHING Training Request or Batch for this sequential training plan.",
                                    "skipped_participants_count": len(skipped_for_plan),
                                    "skipped_participants": skipped_for_plan,
                                })
                                continue
                        else:
                            eligible_participants = participants_data

                        tr_instance = TrainingRequest.objects.create(
                            financial_year=fin_year,
                            training_plan=plan_obj,
                            partner=tr_data["partner"],
                            training_type=t_type,
                            level=tr_data.get("level", "BLOCK"),
                            status=tr_data.get("status", "BATCHING"),
                            district=district,
                            block=tr_data.get("block"),
                            remarks=tr_data.get("remarks") or "",
                            is_old=tr_data.get("is_old", False),
                            created_by=creator,
                            is_active=True,
                        )

                        created_participants_count = 0

                        if t_type == "BENEFICIARY":
                            beneficiary_objs = [
                                TRBeneficiary(
                                    training=tr_instance,
                                    lokos_shg_code=p.get("lokos_shg_code") or "",
                                    lokos_shg_name=p.get("lokos_shg_name") or "",
                                    lokos_member_code=p["lokos_member_code"],
                                    member_name=p["member_name"],
                                    relation=p.get("relation") or "",
                                    relation_name=p.get("relation_name") or "",
                                    age=p.get("age"),
                                    gender=p.get("gender") or "",
                                    designation=p.get("designation") or "",
                                    pld_status=p.get("pld_status") or "NO",
                                    social_category=p.get("social_category") or "",
                                    religion=p.get("religion") or "",
                                    mobile=p.get("mobile") or "",
                                    email=p.get("email") or "",
                                    education=p.get("education") or "",
                                    address=p.get("address") or "",
                                    district=p.get("district") or tr_instance.district,
                                    block=p.get("block") or tr_instance.block,
                                    panchayat=p.get("panchayat"),
                                    village=p.get("village"),
                                    remarks=p.get("remarks") or "",
                                    created_by=creator,
                                    is_active=True,
                                )
                                for p in eligible_participants
                            ]
                            TRBeneficiary.objects.bulk_create(beneficiary_objs)
                            created_participants_count = len(beneficiary_objs)
                            for b_obj in beneficiary_objs:
                                code_clean = (b_obj.lokos_shg_code or "").strip()
                                if code_clean:
                                    shg_codes_to_enqueue.add(code_clean)

                        elif t_type == "TRAINER":
                            trainer_objs = []
                            for p in eligible_participants:
                                mt = p["trainer"]
                                trainer_objs.append(
                                    TRTrainer(
                                        training=tr_instance,
                                        trainer=mt,
                                        full_name=p.get("full_name") or mt.full_name or "",
                                        mobile_no=p.get("mobile_no") or mt.mobile_no or "",
                                        aadhaar_no=p.get("aadhaar_no") or mt.aadhaar_no or "",
                                        district=p.get("district") or mt.empanel_district or tr_instance.district,
                                        block=p.get("block") or mt.empanel_block or tr_instance.block,
                                        remarks=p.get("remarks") or "",
                                        created_by=creator,
                                        is_active=True,
                                    )
                                )
                            TRTrainer.objects.bulk_create(trainer_objs)
                            created_participants_count = len(trainer_objs)

                        elif t_type == "STAFF":
                            staff_objs = []
                            for p in eligible_participants:
                                sp = p["staff"]
                                staff_objs.append(
                                    TRStaff(
                                        training=tr_instance,
                                        staff=sp,
                                        full_name=p.get("full_name") or sp.full_name or "",
                                        designation=p.get("designation") or sp.designation or "",
                                        theme=p.get("theme") or sp.theme,
                                        district=p.get("district") or sp.district or tr_instance.district,
                                        block=p.get("block") or sp.block or tr_instance.block,
                                        remarks=p.get("remarks") or "",
                                        created_by=creator,
                                        is_active=True,
                                    )
                                )
                            TRStaff.objects.bulk_create(staff_objs)
                            created_participants_count = len(staff_objs)

                        created_requests_summary.append({
                            "training_request_id": tr_instance.id,
                            "TH_urid": tr_instance.TH_urid,
                            "training_type": tr_instance.training_type,
                            "training_plan_id": tr_instance.training_plan_id,
                            "level": tr_instance.level,
                            "status": tr_instance.status,
                            "district_id": tr_instance.district_id,
                            "block_id": tr_instance.block_id,
                            "participants_created": created_participants_count,
                            "skipped_participants_count": len(skipped_for_plan),
                            "skipped_participants": skipped_for_plan,
                        })

                # Enqueue / bump involved SHG codes to Priority 1 PENDING for LokOS Sync
                if shg_codes_to_enqueue:
                    existing_codes = set(
                        LokosSHGSyncTracker.objects.filter(
                            lokos_shg_code__in=shg_codes_to_enqueue
                        ).values_list("lokos_shg_code", flat=True)
                    )
                    new_codes = shg_codes_to_enqueue - existing_codes
                    if new_codes:
                        LokosSHGSyncTracker.objects.bulk_create(
                            [
                                LokosSHGSyncTracker(
                                    lokos_shg_code=code,
                                    sync_status="PENDING",
                                    priority=1,
                                    created_by=request_user,
                                    is_active=True,
                                )
                                for code in new_codes
                            ],
                            ignore_conflicts=True,
                        )
                    if existing_codes:
                        LokosSHGSyncTracker.objects.filter(
                            lokos_shg_code__in=existing_codes
                        ).update(
                            sync_status="PENDING",
                            priority=1,
                            next_retry_at=None,
                            retry_count=0,
                            is_active=True,
                            updated_by=request_user,
                            updated_at=timezone.now(),
                        )

            return Response(
                {
                    "message": f"Successfully created {len(created_requests_summary)} Training Request(s) including auto-generated sequential steps.",
                    "total_requests_created": len(created_requests_summary),
                    "results": created_requests_summary,
                    "skipped_sequential_plans": skipped_sequential_plans,
                },
                status=status.HTTP_201_CREATED,
            )

        except Exception as e:
            logger.exception(f"Atomic TrainingRequest creation failed: {e}")
            return Response(
                {
                    "error": "Failed to create Training Request(s). Transaction rolled back completely.",
                    "detail": str(e),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )