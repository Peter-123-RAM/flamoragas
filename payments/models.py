
import uuid
from decimal import Decimal

from django.db import models
from django.db.models import Q
from django.utils import timezone


# =========================================================
# VENDOR REGISTRATION SETTINGS
# =========================================================

class VendorRegistrationSettings(models.Model):

    registration_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('100.00'),
        help_text='Registration fee charged to new vendors in Kenyan Shillings.'
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Vendor Registration Setting'
        verbose_name_plural = 'Vendor Registration Settings'

    def __str__(self):
        return f"Vendor Registration Fee: KSh {self.registration_fee}"

    @classmethod
    def get_registration_fee(cls):
        """
        Retrieve the current vendor registration fee.

        Creates the default settings record if it does not exist.
        """
        settings_obj, created = cls.objects.get_or_create(
            pk=1,
            defaults={
                'registration_fee': Decimal('100.00')
            }
        )

        return settings_obj.registration_fee

    def save(self, *args, **kwargs):
        # Keep only one global registration settings record.
        self.pk = 1
        super().save(*args, **kwargs)


# =========================================================
# CUSTOMER ORDER PAYMENTS
# =========================================================

class Payment(models.Model):

    class Method(models.TextChoices):
        MPESA = 'MPESA', 'M-Pesa'
        COD = 'COD', 'Cash on Delivery'

    class Status(models.TextChoices):
        INITIATED = 'INITIATED', 'Initiated'
        PENDING = 'PENDING', 'Pending Confirmation'
        SUCCESS = 'SUCCESS', 'Successful'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'
        REVERSED = 'REVERSED', 'Reversed'

    payment_reference = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    order = models.ForeignKey(
        'orders.Order',
        on_delete=models.PROTECT,
        related_name='payments'
    )

    method = models.CharField(
        max_length=20,
        choices=Method.choices,
        default=Method.MPESA
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    currency = models.CharField(
        max_length=3,
        default='KES'
    )

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    merchant_request_id = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        db_index=True
    )

    checkout_request_id = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        unique=True
    )

    mpesa_receipt_number = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        unique=True
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INITIATED,
        db_index=True
    )

    result_code = models.CharField(
        max_length=20,
        blank=True
    )

    result_description = models.TextField(
        blank=True
    )

    callback_data = models.JSONField(
        default=dict,
        blank=True
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        ordering = ['-created_at']

        verbose_name = 'Payment'
        verbose_name_plural = 'Payments'

        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_must_be_positive'
            ),

            models.UniqueConstraint(
                fields=['order'],
                condition=Q(status='SUCCESS'),
                name='one_successful_payment_per_order'
            ),
        ]

        indexes = [
            models.Index(
                fields=['order', 'status'],
                name='payment_order_status_idx'
            ),

            models.Index(
                fields=['status', 'created_at'],
                name='payment_status_date_idx'
            ),
        ]

    def __str__(self):
        return (
            f"Payment {self.payment_reference} - "
            f"Order {self.order.order_number} - "
            f"{self.get_status_display()}"
        )

    @property
    def is_successful(self):
        return self.status == self.Status.SUCCESS

    @property
    def is_pending(self):
        return self.status in [
            self.Status.INITIATED,
            self.Status.PENDING
        ]

    @property
    def is_failed(self):
        return self.status == self.Status.FAILED

    @property
    def is_cancelled(self):
        return self.status == self.Status.CANCELLED

    @property
    def is_reversed(self):
        return self.status == self.Status.REVERSED

    def mark_as_successful(self):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.SUCCESS

        if not self.paid_at:
            self.paid_at = timezone.now()

        self.save(
            update_fields=[
                'status',
                'paid_at',
                'updated_at'
            ]
        )

    def mark_as_failed(self, description=''):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.FAILED

        if description:
            self.result_description = description

        self.save(
            update_fields=[
                'status',
                'result_description',
                'updated_at'
            ]
        )

    def mark_as_cancelled(self, description=''):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.CANCELLED

        if description:
            self.result_description = description

        self.save(
            update_fields=[
                'status',
                'result_description',
                'updated_at'
            ]
        )

    def mark_as_reversed(self, description=''):
        self.status = self.Status.REVERSED

        if description:
            self.result_description = description

        self.save(
            update_fields=[
                'status',
                'result_description',
                'updated_at'
            ]
        )


# =========================================================
# VENDOR REGISTRATION PAYMENTS
# =========================================================

class VendorRegistrationPayment(models.Model):

    class Status(models.TextChoices):
        INITIATED = 'INITIATED', 'Initiated'
        PENDING = 'PENDING', 'Pending Confirmation'
        SUCCESS = 'SUCCESS', 'Successful'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    payment_reference = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    vendor = models.ForeignKey(
        'vendors.Vendor',
        on_delete=models.PROTECT,
        related_name='registration_payments'
    )

    # The amount must always be supplied from
    # VendorRegistrationSettings when creating a payment.
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    currency = models.CharField(
        max_length=3,
        default='KES'
    )

    phone_number = models.CharField(
        max_length=20
    )

    merchant_request_id = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        db_index=True
    )

    checkout_request_id = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        unique=True
    )

    mpesa_receipt_number = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        unique=True
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INITIATED,
        db_index=True
    )

    result_code = models.CharField(
        max_length=20,
        blank=True
    )

    result_description = models.TextField(
        blank=True
    )

    callback_data = models.JSONField(
        default=dict,
        blank=True
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        ordering = ['-created_at']

        verbose_name = 'Vendor Registration Payment'
        verbose_name_plural = 'Vendor Registration Payments'

        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='vendor_reg_payment_positive'
            ),

            models.UniqueConstraint(
                fields=['vendor'],
                condition=Q(status='SUCCESS'),
                name='one_successful_vendor_registration_payment'
            ),
        ]

        indexes = [
            models.Index(
                fields=['vendor', 'status'],
                name='vendor_reg_payment_status_idx'
            ),

            models.Index(
                fields=['status', 'created_at'],
                name='vendor_reg_payment_date_idx'
            ),
        ]

    def __str__(self):
        return (
            f"Vendor Registration Payment "
            f"{self.payment_reference} - "
            f"{self.vendor.business_name} - "
            f"{self.get_status_display()}"
        )

    @property
    def is_successful(self):
        return self.status == self.Status.SUCCESS

    @property
    def is_pending(self):
        return self.status in [
            self.Status.INITIATED,
            self.Status.PENDING
        ]

    @property
    def is_failed(self):
        return self.status == self.Status.FAILED

    @property
    def is_cancelled(self):
        return self.status == self.Status.CANCELLED

    def mark_as_successful(self):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.SUCCESS

        if not self.paid_at:
            self.paid_at = timezone.now()

        self.save(
            update_fields=[
                'status',
                'paid_at',
                'updated_at'
            ]
        )

    def mark_as_failed(self, description=''):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.FAILED

        if description:
            self.result_description = description

        self.save(
            update_fields=[
                'status',
                'result_description',
                'updated_at'
            ]
        )

    def mark_as_cancelled(self, description=''):
        if self.status == self.Status.SUCCESS:
            return

        self.status = self.Status.CANCELLED

        if description:
            self.result_description = description

        self.save(
            update_fields=[
                'status',
                'result_description',
                'updated_at'
            ]
        )
