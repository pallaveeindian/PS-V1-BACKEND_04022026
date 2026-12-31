# pragati_setu/TMS/models.py
import uuid
import random
import string
from django.db import models, transaction
from django.utils import timezone
from django.core.validators import MinValueValidator, MaxValueValidator
from django.core.exceptions import ValidationError
from core.models import MasterUser, MasterDistrict, MasterBlock, MasterPanchayat, MasterVillage
from django.db.models import Max, UniqueConstraint, Q
from django.db.models.signals import post_save
from django.dispatch import receiver

def generate_custom_th_urid():
    # Example generator for format like: TH_1AN33KN221 (prefix TH_ + 11 alnum)
    body = ''.join(random.choices(string.ascii_uppercase + string.digits, k=11))
    return f"TH_{body}"

class SoftDeleteMixin(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_column='created_at')
    updated_at = models.DateTimeField(auto_now=True, db_column='updated_at')
    deleted_at = models.DateTimeField(null=True, blank=True, db_column='deleted_at')
    created_by = models.ForeignKey(
        MasterUser, null=True, blank=True, on_delete=models.SET_NULL,
        db_column='created_by', related_name='+', db_constraint=False
    )
    updated_by = models.ForeignKey(
        MasterUser, null=True, blank=True, on_delete=models.SET_NULL,
        db_column='updated_by', related_name='+', db_constraint=False
    )
    deleted_by = models.ForeignKey(
        MasterUser, null=True, blank=True, on_delete=models.SET_NULL,
        db_column='deleted_by', related_name='+', db_constraint=False
    )
    is_active = models.BooleanField(default=True, db_column='is_active')

    TH_urid = models.CharField(
        max_length=36,
        default=generate_custom_th_urid,
        editable=False,
        db_column='TH_urid'
    )

    class Meta:
        abstract = True

    def delete(self, using=None, keep_parents=False, by_user: MasterUser = None):
        self.deleted_at = timezone.now()
        self.is_active = False
        if by_user is not None:
            try:
                if isinstance(by_user, MasterUser):
                    self.deleted_by = by_user
                else:
                    self.deleted_by_id = int(by_user)
            except Exception:
                pass
        self.save()

    def hard_delete(self):
        super().delete()

# ----------------------------
# Bank models
# ----------------------------

class Bank(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    bank_name = models.CharField(max_length=255)

    class Meta:
        db_table = 'tms_bank'
        managed = True

    def __str__(self):
        return self.bank_name or str(self.id)    

class BankBranch(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    branch_name = models.CharField(max_length=255)
    bank = models.ForeignKey(Bank, on_delete=models.SET_NULL, null=True, related_name='BANK_BRANCH')

    class Meta:
        db_table = 'tms_bankbranch'
        managed = True

    def __str__(self):
        return self.branch_name or str(self.id)

class BankIFSC(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    ifsc_code = models.CharField(max_length=255)
    bank = models.ForeignKey(Bank, on_delete=models.SET_NULL, null=True, related_name='BANK_IFSC')

    class Meta:
        db_table = 'tms_bankifsc'
        managed = True

    def __str__(self):
        return self.ifsc_code or str(self.id)

# ----------------------------
# TrainingPlan Related
# ----------------------------

class TrainingTheme(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    theme_name = models.CharField(max_length=200, blank=True, null=True)
    expert = models.ForeignKey(MasterUser, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        db_table = 'tms_trainingtheme'
        managed = True
        indexes = [
            models.Index(fields=['theme_name']),
            models.Index(fields=['expert']),
        ]

    def __str__(self):
        return self.theme_name or f"Theme-{self.id}"

class TrainingPlan(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    training_name = models.CharField("Training name", max_length=255)
    theme = models.ForeignKey(
        TrainingTheme,
        on_delete=models.SET_NULL,
        null=True,
        related_name='THEME'
    )

    TYPE_CHOICES = [
        ("RES", "Residential"),
        ("NON RES", "Non-residential"),
        ("OTHER", "Other"),
    ]
    type_of_training = models.CharField(
        "Type of Training",
        max_length=20,
        choices=TYPE_CHOICES,
        default="OTHER",
    )

    LEVEL_CHOICES = [
        ("VILLAGE", "Village"),
        ("SHG", "SHG"),
        ("CLF", "CLF"),
        ("BLOCK", "Block"),
        ("BLOCK_DISTRICT", "Block/District"),
        ("CMTC/BLOCK", "CMTC/Block"),
        ("DISTRICT", "District"),
        ("STATE", "State"),
        ("WITHIN_STATE", "Within State"),
        ("OUTSIDE_STATE", "Outside State"),
    ]
    level_of_training = models.CharField(
        "Level of training",
        max_length=32,
        choices=LEVEL_CHOICES,
        blank=True,
        null=True,
    )

    no_of_days = models.PositiveIntegerField("No of Days", blank=True, null=True)

    APPROVAL_CHOICES = [
        ("SANCTIONED", "Sanctioned"),
        ("PENDING", "Pending"),
        ("DENIED", "Denied"),
    ]
    approval_status = models.CharField(
        "Approval of Training Plan",
        max_length=20,
        choices=APPROVAL_CHOICES,
        blank=True,
        null=True,
    )

    class Meta:
        db_table = 'tms_trainingplan'
        managed = True
        indexes = [
            models.Index(fields=['training_name']),
            models.Index(fields=['approval_status']),
            models.Index(fields=['level_of_training']),
            models.Index(fields=['type_of_training']),
            models.Index(fields=['theme']),
        ]

    def __str__(self):
        return self.training_name or str(self.id)

# ----------------------------
# Training Plan Recurring Sequences (Modular Steps)
# ----------------------------

class TrainingPlanSequence(SoftDeleteMixin):
    """
    Tracks sequential multi-module relationships between TrainingPlans 
    (e.g., Samuh Sakhi M1 -> M2 -> M3 -> M4).
    """
    id = models.BigAutoField(primary_key=True)
    
    # The parent or primary chain identifier (groups sequences together, e.g., 'Samuh Sakhi Training')
    sequence_group_name = models.CharField(max_length=255, db_index=True)
    
    # The current training plan step
    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.CASCADE, related_name='sequence_steps'
    )
    
    # Sequential ordering step number (1, 2, 3, 4...)
    step_order = models.PositiveIntegerField(default=1)
    
    # Pointer to the next logical training plan in the sequence
    next_training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='previous_steps'
    )

    class Meta:
        db_table = 'tms_trainingplansequence'
        managed = True
        ordering = ['sequence_group_name', 'step_order']
        constraints = [
            UniqueConstraint(
                fields=['sequence_group_name', 'training_plan'],
                condition=Q(is_active=True),
                name='unique_active_plan_in_sequence'
            )
        ]
        indexes = [
            models.Index(fields=['sequence_group_name', 'step_order']),
            models.Index(fields=['training_plan']),
        ]

    def __str__(self):
        plan_name = getattr(self.training_plan, 'training_name', f"Plan-{self.training_plan_id}")
        return f"{self.sequence_group_name} [Step {self.step_order}]: {plan_name}"

# ----------------------------
# Staff Profiles
# ----------------------------

class StaffProfile(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    mobile = models.CharField(max_length=20, null=True, blank=True)
    email = models.EmailField(null=True, blank=True)
    employee_id = models.CharField(max_length=100, null=True, blank=True)
    
    full_name = models.CharField(max_length=255)
    designation = models.CharField(max_length=255)
    employment_type = models.CharField(max_length=255, null=True, blank=True)
    theme = models.ForeignKey(
        TrainingTheme,
        on_delete=models.SET_NULL,
        null=True,
        related_name='staff_theme'
    )
    doj = models.DateTimeField(null=True, blank=True)
    dob = models.DateTimeField(null=True, blank=True)

    gender = models.CharField(max_length=50, null=True, blank=True)
    marital_status = models.CharField(max_length=50)

    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )

    perma_address = models.TextField("Permanent Address", blank=True, null=True)
    current_address = models.TextField("Current Address", blank=True, null=True)

    program = models.CharField(max_length=255)
    social_category = models.CharField(max_length=255, null=True, blank=True)
    
    aadhar = models.BigIntegerField(
        validators=[
            MinValueValidator(100000000000),   
            MaxValueValidator(999999999999),   
        ]
    )
    pan = models.CharField(max_length=255)
    uan = models.CharField(max_length=255)
    epf = models.CharField(max_length=255)
    esic = models.CharField(max_length=255)

    bank = models.ForeignKey(Bank, on_delete=models.DO_NOTHING, blank=True, null=True)
    bank_branch = models.ForeignKey(BankBranch, on_delete=models.DO_NOTHING, blank=True, null=True)
    bank_ifsc = models.ForeignKey(BankIFSC, on_delete=models.DO_NOTHING, blank=True, null=True)
    bank_account_no = models.CharField(max_length=255)

    class Meta:
        db_table = 'tms_staffprofile'
        managed = True
        indexes = [
            models.Index(fields=['employee_id']),
            models.Index(fields=['theme']),
            models.Index(fields=['aadhar']),
            models.Index(fields=['district']),
            models.Index(fields=['block']),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.employee_id})"    

# ----------------------------
# MasterTrainer & Certificates
# ----------------------------

class MasterTrainer(SoftDeleteMixin):
    id = models.AutoField(primary_key=True)
    master_user = models.ForeignKey(
        MasterUser, on_delete=models.PROTECT, db_column='user_id',
        related_name='master_trainer', null=True, blank=True, db_constraint=False
    )

    full_name = models.CharField(max_length=200)
    profile_picture = models.ImageField(upload_to='trainer_pfps/', blank=True, null=True)
    date_of_birth = models.DateField(blank=True, null=True)
    mobile_no = models.CharField(
        "Mobile No.", max_length=20, blank=True, null=True, db_index=True, unique=True
    )
    aadhaar_no = models.CharField("Aadhaar No", max_length=20, blank=True, null=True)

    theme = models.ForeignKey(
        TrainingTheme, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='master_trainers'
    )
    induction = models.BooleanField("Induction (YES/NO)", default=False)
    tot_smcb = models.BooleanField("TOT SMCB (YES/NO)", default=False)
    tot_mffi = models.BooleanField("TOT MFFI (YES/NO)", default=False)
    tot_sisd = models.BooleanField("TOT SISD (YES/NO)", default=False)
    tot_farm_lh = models.BooleanField("TOT FARM LH (YES/NO)", default=False)
    tot_non_farm_lh = models.BooleanField("TOT NON FARM LH (YES/NO)", default=False)
    tot_model_clf = models.BooleanField("TOT MODEL CLF (YES/NO)", default=False)
    tot_lokos = models.BooleanField("TOT LOKOS (YES/NO)", default=False)
    # ------------------------------------------------------------

    empanel_district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    empanel_block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )

    social_category = models.CharField("Social Category", max_length=50, blank=True, null=True)
    gender = models.CharField(max_length=20, blank=True, null=True)
    education = models.CharField(max_length=200, blank=True, null=True)
    marital_status = models.CharField(max_length=50, blank=True, null=True)
    parent_or_spouse_name = models.CharField(
        "Father/Mother/Spouse Name", max_length=200, blank=True, null=True
    )

    skills = models.TextField("Skills / Thematic Sectors", blank=True, null=True)
    thematic_expert_recommendation = models.CharField(max_length=255, blank=True, null=True)
    success_rate = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)
    any_other_tots = models.TextField(blank=True, null=True)
    other_achievements = models.TextField(blank=True, null=True)
    recommended_tots_by_dmmu = models.TextField(blank=True, null=True)
    success_story_publications = models.TextField(blank=True, null=True)

    bank_account_number = models.CharField("Account Number", max_length=64, blank=True, null=True)
    ifsc = models.CharField("IFSC", max_length=32, blank=True, null=True)
    branch_name = models.CharField("Branch Name", max_length=200, blank=True, null=True)
    bank_name = models.CharField("Bank Name", max_length=200, blank=True, null=True)

    designation = models.CharField(
        "Designation",
        max_length=255,
        blank=True,
        null=True,
        db_index=True,
    )

    class Meta:
        db_table = 'tms_mastertrainer'
        managed = True
        indexes = [
            models.Index(fields=['mobile_no']),
            models.Index(fields=['designation']),
            models.Index(fields=['empanel_district']),
            models.Index(fields=['empanel_block']),
            models.Index(fields=['success_rate']),
        ]

    def __str__(self):
        return self.full_name

class MasterTrainerCertificate(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    trainer = models.ForeignKey(
        MasterTrainer, on_delete=models.CASCADE, related_name='certificates'
    )
    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.SET_NULL, null=True, blank=True
    )
    theme = models.ForeignKey(
        TrainingTheme, on_delete=models.SET_NULL, null=True, blank=True
    )
    certificate_no = models.CharField(max_length=255, blank=True, null=True)
    issued_on = models.DateField(blank=True, null=True)
    certificate_file = models.FileField(
        upload_to='trainer_certificates/', blank=True, null=True,
        help_text="Upload certificate image/PDF (jpeg, png, pdf)."
    )
    
    class Meta:
        db_table = 'tms_mastertrainercertificate'
        managed = True

class MasterTrainerProfileStatus(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    trainer = models.OneToOneField(
        MasterTrainer, 
        on_delete=models.CASCADE, 
        related_name='profile_status'
    )
    
    STATUS_CHOICES = [
        ('PENDING', 'Verification Pending'),
        ('VERIFIED', 'Verified'),
        ('REJECTED', 'Rejected'),
    ]
    status = models.CharField(
        max_length=20, 
        choices=STATUS_CHOICES, 
        default='PENDING'
    )
    remarks = models.TextField(blank=True, null=True)
    
    verified_by = models.ForeignKey(
        MasterUser, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='verified_mt_profiles',
        db_constraint=False
    )
    verified_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'tms_mastertrainerprofilestatus'
        managed = True
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['trainer']),
        ]

    def __str__(self):
        trainer_name = getattr(self.trainer, 'full_name', f"Trainer-{self.trainer_id}")
        return f"{trainer_name} - {self.status}"
        
# ----------------------------
# TrainingPartner & centres
# ----------------------------

class TrainingPartner(SoftDeleteMixin):
    id = models.AutoField(primary_key=True)

    master_user = models.ForeignKey(
        MasterUser, on_delete=models.PROTECT, db_column='user_id',
        related_name='tp_account', null=True, blank=True, db_constraint=False
    )

    name = models.CharField(max_length=255)
    email = models.EmailField(blank=True, null=True)
    address = models.TextField(blank=True, null=True)

    tp_short_name = models.CharField("Short Name", max_length=100, blank=True, null=True)

    tpm_registration_no = models.CharField(
        "Registration No (TPM/Org)", max_length=128, blank=True, null=True
    )
    mou_form = models.FileField(
        "Signed MoU (PDF)", upload_to='partner_mous/', blank=True, null=True
    )

    class Meta:
        db_table = 'tms_trainingpartner'
        managed = True
        indexes = [
            models.Index(fields=['name']),
            models.Index(fields=['tpm_registration_no']),
        ]

    def __str__(self):
        return f"{self.name} ({self.tpm_registration_no or 'N/A'})"

class TrainingPartnerBank(SoftDeleteMixin):
    id = models.AutoField(primary_key=True)

    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='banks'
    )

    bank_name = models.CharField("Bank Name", max_length=255, blank=True, null=True)
    bank_branch = models.CharField("Branch", max_length=255, blank=True, null=True)
    bank_ifsc = models.CharField("IFSC / Routing", max_length=32, blank=True, null=True)
    bank_account_number = models.CharField("Account Number", max_length=64, blank=True, null=True)
    gstin = models.CharField("GSTIN", max_length=64, blank=True, null=True)
    pan = models.CharField("PAN", max_length=64, blank=True, null=True)

    class Meta:
        db_table = 'tms_tpbanks'
        managed = True

    def __str__(self):
        return f"{self.partner.name} - {self.bank_account_number}"

# ----------------------------
# TC Module - New District TP
# ----------------------------

class DistrictTP(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    
    partner = models.ForeignKey(
        TrainingPartner, 
        on_delete=models.CASCADE, 
        related_name='district_nodes'
    )
    
    master_user = models.ForeignKey(
        MasterUser, 
        on_delete=models.PROTECT, 
        db_column='user_id',
        related_name='dtp_account', 
        null=True, 
        blank=True, 
        db_constraint=False
    )

    district = models.ForeignKey(
        MasterDistrict,
        on_delete=models.RESTRICT,
        related_name='district_tp_assignments'
    )

    is_active_dtp = models.BooleanField("Is Active District TP", default=True)

    class Meta:
        db_table = 'tms_districttp'
        managed = True
        unique_together = ('partner', 'district')
        indexes = [
            models.Index(fields=['partner']),
            models.Index(fields=['district']),
            models.Index(fields=['master_user']),
        ]

    def __str__(self):
        tp_name = self.partner.tp_short_name or self.partner.name
        district_name = getattr(self.district, 'district_name_en', f"District-{self.district_id}")
        return f"{tp_name} - {district_name}"

class TrainingPartnerCP(SoftDeleteMixin):
    id = models.AutoField(primary_key=True)

    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='contact_person'
    )
    master_user = models.ForeignKey(
        MasterUser, on_delete=models.PROTECT, db_column='user_id',
        related_name='tpcp_account', null=True, blank=True, db_constraint=False
    )

    name = models.CharField(max_length=255)
    mobile_number = models.CharField(max_length=20, null=True, blank=True)
    email = models.EmailField(blank=True, null=True)
    address = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_tpcontactperson'
        managed = True

    def __str__(self):
        return f"{self.partner.name} - {self.name}"

class TrainingPartnerCentre(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='centres'
    )

    # Basic Details
    serial_number = models.IntegerField(blank=True, null=True)
    district = models.ForeignKey(
        MasterDistrict,
        on_delete=models.SET_NULL,
        related_name='trainingpartner_centre_district',
        null=True, blank=True,
    )
    block = models.ForeignKey(
        MasterBlock,
        on_delete=models.SET_NULL,
        related_name='trainingpartner_centre_block',
        null=True, blank=True,
    )
    panchayat = models.ForeignKey(
        MasterPanchayat,
        on_delete=models.SET_NULL,
        related_name='trainingpartner_centre_panchayat',
        null=True, blank=True,
    )
    village = models.ForeignKey(
        MasterVillage,
        on_delete=models.SET_NULL,
        related_name='trainingpartner_centre_village',
        null=True, blank=True,
    )

    venue_name = models.CharField("Venue Name", max_length=120, blank=True, null=True)
    venue_address = models.CharField("Venue Address", max_length=500, blank=True, null=True)

    # Training Hall
    training_hall_count = models.IntegerField(
        "Number of Training Halls", blank=True, null=True
    )
    training_hall_capacity = models.IntegerField(
        "Training Hall Capacity (max 35 participants/batch)", blank=True, null=True
    )

    # Facilities
    security_arrangements = models.CharField(
        "Security Arrangements", max_length=255, blank=True, null=True
    )
    toilets_bathrooms = models.IntegerField(
        "Total Toilets/Bathrooms", blank=True, null=True
    )
    power_water_facility = models.CharField(
        "Power/Water Availability", max_length=255, blank=True, null=True
    )
    medical_kit = models.BooleanField("Medical Kit Available", default=False)
    centre_type = models.CharField(
        "Centre Type (Private/Govt/Lodge/Rented)", max_length=255, blank=True, null=True
    )
    open_space = models.BooleanField("Open Space for Group Activity", default=False)
    field_visit_facility = models.BooleanField("Field Visit Facility", default=False)
    transport_facility = models.BooleanField("Transport Facility", default=False)
    dining_facility = models.BooleanField("Dining Room Facility", default=False)
    other_details = models.TextField("Other Details", blank=True, null=True)

    class Meta:
        db_table = 'tms_trainingpartnercentre'
        managed = True
        indexes = [
            models.Index(fields=['partner']),
            models.Index(fields=['district']),
            models.Index(fields=['block']),
            models.Index(fields=['panchayat']),
            models.Index(fields=['village']),
        ]

    def __str__(self):
        return f"{self.partner.name} - {self.venue_name}"

class TrainingPartnerCentreRooms(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    centre = models.ForeignKey(
        TrainingPartnerCentre, on_delete=models.CASCADE, related_name='rooms'
    )
    room_name = models.CharField(max_length=200)
    room_capacity = models.IntegerField(default=0)

    class Meta:
        db_table = 'tms_trainingpartnercentrerooms'
        managed = True

    def __str__(self):
        return f"{self.centre.venue_name} - {self.room_name}"

class TPCPToCentre(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    contact_person = models.ForeignKey(
        TrainingPartnerCP, on_delete=models.CASCADE, db_constraint=False
    )
    allocated_centre = models.ForeignKey(
        TrainingPartnerCentre, on_delete=models.CASCADE, db_constraint=False
    )

    class Meta:
        db_table = 'tms_tpcp_centre'
        constraints = [
            UniqueConstraint(
                fields=['contact_person', 'allocated_centre'],
                condition=Q(is_active=True),
                name='unique_active_tpcp_centre'
            )
        ]
        managed = True

    def __str__(self):
        return f"{self.contact_person_id} -> {self.allocated_centre_id}"

class TrainingPartnerSubmission(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='submissions'
    )
    centre = models.ForeignKey(
        TrainingPartnerCentre,
        on_delete=models.CASCADE,
        related_name='submissions',
        blank=True,
        null=True,
    )

    CATEGORY_CHOICES = [
        ('FOODING', 'Fooding'),
        ('TOILET', 'Toilet'),
        ('CENTRE_FRONT', 'Centre (front)'),
        ('HOSTEL', 'Hostel'),
        ('CCTV_SECURITY', 'CCTV SECURITY'),
        ('ACTIVITY_HALL', 'Activity Hall'),
        ('OTHER', 'Other'),
    ]
    category = models.CharField(max_length=32, choices=CATEGORY_CHOICES, default='OTHER')
    file = models.FileField(
        upload_to='partner_photos_or_pdfs/', blank=True, null=True,
        help_text='Upload image (jpeg/png) or a PDF containing required photos.'
    )
    notes = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_trainingpartnersubmission'
        managed = True

# ----------------------------
# TrainingPartnerTargets
# ----------------------------  

class TrainingPartnerTargets(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='targets'
    )

    TARGET_TYPE_CHOICES = [
        ("DISTRICT", "District"),
        ("MODULE", "Module"),
        ("THEME", "Theme"),
    ]
    target_type = models.CharField(max_length=20, choices=TARGET_TYPE_CHOICES)
    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.CASCADE,
        related_name='partner_targets', null=True, blank=True
    )
    district = models.ForeignKey(
        MasterDistrict,
        on_delete=models.SET_NULL,
        related_name='trainingpartner_district_target',
        null=True, blank=True,
    )
    theme = models.CharField(max_length=200, blank=True, null=True)
    budget_head = models.CharField(max_length=200, blank=True, null=True)

    target_count = models.PositiveIntegerField("Target count (batches)", default=0)
    notes = models.TextField("Notes / rationale", blank=True, null=True)
    financial_year = models.CharField("Financial year", max_length=9, null=True, blank=True)

    class Meta:
        db_table = 'tms_trainingpartnertargets'
        managed = True
        indexes = [
            models.Index(fields=['partner']),
            models.Index(fields=['target_type']),
            models.Index(fields=['district']),
            models.Index(fields=['training_plan']),
            models.Index(fields=['theme']),
            models.Index(fields=['financial_year']),
        ]

    def clean(self):
        if not self.partner:
            raise ValidationError("partner is required.")
        if not self.financial_year:
            raise ValidationError("financial_year is required (e.g. '2023-24').")
        if self.target_count < 0:
            raise ValidationError("target_count cannot be negative.")

        if self.target_type == "DISTRICT":
            if not self.district:
                raise ValidationError("district must be set for DISTRICT targets.")
        elif self.target_type == "MODULE":
            if not self.training_plan:
                raise ValidationError("training_plan must be set for MODULE targets.")
            if not self.district:
                raise ValidationError("district must be set for MODULE targets.")
        elif self.target_type == "THEME":
            # theme must be present either explicitly or via training_plan.theme
            tp_theme_name = None
            if self.training_plan and self.training_plan.theme:
                tp_theme_name = self.training_plan.theme.theme_name
            if not (self.theme or tp_theme_name):
                raise ValidationError(
                    "theme must be present for THEME targets (inferred from logged-in SMMU or training_plan)."
                )

        if len(self.financial_year) < 5:
            raise ValidationError("financial_year looks invalid (expected e.g. '2023-24').")

    def save(self, *args, **kwargs):
        # Populate theme automatically when possible
        if not self.theme and self.training_plan and self.training_plan.theme:
            self.theme = self.training_plan.theme.theme_name
        self.full_clean()
        # Check if this is a brand new record being inserted
        is_new = self.pk is None        
        super().save(*args, **kwargs)
        # --- NEW SURGICAL ADDITION: Auto-populate Achievement ---
        if is_new:
            TrainingPartnerAchievement.objects.create(
                partner=self.partner,
                assigned_target=self,
                batches_completed=0,
                financial_year=self.financial_year,
                training_plan=self.training_plan,
                district=self.district,
            )        

    def __str__(self):
        scope = self.target_type
        if self.target_type == "MODULE":
            scope += f" - {getattr(self.training_plan, 'training_name', self.training_plan_id)} / {getattr(self.district, 'district_name_en', self.district_id)}"
        elif self.target_type == "DISTRICT":
            scope += f" - {getattr(self.district, 'district_name_en', self.district_id)}"
        else:
            scope += f" - {self.theme or 'N/A'}"
        return f"{self.partner.name} — {scope} = {self.target_count} ({self.financial_year})"

# ---------------------------------------
# Training Request Participant Authority
# ---------------------------------------

class TRPUserScope(SoftDeleteMixin):
    """
    Maps master_user.role_id (user_role_id) to TrainingPlan.id (training_id).
    Purpose: specify participant selection authority for any training.
    """
    id = models.BigAutoField(primary_key=True)
    user_role_id = models.BigIntegerField(db_index=True)
    training_id = models.BigIntegerField(blank=True, null=True, db_index=True)

    class Meta:
        managed = True
        db_table = 'tms_trpuserscope'

    def __str__(self):
        return f'TRPScope(user_role_id={self.user_role_id}, training={self.training_id})'

# ----------------------------
# Training Request
# ----------------------------

class TrainingRequest(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='requests'
    )
    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.SET_NULL, null=True, blank=True
    )
    TRAINING_TYPE_CHOICES = [
        ('BENEFICIARY', 'Beneficiary'),
        ('TRAINER', 'Master Trainer'),
        ('STAFF', 'Staff'),
    ]
    training_type = models.CharField(
        "Applicable For", max_length=20, choices=TRAINING_TYPE_CHOICES
    )

    LEVEL_CHOICES = [
        ('BLOCK', 'Block'),
        ('DISTRICT', 'District'),
        ('STATE', 'State'),
    ]
    level = models.CharField(
        max_length=50, choices=LEVEL_CHOICES, default='BLOCK', blank=True, null=True
    )

    STATUS_CHOICES = [
        ('BATCHING', 'Batching Phase'),
        ('PENDING', 'Pending Approval'),
        ('ONGOING', 'Ongoing'),
        ('REVIEW', 'Review Phase'),
        ('COMPLETED', 'Completed'),
        ('REJECTED', 'Rejected'),
    ]
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='BATCHING')
    rejection_reason = models.CharField(max_length=500, blank=True, null=True)

    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )    

    financial_year = models.CharField("Financial year", max_length=9, null=True, blank=True)
    remarks = models.TextField(blank=True, null=True)

    # For Backlog offline batches
    is_old = models.BooleanField(default=False, db_column='is_old')

    class Meta:
        db_table = 'tms_trainingrequest'
        managed = True
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['level']),
            models.Index(fields=['training_type']),
            models.Index(fields=['training_plan']),
            models.Index(fields=['partner']),
        ]

    def __str__(self):
        title = getattr(self.training_plan, 'training_name', None)
        return f"{self.id} - {title or 'No plan'}"

# ----------------------------
# Training Request to Beneficiary Joint
# ----------------------------

class TRBeneficiary(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    training = models.ForeignKey(
        TrainingRequest, on_delete=models.CASCADE,
        related_name='beneficiary_registrations'
    )
    lokos_shg_code = models.CharField(max_length=100, null=True, blank=True)
    lokos_shg_name = models.CharField(max_length=255, null=True, blank=True)

    lokos_member_code = models.CharField(max_length=100, db_column='lokos_member_code')
    member_name = models.CharField(max_length=255)

    relation = models.CharField(max_length=255, null=True, blank=True)
    relation_name = models.CharField(max_length=255, null=True, blank=True)
    
    age = models.PositiveIntegerField(null=True, blank=True)
    gender = models.CharField(max_length=50, null=True, blank=True)
    designation = models.CharField(max_length=255, null=True, blank=True)
    pld_status = models.CharField(max_length=50)

    social_category = models.CharField(max_length=255, null=True, blank=True)
    religion = models.CharField(max_length=255, null=True, blank=True)

    mobile = models.CharField(max_length=20, null=True, blank=True)
    email = models.EmailField(null=True, blank=True)
    education = models.CharField(max_length=255, null=True, blank=True)

    address = models.TextField(null=True, blank=True)
    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    panchayat = models.ForeignKey(
        MasterPanchayat, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    village = models.ForeignKey(
        MasterVillage, on_delete=models.DO_NOTHING, blank=True, null=True
    )

    pri_occupation = models.CharField(max_length=255, null=True, blank=True)
    sec_occupation = models.CharField(max_length=255, null=True, blank=True)
    tert_occupation = models.CharField(max_length=255, null=True, blank=True)

    remarks = models.TextField(blank=True, null=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    registered_on = models.DateTimeField(auto_now_add=True)

    CB_selected = models.BooleanField(default=False)

    # LOKOS Sync Tracking timestamp (for incremental updates)
    last_lokos_synced_at = models.DateTimeField(null=True,blank=True)

    class Meta:
        db_table = 'tms_trbeneficiary'
        managed = True
        indexes = [
            models.Index(fields=['training']),
            models.Index(fields=['lokos_shg_code']),
            models.Index(fields=['lokos_member_code']),

            # Composite index for optimized SHG-wise member lookups
            models.Index(
                fields=['lokos_shg_code', 'lokos_member_code'],
                name='idx_trb_shg_member'
            ),

            models.Index(fields=['pld_status']),
            models.Index(fields=['district']),
            models.Index(fields=['block']),
        ]

    def __str__(self):
        return f"{self.member_name} ({self.lokos_member_code})"

# ----------------------------
# Training Request to Trainer Joint
# ----------------------------

class TRTrainer(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    training = models.ForeignKey(
        TrainingRequest,
        on_delete=models.CASCADE,
        related_name='trainer_registrations',
    )
    trainer = models.ForeignKey(
        MasterTrainer, on_delete=models.SET_NULL, null=True, blank=True
    )

    full_name = models.CharField(max_length=200, blank=True, null=True)

    mobile_no = models.CharField(
        "Mobile No.", max_length=20, blank=True, null=True, db_index=True
    )
    aadhaar_no = models.CharField("Aadhaar No", max_length=20, blank=True, null=True)

    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )

    remarks = models.TextField(blank=True, null=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    registered_on = models.DateTimeField(auto_now_add=True)

    CB_selected = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_trtrainer'
        managed = True
        indexes = [
            models.Index(fields=['training']),
            models.Index(fields=['trainer']),
        ]

    def __str__(self):
        return f"TRTrainer({self.trainer_id}) for TR {self.training_id}"

# ----------------------------
# Training Request to Staff Joint
# ----------------------------

class TRStaff(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    training = models.ForeignKey(
        TrainingRequest, on_delete=models.CASCADE,
        related_name='staff_registrations'
    )

    staff = models.ForeignKey(
        StaffProfile, on_delete=models.SET_NULL, null=True, blank=True
    )

    full_name = models.CharField(max_length=255)
    designation = models.CharField(max_length=255)
    theme = models.ForeignKey(
        TrainingTheme,
        on_delete=models.SET_NULL,
        null=True,
        related_name='trstaff_theme'
    )

    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )

    remarks = models.TextField(blank=True, null=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    registered_on = models.DateTimeField(auto_now_add=True)

    CB_selected = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_trstaff'
        managed = True
        indexes = [
            models.Index(fields=['training']),
            models.Index(fields=['staff']),
            models.Index(fields=['theme']),
            models.Index(fields=['district']),
            models.Index(fields=['block']),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.designation})"

# ----------------------------
# Batch
# ----------------------------

class Batch(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)

    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='plan_batches'
    )

    district = models.ForeignKey(
        MasterDistrict, on_delete=models.DO_NOTHING, blank=True, null=True
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.DO_NOTHING, blank=True, null=True
    )    

    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='partner_batches'
    )
    centre = models.ForeignKey(
        TrainingPartnerCentre, on_delete=models.SET_NULL, null=True, blank=True
    )

    master_trainers = models.ManyToManyField(
        MasterTrainer,
        blank=True,
        related_name='master_trainers_for_batch',
        through='BatchMasterTrainer',
    )
    beneficiary = models.ManyToManyField(
        TRBeneficiary,
        blank=True,
        related_name='beneficiaries_for_batch',
        through='BatchBeneficiary',
    )
    trainer = models.ManyToManyField(
        TRTrainer,
        blank=True,
        related_name='trainers_for_batch',
        through='BatchTrainer',
    )
    staff = models.ManyToManyField(
        TRStaff,
        blank=True,
        related_name='staff_for_batch',
        through='BatchStaff',
    )

    LEVEL_CHOICES = [
        ('BLOCK', 'Block'),
        ('DISTRICT', 'District'),
        ('STATE', 'State'),
    ]
    level = models.CharField(
        max_length=50, choices=LEVEL_CHOICES, default='BLOCK', blank=True, null=True
    )

    PARTICIPANT_TYPE_CHOICES = [
        ('BENEFICIARY', 'Beneficiary'),
        ('TRAINER', 'Master Trainer'),
        ('STAFF', 'Staff'),
    ]
    participant_type = models.CharField(
        "Applicable For", max_length=20, choices=PARTICIPANT_TYPE_CHOICES, null=True, blank=True
    )

    BATCH_TYPE = [
        ('SEPARATE', 'Separate Batch'),
        ('COMBINED', 'Combined Batch'),
    ]
    batch_type = models.CharField(
        max_length=30, choices=BATCH_TYPE,
        default='SEPARATE', blank=True, null=True
    )

    code = models.CharField(
        max_length=255, unique=True, blank=True, null=True, db_index=True
    )

    STATUS = [
        ('DRAFT', 'Draft'),
        ('PENDING', 'Pending Approval'),
        ('ONGOING', 'Ongoing'),
        ('SCHEDULED', 'Scheduled'),
        ('COMPLETED', 'Completed'),
        ('REVIEW', 'Under Review'),
        ('CLOSED', 'Closed'),
        ('REJECTED', 'Rejected'),
    ]
    status = models.CharField(
        max_length=30, choices=STATUS, default='DRAFT'
    )

    # For Backlog offline batches
    is_old = models.BooleanField(default=False, db_column='is_old')

    rejection_reason = models.CharField(max_length=500, blank=True, null=True)
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    time_of_training = models.CharField(max_length=255, blank=True, null=True)
    is_achievement_counted = models.BooleanField(default=False)
    financial_year = models.CharField("Financial year", max_length=9, null=True, blank=True)
    includes_lateral_entries = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if not self.code:
            # 1. Normalize Batch Metadata
            level = (self.level or "BLOCK").strip().upper()
            batch_type = (self.batch_type or "SEPARATE").strip().upper()
            participant_type = (self.participant_type or "BENEFICIARY").strip().upper()

            self.level = level
            self.batch_type = batch_type

            # 2. Strict Pre-Generation Validation (Error Reporting)
            if not self.financial_year or len(str(self.financial_year).strip()) < 4:
                raise ValueError(
                    f"Batch code generation failed: Invalid or missing financial_year '{self.financial_year}'."
                )

            if not self.training_plan_id:
                raise ValueError(
                    "Batch code generation failed: 'training_plan' is required."
                )

            if not self.partner_id:
                raise ValueError(
                    "Batch code generation failed: 'partner' is missing and could not be resolved from centre or user."
                )

            # 3. Extract Base Code Tokens
            fy_code = str(self.financial_year).strip()[2:4]
            tp = (getattr(self.partner, "tp_short_name", None) or "XXX").strip()
            plan_id = self.training_plan_id

            # 4. Determine Prefix Strictly by Level & Batch Type
            if level == "STATE":
                if self.district:
                    district = (getattr(self.district, "district_short_name_en", None) or "XXX").strip()
                    prefix = f"{fy_code}-UP-{district}-{tp}-{plan_id}"
                else:
                    prefix = f"{fy_code}-UP-STATE-{tp}-{plan_id}"

            elif level == "DISTRICT":
                if not self.district:
                    raise ValueError(
                        "Batch code generation failed: 'district' is required for a DISTRICT-level batch."
                    )
                district = (getattr(self.district, "district_short_name_en", None) or "XXX").strip()
                if batch_type == "COMBINED":
                    prefix = f"{fy_code}-{district}-COMB-{tp}-{plan_id}"
                else:
                    prefix = f"{fy_code}-UP-{district}-{tp}-{plan_id}"

            elif level == "BLOCK":
                if not self.district:
                    raise ValueError(
                        "Batch code generation failed: 'district' is missing for a BLOCK-level batch (blocked fallback to STATE code)."
                    )
                district = (getattr(self.district, "district_short_name_en", None) or "XXX").strip()

                if batch_type == "COMBINED":
                    prefix = f"{fy_code}-{district}-COMB-{tp}-{plan_id}"
                elif self.block:
                    block_name = (
                        getattr(self.block, "block_name_local", None)
                        or "XXX"
                    ).strip()
                    prefix = f"{fy_code}-{district}-{block_name}-{tp}-{plan_id}"
                elif participant_type in ["TRAINER", "STAFF"]:
                    # Trainer/Staff separate batches may not have a block assigned
                    prefix = f"{fy_code}-UP-{district}-{tp}-{plan_id}"
                else:
                    raise ValueError(
                        "Batch code generation failed: 'block' is required for a SEPARATE BLOCK-level BENEFICIARY batch."
                    )
            else:
                raise ValueError(
                    f"Batch code generation failed: Unsupported batch level '{level}'."
                )

            # 5. Sequence Generation with Race-Condition & Prefix-Collision Protection
            prefix_with_sep = f"{prefix}-"
            with transaction.atomic():
                last_batch = (
                    Batch.objects.select_for_update()
                    .filter(code__startswith=prefix_with_sep)
                    .aggregate(max_seq=Max("code"))
                )

                last_code = last_batch["max_seq"]
                last_seq = 0

                if last_code:
                    try:
                        last_seq = int(last_code.rsplit("-", 1)[-1])
                    except (ValueError, IndexError):
                        last_seq = 0

                new_seq = str(last_seq + 1).zfill(4)
                self.code = f"{prefix_with_sep}{new_seq}"

        super(Batch, self).save(*args, **kwargs)

    class Meta:
        db_table = 'tms_batch'
        managed = True
        indexes = [
            models.Index(fields=['training_plan']),
            models.Index(fields=['partner']),
            models.Index(fields=['centre']),
            models.Index(fields=['status']),
            models.Index(fields=['start_date']),
            models.Index(fields=['end_date']),
        ]

    def __str__(self):
        return self.code or str(self.id)

# ----------------------------
# Participants attached to a batch
# ----------------------------

class BatchMasterTrainer(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='master_trainer_participations'
    )
    master_trainer = models.ForeignKey(
        MasterTrainer, on_delete=models.SET_NULL, null=True, blank=True
    )
    participated = models.BooleanField(default=False)

    STATUS_CHOICES = [
        ('AVAILABLE', 'Available'),
        ('UNAVAILABLE', 'Unavailable'),
    ]
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='AVAILABLE',
        blank=True, null=True
    )

    remarks = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_batchmastertrainer'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['master_trainer']),
        ]

    def __str__(self):
        trainer_name = getattr(self.master_trainer, "full_name", None) or f"Trainer-{getattr(self.master_trainer, 'id', '')}"
        batch_code = ""
        try:
            if self.batch:
                batch_code = getattr(self.batch, "code", None) or (f"Batch-{getattr(self.batch, 'id', '')}" if getattr(self.batch, 'id', None) else "")
        except Exception:
            batch_code = ""
        status = self.status or ""
        return f"{trainer_name}" + (f" - {batch_code}" if batch_code else "") + (f" [{status}]" if status else "")


class BatchBeneficiary(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='beneficiary_participations'
    )
    beneficiary = models.ForeignKey(
        TRBeneficiary, on_delete=models.SET_NULL, null=True, blank=True
    )
    
    training_request = models.ForeignKey(
        TrainingRequest, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_beneficiary_mappings'
    )

    registered_on = models.DateTimeField(auto_now_add=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    is_lateral = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_batchbeneficiary'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['beneficiary']),
            models.Index(fields=['training_request']),
        ]

    def __str__(self):
        return f"BatchBeneficiary({self.beneficiary_id}) in Batch {self.batch_id}"


class BatchTrainer(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='trainer_participations'
    )
    trainer = models.ForeignKey(
        TRTrainer, on_delete=models.SET_NULL, null=True, blank=True
    )
    
    training_request = models.ForeignKey(
        TrainingRequest, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_trainer_mappings'
    )

    registered_on = models.DateTimeField(auto_now_add=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    is_lateral = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_batchtrainer'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['trainer']),
            models.Index(fields=['training_request']),
        ]

    def __str__(self):
        return f"BatchTrainer({self.trainer_id}) in Batch {self.batch_id}"


class BatchStaff(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='staff_participations'
    )
    staff = models.ForeignKey(
        TRStaff, on_delete=models.SET_NULL, null=True, blank=True
    )
    
    training_request = models.ForeignKey(
        TrainingRequest, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_staff_mappings'
    )

    registered_on = models.DateTimeField(auto_now_add=True)
    attended = models.BooleanField(default=False)
    is_replaced = models.BooleanField(default=False)
    is_lateral = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_batchstaff'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['staff']),
            models.Index(fields=['training_request']),
        ]

    def __str__(self):
        return f"BatchStaff({self.staff_id}) in Batch {self.batch_id}"


# ----------------------------
# Batch Block Coverage Tracker
# ----------------------------

class BatchBlockCoverage(SoftDeleteMixin):
    """
    Tracks how many participants from specific blocks are inside a Batch.
    If a Batch has >1 records here, it is automatically a 'COMBINED' batch.
    """
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='block_coverages'
    )
    block = models.ForeignKey(
        MasterBlock, on_delete=models.CASCADE, related_name='covered_batches'
    )
    participant_count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'tms_batchblockcoverage'
        managed = True
        unique_together = ('batch', 'block')
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['block']),
        ]

    def __str__(self):
        return f"Batch {self.batch_id} covers Block {self.block_id} ({self.participant_count} pax)"

# ----------------------------
# Batch eKYC verification & attendance
# ----------------------------

class BatchSchedule(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='schedules'
    )
    schedule_date = models.DateField()
    start_time = models.TimeField(blank=True, null=True)
    remarks = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_batchschedule'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['schedule_date']),
        ]

    def __str__(self):
        return f"BatchSchedule({self.batch_id}) on {self.schedule_date}"    

class BatchEkycVerification(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='ekyc_verifications'
    )

    participant_id = models.CharField(max_length=255)
    participant_role = models.CharField(
        max_length=20,
        choices=[('trainer', 'Trainer'), ('trainee', 'Trainee')]
    )
    ekyc_status = models.CharField(
        max_length=20,
        choices=[('PENDING', 'Pending'), ('VERIFIED', 'Verified'), ('FAILED', 'Failed')],
        default='PENDING'
    )
    ekyc_document = models.FileField(upload_to='ekyc_documents/', blank=True, null=True)
    verified_on = models.DateTimeField(blank=True, null=True)
    remarks = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_batchekycverification'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['participant_id']),
            models.Index(fields=['participant_role']),
            models.Index(fields=['ekyc_status']),
            models.Index(fields=['verified_on']),
        ]

class BatchAttendance(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='attendances'
    )
    date = models.DateField()
    csv_upload = models.FileField(upload_to='attendance_csvs/', blank=True, null=True)

    class Meta:
        db_table = 'tms_batchattendance'
        managed = True
        unique_together = ('batch', 'date')
        indexes = [
            models.Index(fields=['batch', 'date']),
        ]

class ParticipantAttendance(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    attendance = models.ForeignKey(
        BatchAttendance, on_delete=models.CASCADE, related_name='participant_records'
    )
    participant_id = models.CharField(max_length=128)
    participant_name = models.CharField(max_length=255, blank=True, null=True)
    participant_role = models.CharField(
        max_length=50, choices=[('trainer', 'Trainer'), ('trainee', 'Trainee')]
    )
    present = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_participantattendance'
        managed = True
        indexes = [
            models.Index(fields=['attendance']),
            models.Index(fields=['participant_id']),
            models.Index(fields=['participant_role']),
            models.Index(fields=['present']),
        ]

# ----------------------------
# Batch Closure, cost, media, certificates
# ----------------------------

class TPBatchCostBreakup(SoftDeleteMixin):
    """
    Line-item cost for a SINGLE participant in a batch.
    Only participants with is_successful=True will have this row created.
    """
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, 
        related_name='participant_costs'
    )

    # Directly link to the specific participant (only one will be populated per row)
    batch_mastertrainer = models.ForeignKey(
        'BatchMasterTrainer', on_delete=models.CASCADE,
        null=True, blank=True, related_name='cost_breakup'
    )    
    batch_beneficiary = models.ForeignKey(
        'BatchBeneficiary', on_delete=models.CASCADE,
        null=True, blank=True, related_name='cost_breakup'
    )
    batch_trainer = models.ForeignKey(
        'BatchTrainer', on_delete=models.CASCADE,
        null=True, blank=True, related_name='cost_breakup'
    )
    batch_staff = models.ForeignKey(
        'BatchStaff', on_delete=models.CASCADE,
        null=True, blank=True, related_name='cost_breakup'
    )    
    participant_type = models.CharField(
        max_length=20,
        choices=[('BENEFICIARY', 'Beneficiary'), ('TRAINER', 'Trainer'), ('MASTER_TRAINER', 'Master Trainer'), ('STAFF', 'Staff')]
    )
    trainer_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    training_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hra = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    lm_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    ta_da = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0) # hra + ta_da

    class Meta:
        db_table = 'tms_tpbatchcostbreakup'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['batch_beneficiary']),
            models.Index(fields=['batch_trainer']),
        ]

    def __str__(self):
        return f"CostBreakup(Batch {self.batch_id} - Part: {self.batch_beneficiary_id or self.batch_trainer_id})"

class BatchCost(SoftDeleteMixin):
    """
    The master invoice for the entire Batch.
    """
    id = models.BigAutoField(primary_key=True)
    training = models.ForeignKey(
        TrainingRequest, on_delete=models.SET_NULL, null=True,
        related_name='TR_of_batch'
    )
    
    # Changed to OneToOne because a Batch should only have ONE total cost summary
    batch = models.OneToOneField(
        Batch, on_delete=models.CASCADE, 
        related_name='batch_costing'
    )

    is_exposure_visit = models.BooleanField(default=False)
    exposure_visit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    
    is_field_visit = models.BooleanField(default=False)
    field_visit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # The sum of ALL TPBatchCostBreakup rows + the visit costs above
    grand_total_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        db_table = 'tms_batchcost'
        managed = True

    def __str__(self):
        return f"BatchCost(Batch {self.batch_id} - Total: {self.grand_total_cost})"

class BatchClosureRequest(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    
    # Changed to OneToOne because a Batch only gets closed once
    batch = models.OneToOneField(
        Batch, on_delete=models.CASCADE, 
        related_name='batch_closing'
    )
    
    # Point this to the Master Invoice (BatchCost), NOT the line items
    batch_costing = models.ForeignKey(
        BatchCost, on_delete=models.SET_NULL, null=True,
        related_name='closure_requests'
    )
    
    certificates_issued = models.BooleanField(default=False)

    class Meta:
        db_table = 'tms_batchclosurerequest'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['certificates_issued']),
        ]

    def __str__(self):
        return f"BatchClosureRequest(Batch {self.batch_id})"

class BatchMedia(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.SET_NULL, null=True,
        related_name='batch_pictures'
    )

    date = models.CharField(max_length=100, blank=True, null=True)
    
    CATEGORY_CHOICES = [
        ('FOODING', 'Fooding'),
        ('CLASS', 'Classroom'),
        ('TRAINING', 'Pictures with Ongoing Training'),
        ('PARTICIPANTS', 'Pictures with all Participants'),
        ('ATTENDANCE', 'Pictures while Attendance'),
        ('OTHER', 'Other'),
    ]
    category = models.CharField(max_length=32, choices=CATEGORY_CHOICES, default='OTHER')
    file = models.FileField(
        upload_to='batch_photos_or_pdfs/', blank=True, null=True,
        help_text='Upload image (jpeg/png) or a PDF containing required photos.'
    )
    notes = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'tms_batchmedia'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['category']),
        ]

    def __str__(self):
        return f"BatchMedia(Batch {self.batch_id}, {self.category})"

class BatchReport(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.SET_NULL, null=True,
        related_name='batch_report'
    )

    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('BMM_SIGNED', 'Signed by BMMU'),
        ('DMM_SIGNED', 'Signed by DMMU'),
        ('SMM_SIGNED', 'Signed by SMMU'),
    ]
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='DRAFT'
    )
    report_file = models.FileField(
        upload_to='batch_reports/', blank=True, null=True,
        help_text='Upload Batch Report Document PDF.'
    )

    class Meta:
        db_table = 'tms_batchreport'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
        ]

    def __str__(self):
        return f"BatchReport(Batch {self.batch_id})"

class BatchParticipantCertificate(SoftDeleteMixin):
    """
    Certificate per participant (beneficiary or trainer) in a batch.

    issue_code format:
      <TrainingPlan_ID> D <BatchEndDateYYYYMMDD> I <TRBeneficiary_or_TRTrainer_id>
    """
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, on_delete=models.SET_NULL, null=True,
        related_name='batch_certificates'
    )

    # Link to underlying participant in TrainingRequest
    tr_beneficiary = models.ForeignKey(
        TRBeneficiary, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='certificates'
    )
    tr_trainer = models.ForeignKey(
        TRTrainer, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='certificates'
    )
    tr_staff = models.ForeignKey(
        TRStaff, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='certificates'
    )
    issued_on = models.DateTimeField(blank=True, null=True)
    issue_code = models.CharField(max_length=255, db_index=True, blank=True, null=True)
    attendance_rate = models.CharField(max_length=50, blank=True, null=True)

    class Meta:
        db_table = 'tms_batchparticipantcertificate'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['issue_code']),
        ]

    def clean(self):
        # must have exactly one participant
        if self.tr_beneficiary and self.tr_trainer and self.tr_staff:
            raise ValidationError("Only one of tr_beneficiary or tr_trainer or tr_staff can be set.")
        if not self.tr_beneficiary and not self.tr_trainer and not self.tr_staff:
            raise ValidationError("Either tr_beneficiary or tr_trainer or tr_staff must be set.")

        # must be consistent with batch.participant_type if possible
        if self.batch and self.batch.participant_type:
            t_type = self.batch.participant_type
            if t_type == 'BENEFICIARY' and self.tr_trainer:
                raise ValidationError("For BENEFICIARY participant_type, use tr_beneficiary, not tr_trainer.")
            if t_type == 'TRAINER' and self.tr_beneficiary:
                raise ValidationError("For TRAINER participant_type, use tr_trainer, not tr_beneficiary.")
            if t_type == 'BENEFICIARY' and self.tr_staff:
                raise ValidationError("For BENEFICIARY participant_type, use tr_beneficiary, not tr_staff.")
            if t_type == 'TRAINER' and self.tr_staff:
                raise ValidationError("For TRAINER participant_type, use tr_trainer, not tr_staff.")

    def save(self, *args, **kwargs):
        from django.utils import timezone

        if not self.issued_on:
            self.issued_on = timezone.now()

        # Auto-generate issue_code if missing
        if not self.issue_code and self.batch:
            training_plan_id = self.batch.training_plan_id or 0

            date_part = ""
            if self.batch.end_date:
                # yyyymmdd for deterministic format
                date_part = self.batch.end_date.strftime("%Y%m%d")

            # Pick participant id from TRBeneficiary or TRTrainer
            participant_id_part = ""
            if self.tr_beneficiary_id:
                participant_id_part = str(self.tr_beneficiary_id)
            elif self.tr_trainer_id:
                participant_id_part = str(self.tr_trainer_id)
            elif self.tr_staff_id:
                participant_id_part = str(self.tr_staff_id)

            self.issue_code = f"{training_plan_id}D{date_part}I{participant_id_part}"

        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.issue_code or f"Certificate-{self.id}"

class BeneficiaryAttendanceSummary(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    
    # Traceability Foreign Keys
    batch_beneficiary = models.OneToOneField(
        'BatchBeneficiary', on_delete=models.CASCADE, related_name='attendance_summary',
        null=True, blank=True
    )
    batch_trainer = models.OneToOneField(
        'BatchTrainer', on_delete=models.CASCADE, related_name='attendance_summary',
        null=True, blank=True
    )
    batch_staff = models.OneToOneField(
        'BatchStaff', on_delete=models.CASCADE, related_name='attendance_summary',
        null=True, blank=True
    )
    batch_master_trainer = models.OneToOneField(
        'BatchMasterTrainer', on_delete=models.CASCADE, related_name='attendance_summary',
        null=True, blank=True
    )
    batch = models.ForeignKey(
        'Batch', on_delete=models.CASCADE, related_name='beneficiary_summaries'
    )
    training_request = models.ForeignKey(
        'TrainingRequest', on_delete=models.CASCADE, related_name='all_attendance_summaries'
    )

    # Calculated Metrics
    total_training_days = models.PositiveIntegerField(default=0)
    days_present = models.PositiveIntegerField(default=0)
    attendance_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    
    # Flags
    is_dropout = models.BooleanField(default=False)
    is_successful = models.BooleanField(
        default=False, 
        help_text="True if attendance is >= 80% and participant is NOT a dropout."
    )

    class Meta:
        db_table = 'tms_beneficiaryattendancesummary'
        managed = True
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['training_request']),
            models.Index(fields=['is_dropout']),
            models.Index(fields=['is_successful']),
        ]

    def clean(self):
        # Validation to ensure exactly ONE participant type is linked
        participants = [
            self.batch_beneficiary, 
            self.batch_trainer, 
            self.batch_staff, 
            self.batch_master_trainer
        ]
        
        # Count how many participant records are attached
        active_links = sum(1 for p in participants if p is not None)
        
        if active_links == 0:
            raise ValidationError("A participant (Beneficiary, Trainer, Master Trainer, or Staff) MUST be linked to this attendance summary.")
        elif active_links > 1:
            raise ValidationError("Only ONE participant type can be linked to a single attendance summary.")

    def __str__(self):
        # Safely fetch the name depending on which participant is linked
        if self.batch_beneficiary:
            name = getattr(self.batch_beneficiary.beneficiary, 'member_name', 'Unknown')
        elif self.batch_master_trainer:
            name = getattr(self.batch_master_trainer.master_trainer, 'full_name', getattr(self.batch_master_trainer.master_trainer, 'member_name', 'Unknown'))    
        elif self.batch_trainer:
            name = getattr(self.batch_trainer.trainer, 'full_name', getattr(self.batch_trainer.trainer, 'member_name', 'Unknown'))
        elif self.batch_staff:
            name = getattr(self.batch_staff.staff, 'full_name', getattr(self.batch_staff.staff, 'full_name', 'Unknown'))
        else:
            name = "Unknown"
            
        return f"Summary: {name} - {self.attendance_percentage}%"

class TrainingPartnerAchievement(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    partner = models.ForeignKey(
        TrainingPartner, on_delete=models.CASCADE, related_name='achievements'
    )
    assigned_target = models.ForeignKey(
        TrainingPartnerTargets, on_delete=models.SET_NULL, null=True, blank=True, related_name='achievements'
    )
    batches_completed = models.PositiveIntegerField(default=0)
    financial_year = models.CharField("Financial year", max_length=9, null=True, blank=True)
    training_plan = models.ForeignKey(
        TrainingPlan, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='achievements'
    )
    district = models.ForeignKey(
        MasterDistrict, on_delete=models.SET_NULL, null=True, blank=True
    )
    date_achieved = models.DateField(blank=True, null=True)

    class Meta:
        db_table = 'tms_trainingpartnerachievement'
        managed = True
        indexes = [
            models.Index(fields=['partner']),
            models.Index(fields=['assigned_target']),
            models.Index(fields=['date_achieved']),
        ]

    def __str__(self):
        return f"{self.partner.name} - {self.title}"

class TMSFirstLoginTracker(models.Model):
    master_user = models.OneToOneField(
        MasterUser, 
        on_delete=models.CASCADE, 
        related_name='tms_first_login'
    )
    first_login_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    must_change_password = models.BooleanField(default=True)

    class Meta:
        managed = True
        db_table = 'tms_first_login_tracker'

    def __str__(self):
        return f"{self.master_user.username} - First TMS Login"

# ----------------------------
# Batch History Tracker
# ----------------------------

class BatchHistory(SoftDeleteMixin):
    """
    Automatically tracks date and timestamps of a Batch's status changes.
    Records every transition (DRAFT, PENDING, SCHEDULED, REJECTED, etc.)
    """
    id = models.BigAutoField(primary_key=True)
    batch = models.ForeignKey(
        Batch, 
        on_delete=models.CASCADE, 
        related_name='status_history'
    )
    status = models.CharField(
        max_length=30, 
        choices=Batch.STATUS
    )
    remarks = models.TextField(
        blank=True, 
        null=True, 
        help_text="Stores rejection reasons or automated system tracking remarks."
    )

    class Meta:
        db_table = 'tms_batchhistory'
        managed = True
        ordering = ['-created_at']  # Newest history appears first
        indexes = [
            models.Index(fields=['batch']),
            models.Index(fields=['status']),
            models.Index(fields=['created_at']),
        ]

    def __str__(self):
        batch_identifier = self.batch.code or f"ID-{self.batch.id}"
        return f"Batch {batch_identifier} -> {self.status} on {self.created_at.strftime('%Y-%m-%d %H:%M')}"

# =====================================================================
# SIGNAL: The Engine that makes BatchHistory "Self-Populating"
# =====================================================================

@receiver(post_save, sender=Batch)
def track_batch_status_history(sender, instance, created, **kwargs):
    """
    Automatically creates a BatchHistory record whenever a Batch is created 
    or its status is updated. It compares the current status against the 
    last recorded status to prevent duplicate log entries.
    """
    if created:
        # 1. Triggered when the Batch is first created (e.g., DRAFT)
        BatchHistory.objects.create(
            batch=instance,
            status=instance.status,
            remarks=f"Batch Initialized as {instance.status}.",
            created_by=instance.created_by
        )
    else:
        # 2. Triggered on subsequent updates
        # Fetch the most recent history record for this batch
        last_history = BatchHistory.objects.filter(batch=instance).order_by('-created_at').first()
        
        # Only create a new history row if the status has actually changed
        if not last_history or last_history.status != instance.status:
            
            # Safely capture who made the change
            user = instance.updated_by if instance.updated_by else instance.created_by
            
            # Auto-capture rejection reasons if applicable
            remarks = None
            if instance.status == 'REJECTED' and instance.rejection_reason:
                remarks = f"Rejected Reason: {instance.rejection_reason}"
            else:
                remarks = f"Status automatically transitioned to {instance.status}"
            
            BatchHistory.objects.create(
                batch=instance,
                status=instance.status,
                remarks=remarks,
                created_by=user
            )            

# ----------------------------
# Learning Material Module
# ----------------------------            

class LearningMaterial(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    title = models.CharField("Material Title", max_length=255)
    description = models.TextField("Description", blank=True, null=True)
    
    file = models.FileField(
        upload_to='learning_materials/', 
        help_text='Upload document, PDF, video, or image.'
    )
    
    theme = models.ForeignKey(
        TrainingTheme, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='learning_materials'
    )
    training_plan = models.ForeignKey(
        TrainingPlan, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='learning_materials'
    )

    class Meta:
        db_table = 'tms_learningmaterial'
        managed = True
        indexes = [
            models.Index(fields=['theme']),
            models.Index(fields=['training_plan']),
        ]

    def __str__(self):
        return self.title or f"LearningMaterial-{self.id}"

# ----------------------------
# Portal Summary Nightly Snapshot
# ----------------------------

class TMSPortalSummary(SoftDeleteMixin):
    """
    Stores daily midnight snapshots of the TMS Portal Summary Report at
    STATE, DISTRICT, and BLOCK levels—both overall (training_plan=None)
    and per TrainingPlan.
    """

    SCOPE_LEVEL_CHOICES = [
        ("STATE", "State"),
        ("DISTRICT", "District"),
        ("BLOCK", "Block"),
    ]

    id = models.BigAutoField(primary_key=True)
    snapshot_date = models.DateField(db_index=True)
    financial_year = models.CharField("Financial year", max_length=9, db_index=True)
    scope_level = models.CharField(
        max_length=16, choices=SCOPE_LEVEL_CHOICES, db_index=True
    )

    # Deterministic unique key (prevents MySQL duplicate rows when FK columns are NULL)
    # Format: "{YYYY-MM-DD}|{FY}|{SCOPE}|D{district_id or 0}|B{block_id or 0}|P{plan_id or 0}"
    snapshot_key = models.CharField(max_length=128, unique=True, db_index=True, default="")

    # Geoscope References
    district = models.ForeignKey(
        MasterDistrict,
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        related_name="tms_portal_summaries",
    )
    district_name = models.CharField(max_length=255, null=True, blank=True)

    block = models.ForeignKey(
        MasterBlock,
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        related_name="tms_portal_summaries",
    )
    block_name = models.CharField(max_length=255, null=True, blank=True)
    block_name_local = models.CharField(max_length=255, null=True, blank=True)

    # Theme & Training Plan References (NULL = All Plans overall snapshot)
    theme = models.ForeignKey(
        TrainingTheme,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tms_portal_summaries",
    )
    theme_name = models.CharField(max_length=200, null=True, blank=True)

    training_plan = models.ForeignKey(
        TrainingPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tms_portal_summaries",
    )
    training_plan_name = models.CharField(max_length=255, null=True, blank=True)

    # ---------------------------------------------------------
    # Batch Counts (Columns 1 - 14)
    # ---------------------------------------------------------
    total_batches_created = models.PositiveIntegerField(default=0)
    scheduled_batches = models.PositiveIntegerField(default=0)
    batches_pending_at_dmm = models.PositiveIntegerField(default=0)
    ongoing_batches = models.PositiveIntegerField(default=0)
    completed_batches = models.PositiveIntegerField(default=0)
    completed_batches_for_verification = models.PositiveIntegerField(default=0)
    completed_batch_closed = models.PositiveIntegerField(default=0)
    batches_rejected_by_dmm = models.PositiveIntegerField(default=0)
    total_batches_completed = models.PositiveIntegerField(default=0)

    participants_trained = models.PositiveIntegerField(default=0)
    participants_dropout = models.PositiveIntegerField(default=0)
    total_target = models.BigIntegerField(default=0)
    participants_onboarded = models.PositiveIntegerField(default=0)
    participants_enrolled_in_batches = models.PositiveIntegerField(default=0)
    remaining_participants_for_enrollment = models.PositiveIntegerField(default=0)
    achievement_percentage = models.DecimalField(
        max_digits=9, decimal_places=2, default=0.00
    )

    # ---------------------------------------------------------
    # Participant Counts by Batch Status (Columns 1 - 9)
    # ---------------------------------------------------------
    pax_total_batches_created = models.PositiveIntegerField(default=0)
    pax_scheduled_batches = models.PositiveIntegerField(default=0)
    pax_batches_pending_at_dmm = models.PositiveIntegerField(default=0)
    pax_ongoing_batches = models.PositiveIntegerField(default=0)
    pax_completed_batches = models.PositiveIntegerField(default=0)
    pax_completed_batches_for_verification = models.PositiveIntegerField(default=0)
    pax_completed_batch_closed = models.PositiveIntegerField(default=0)
    pax_batches_rejected_by_dmm = models.PositiveIntegerField(default=0)
    pax_total_batches_completed = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "tms_portal_summary"
        managed = True
        ordering = ["-snapshot_date", "scope_level", "district_name", "block_name"]
        indexes = [
            models.Index(
                fields=["snapshot_date", "financial_year", "scope_level"],
                name="idx_tms_ps_date_fy_scope",
            ),
            models.Index(
                fields=["snapshot_date", "financial_year", "scope_level", "district"],
                name="idx_tms_ps_date_fy_sc_dist",
            ),
            models.Index(
                fields=["snapshot_date", "financial_year", "scope_level", "training_plan"],
                name="idx_tms_ps_date_fy_sc_plan",
            ),
            models.Index(
                fields=["snapshot_date", "financial_year", "scope_level", "theme"],
                name="idx_tms_ps_date_fy_sc_theme",
            ),
        ]

    def to_summary_dict(self):
        """Returns the exact JSON shape expected by PortalSummaryReportAPIView."""
        ach_float = float(self.achievement_percentage or 0)
        return {
            "batch_counts": {
                "1_total_batches_created": self.total_batches_created,
                "2_scheduled_batches": self.scheduled_batches,
                "3_batches_pending_at_dmm": self.batches_pending_at_dmm,
                "4_ongoing_batches": self.ongoing_batches,
                "5_completed_batches": self.completed_batches,
                "6_completed_batches_for_verification": self.completed_batches_for_verification,
                "7_completed_batch_closed": self.completed_batch_closed,
                "8_batches_rejected_by_dmm": self.batches_rejected_by_dmm,
                "9_total_batches_completed": self.total_batches_completed,
                "9a_participants_trained": self.participants_trained,
                "9b_participants_dropout": self.participants_dropout,
                "10_total_target": self.total_target,
                "11_participants_onboarded": self.participants_onboarded,
                "12_participants_enrolled_in_batches": self.participants_enrolled_in_batches,
                "13_remaining_participants_for_enrollment": self.remaining_participants_for_enrollment,
                "14_achievement_percentage": f"{ach_float}%",
            },
            "participant_counts": {
                "1_total_batches_created": self.pax_total_batches_created,
                "2_scheduled_batches": self.pax_scheduled_batches,
                "3_batches_pending_at_dmm": self.pax_batches_pending_at_dmm,
                "4_ongoing_batches": self.pax_ongoing_batches,
                "5_completed_batches": self.pax_completed_batches,
                "6_completed_batches_for_verification": self.pax_completed_batches_for_verification,
                "7_completed_batch_closed": self.pax_completed_batch_closed,
                "8_batches_rejected_by_dmm": self.pax_batches_rejected_by_dmm,
                "9_total_batches_completed": self.pax_total_batches_completed,
                "9a_participants_trained": self.participants_trained,
                "9b_participants_dropout": self.participants_dropout,
                "10_total_target": None,
                "11_participants_onboarded": None,
                "12_participants_enrolled_in_batches": None,
                "13_remaining_participants_for_enrollment": None,
                "14_achievement_percentage": None,
            },
        }

    def __str__(self):
        loc = self.block_name or self.district_name or "UP STATE"
        plan_lbl = self.training_plan_name or "ALL PLANS"
        return f"[{self.snapshot_date}] {self.financial_year} | {self.scope_level} | {loc} | {plan_lbl}"     

# LokOS SHG Sync Tracker Model
class LokosSHGSyncTracker(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)
    lokos_shg_code = models.CharField(max_length=100, unique=True, db_index=True)

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
        ("NOT_FOUND", "Not Found in LokOS"),
    ]
    sync_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    priority = models.PositiveSmallIntegerField(default=5, db_index=True)  # 1 = Urgent/New TR, 5 = Routine

    last_synced_at = models.DateTimeField(null=True, blank=True, db_index=True)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    retry_count = models.PositiveSmallIntegerField(default=0)

    lokos_shg_updated_date = models.CharField(max_length=50, null=True, blank=True)  # from API "updated_date"
    payload_hash = models.CharField(max_length=64, null=True, blank=True)            # SHA-256 to skip unchanged SHGs
    last_error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "tms_lokos_shg_sync_tracker"
        managed = True
        indexes = [
            models.Index(fields=["sync_status", "priority", "last_synced_at"]),
            models.Index(fields=["next_retry_at"]),
        ]        

# Beneficiary PLD Transition Log Model
class BeneficiaryPLDTransitionLog(SoftDeleteMixin):
    id = models.BigAutoField(primary_key=True)

    lokos_shg_code = models.CharField(max_length=100, db_index=True)
    lokos_shg_name = models.CharField(max_length=255, null=True, blank=True)
    lokos_member_code = models.CharField(max_length=100, db_index=True)
    member_name = models.CharField(max_length=255, null=True, blank=True)

    # Latest active TRBeneficiary reference & geography snapshot
    tr_beneficiary = models.ForeignKey(
        TRBeneficiary, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="pld_transitions"
    )
    district = models.ForeignKey(MasterDistrict, on_delete=models.DO_NOTHING, null=True, blank=True)
    block = models.ForeignKey(MasterBlock, on_delete=models.DO_NOTHING, null=True, blank=True)
    panchayat = models.ForeignKey(MasterPanchayat, on_delete=models.DO_NOTHING, null=True, blank=True)
    village = models.ForeignKey(MasterVillage, on_delete=models.DO_NOTHING, null=True, blank=True)

    # Transition Details
    TRANSITION_CHOICES = [
        ("FALSE_TO_TRUE", "False -> True (Became PLD)"),
        ("TRUE_TO_FALSE", "True -> False (Removed from PLD)"),
    ]
    previous_pld_status = models.BooleanField()
    new_pld_status = models.BooleanField()
    transition_type = models.CharField(max_length=20, choices=TRANSITION_CHOICES, db_index=True)
    transitioned_at = models.DateTimeField(default=timezone.now, db_index=True)
    lokos_member_updated_date = models.CharField(max_length=50, null=True, blank=True)

    # All 3 Occupations Snapshot at Time of Transition
    pri_occupation = models.CharField(max_length=255, null=True, blank=True)
    sec_occupation = models.CharField(max_length=255, null=True, blank=True)
    tert_occupation = models.CharField(max_length=255, null=True, blank=True)

    # Previous Occupations (Optional audit comparison)
    prev_pri_occupation = models.CharField(max_length=255, null=True, blank=True)
    prev_sec_occupation = models.CharField(max_length=255, null=True, blank=True)
    prev_tert_occupation = models.CharField(max_length=255, null=True, blank=True)

    # Distinguishes first-ever backfill from genuine live transitions
    is_initial_sync = models.BooleanField(default=False, db_index=True)

    class Meta:
        db_table = "tms_beneficiary_pld_transition_log"
        managed = True
        ordering = ["-transitioned_at"]
        indexes = [
            models.Index(fields=["lokos_member_code", "transitioned_at"]),
            models.Index(fields=["transition_type", "transitioned_at"]),
            models.Index(fields=["district", "block", "transitioned_at"]),
            models.Index(fields=["is_initial_sync", "transition_type"]),
        ]        