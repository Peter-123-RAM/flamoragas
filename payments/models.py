
import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone


class Payment(models.Model):

    # -----------------------------------------------------
    # PAYMENT METHODS
    # -----------------------------------------------------

    class Method(models.TextChoices):
        MPESA = 'MPESA', 'M-Pesa'
        COD = 'COD', 'Cash on Delivery'

    # -----------------------------------------------------
    # PAYMENT STATUSES
    # -----------------------------------------------------

    class Status(models.TextChoices):
        INITIATED = 'INITIATED', 'Initiated'
        PENDING = 'PENDING', 'Pending Confirmation'
        SUCCESS = 'SUCCESS', 'Successful'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'
        REVERSED = 'REVERSED', 'Reversed'

    # -----------------------------------------------------
    # UNIQUE PAYMENT REFERENCE
    # -----------------------------------------------------

    payment_reference = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    # -----------------------------------------------------
    # RELATED ORDER
    # -----------------------------------------------------

    order = models.ForeignKey(
        'orders.Order',
        on_delete=models.PROTECT,
        related_name='payments'
    )

    # -----------------------------------------------------
    # PAYMENT METHOD
    # -----------------------------------------------------

    method = models.CharField(
        max_length=20,
        choices=Method.choices,
        default=Method.MPESA
    )

    # -----------------------------------------------------
    # PAYMENT AMOUNT
    # -----------------------------------------------------

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    currency = models.CharField(
        max_length=3,
        default='KES'
    )

    # -----------------------------------------------------
    # CUSTOMER PHONE NUMBER
    # -----------------------------------------------------

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    # -----------------------------------------------------
    # SAFARICOM TRANSACTION IDENTIFIERS
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # PAYMENT STATUS
    # -----------------------------------------------------

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INITIATED,
        db_index=True
    )

    # -----------------------------------------------------
    # DARAJA RESPONSE DETAILS
    # -----------------------------------------------------

    result_code = models.CharField(
        max_length=20,
        blank=True
    )

    result_description = models.TextField(
        blank=True
    )

    # -----------------------------------------------------
    # SAFARICOM CALLBACK DATA
    # -----------------------------------------------------

    callback_data = models.JSONField(
        default=dict,
        blank=True
    )

    # -----------------------------------------------------
    # PAYMENT TIMESTAMPS
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # DATABASE CONFIGURATION
    # -----------------------------------------------------

    class Meta:

        ordering = ['-created_at']

        verbose_name = 'Payment'
        verbose_name_plural = 'Payments'

        constraints = [

            # Payment amount must be greater than zero.
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_must_be_positive'
            ),

            # An order cannot have multiple successful payments.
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

    # -----------------------------------------------------
    # STRING REPRESENTATION
    # -----------------------------------------------------

    def __str__(self):

        return (
            f"Payment {self.payment_reference} - "
            f"Order {self.order.order_number} - "
            f"{self.get_status_display()}"
        )

    # -----------------------------------------------------
    # PAYMENT PROPERTIES
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # MARK PAYMENT AS SUCCESSFUL
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # MARK PAYMENT AS FAILED
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # MARK PAYMENT AS CANCELLED
    # -----------------------------------------------------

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

    # -----------------------------------------------------
    # MARK PAYMENT AS REVERSED
    # -----------------------------------------------------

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
